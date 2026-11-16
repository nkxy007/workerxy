"""
Unit tests verifying that tasks dispatched from the voice agent preserve
the user's selected main agent and subagent models rather than falling back to gpt-5.6-terra-medium.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from services.agent_service import AgentService


@pytest.fixture
def mock_agent_service():
    # Bypass the production singleton so per-test method stubs and incomplete
    # fixture state cannot leak into unrelated AgentService tests.
    service = object.__new__(AgentService)
    service.default_main_model = "gpt-5.6-terra-medium"
    service.default_subagent_model = "gpt-5.6-terra-medium"
    service.default_design_model = "gpt-5.1"
    service.default_vision_model = "gemini-3.5-flash"
    service.default_rag_llm = "gpt-5.6-terra-medium"
    service.default_rag_embedding = "text-embedding-3-small"
    service.mcp_server_urls = None
    service.a2a_tools = []
    service.router_enabled = False
    service.routing_bias = None
    service.intelligent_analyzer = False
    service.analyzer_model = None
    service.analyzer_strategy = "existing_heuristic"
    service.decisions_options = {}
    service.intelligent_evaluator = False
    service.evaluator_model = None
    service.history_feedback = False
    service.custom_system_prompt = None
    service.subagent_prompt_overrides = {}
    service._agent_configs = {}
    service._agent_instances = {}

    service.session_manager = MagicMock()
    service.session_manager.session_exists.return_value = True
    service.session_manager.get_session.return_value = {"metadata": {}}
    service.session_manager.add_artifact = MagicMock()

    return service


@pytest.mark.asyncio
async def test_voice_preserves_session_configured_models(mock_agent_service):
    """When a session already has selected models in _agent_configs, voice tasks use them."""
    session_id = "sess-custom-models"
    mock_agent_service._agent_configs[session_id] = {
        "main_model": "claude-3-5-sonnet",
        "subagent_model": "gpt-5.4-mini",
        "design_model": "gpt-5.1",
        "vision_model": "gemini-3.5-flash",
        "rag_llm": "gpt-5.6-terra-medium",
        "rag_embedding": "text-embedding-3-small",
        "llm_proxy_base_url": None,
        "llm_proxy_ssl_verify": None,
        "user": "anonymous",
        "roles": (),
        "custom_prompt": None,
        "subagent_prompt_fingerprint": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "enabled_subagents": None,
        "mcp_server_config_fingerprint": None,
        "has_request_scoped_lab_tools": False,
        "router_enabled": False,
        "routing_bias": None,
        "intelligent_analyzer": False,
        "analyzer_model": None,
        "intelligent_evaluator": False,
        "evaluator_model": None,
        "history_feedback": False,
        "tool_monitor_mode": "legacy",
    }
    mock_agent_instance = MagicMock()
    mock_agent_service._agent_instances[session_id] = mock_agent_instance

    captured_kwargs = {}
    async def mock_stream_response(
        message, session_id, main_model=None, subagent_model=None, authz=None, **kwargs,
    ):
        captured_kwargs["main_model"] = main_model
        captured_kwargs["subagent_model"] = subagent_model
        yield {"type": "model", "content": "Done checking BGP neighbors."}

    mock_agent_service.stream_response = mock_stream_response

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_agent_instance
        res = await mock_agent_service.process_message_for_voice("check BGP", session_id)
        assert res["text"] == "Done checking BGP neighbors."

        # get_agent_for_session called with None should retain claude-3-5-sonnet
        agent = await mock_agent_service.get_agent_for_session(session_id=session_id)
        config_key = mock_agent_service._agent_configs[session_id]
        assert config_key["main_model"] == "claude-3-5-sonnet"
        assert config_key["subagent_model"] == "gpt-5.4-mini"


@pytest.mark.asyncio
async def test_voice_preserves_session_metadata_models(mock_agent_service):
    """When a session has models in session metadata (loaded from disk), voice tasks use them."""
    session_id = "sess-from-disk"
    mock_agent_service.session_manager.get_session.return_value = {
        "metadata": {
            "main_model": "gemini-1.5-pro",
            "subagent_model": "gemini-1.5-flash",
        }
    }

    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = MagicMock()
        agent = await mock_agent_service.get_agent_for_session(session_id=session_id)
        config_key = mock_agent_service._agent_configs[session_id]
        assert config_key["main_model"] == "gemini-1.5-pro"
        assert config_key["subagent_model"] == "gemini-1.5-flash"
        mock_create.assert_awaited_once()


def test_set_session_models_updates_metadata_and_configs(mock_agent_service):
    """Calling set_session_models updates session metadata and agent configs."""
    session_id = "sess-set-models"
    stored_meta = {}
    mock_agent_service.session_manager.update_session_metadata = lambda sid, updates: stored_meta.update(updates)
    mock_agent_service.session_manager.get_session.return_value = {"metadata": stored_meta}

    mock_agent_service.set_session_models(
        session_id,
        main_model="gpt-5.6-terra",
        subagent_model="gpt-5.6-luna",
    )

    assert stored_meta["main_model"] == "gpt-5.6-terra"
    assert stored_meta["subagent_model"] == "gpt-5.6-luna"
    assert mock_agent_service._agent_configs[session_id]["main_model"] == "gpt-5.6-terra"
    assert mock_agent_service._agent_configs[session_id]["subagent_model"] == "gpt-5.6-luna"
