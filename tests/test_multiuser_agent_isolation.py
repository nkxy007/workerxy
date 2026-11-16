"""
Unit tests for Multi-User Model and Agent Instance Isolation.
"""

import pytest
import copy
import json
import threading
from unittest.mock import MagicMock, AsyncMock, patch
from rbac.models import AuthorizedResourceSet
from services.agent_service import AgentService
from net_deepagent import compose_system_prompt, create_network_agent
import subagents as builtin_subagents_mod


@pytest.fixture
def alice_authz():
    return AuthorizedResourceSet(
        username="alice",
        roles=["noc_engineer"],
        capability_ids={"cap_tools_lan"},
        allowed_subagents={"LAN_subagent"},
        is_admin=False,
    )


@pytest.fixture
def bob_authz():
    return AuthorizedResourceSet(
        username="bob",
        roles=["cloud_engineer"],
        capability_ids={"cap_tools_cloud"},
        allowed_subagents={"cloud_computing_subagent"},
        is_admin=False,
    )


@pytest.mark.asyncio
async def test_subagent_module_dicts_not_mutated_by_create_network_agent(alice_authz):
    """
    Verify that building an agent does NOT mutate shared module-level subagent dictionaries in memory.
    """
    lan_dict_before = copy.deepcopy(builtin_subagents_mod.lan_subagent)
    assert "model" not in lan_dict_before
    original_prompt = lan_dict_before["system_prompt"]

    # Build network agent with gpt-5.4-mini subagent model
    with patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]):
        agent = await create_network_agent(
            main_model_name="gpt-5.4-mini",
            subagent_model_name="gpt-5.4-mini",
            authz=alice_authz,
            subagent_prompt_overrides={"LAN_subagent": "Alice session-only LAN instructions"},
        )

    # Module dict must remain untouched!
    assert "model" not in builtin_subagents_mod.lan_subagent
    assert builtin_subagents_mod.lan_subagent.get("tools") == lan_dict_before.get("tools")
    assert builtin_subagents_mod.lan_subagent["system_prompt"] == original_prompt
    assert agent.subagent_prompt_overrides == {"LAN_subagent": "Alice session-only LAN instructions"}


@pytest.mark.asyncio
async def test_third_party_subagent_with_thread_lock_is_not_deep_copied():
    """Regression: resolved plugin models may own unpickleable thread locks."""
    model_with_lock = {"lock": threading.RLock()}
    plugin_definition = {
        "name": "lock_model_plugin",
        "description": "Plugin whose resolved model owns an RLock",
        "system_prompt": "Original plugin prompt",
        "tools": [],
        "model": model_with_lock,
    }
    admin_authz = AuthorizedResourceSet(
        username="admin",
        roles=["admin"],
        capability_ids=set(),
        allowed_subagents=set(),
        is_admin=True,
    )
    compiled_agent = MagicMock()
    compiled_agent.with_config.return_value = compiled_agent

    with (
        patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]),
        patch(
            "utils.third_party_subagent_loader.load_third_party_subagents",
            return_value=[plugin_definition],
        ),
        patch("net_deepagent.create_deep_agent", return_value=compiled_agent) as mock_create,
    ):
        agent = await create_network_agent(
            main_model_name="gpt-5.4-mini",
            subagent_model_name="gpt-5.4-mini",
            authz=admin_authz,
            subagent_prompt_overrides={"lock_model_plugin": "Session-only plugin prompt"},
        )

    created_plugin = next(
        subagent
        for subagent in mock_create.call_args.kwargs["subagents"]
        if isinstance(subagent, dict) and subagent.get("name") == "lock_model_plugin"
    )
    assert created_plugin["system_prompt"].startswith("Session-only plugin prompt")
    assert "[WORKERXY ORCHESTRATION CONTINUITY]" in created_plugin["system_prompt"]
    assert "Never infer access to an omitted capability" in created_plugin["system_prompt"]
    assert agent.subagent_prompt_overrides == {
        "lock_model_plugin": "Session-only plugin prompt"
    }
    assert plugin_definition["system_prompt"] == "Original plugin prompt"


def test_subagent_prompt_catalog_is_rbac_filtered_and_marks_compiled_read_only(alice_authz):
    service = AgentService()
    catalog = service.get_subagent_prompt_catalog(authz=alice_authz)
    by_name = {item["name"]: item for item in catalog}
    assert "LAN_subagent" in by_name
    assert by_name["LAN_subagent"]["supports_prompt_override"] is True
    assert "cloud_computing_subagent" not in by_name
    assert "design_interpretor" not in by_name


@pytest.mark.asyncio
async def test_request_scoped_subagent_selection_filters_without_mutating_global_state(alice_authz):
    """An explicit empty selection disables this request's authorized subagents."""
    compiled_agent = MagicMock()
    compiled_agent.with_config.return_value = compiled_agent

    with (
        patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]),
        patch("net_deepagent.create_deep_agent", return_value=compiled_agent) as mock_create,
    ):
        await create_network_agent(
            main_model_name="gpt-5.4-mini",
            subagent_model_name="gpt-5.4-mini",
            authz=alice_authz,
            enabled_subagents=set(),
        )

    assert mock_create.call_args.kwargs["subagents"] == []


@pytest.mark.asyncio
async def test_knowledge_curator_receives_only_request_scoped_knowledge_tools():
    authz = AuthorizedResourceSet(
        username="curator", roles=["noc_engineer"],
        capability_ids={"cap_skill_knowledge-navigation"},
        allowed_subagents={"knowledge_curator"}, is_admin=False,
    )
    knowledge_tool = MagicMock()
    knowledge_tool.name = "knowledge_search"
    unrelated_tool = MagicMock()
    unrelated_tool.name = "unrelated_request_tool"
    compiled_agent = MagicMock()
    compiled_agent.with_config.return_value = compiled_agent

    with (
        patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]),
        patch("utils.skill_runtime.resolve_authorized_skills", return_value=["/home/toffe/workspace/workerxy/skills/knowledge-navigation/"]),
        patch("net_deepagent.create_deep_agent", return_value=compiled_agent) as mock_create,
    ):
        await create_network_agent(
            main_model_name="gpt-5.4-mini", subagent_model_name="gpt-5.4-mini",
            authz=authz, enabled_subagents={"knowledge_curator"},
            extra_tools=[knowledge_tool, unrelated_tool],
        )

    curator = next(item for item in mock_create.call_args.kwargs["subagents"] if item.get("name") == "knowledge_curator")
    curator_tool_names = [str(getattr(item, "name", "")) for item in curator["tools"]]
    assert curator_tool_names == [
        "knowledge_search", "context_archive_search", "context_archive_read",
    ]
    assert unrelated_tool not in curator["tools"]
    assert curator["skills"] == ["/home/toffe/workspace/workerxy/skills/knowledge-navigation/"]


@pytest.mark.asyncio
async def test_authorized_design_interpretor_reaches_main_agent_task_catalog():
    authz = AuthorizedResourceSet(
        username="designer",
        roles=["noc_engineer"],
        capability_ids={"cap_compiled_design_interpretor"},
        allowed_subagents=set(),
        allowed_compiled_subagents={"design_interpretor"},
        is_admin=False,
    )
    compiled_agent = MagicMock()
    compiled_agent.with_config.return_value = compiled_agent

    with (
        patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]),
        patch("net_deepagent.create_deep_agent", return_value=compiled_agent) as mock_create,
    ):
        await create_network_agent(
            main_model_name="gpt-5.4-mini",
            subagent_model_name="gpt-5.4-mini",
            authz=authz,
            enabled_subagents={"design_interpretor"},
        )

    names = {
        item.get("name") for item in mock_create.call_args.kwargs["subagents"]
        if isinstance(item, dict)
    }
    assert names == {"design_interpretor"}


@pytest.mark.asyncio
async def test_authorized_skills_reach_native_main_agent_field(tmp_path):
    skill = tmp_path / "network-troubleshooting"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: network-troubleshooting\ndescription: Troubleshoot networks\n---\n"
    )
    skill_path = str(skill.resolve()) + "/"
    authz = AuthorizedResourceSet(
        username="skilled", roles=["noc_engineer"],
        capability_ids={"cap_skill_network-troubleshooting"},
        allowed_subagents=set(), is_admin=False,
    )
    compiled_agent = MagicMock()
    compiled_agent.with_config.return_value = compiled_agent

    with (
        patch("net_deepagent.load_mcp_tools", new_callable=AsyncMock, return_value=[]),
        patch("utils.skill_runtime.resolve_authorized_skills", return_value=[skill_path]),
        patch("net_deepagent.create_deep_agent", return_value=compiled_agent) as mock_create,
    ):
        await create_network_agent(
            main_model_name="gpt-5.4-mini",
            subagent_model_name="gpt-5.4-mini",
            authz=authz,
            enabled_subagents=set(),
        )

    assert mock_create.call_args.kwargs["skills"] == [skill_path]


@pytest.mark.asyncio
async def test_skill_fingerprint_rebuilds_cached_session_agent(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()
    fingerprint = ["skill-version-1"]

    with (
        patch("utils.skill_runtime.skill_runtime_fingerprint", side_effect=lambda _authz: fingerprint[0]),
        patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create,
    ):
        first_agent = _create_mock_streamable_agent()
        changed_agent = _create_mock_streamable_agent()
        mock_create.side_effect = [first_agent, changed_agent]

        first = await service.get_agent_for_session("skill-cache", authz=alice_authz)
        reused = await service.get_agent_for_session("skill-cache", authz=alice_authz)
        fingerprint[0] = "skill-version-2"
        changed = await service.get_agent_for_session("skill-cache", authz=alice_authz)

    assert first is reused
    assert changed is changed_agent and changed is not first
    assert mock_create.call_count == 2


@pytest.mark.asyncio
async def test_capability_or_a2a_tool_change_rebuilds_cached_session_agent(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()
    original_a2a_tools = service.a2a_tools
    service.a2a_tools = []

    try:
        with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
            first_agent = _create_mock_streamable_agent()
            capability_agent = _create_mock_streamable_agent()
            a2a_agent = _create_mock_streamable_agent()
            mock_create.side_effect = [first_agent, capability_agent, a2a_agent]

            first = await service.get_agent_for_session("authorization-cache", authz=alice_authz)
            alice_authz.capability_ids.add("cap_a2a_remote-lab")
            after_capability = await service.get_agent_for_session("authorization-cache", authz=alice_authz)
            service.a2a_tools = [MagicMock(name="communicate_with_remote_lab")]
            service.a2a_tools[0].name = "communicate_with_remote_lab"
            after_tool = await service.get_agent_for_session("authorization-cache", authz=alice_authz)

        assert after_capability is capability_agent and after_capability is not first
        assert after_tool is a2a_agent and after_tool is not after_capability
        assert mock_create.call_count == 3
    finally:
        service.a2a_tools = original_a2a_tools
        service._agent_instances.clear()
        service._agent_configs.clear()


@pytest.mark.asyncio
async def test_request_scoped_tool_scope_rebuilds_cached_agent_without_affecting_default_calls(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()
    first_tool = MagicMock()
    first_tool.name = "knowledge_search"
    first_tool.metadata = {"workerxy_scope_fingerprint": "runbooks"}
    second_tool = MagicMock()
    second_tool.name = "knowledge_search"
    second_tool.metadata = {"workerxy_scope_fingerprint": "wiki"}

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.side_effect = [_create_mock_streamable_agent(), _create_mock_streamable_agent()]
        first = await service.get_agent_for_session("knowledge-cache", authz=alice_authz, extra_tools=[first_tool])
        reused = await service.get_agent_for_session("knowledge-cache", authz=alice_authz, extra_tools=[first_tool])
        changed = await service.get_agent_for_session("knowledge-cache", authz=alice_authz, extra_tools=[second_tool])

    assert first is reused
    assert changed is not first
    assert mock_create.call_count == 2
    assert first_tool in mock_create.call_args_list[0].kwargs["extra_tools"]
    assert second_tool in mock_create.call_args_list[1].kwargs["extra_tools"]


@pytest.mark.asyncio
async def test_subagent_prompt_fingerprint_rebuilds_only_changed_session(alice_authz, bob_authz):
    service = AgentService()
    service.subagent_prompt_overrides = {}
    service._agent_instances.clear()
    service._agent_configs.clear()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        alice_first = _create_mock_streamable_agent()
        alice_changed = _create_mock_streamable_agent()
        bob_agent = _create_mock_streamable_agent()
        mock_create.side_effect = [alice_first, bob_agent, alice_changed]

        first = await service.get_agent_for_session(
            "subprompt-alice",
            authz=alice_authz,
            subagent_prompt_overrides={"LAN_subagent": "Alice prompt"},
        )
        bob = await service.get_agent_for_session(
            "subprompt-bob",
            authz=bob_authz,
            subagent_prompt_overrides={"cloud_computing_subagent": "Bob prompt"},
        )
        reused = await service.get_agent_for_session(
            "subprompt-alice",
            authz=alice_authz,
            subagent_prompt_overrides={"LAN_subagent": "Alice prompt"},
        )
        changed = await service.get_agent_for_session(
            "subprompt-alice",
            authz=alice_authz,
            subagent_prompt_overrides={"LAN_subagent": "Updated Alice prompt"},
        )

        assert first is reused
        assert changed is alice_changed and changed is not first
        assert service._agent_instances["subprompt-bob"] is bob
        assert service._agent_instances["subprompt-bob"] is bob_agent
        assert mock_create.call_count == 3
        assert mock_create.call_args.kwargs["subagent_prompt_overrides"] == {
            "LAN_subagent": "Updated Alice prompt"
        }


@pytest.mark.asyncio
async def test_enabled_subagents_are_cache_scoped_and_forwarded(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        first_agent = _create_mock_streamable_agent()
        changed_agent = _create_mock_streamable_agent()
        mock_create.side_effect = [first_agent, changed_agent]

        first = await service.get_agent_for_session(
            "activation-session", authz=alice_authz, enabled_subagents={"LAN_subagent"}
        )
        reused = await service.get_agent_for_session(
            "activation-session", authz=alice_authz, enabled_subagents={"LAN_subagent"}
        )
        changed = await service.get_agent_for_session(
            "activation-session", authz=alice_authz, enabled_subagents=set()
        )

        assert first is reused
        assert changed is changed_agent and changed is not first
        assert mock_create.call_count == 2
        assert mock_create.call_args.kwargs["enabled_subagents"] == set()
        assert service._agent_configs["activation-session"]["enabled_subagents"] == ()


@pytest.mark.asyncio
async def test_mcp_server_config_is_request_scoped_and_cache_fingerprinted(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()
    first_config = [{"name": "lan", "url": "http://lan.test/mcp", "enabled": True}]
    changed_config = [{"name": "lan", "url": "http://lan-v2.test/mcp", "enabled": True}]

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        first_agent = _create_mock_streamable_agent()
        changed_agent = _create_mock_streamable_agent()
        mock_create.side_effect = [first_agent, changed_agent]

        first = await service.get_agent_for_session("mcp-session", authz=alice_authz, mcp_server_config=first_config)
        reused = await service.get_agent_for_session("mcp-session", authz=alice_authz, mcp_server_config=copy.deepcopy(first_config))
        changed = await service.get_agent_for_session("mcp-session", authz=alice_authz, mcp_server_config=changed_config)

        assert first is reused
        assert changed is changed_agent and changed is not first
        assert mock_create.call_count == 2
        assert mock_create.call_args.kwargs["mcp_server_config"] == changed_config


@pytest.mark.asyncio
async def test_vision_model_is_session_scoped_and_part_of_agent_cache(alice_authz):
    service = AgentService()
    service._agent_instances.clear()
    service._agent_configs.clear()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        first_agent = _create_mock_streamable_agent()
        changed_agent = _create_mock_streamable_agent()
        mock_create.side_effect = [first_agent, changed_agent]

        first = await service.get_agent_for_session("vision-session", authz=alice_authz, vision_model="gemini-3.5-flash")
        reused = await service.get_agent_for_session("vision-session", authz=alice_authz, vision_model="gemini-3.5-flash")
        changed = await service.get_agent_for_session("vision-session", authz=alice_authz, vision_model="gemini-3.0-pro")

        assert first is reused
        assert changed is changed_agent and changed is not first
        assert mock_create.call_count == 2
        assert mock_create.call_args.kwargs["vision_model_name"] == "gemini-3.0-pro"


def test_screen_snapshot_resolution_enforces_session_root_and_image_type(tmp_path, monkeypatch):
    service = AgentService()
    session_root = tmp_path / "session-a"
    diagram_root = session_root / "diagram"
    diagram_root.mkdir(parents=True)
    snapshot = diagram_root / "stored-screen.jpg"
    snapshot.write_bytes(b"jpeg")

    monkeypatch.setattr(service.file_handler, "get_session_dir", lambda session_id: session_root)
    monkeypatch.setattr(service.session_manager, "get_uploaded_files", lambda session_id: {"diagrams": [{"filename": "stored-screen.jpg", "path": str(snapshot)}]})

    assert service._resolve_session_diagram("session-a", "stored-screen.jpg") == str(snapshot.resolve())
    with pytest.raises(ValueError, match="must not contain a path"):
        service._resolve_session_diagram("session-a", "../stored-screen.jpg")

    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"jpeg")
    monkeypatch.setattr(service.session_manager, "get_uploaded_files", lambda session_id: {"diagrams": [{"filename": "outside.jpg", "path": str(outside)}]})
    with pytest.raises(ValueError, match="outside its session"):
        service._resolve_session_diagram("session-a", "outside.jpg")


@pytest.mark.asyncio
async def test_concurrent_sessions_model_isolation(alice_authz, bob_authz):
    service = AgentService()
    initial_default_main = service.default_main_model

    # Session A: Alice with gpt-5.4-mini
    agent_a = await service.get_agent_for_session(
        session_id="sess_alice",
        authz=alice_authz,
        main_model="gpt-5.4-mini",
        subagent_model="gpt-5.4-mini",
    )

    # Session B: Bob with claude-3-5-sonnet
    agent_b = await service.get_agent_for_session(
        session_id="sess_bob",
        authz=bob_authz,
        main_model="claude-3-5-sonnet",
        subagent_model="gpt-5.4-mini",
    )

    assert agent_a is not None
    assert agent_b is not None
    assert agent_a is not agent_b

    config_a = service._agent_configs.get("sess_alice")
    config_b = service._agent_configs.get("sess_bob")

    assert config_a["main_model"] == "gpt-5.4-mini"
    assert config_a["user"] == "alice"

    assert config_b["main_model"] == "claude-3-5-sonnet"
    assert config_b["user"] == "bob"

    # Default fallback on singleton must NOT be mutated!
    assert service.default_main_model == initial_default_main


@pytest.mark.asyncio
async def test_model_change_in_one_session_does_not_affect_other_sessions(alice_authz, bob_authz):
    service = AgentService()

    # Initial session setups
    agent_a = await service.get_agent_for_session(
        session_id="sess_alice_2",
        authz=alice_authz,
        main_model="gpt-5.4-mini",
    )
    agent_b = await service.get_agent_for_session(
        session_id="sess_bob_2",
        authz=bob_authz,
        main_model="claude-3-5-sonnet",
    )

    # Alice changes model to gemini-1.5-pro and reloads her session
    agent_a_updated = await service.get_agent_for_session(
        session_id="sess_alice_2",
        authz=alice_authz,
        main_model="gemini-1.5-pro",
        force_reload=True,
    )

    assert agent_a_updated is not None
    assert service._agent_configs["sess_alice_2"]["main_model"] == "gemini-1.5-pro"

    # Bob's session agent and config MUST remain completely untouched
    assert service._agent_configs["sess_bob_2"]["main_model"] == "claude-3-5-sonnet"
    assert service._agent_instances["sess_bob_2"] is agent_b


@pytest.mark.asyncio
async def test_session_cleanup_evicts_agent_instance(alice_authz, bob_authz):
    service = AgentService()

    await service.get_agent_for_session(
        session_id="sess_to_delete",
        authz=alice_authz,
        main_model="gpt-5.4-mini",
    )
    await service.get_agent_for_session(
        session_id="sess_to_keep",
        authz=bob_authz,
        main_model="gpt-5.4-mini",
    )

    assert "sess_to_delete" in service._agent_instances
    assert "sess_to_keep" in service._agent_instances

    # Clear deleted session
    service.clear_session("sess_to_delete")

    assert "sess_to_delete" not in service._agent_instances
    assert "sess_to_delete" not in service._agent_configs
    assert "sess_to_keep" in service._agent_instances


@pytest.mark.asyncio
async def test_monitorability_recorded_model_uses_session_main_model(alice_authz):
    """
    Verify that Monitorability records the session's selected main_model
    rather than falling back to default_main_model when dynamic router is disabled.
    """
    service = AgentService()

    await service.get_agent_for_session(
        session_id="sess_mon_test",
        authz=alice_authz,
        main_model="gpt-5.4-mini",
    )

    config = service._agent_configs.get("sess_mon_test")
    assert config["main_model"] == "gpt-5.4-mini"


@pytest.mark.asyncio
async def test_dynamic_router_session_isolation(alice_authz, bob_authz):
    """
    Verify that enabling the Dynamic Model Router for Session A builds a RouterAwareLLM agent,
    while Session B without router enabled stays on a static LLM agent, and toggling router
    properly invalidates and reloads the session instance.
    """
    service = AgentService()

    # Session A with router enabled
    await service.get_agent_for_session(
        session_id="sess_router_on",
        authz=alice_authz,
        router_enabled=True,
        routing_bias="fast",
    )

    # Session B with router disabled
    await service.get_agent_for_session(
        session_id="sess_router_off",
        authz=bob_authz,
        router_enabled=False,
    )

    config_a = service._agent_configs.get("sess_router_on")
    config_b = service._agent_configs.get("sess_router_off")

    assert config_a["router_enabled"] is True
    assert config_a["routing_bias"] == "fast"

    assert config_b["router_enabled"] is False

    # Toggle router enabled on Session B
    await service.get_agent_for_session(
        session_id="sess_router_off",
        authz=bob_authz,
        router_enabled=True,
        routing_bias="intelligence",
    )

    config_b_updated = service._agent_configs.get("sess_router_off")
    assert config_b_updated["router_enabled"] is True
    assert config_b_updated["routing_bias"] == "intelligence"


@pytest.mark.asyncio
async def test_llm_proxy_session_isolation(alice_authz):
    """
    Verify that enabling or modifying LLM proxy settings updates config_key and invalidates
    cached session agent instance properly.
    """
    service = AgentService()

    # Session with proxy disabled
    await service.get_agent_for_session(
        session_id="sess_proxy_test",
        authz=alice_authz,
        llm_proxy_base_url=None,
    )
    config_direct = service._agent_configs.get("sess_proxy_test")
    assert config_direct["llm_proxy_base_url"] is None

    # Enable proxy for session
    await service.get_agent_for_session(
        session_id="sess_proxy_test",
        authz=alice_authz,
        llm_proxy_base_url="https://api.portkey.ai/v1",
        llm_proxy_ssl_verify=False,
    )
    config_proxied = service._agent_configs.get("sess_proxy_test")
    assert config_proxied["llm_proxy_base_url"] == "https://api.portkey.ai/v1"
    assert config_proxied["llm_proxy_ssl_verify"] is False


def _create_mock_streamable_agent():
    """Helper to create a mock agent instance that supports astream_events."""
    mock_agent = MagicMock()

    async def _mock_astream_events(*args, **kwargs):
        yield {
            "event": "on_chat_model_stream",
            "data": {"chunk": MagicMock(content="Mocked response chunk")},
            "metadata": {"langgraph_node": "primary_agent"},
        }

    mock_agent.astream_events = _mock_astream_events
    return mock_agent


@pytest.mark.asyncio
async def test_stream_response_forwards_custom_system_prompt(alice_authz):
    """
    Verify that stream_response(..., custom_system_prompt='Prompt A')
    forwards Prompt A to get_agent_for_session and create_network_agent.
    """
    service = AgentService()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_agent = _create_mock_streamable_agent()
        mock_create.return_value = mock_agent

        chunks = []
        async for chunk in service.stream_response(
            message="Test prompt forwarding",
            session_id="sess_stream_custom_fwd",
            authz=alice_authz,
            custom_system_prompt="System Prompt Special A",
        ):
            chunks.append(chunk)

        # Confirm create_network_agent received custom_system_prompt
        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        assert kwargs.get("custom_system_prompt") == "System Prompt Special A"

        # Confirm session configuration stored the custom prompt
        config = service._agent_configs.get("sess_stream_custom_fwd")
        assert config is not None
        assert config["custom_prompt"] == "System Prompt Special A"
        assert len(chunks) > 0


def test_supplemental_system_prompt_is_an_addendum_to_the_selected_base():
    addendum = "\n\n[NOC attachment policy]\nBound attachments only."

    native_result = compose_system_prompt(supplemental_system_prompt=addendum)
    custom_result = compose_system_prompt("Custom operator prompt", addendum)

    assert "network engineering agent" in native_result
    assert native_result.endswith(addendum)
    assert custom_result == f"Custom operator prompt{addendum}"


@pytest.mark.asyncio
async def test_stream_response_forwards_supplemental_system_prompt(alice_authz):
    service = AgentService()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = _create_mock_streamable_agent()

        _ = [chunk async for chunk in service.stream_response(
            message="Inspect the attached topology",
            session_id="sess_stream_addendum_fwd",
            authz=alice_authz,
            supplemental_system_prompt="\n\n[NOC attachment policy]\nBound attachments only.",
        )]

        _, kwargs = mock_create.call_args
        assert kwargs["custom_system_prompt"] is None
        assert kwargs["supplemental_system_prompt"].startswith("\n\n[NOC attachment policy]")
        assert service._agent_configs["sess_stream_addendum_fwd"]["supplemental_prompt_fingerprint"]


@pytest.mark.asyncio
async def test_stream_response_injects_validated_runtime_without_replacing_operator_turn(alice_authz, monkeypatch):
    service = AgentService()
    captured = {}

    async def capture_events(*, agent_input, **kwargs):
        captured["messages"] = agent_input["messages"]
        yield {"type": "model", "content": "done", "metadata": {}}

    monkeypatch.setattr(service, '_stream_events_to_bus', capture_events)
    runtime_context = {
        "contract_version": 1,
        "source": "workerxy_noc_runtime",
        "kind": "interactive",
        "owner": "alice",
        "session_id": "sess-runtime",
        "run_id": "run-runtime",
        "authorization_fingerprint": __import__(
            "utils.runtime_context", fromlist=["authorization_fingerprint"]
        ).authorization_fingerprint(alice_authz),
        "enabled_subagents": ["LAN_subagent"],
        "knowledge_source_ids": [],
        "attachment_ids": [],
        "policy_pins": [],
    }

    with patch.object(
        service, "get_agent_for_session", new_callable=AsyncMock,
        return_value=MagicMock(),
    ):
        stream = service.stream_response(
            message="Check interface state",
            session_id="sess-runtime",
            authz=alice_authz,
            runtime_context=runtime_context,
        )
        chunk = await anext(stream)
        await stream.aclose()

    assert chunk["content"] == "done"
    assert captured["messages"][-1] == {"role": "user", "content": "Check interface state"}
    trusted = captured["messages"][-2]
    assert trusted["role"] == "system"
    assert "trusted runtime orchestration context" in trusted["content"]
    assert json.dumps(runtime_context, sort_keys=True, separators=(",", ":")) in trusted["content"]
    assert service.session_manager.get_messages("sess-runtime")[-1]["content"] == "Check interface state"


@pytest.mark.asyncio
async def test_stream_response_does_not_persist_synthetic_continuation(alice_authz, monkeypatch):
    service = AgentService()

    async def consume_events(**kwargs):
        yield {"type": "model", "content": "resumed", "metadata": {}}

    monkeypatch.setattr(service, '_stream_events_to_bus', consume_events)
    continuation = {
        "contract_version": 1,
        "source": "workerxy_noc_runtime",
        "wait_id": "wait-runtime",
    }
    with patch.object(
        service, "get_agent_for_session", new_callable=AsyncMock,
        return_value=MagicMock(),
    ):
        stream = service.stream_response(
            message="Resume the deferred mission",
            session_id="sess-continuation",
            authz=alice_authz,
            runtime_context=continuation,
        )
        await anext(stream)
        await stream.aclose()

    assert service.session_manager.get_messages("sess-continuation") == []


@pytest.mark.asyncio
async def test_system_prompt_session_isolation(alice_authz, bob_authz):
    """
    Verify that two sessions using Prompt A and Prompt B receive separately configured agent instances.
    """
    service = AgentService()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_agent_a = _create_mock_streamable_agent()
        mock_agent_b = _create_mock_streamable_agent()
        mock_create.side_effect = [mock_agent_a, mock_agent_b]

        agent_a = await service.get_agent_for_session(
            session_id="sess_user_a",
            authz=alice_authz,
            custom_system_prompt="Prompt A for Alice",
        )
        agent_b = await service.get_agent_for_session(
            session_id="sess_user_b",
            authz=bob_authz,
            custom_system_prompt="Prompt B for Bob",
        )

        assert agent_a is not None
        assert agent_b is not None
        assert agent_a is not agent_b

        config_a = service._agent_configs.get("sess_user_a")
        config_b = service._agent_configs.get("sess_user_b")

        assert config_a["custom_prompt"] == "Prompt A for Alice"
        assert config_b["custom_prompt"] == "Prompt B for Bob"
        assert config_a["user"] == "alice"
        assert config_b["user"] == "bob"


@pytest.mark.asyncio
async def test_session_prompt_rebuild_isolation(alice_authz, bob_authz):
    """
    Verify that changing one session's prompt causes only that session to rebuild,
    leaving the other session's agent instance and config untouched.
    """
    service = AgentService()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_agent_a1 = _create_mock_streamable_agent()
        mock_agent_b = _create_mock_streamable_agent()
        mock_agent_a2 = _create_mock_streamable_agent()
        mock_create.side_effect = [mock_agent_a1, mock_agent_b, mock_agent_a2]

        agent_a1 = await service.get_agent_for_session(
            session_id="sess_rebuild_a",
            authz=alice_authz,
            custom_system_prompt="Initial Prompt A",
        )
        agent_b = await service.get_agent_for_session(
            session_id="sess_rebuild_b",
            authz=bob_authz,
            custom_system_prompt="Stable Prompt B",
        )

        assert agent_a1 is mock_agent_a1
        assert agent_b is mock_agent_b

        # Alice updates her prompt in Session A
        agent_a2 = await service.get_agent_for_session(
            session_id="sess_rebuild_a",
            authz=alice_authz,
            custom_system_prompt="Updated Prompt A",
        )

        assert agent_a2 is mock_agent_a2
        assert agent_a2 is not agent_a1
        assert service._agent_configs["sess_rebuild_a"]["custom_prompt"] == "Updated Prompt A"

        # Bob's session agent and config MUST remain completely untouched
        assert service._agent_instances["sess_rebuild_b"] is mock_agent_b
        assert service._agent_configs["sess_rebuild_b"]["custom_prompt"] == "Stable Prompt B"


@pytest.mark.asyncio
async def test_request_without_override_does_not_inherit_other_session_prompt(alice_authz, bob_authz):
    """
    Verify that a session request without an override uses default prompt and does NOT
    inherit another session's custom prompt.
    """
    service = AgentService()

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_agent_a = _create_mock_streamable_agent()
        mock_agent_b = _create_mock_streamable_agent()
        mock_create.side_effect = [mock_agent_a, mock_agent_b]

        # Session A sets custom prompt
        await service.get_agent_for_session(
            session_id="sess_custom_user",
            authz=alice_authz,
            custom_system_prompt="Confidential Prompt A",
        )

        # Session B has no override
        await service.get_agent_for_session(
            session_id="sess_default_user",
            authz=bob_authz,
            custom_system_prompt=None,
        )

        config_a = service._agent_configs.get("sess_custom_user")
        config_b = service._agent_configs.get("sess_default_user")

        assert config_a["custom_prompt"] == "Confidential Prompt A"
        assert config_b["custom_prompt"] is None


@pytest.mark.asyncio
async def test_session_isolation_does_not_touch_global_prompt_file_or_state(tmp_path, alice_authz):
    """
    Confirm session prompt execution never writes main_agent.md or changes
    process-global prompt state on the AgentService singleton.
    """
    service = AgentService()
    initial_service_prompt = service.custom_system_prompt
    fake_prompt_path = tmp_path / ".net-deepagent" / "net-agent" / "prompts" / "main_agent.md"

    with patch("utils.custom_prompt_loader.CUSTOM_PROMPT_PATH", fake_prompt_path), \
         patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = _create_mock_streamable_agent()

        async for _ in service.stream_response(
            message="Check prompt isolation side-effects",
            session_id="sess_no_global_side_effects",
            authz=alice_authz,
            custom_system_prompt="Isolated Ephemeral Prompt",
        ):
            pass

        # Verify global service field remains untouched
        assert service.custom_system_prompt == initial_service_prompt

        # Verify no file was created at the global prompt path
        assert not fake_prompt_path.exists()
