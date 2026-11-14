import pytest
import tempfile
import asyncio
from pathlib import Path
import json

from utils.model_registry import ModelRegistry, ModelCost, ModelEntry
from services.trace_db import TraceDB
from utils.session_persistence import SessionPersistence
from services.agent_service import AgentService


def test_model_registry_calculate_cost():
    reg = ModelRegistry.get_instance()
    # Gemini 3.5 Flash-Lite: $0.30 input / $2.50 output per 1M tokens.
    cost = reg.calculate_cost("gemini-3.5-flash-lite", prompt_tokens=1_000_000, completion_tokens=1_000_000)
    assert pytest.approx(cost, rel=1e-3) == 2.80

    # Test partial token counts: 10,000 prompt + 2,000 completion
    cost_small = reg.calculate_cost("gemini-3.5-flash-lite", prompt_tokens=10_000, completion_tokens=2_000)
    expected = (10_000 / 1_000_000 * 0.30) + (2_000 / 1_000_000 * 2.50)
    assert pytest.approx(cost_small, rel=1e-4) == expected

    # Test provider-prefixed dynamic resolution.
    cost_dyn = reg.calculate_cost("google__gemini-3.5-flash-lite", prompt_tokens=1_000_000, completion_tokens=0)
    assert pytest.approx(cost_dyn, rel=1e-3) == 0.30

    # Test zero or unknown model
    assert reg.calculate_cost("nonexistent-model-xyz", 1000, 1000) == 0.0
    assert reg.calculate_cost("gemini-3.5-flash-lite", 0, 0) == 0.0


@pytest.mark.asyncio
async def test_trace_db_session_token_usage(tmp_path):
    db_file = tmp_path / "test_traces.db"
    db = TraceDB(db_path=db_file)
    session_id = "test-session-123"

    # Record tokens for main agent on gpt-5.6-terra-medium
    await db.record_session_tokens(
        session_id=session_id,
        model="gpt-5.6-terra-medium",
        agent_name="main_agent",
        prompt_tokens=5000,
        completion_tokens=1000,
        cost_usd=0.00135,
    )

    # Record tokens for lan_subagent on gpt-5.6-terra-medium
    await db.record_session_tokens(
        session_id=session_id,
        model="gpt-5.6-terra-medium",
        agent_name="lan_subagent",
        prompt_tokens=3000,
        completion_tokens=500,
        cost_usd=0.00075,
    )

    # Record tokens for design_interpretor on gemini-3.5-flash
    await db.record_session_tokens(
        session_id=session_id,
        model="gemini-3.5-flash",
        agent_name="design_interpretor",
        prompt_tokens=4200,
        completion_tokens=1720,
        cost_usd=0.0011,
    )

    db.flush()

    summary = await db.get_session_token_summary(session_id)
    assert summary["session_id"] == session_id
    assert summary["total_tokens"] == (5000 + 1000) + (3000 + 500) + (4200 + 1720)
    assert summary["prompt_tokens"] == 5000 + 3000 + 4200
    assert summary["completion_tokens"] == 1000 + 500 + 1720
    assert pytest.approx(summary["estimated_cost_usd"], rel=1e-3) == (0.00135 + 0.00075 + 0.0011)

    # Validate by_model breakdown
    assert "gpt-5.6-terra-medium" in summary["by_model"]
    assert summary["by_model"]["gpt-5.6-terra-medium"]["prompt_tokens"] == 8000
    assert summary["by_model"]["gpt-5.6-terra-medium"]["completion_tokens"] == 1500
    assert summary["by_model"]["gpt-5.6-terra-medium"]["calls_count"] == 2

    assert "gemini-3.5-flash" in summary["by_model"]
    assert summary["by_model"]["gemini-3.5-flash"]["prompt_tokens"] == 4200
    assert summary["by_model"]["gemini-3.5-flash"]["completion_tokens"] == 1720

    # Validate by_agent breakdown with models tagged
    assert "main_agent" in summary["by_agent"]
    assert summary["by_agent"]["main_agent"]["model"] == "gpt-5.6-terra-medium"
    assert summary["by_agent"]["main_agent"]["prompt_tokens"] == 5000

    assert "lan_subagent" in summary["by_agent"]
    assert summary["by_agent"]["lan_subagent"]["model"] == "gpt-5.6-terra-medium"
    assert summary["by_agent"]["lan_subagent"]["prompt_tokens"] == 3000

    assert "design_interpretor" in summary["by_agent"]
    assert summary["by_agent"]["design_interpretor"]["model"] == "gemini-3.5-flash"
    assert summary["by_agent"]["design_interpretor"]["prompt_tokens"] == 4200

    db.close()


def test_session_persistence_token_usage(tmp_path):
    persistence = SessionPersistence(base_dir=str(tmp_path))
    session_id = "test-session-tokens-456"

    # Record token usage for main agent and subagents
    success, err = persistence.record_token_usage(
        session_id=session_id,
        model="gpt-5.6-terra-medium",
        agent_name="main_agent",
        prompt_tokens=4000,
        completion_tokens=800,
        cost_usd=0.00108,
    )
    assert success is True
    assert err is None

    success, err = persistence.record_token_usage(
        session_id=session_id,
        model="deepseek-v4-flash-vision",
        agent_name="design_subagent",
        prompt_tokens=2000,
        completion_tokens=1200,
        cost_usd=0.0008,
    )
    assert success is True

    # Retrieve via get_session_token_usage
    usage = persistence.get_session_token_usage(session_id)
    assert usage["total_tokens"] == 4800 + 3200
    assert usage["prompt_tokens"] == 6000
    assert usage["completion_tokens"] == 2000
    assert pytest.approx(usage["estimated_cost_usd"], rel=1e-3) == (0.00108 + 0.0008)

    # Check by_agent contains tagged models
    assert usage["by_agent"]["main_agent"]["model"] == "gpt-5.6-terra-medium"
    assert usage["by_agent"]["design_subagent"]["model"] == "deepseek-v4-flash-vision"

    # Check by_model contains breakdown
    assert usage["by_model"]["gpt-5.6-terra-medium"]["prompt_tokens"] == 4000
    assert usage["by_model"]["deepseek-v4-flash-vision"]["prompt_tokens"] == 2000

    # Validate metadata.json contains token_usage
    meta = persistence.get_metadata(session_id)
    assert meta is not None
    assert "token_usage" in meta
    assert meta["token_usage"]["total_tokens"] == 8000


def test_agent_service_token_tracking():
    service = AgentService()
    session_id = "test-service-sess-789"

    service._record_session_tokens(
        session_id=session_id,
        model="gpt-5.6-terra-medium",
        agent_name="main_agent",
        prompt_tokens=1500,
        completion_tokens=300,
        cost_usd=0.0004,
    )
    service._record_session_tokens(
        session_id=session_id,
        model="claude-4.6-sonnet",
        agent_name="cloud_subagent",
        prompt_tokens=2500,
        completion_tokens=500,
        cost_usd=0.015,
    )

    usage = service.get_session_token_usage(session_id)
    assert usage["total_tokens"] == 1800 + 3000
    assert usage["prompt_tokens"] == 4000
    assert usage["completion_tokens"] == 800
    assert "main_agent" in usage["by_agent"]
    assert usage["by_agent"]["main_agent"]["model"] == "gpt-5.6-terra-medium"
    assert "cloud_subagent" in usage["by_agent"]
    assert usage["by_agent"]["cloud_subagent"]["model"] == "claude-4.6-sonnet"


@pytest.mark.asyncio
async def test_cli_stream_agent_response_token_tracking(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from langchain_core.messages import AIMessage, HumanMessage
    from net_deepagent_cli.loop import stream_agent_response
    from net_deepagent_cli.ui import TerminalUI
    import services.trace_db as trace_db_mod

    db_file = tmp_path / "cli_test_traces.db"
    db = TraceDB(db_path=db_file)
    monkeypatch.setattr(trace_db_mod, "get_trace_db", lambda *args, **kwargs: db)

    ui = TerminalUI("test-agent")
    session_id = "test-cli-sess-999"
    ui.current_session_id = session_id

    # Mock agent
    mock_agent = MagicMock()
    ai_msg = AIMessage(
        content="Testing CLI stream response",
        usage_metadata={"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500},
        response_metadata={"model_name": "gpt-5.6-terra-medium"},
    )
    async def mock_astream(*args, **kwargs):
        yield {"messages": [HumanMessage(content="Hello"), ai_msg]}

    mock_agent.astream = mock_astream

    messages = [HumanMessage(content="Hello")]
    await stream_agent_response(
        agent=mock_agent,
        messages=messages,
        ui=ui,
        auto_approve=True,
        task_input="Hello",
        session_id=session_id,
        llm_model="gpt-5.6-terra-medium",
    )

    db.flush()

    # Verify session token usage in TraceDB
    summary = await db.get_session_token_summary(session_id)
    assert summary["session_id"] == session_id
    assert summary["total_tokens"] == 1500
    assert summary["prompt_tokens"] == 1200
    assert summary["completion_tokens"] == 300
    assert summary["estimated_cost_usd"] > 0
    assert "gpt-5.6-terra-medium" in summary["by_model"]

    # Verify trace in TraceDB
    traces = await db.list_traces()
    cli_traces = [t for t in traces if t.get("session_id") == session_id]
    assert len(cli_traces) == 1
    assert cli_traces[0]["total_tokens"] == 1500
    assert cli_traces[0]["total_cost_usd"] > 0
    assert cli_traces[0]["source"] == "deep_agent"

    db.close()

