"""
Unit tests for GPTLive1Relay (voice_server.py).
"""

import asyncio
import json
from pathlib import Path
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


def test_voice_worklet_resamples_microphone_audio_to_declared_rate():
    voice_html = (Path(__file__).parents[1] / "ui" / "voice.html").read_text()

    assert "this._TARGET_RATE=24000" in voice_html
    assert "this._ratio=sampleRate/this._TARGET_RATE" in voice_html
    assert "new AudioContextClass({sampleRate:24000})" not in voice_html
    assert "sampleRate: 16000" not in voice_html


# ─── Session update payload ───────────────────────────────────────────────────

def test_build_session_update_terra(relay_terra):
    payload = relay_terra._build_session_update()
    assert payload["type"] == "session.update"
    assert "model" not in payload["session"]
    delegation = payload["session"]["delegation"]
    assert delegation["type"] == "responses"
    assert delegation["responses"]["model"] == "gpt-5.6-terra"
    assert "dispatch_task" in delegation["responses"]["instructions"]

    # Verify that initial session start contains the live model
    start_payload = relay_terra._build_session_start()
    assert start_payload["type"] == "session.start"
    assert start_payload["session"]["model"] == "gpt-live-1"
    assert "Backchannel policy" in start_payload["session"]["instructions"]
    assert "dispatch_task" not in start_payload["session"]["instructions"]
    assert start_payload["session"]["instructions"] != delegation["responses"]["instructions"]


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
async def test_delegated_response_output_text_dispatches_agent(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._dispatch_agent = AsyncMock()
    relay_terra._closed = False

    async def fake_iter():
        events = [
            json.dumps({
                "type": "response.event",
                "delegation_id": "item_123",
                "event": {
                    "type": "response.output_text.delta",
                    "delta": "All good, going ahead with task. [TASK_READY] Ping 8.8.8.8 from local agent",
                },
            }),
            json.dumps({
                "type": "response.event",
                "event": {
                    "type": "response.output_text.done",
                    "text": "All good, going ahead with task. [TASK_READY] Ping 8.8.8.8 from local agent",
                },
            }),
        ]
        for e in events:
            yield e

    class FakeLiveWS:
        def __aiter__(self):
            return fake_iter()

    await relay_terra._gpt_live1_to_browser(FakeLiveWS())
    relay_terra._dispatch_agent.assert_awaited_once_with("Ping 8.8.8.8 from local agent")


@pytest.mark.asyncio
async def test_top_level_output_audio_transcript_dispatches_agent(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._dispatch_agent = AsyncMock()
    relay_terra._closed = False

    async def fake_iter():
        events = [
            json.dumps({
                "type": "response.output_audio_transcript.delta",
                "delta": "[TASK_READY] inspect spine switches",
            }),
            json.dumps({
                "type": "response.output_audio_transcript.done",
            }),
        ]
        for e in events:
            yield e

    class FakeLiveWS:
        def __aiter__(self):
            return fake_iter()

    await relay_terra._gpt_live1_to_browser(FakeLiveWS())
    relay_terra._dispatch_agent.assert_awaited_once_with("inspect spine switches")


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


# ─── Application status steers the spoken frontend without backend work ─────

@pytest.mark.asyncio
async def test_inject_status_sends_live_commentary(relay_terra):
    sent_frames = []
    mock_live_ws = MagicMock()
    mock_live_ws.send = AsyncMock(side_effect=lambda d: sent_frames.append(json.loads(d)))
    relay_terra._live_ws = mock_live_ws

    await relay_terra._inject_status_to_voice_model("Task at step 5.")

    types = [f["type"] for f in sent_frames]
    assert types == ["session.commentary.append"]
    assert sent_frames[0]["delegation_id"] is None
    assert sent_frames[0]["content"] == "Task at step 5."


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


@pytest.mark.asyncio
async def test_gpt_live1_interruption_with_task_ready_dispatches_task(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._dispatch_agent = AsyncMock()
    relay_terra._closed = False
    relay_terra._model_transcript_buffer = [
        "All good. [TASK_READY] Check whether 1.1.1.1 is reachable and report back."
    ]

    async def fake_iter():
        yield json.dumps({"type": "input_audio_buffer.speech_started"})

    fake_ws = MagicMock()
    fake_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_ws)

    # Task should be dispatched even though an interruption occurred
    relay_terra._dispatch_agent.assert_awaited_once_with("Check whether 1.1.1.1 is reachable and report back.")
    assert relay_terra._model_transcript_buffer == []


@pytest.mark.asyncio
async def test_gpt_live1_echo_transcription_suppressed(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False
    relay_terra.transcript_history = [
        "Assistant: All good, going ahead with task, I will get back to you shortly. Check whether 1.1.1.1 is reachable and report back."
    ]

    async def fake_iter():
        # Whisper transcribes speaker bleed
        yield json.dumps({
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "all good going ahead with task I will get back to you shortly",
        })

    fake_ws = MagicMock()
    fake_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_ws)

    # Should NOT have sent transcript to browser or added to history
    assert len(relay_terra.transcript_history) == 1
    # Check that send_json was not called with role="user"
    user_transcripts = [
        call.args[0] for call in relay_terra.ws.send_json.call_args_list
        if isinstance(call.args[0], dict) and call.args[0].get("role") == "user"
    ]
    assert len(user_transcripts) == 0


@pytest.mark.asyncio
async def test_user_transcript_does_not_clear_model_buffer(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False
    relay_terra._model_transcript_buffer = ["Model is still speaking..."]

    async def fake_iter():
        yield json.dumps({
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "A distinct user question?",
        })

    fake_ws = MagicMock()
    fake_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_ws)

    # Model transcript buffer must remain intact
    assert relay_terra._model_transcript_buffer == ["Model is still speaking..."]


# ─── Delegation Tools & Function Calling ─────────────────────────────────────

def test_delegation_tools_in_session_start_and_update(relay_terra):
    start = relay_terra._build_session_start()
    tools = start["session"]["delegation"]["responses"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert "dispatch_task" in tool_names
    assert "check_task_status" in tool_names
    assert "cancel_task" in tool_names
    assert start["session"]["delegation"]["responses"]["tool_choice"] == "auto"

    update = relay_terra._build_session_update()
    update_tools = update["session"]["delegation"]["responses"]["tools"]
    update_tool_names = [t["name"] for t in update_tools]
    assert "dispatch_task" in update_tool_names


@pytest.mark.asyncio
async def test_delegation_function_call_dispatch_task(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._dispatch_agent = AsyncMock()
    relay_terra._closed = False

    fake_live_ws = AsyncMock()
    fake_live_ws.send = AsyncMock()

    async def fake_iter():
        yield json.dumps({
            "type": "response.event",
            "event": {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_dispatch_123",
                    "name": "dispatch_task",
                    "arguments": json.dumps({
                        "task_description": "Check whether 8.8.8.8 is reachable from the agent's local machine",
                    }),
                },
            },
        })
        yield json.dumps({
            "type": "response.event",
            "event": {"type": "response.completed", "response": {"id": "resp_1"}},
        })

    fake_live_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_live_ws)

    # 1. Agent should be dispatched with the exact task description
    relay_terra._dispatch_agent.assert_awaited_once_with(
        "Check whether 8.8.8.8 is reachable from the agent's local machine"
    )
    assert relay_terra._task_dispatched is True

    # 2. function_call_output must be sent back to live_ws
    sent_msgs = [json.loads(call.args[0]) for call in fake_live_ws.send.call_args_list]
    call_output = next(
        (m for m in sent_msgs if m.get("type") == "response.item.create"), None
    )
    assert call_output is not None
    assert call_output["item"]["type"] == "function_call_output"
    assert call_output["item"]["call_id"] == "call_dispatch_123"
    assert "success" in call_output["item"]["output"]

    # 3. response.create must be triggered to speak confirmation
    resp_create = next((m for m in sent_msgs if m.get("type") == "response.create"), None)
    assert resp_create is not None


@pytest.mark.asyncio
async def test_delegation_function_call_check_task_status(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False

    fake_live_ws = AsyncMock()
    fake_live_ws.send = AsyncMock()

    async def fake_iter():
        yield json.dumps({
            "type": "response.event",
            "event": {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_status_456",
                    "name": "check_task_status",
                    "arguments": "{}",
                },
            },
        })
        yield json.dumps({
            "type": "response.event",
            "event": {"type": "response.completed", "response": {"id": "resp_2"}},
        })

    fake_live_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_live_ws)

    sent_msgs = [json.loads(call.args[0]) for call in fake_live_ws.send.call_args_list]
    call_output = next(
        (m for m in sent_msgs if m.get("type") == "response.item.create"), None
    )
    assert call_output is not None
    assert call_output["item"]["type"] == "function_call_output"
    assert call_output["item"]["call_id"] == "call_status_456"
    assert "No agent task is currently running" in call_output["item"]["output"]


@pytest.mark.asyncio
async def test_delegation_function_call_cancel_task(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False

    mock_task = MagicMock()
    mock_task.done.return_value = False
    relay_terra._agent_task = mock_task

    fake_live_ws = AsyncMock()
    fake_live_ws.send = AsyncMock()

    async def fake_iter():
        yield json.dumps({
            "type": "response.event",
            "event": {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_cancel_789",
                    "name": "cancel_task",
                    "arguments": "{}",
                },
            },
        })
        yield json.dumps({
            "type": "response.event",
            "event": {"type": "response.completed", "response": {"id": "resp_3"}},
        })

    fake_live_ws.__aiter__ = lambda self: fake_iter()

    await relay_terra._gpt_live1_to_browser(fake_live_ws)

    mock_task.cancel.assert_called_once()
    sent_msgs = [json.loads(call.args[0]) for call in fake_live_ws.send.call_args_list]
    call_output = next(
        (m for m in sent_msgs if m.get("type") == "response.item.create"), None
    )
    assert call_output is not None
    assert call_output["item"]["call_id"] == "call_cancel_789"
    assert "cancelled" in call_output["item"]["output"]


@pytest.mark.asyncio
async def test_multiple_function_outputs_are_batched_before_one_continuation(relay_terra):
    relay_terra.ws = MagicMock()
    relay_terra.ws.closed = False
    relay_terra.ws.send_json = AsyncMock()
    relay_terra._closed = False
    relay_terra._get_task_status_msg = AsyncMock(return_value="Task is running.")

    fake_live_ws = AsyncMock()
    fake_live_ws.send = AsyncMock()

    async def fake_iter():
        for call_id in ("call_status_a", "call_status_b"):
            yield json.dumps({
                "type": "response.event",
                "event": {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": "check_task_status",
                        "arguments": "{}",
                    },
                },
            })
        # No output is allowed to trigger continuation until all calls are known.
        assert fake_live_ws.send.await_count == 0
        yield json.dumps({
            "type": "response.event",
            "event": {"type": "response.completed", "response": {"id": "resp_batch"}},
        })

    fake_live_ws.__aiter__ = lambda self: fake_iter()
    await relay_terra._gpt_live1_to_browser(fake_live_ws)

    sent = [json.loads(call.args[0]) for call in fake_live_ws.send.call_args_list]
    assert [frame["type"] for frame in sent] == [
        "response.item.create",
        "response.item.create",
        "response.create",
    ]
    assert {frame["item"]["call_id"] for frame in sent[:2]} == {
        "call_status_a",
        "call_status_b",
    }


@pytest.mark.asyncio
async def test_response_create_is_deferred_while_delegation_is_in_progress(relay_terra):
    fake_live_ws = AsyncMock()
    fake_live_ws.send = AsyncMock()
    relay_terra._delegated_response_in_progress = True

    sent = await relay_terra._request_response_create(fake_live_ws, "typed input")

    assert sent is False
    assert relay_terra._response_create_queued is True
    fake_live_ws.send.assert_not_awaited()
