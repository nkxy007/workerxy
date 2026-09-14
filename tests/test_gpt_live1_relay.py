"""
Unit tests for GPTLive1Relay (voice_server.py).
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, MagicMock
from aiohttp.web_ws import WSMsgType


@pytest.fixture
def fake_agent_service():
    svc = MagicMock()
    svc.session_manager = MagicMock()
    svc.session_manager.get_messages.return_value = []
    svc.process_message_for_voice = AsyncMock(return_value={"text": "done", "artifacts": []})
    return svc


@pytest.fixture
def relay_terra(fake_agent_service):
    from ui.voice_server import GPTLive1Relay
    return GPTLive1Relay(
        session_id="sess-live1",
        agent_service=fake_agent_service,
        delegation_model="gpt-5.6-terra",
    )


@pytest.fixture
def relay_luna(fake_agent_service):
    from ui.voice_server import GPTLive1Relay
    return GPTLive1Relay(
        session_id="sess-live1-luna",
        agent_service=fake_agent_service,
        delegation_model="gpt-5.6-luna",
    )


# ─── Delegation model selection ──────────────────────────────────────────────

def test_terra_delegation_model(relay_terra):
    assert relay_terra._delegation_model == "gpt-5.6-terra"


def test_luna_delegation_model(relay_luna):
    assert relay_luna._delegation_model == "gpt-5.6-luna"


def test_unknown_delegation_model_falls_back_to_terra(fake_agent_service):
    from ui.voice_server import GPTLive1Relay
    relay = GPTLive1Relay(
        session_id="sess-fallback",
        agent_service=fake_agent_service,
        delegation_model="gpt-5.6-unknown",
    )
    assert relay._delegation_model == "gpt-5.6-terra"


# ─── Session update payload ───────────────────────────────────────────────────

def test_build_session_update_terra(relay_terra):
    payload = relay_terra._build_session_update()
    assert payload["type"] == "session.update"
    assert "model" not in payload["session"]
    delegation = payload["session"]["delegation"]
    assert delegation["type"] == "responses"
    assert delegation["responses"]["model"] == "gpt-5.6-terra"
    assert "[TASK_READY]" in delegation["responses"]["instructions"]

    # Verify that initial session start contains the live model
    start_payload = relay_terra._build_session_start()
    assert start_payload["type"] == "session.start"
    assert start_payload["session"]["model"] == "gpt-live-1"


def test_build_session_update_luna(relay_luna):
    payload = relay_luna._build_session_update()
    assert payload["session"]["delegation"]["responses"]["model"] == "gpt-5.6-luna"


def test_build_session_update_includes_history(relay_terra):
    relay_terra.transcript_history = [
        "User: check the router",
        "Assistant: [TASK_READY] check router status",
    ]
    payload = relay_terra._build_session_update()
    instructions = payload["session"]["delegation"]["responses"]["instructions"]
    assert "check the router" in instructions
    assert "Resume the interaction" in instructions


# ─── Transcript accumulation ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_task_ready_sentinel_dispatches_agent(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._dispatch_agent = AsyncMock()
    relay_terra._closed = False

    async def fake_iter():
        events = [
            json.dumps({"type": "session.output_transcript.delta",
                        "delta": "[TASK_READY] check router"}),
            json.dumps({"type": "session.output_transcript.done"}),
        ]
        for e in events:
            yield e

    class FakeLiveWS:
        def __aiter__(self):
            return fake_iter()

    await relay_terra._gpt_live1_to_browser(FakeLiveWS())
    relay_terra._dispatch_agent.assert_awaited_once_with("check router")


@pytest.mark.asyncio
async def test_check_task_status_sentinel(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._handle_task_status_check = AsyncMock()
    relay_terra._closed = False

    async def fake_iter():
        events = [
            json.dumps({"type": "session.output_transcript.delta",
                        "delta": "[CHECK_TASK_STATUS]"}),
            json.dumps({"type": "session.output_transcript.done"}),
        ]
        for e in events:
            yield e

    class FakeLiveWS:
        def __aiter__(self):
            return fake_iter()

    await relay_terra._gpt_live1_to_browser(FakeLiveWS())
    relay_terra._handle_task_status_check.assert_awaited_once()


# ─── Inject status uses thinking.append ──────────────────────────────────────

@pytest.mark.asyncio
async def test_inject_status_sends_thinking_and_commentary(relay_terra):
    sent_frames = []
    mock_live_ws = MagicMock()
    mock_live_ws.send = AsyncMock(side_effect=lambda d: sent_frames.append(json.loads(d)))
    relay_terra._live_ws = mock_live_ws

    await relay_terra._inject_status_to_voice_model("Task at step 5.")

    types = [f["type"] for f in sent_frames]
    assert "session.thinking.append" in types
    assert "session.commentary.append" in types
    thinking = next(f for f in sent_frames if f["type"] == "session.thinking.append")
    assert "Task at step 5." in thinking["content"]


# ─── Task cancel ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_handle_task_cancel_cancels_task(relay_terra):
    mock_task = MagicMock()
    mock_task.done.return_value = False
    mock_task.cancel = MagicMock()
    relay_terra._agent_task = mock_task

    relay_terra._inject_status_to_voice_model = AsyncMock()
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()

    await relay_terra._handle_task_cancel()
    mock_task.cancel.assert_called_once()
    relay_terra._inject_status_to_voice_model.assert_awaited_once()


@pytest.mark.asyncio
async def test_handle_task_cancel_no_active_task(relay_terra):
    relay_terra._agent_task = None
    relay_terra._inject_status_to_voice_model = AsyncMock()
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()

    await relay_terra._handle_task_cancel()
    relay_terra._inject_status_to_voice_model.assert_awaited_once()
    msg = relay_terra._inject_status_to_voice_model.call_args[0][0]
    assert "no active task" in msg.lower()


# ─── Voice Character Selection ──────────────────────────────────────────────

def test_gpt_live1_voice_character_mapping(fake_agent_service):
    from ui.voice_server import GPTLive1Relay, resolve_voice
    assert resolve_voice("athena", "openai") == "coral"
    assert resolve_voice("atlas", "openai") == "echo"
    assert resolve_voice("nova", "openai") == "shimmer"
    assert resolve_voice("echo", "openai") == "verse"
    assert resolve_voice("orion", "openai") == "ash"

    relay = GPTLive1Relay(
        session_id="sess-voice-nova",
        agent_service=fake_agent_service,
        voice="nova",
    )
    assert relay.voice_name == "shimmer"
    start_payload = relay._build_session_start()
    assert start_payload["session"]["audio"]["output"]["voice"] == "shimmer"


def test_gemini_voice_character_mapping():
    from ui.voice_server import resolve_voice
    assert resolve_voice("athena", "gemini") == "Aoede"
    assert resolve_voice("nova", "gemini") == "Kore"
    assert resolve_voice("atlas", "gemini") == "Fenrir"
    assert resolve_voice("echo", "gemini") == "Puck"
    assert resolve_voice("orion", "gemini") == "Charon"


# ─── Interruption & Turn Detection ──────────────────────────────────────────

def test_gpt_live1_session_update_omits_startup_only_fields(relay_terra):
    payload = relay_terra._build_session_update()
    # model, voice, and turn_detection are startup-only and rejected if sent in session.update
    assert "model" not in payload["session"]
    assert "voice" not in payload["session"]
    assert "turn_detection" not in payload["session"]


@pytest.mark.asyncio
async def test_gpt_live1_speech_started_sends_interrupted_event(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False
    relay_terra._transcript_buffer = ["partial text"]

    async def fake_iter():
        yield json.dumps({"type": "input_audio_buffer.speech_started"})

    fake_ws = MagicMock()
    fake_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_ws)

    # Transcript buffer should be cleared
    assert relay_terra._transcript_buffer == []
    # Interrupted event should be sent to browser
    relay_terra.ws.send_json.assert_awaited_with({"type": "interrupted"})


