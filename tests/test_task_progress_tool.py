"""
Unit tests for the [CHECK_TASK_STATUS] and [TASK_CANCELLED] task progress/cancel
tools wired into GeminiLiveRelay and OpenAILiveRelay.
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from aiohttp.web_ws import WSMsgType


@pytest.fixture
def fake_agent_service():
    svc = MagicMock()
    svc.session_manager = MagicMock()
    svc.session_manager.get_messages.return_value = []
    svc.process_message_for_voice = AsyncMock(return_value={"text": "done", "artifacts": []})
    return svc


@pytest.fixture
def gemini_relay(fake_agent_service):
    from ui.voice_server import GeminiLiveRelay
    r = GeminiLiveRelay(session_id="sess-g", agent_service=fake_agent_service)
    r.ws = MagicMock()
    r.ws.closed = False
    r.ws.send_json = AsyncMock()
    return r


@pytest.fixture
def openai_relay(fake_agent_service):
    from ui.voice_server import OpenAILiveRelay
    r = OpenAILiveRelay(
        session_id="sess-o", agent_service=fake_agent_service, model="gpt-realtime-mini"
    )
    r.ws = MagicMock()
    r.ws.closed = False
    r.ws.send_json = AsyncMock()
    return r


# ─── _handle_task_status_check — no running task ─────────────────────────────

@pytest.mark.asyncio
async def test_status_check_no_task_gemini(gemini_relay):
    gemini_relay._agent_task = None
    injected = []
    gemini_relay._inject_status_to_voice_model = AsyncMock(
        side_effect=lambda m: injected.append(m)
    )

    with patch("ui.voice_server.GeminiLiveRelay._handle_task_status_check",
               gemini_relay._handle_task_status_check):
        await gemini_relay._handle_task_status_check()

    assert injected
    assert "no agent task" in injected[0].lower()


@pytest.mark.asyncio
async def test_status_check_no_task_openai(openai_relay):
    openai_relay._agent_task = None
    injected = []
    openai_relay._inject_status_to_voice_model = AsyncMock(
        side_effect=lambda m: injected.append(m)
    )
    await openai_relay._handle_task_status_check()
    assert injected
    assert "no agent task" in injected[0].lower()


# ─── _handle_task_status_check — task running, trace available ───────────────

@pytest.mark.asyncio
async def test_status_check_running_task_with_trace(gemini_relay):
    mock_task = MagicMock()
    mock_task.done.return_value = False
    gemini_relay._agent_task = mock_task

    fake_trace = {
        "status": "running",
        "spans": [
            {"agent_name": "router_agent", "kind": "agent"},
            {"agent_name": "ssh_agent", "kind": "agent"},
        ],
    }

    injected = []
    gemini_relay._inject_status_to_voice_model = AsyncMock(
        side_effect=lambda m: injected.append(m)
    )

    mock_db = MagicMock()
    mock_db.get_trace = AsyncMock(return_value=fake_trace)

    mock_listener = MagicMock()
    mock_listener._trace_session_map = {"trace-abc": "sess-g"}
    mock_listener.active_trace_id = "trace-abc"

    with patch("services.trace_db.get_trace_db", return_value=mock_db), \
         patch("services.trace_listener.get_trace_listener", return_value=mock_listener):
        await gemini_relay._handle_task_status_check()

    assert injected
    msg = injected[0]
    assert "2" in msg          # 2 spans
    assert "ssh_agent" in msg  # last agent
    assert "still running" in msg


# ─── _handle_task_cancel ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cancel_running_task_gemini(gemini_relay):
    mock_task = MagicMock()
    mock_task.done.return_value = False
    gemini_relay._agent_task = mock_task
    gemini_relay._inject_status_to_voice_model = AsyncMock()
    # GeminiLiveRelay._send_json uses ws.send_str
    gemini_relay.ws.send_str = AsyncMock()

    await gemini_relay._handle_task_cancel()

    mock_task.cancel.assert_called_once()
    gemini_relay._inject_status_to_voice_model.assert_awaited_once()
    # Status frame sent via _send_json → ws.send_str
    gemini_relay.ws.send_str.assert_awaited()
    sent_text = gemini_relay.ws.send_str.call_args_list[0][0][0]
    import json as _json
    assert _json.loads(sent_text).get("state") == "cancelled"


@pytest.mark.asyncio
async def test_cancel_no_task_openai(openai_relay):
    openai_relay._agent_task = None
    openai_relay._inject_status_to_voice_model = AsyncMock()

    await openai_relay._handle_task_cancel()

    # cancel was not called (no task), but inject was
    openai_relay._inject_status_to_voice_model.assert_awaited_once()
    msg = openai_relay._inject_status_to_voice_model.call_args[0][0]
    assert "no active task" in msg.lower()


# ─── cancelled asyncio.Task in _dispatch_agent is handled gracefully ─────────

@pytest.mark.asyncio
async def test_dispatch_agent_handles_cancellation_gemini(gemini_relay, fake_agent_service):
    """CancelledError in the _run coroutine should not propagate as an error."""
    async def slow_process(*a, **kw):
        await asyncio.sleep(10)

    fake_agent_service.process_message_for_voice = slow_process

    await gemini_relay._dispatch_agent("run BGP check")

    # Cancel immediately
    gemini_relay._agent_task.cancel()
    try:
        await asyncio.wait_for(gemini_relay._agent_task, timeout=1.0)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass  # expected

    # No "error" frame should have been sent
    error_calls = [
        c for c in gemini_relay.ws.send_json.call_args_list
        if c.args and c.args[0].get("type") == "error"
    ]
    assert not error_calls


@pytest.mark.asyncio
async def test_openai_speech_started_sends_interrupted_event(openai_relay):
    openai_relay.ws = MagicMock()
    openai_relay.ws.closed = False
    openai_relay.ws.send_json = AsyncMock()
    openai_relay._closed = False
    openai_relay._transcript_buffer = ["partial text"]

    async def fake_iter():
        yield json.dumps({"type": "input_audio_buffer.speech_started"})

    fake_ws = MagicMock()
    fake_ws.__aiter__ = lambda self: fake_iter()

    await openai_relay._openai_to_browser(fake_ws)

    # Transcript buffer should be cleared
    assert openai_relay._transcript_buffer == []
    # Interrupted event should be sent to browser
    openai_relay.ws.send_json.assert_awaited_with({"type": "interrupted"})
