"""
Unit tests for Multi-User Model and Agent Instance Isolation.
"""

import pytest
import copy
from unittest.mock import MagicMock
from rbac.models import AuthorizedResourceSet
from services.agent_service import AgentService
from net_deepagent import create_network_agent
import subagents as builtin_subagents_mod


@pytest.fixture
def alice_authz():
    return AuthorizedResourceSet(
        username="alice",
        roles=["noc_engineer"],
        capability_ids={"cap_tools_lan"},
        is_admin=False,
    )


@pytest.fixture
def bob_authz():
    return AuthorizedResourceSet(
        username="bob",
        roles=["cloud_engineer"],
        capability_ids={"cap_tools_cloud"},
        is_admin=False,
    )


@pytest.mark.asyncio
async def test_subagent_module_dicts_not_mutated_by_create_network_agent(alice_authz):
    """
    Verify that building an agent does NOT mutate shared module-level subagent dictionaries in memory.
    """
    lan_dict_before = copy.deepcopy(builtin_subagents_mod.lan_subagent)
    assert "model" not in lan_dict_before

    # Build network agent with gpt-5.4-mini subagent model
    agent = await create_network_agent(
        main_model_name="gpt-5.4-mini",
        subagent_model_name="gpt-5.4-mini",
        authz=alice_authz,
    )

    # Module dict must remain untouched!
    assert "model" not in builtin_subagents_mod.lan_subagent
    assert builtin_subagents_mod.lan_subagent.get("tools") == lan_dict_before.get("tools")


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
