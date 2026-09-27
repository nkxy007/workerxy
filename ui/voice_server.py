"""
Voice WebSocket relay server for WorkerXY.

Serves the voice.html chat interface and manages bidirectional streaming
between the browser and the LLM Live API (Gemini/OpenAI).

Architecture:
    Browser (voice.html)
        ↕ WebSocket  ws://localhost:8765/ws/{session_id}
    LiveRelay (this module)
        ↕ Asyncio Queue + Persistent Background Task
    LLM API  (models/gemini-2.5-flash-live-preview / gpt-realtime-mini)
        → transcript / audio chunks
"""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from aiohttp import web, WSMsgType
import websockets

# ---------------------------------------------------------------------------
# Path bootstrap — allow running from any CWD
# ---------------------------------------------------------------------------
_UI_DIR = Path(__file__).parent
_ROOT_DIR = _UI_DIR.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [voice_server] %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants & Globals
# ---------------------------------------------------------------------------
DEFAULT_MODEL = os.environ.get(
    "VOICE_MODEL", "models/gemini-3.1-flash-live-preview"
)
FALLBACK_MODEL = "models/gemini-3.1-flash-live-preview"
HOST = "0.0.0.0"  # bind to all interfaces so remote clients can connect
PORT = 8765

# Sentinel tokens the model emits
_TASK_READY_TOKEN = "[TASK_READY]"
_TASK_CANCELLED_TOKEN = "[TASK_CANCELLED]"
_UI_COMMAND_READY_TOKEN = "[UI_COMMAND_READY]"
_TASK_STATUS_TOKEN = "[CHECK_TASK_STATUS]"

# Selectable voice character profiles across providers
VOICE_PROFILES = {
    "athena": {"gemini": "Aoede", "openai": "coral", "label": "Athena (Warm Female)"},
    "nova": {"gemini": "Kore", "openai": "shimmer", "label": "Nova (Direct Female)"},
    "atlas": {"gemini": "Fenrir", "openai": "echo", "label": "Atlas (Deep Male)"},
    "echo": {"gemini": "Puck", "openai": "verse", "label": "Echo (Dynamic Male)"},
    "orion": {"gemini": "Charon", "openai": "ash", "label": "Orion (Senior Engineer Male)"},
}

DEFAULT_VOICE_CHARACTER = "athena"


def resolve_voice(voice_or_char: str, provider: str) -> str:
    """Resolve a character profile name or raw voice name to the provider's voice identifier."""
    key = (voice_or_char or "").strip().lower()
    target_provider = "openai" if (provider.startswith("gpt") or provider.startswith("openai")) else "gemini"
    if key in VOICE_PROFILES:
        return VOICE_PROFILES[key].get(target_provider, VOICE_PROFILES[DEFAULT_VOICE_CHARACTER][target_provider])
    # Return direct voice name if provided, or default profile voice
    return voice_or_char or VOICE_PROFILES[DEFAULT_VOICE_CHARACTER][target_provider]

# Global registry of active relays to persist across browser disconnects
_ACTIVE_RELAYS = {}
_SERVER_THREAD: Optional[threading.Thread] = None
_SERVER_THREAD_LOCK = threading.Lock()


def start_server_thread(agent_service: Any) -> threading.Thread:
    """Start at most one voice-server thread per Python process.

    Streamlit may invalidate its resource cache while an earlier daemon thread
    remains alive.  Keeping lifecycle state in this imported module survives
    script reruns and prevents a second bind to port 8765.
    """
    global _SERVER_THREAD
    with _SERVER_THREAD_LOCK:
        if _SERVER_THREAD is not None and _SERVER_THREAD.is_alive():
            logger.info("Voice server daemon is already running")
            return _SERVER_THREAD

        def _run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(run_server(agent_service))
            except OSError as exc:
                if exc.errno in {errno.EADDRINUSE, 10048}:
                    logger.warning(
                        "Voice server port %s is already in use; reusing the existing listener",
                        PORT,
                    )
                else:
                    logger.exception("Voice server failed to start")
            except Exception:
                logger.exception("Voice server crashed")
            finally:
                loop.close()

        _SERVER_THREAD = threading.Thread(
            target=_run,
            daemon=True,
            name="voice-server",
        )
        _SERVER_THREAD.start()
        logger.info("Voice server daemon thread started on http://%s:%s", HOST, PORT)
        return _SERVER_THREAD


def _voice_session_key(payload: dict, session_id: str) -> tuple[str, str] | None:
    """Bind a verified token to exactly one user/session relay namespace."""
    username = payload.get("username") or payload.get("sub")
    if not username or payload.get("session_id") != session_id:
        return None
    return str(username), session_id


def _extract_ui_request(text: str) -> str | None:
    if _UI_COMMAND_READY_TOKEN not in text:
        return None
    request = text.split(_UI_COMMAND_READY_TOKEN, 1)[1].strip()
    return request[:2000] or None


def _ready_intent(text: str, interaction_mode: str) -> tuple[str | None, str | None]:
    """Fail closed when a sentinel belongs to the other interaction mode."""
    if interaction_mode == "ui_control":
        request = _extract_ui_request(text)
        return ("ui_request", request) if request else (None, None)
    if _TASK_STATUS_TOKEN in text or _TASK_CANCELLED_TOKEN in text:
        return None, None
    if _TASK_READY_TOKEN in text:
        task = text.split(_TASK_READY_TOKEN, 1)[1].strip()[:10_000]
        # Guard against model mistakenly emitting [TASK_READY] for a status check
        task_clean = task.lower().strip().strip(".?!")
        status_inquiries = {
            "check task status", "check status", "task status",
            "what is the status", "what is the task status",
            "how is the task going", "check progress", "task progress",
            "what step are you on", "what step is the task on",
        }
        if any(task_clean == s or task_clean.startswith(s + " ") or task_clean.startswith(s + ":") for s in status_inquiries):
            return None, None
        return ("network_task", task) if task else (None, None)
    return None, None


# ---------------------------------------------------------------------------
# Gemini Live relay — one persistent instance per session
# ---------------------------------------------------------------------------

class GeminiLiveRelay:
    def __init__(
        self,
        session_id: str,
        agent_service: Any,
        search_past: bool = False,
        authz: Any = None,
        interaction_mode: str = "network",
        voice: str = DEFAULT_VOICE_CHARACTER,
    ):
        self.session_id = session_id
        self.agent_service = agent_service
        self.authz = authz
        self.interaction_mode = interaction_mode
        self.voice_character = voice
        self.voice_name = resolve_voice(voice, "gemini")
        self._model = DEFAULT_MODEL
        self._search_past = search_past
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
        self._run_task: Optional[asyncio.Task] = None
        self._closed = False
        
        self.ws: Optional[web.WebSocketResponse] = None
        self.browser_in_q = asyncio.Queue()
        
        self.transcript_history: list[str] = []
        # Pre-fill LLM context with existing session history
        existing_msgs = self.agent_service.session_manager.get_messages(self.session_id)
        for msg in existing_msgs:
            if msg["role"] == "user":
                self.transcript_history.append(f"User: {msg['content']}")
            elif msg["role"] == "assistant":
                self.transcript_history.append(f"Assistant: {msg['content']}")
            elif msg["role"] == "system":
                self.transcript_history.append(f"System: {msg['content']}")

    def close(self):
        self._closed = True
        self.ws = None
        self.browser_in_q.put_nowait(None)  # poison pill
        if getattr(self, "_run_task", None) and not self._run_task.done():
            self._run_task.cancel()
        if getattr(self, "_agent_task", None) and not self._agent_task.done():
            self._agent_task.cancel()

    async def _send_json(self, payload: dict):
        """Send a JSON frame to the browser if connected."""
        if self.ws and not self.ws.closed:
            try:
                await self.ws.send_str(json.dumps(payload))
            except Exception:
                pass

    def _build_config(self, types):
        from ui.voice_intake_prompt import voice_intake_prompt
        
        system_prompt = voice_intake_prompt(self.interaction_mode)
        if self.transcript_history:
            history_str = "\n".join(self.transcript_history)
            system_prompt += f"\n\n[SYSTEM NOTE: Your connection was reset due to timeout. Here is a transcript of the conversation so far. Resume the interaction exactly where you left off in your consistent persona:]\n{history_str}"

        if self._search_past:
            system_prompt += "\n\n[SYSTEM NOTE: The user has enabled Past Session Search. If the user asks about a past conversation, you must output EXACTLY the token [SEARCH_SESSIONS] followed by a 1-5 word keyword search query. Do NOT output [TASK_READY]. Example: [SEARCH_SESSIONS] router IP address]"

        speech_config = None
        if hasattr(types, "SpeechConfig") and hasattr(types, "VoiceConfig") and hasattr(types, "PrebuiltVoiceConfig"):
            try:
                speech_config = types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice_name)
                    )
                )
            except Exception as e:
                logger.warning(f"Could not build speech_config for voice '{self.voice_name}': {e}")

        config_kwargs = {
            "response_modalities": ["AUDIO"],
            "input_audio_transcription": types.AudioTranscriptionConfig(),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
            "system_instruction": system_prompt,
        }
        if speech_config is not None:
            config_kwargs["speech_config"] = speech_config

        return types.LiveConnectConfig(**config_kwargs)

    async def run(self):
        """Open Gemini Live session and run send/receive loops in the background."""
        from google import genai
        from google.genai import types

        from utils.credentials_helper import get_credential
        api_key = get_credential("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            logger.error("GEMINI_API_KEY not set")
            return

        client = genai.Client(api_key=api_key)

        while not self._closed:
            config = self._build_config(types)
            logger.info(f"[{self.session_id}] Connecting to Gemini Live model: {self._model}")
            
            try:
                async with client.aio.live.connect(model=self._model, config=config) as session:
                    logger.info(f"[{self.session_id}] Gemini Live session opened")
                    await self._send_json({"type": "status", "state": "connected"})
                    
                    # Run until either loop breaks (due to timeout or close)
                    t1 = asyncio.create_task(self._browser_to_gemini(session))
                    t2 = asyncio.create_task(self._gemini_to_browser(session))
                    done, pending = await asyncio.wait(
                        [t1, t2],
                        return_when=asyncio.FIRST_COMPLETED
                    )
                    # Cancel the pending task (e.g. if _gemini_to_browser ended, cancel _browser_to_gemini)
                    for p in pending:
                        p.cancel()
                    
                    # Raise any exceptions from the completed tasks
                    for d in done:
                        d.result()
            except asyncio.CancelledError:
                logger.info(f"[{self.session_id}] Gemini Live relay task cancelled.")
                break
            except Exception as e:
                err_msg = str(e)
                if not self._closed:
                    if "1008" in err_msg:
                        logger.info(f"[{self.session_id}] Gemini timeout (1008). Auto-reconnecting silently...")
                        await asyncio.sleep(1)
                        continue  # Auto-reconnect
                    
                    logger.warning(f"[{self.session_id}] Model {self._model} failed: {e}")
                    # Try fallback model once
                    if self._model != FALLBACK_MODEL:
                        logger.info(f"[{self.session_id}] Retrying with fallback: {FALLBACK_MODEL}")
                        self._model = FALLBACK_MODEL
                        await self._send_json({"type": "status", "state": "reconnecting", "message": "Switching to fallback model…"})
                        continue
                    else:
                        await self._send_json({"type": "error", "message": f"Gemini Live error: {err_msg}"})
                        break

    async def _browser_to_gemini(self, session):
        from google.genai import types
        try:
            while not self._closed:
                msg = await self.browser_in_q.get()
                if msg is None:
                    break

                if msg.type == WSMsgType.BINARY:
                    await session.send_realtime_input(
                        audio=types.Blob(data=msg.data, mime_type="audio/pcm;rate=24000")
                    )
                elif msg.type == WSMsgType.TEXT:
                    try:
                        frame = json.loads(msg.data)
                        if frame.get("type") == "video_chunk":
                            await session.send_realtime_input(video={
                                "mime_type": frame.get("mime_type", "image/jpeg"),
                                "data": frame.get("data")
                            })
                        else:
                            await self._handle_browser_control(frame, session)
                    except json.JSONDecodeError:
                        logger.warning(f"[{self.session_id}] Bad JSON frame: {msg.data[:80]}")
        except Exception as e:
            logger.error(f"[{self.session_id}] _browser_to_gemini error: {e}", exc_info=True)

    async def _handle_browser_control(self, frame: dict, session):
        from google.genai import types
        ftype = frame.get("type")

        if ftype == "text_input":
            text = frame.get("text", "").strip()
            if text:
                logger.info(f"[{self.session_id}] Text input: {text[:80]}")
                self.transcript_history.append(f"User: {text}")
                await self._send_json({"type": "transcript", "role": "user", "text": text})
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=text)]),
                    turn_complete=True,
                )
        elif ftype == "system_prompt":
            text = frame.get("text", "").strip()
            if text:
                logger.info(f"[{self.session_id}] System prompt: {text[:80]}")
                self.transcript_history.append(f"System: {text}")
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=text)]),
                    turn_complete=True,
                )
        elif ftype == "set_model":
            self._model = frame.get("model", self._model)
            logger.info(f"[{self.session_id}] Model set to: {self._model}")
        elif ftype == "ping":
            await self._send_json({"type": "pong"})

    async def _gemini_to_browser(self, session):
        try:
            async for response in session.receive():
                if self._closed:
                    break

                sc = response.server_content
                if sc is None:
                    continue

                if getattr(sc, "interrupted", False):
                    await self._send_json({"type": "interrupted"})
                    self._transcript_buffer.clear()
                    logger.info(f"[{self.session_id}] Model interrupted by user")
                    continue

                if sc.model_turn:
                    for part in sc.model_turn.parts:
                        if part.inline_data:
                            # Send raw PCM bytes directly — skips base64 encode + JSON
                            # overhead on the server and atob() decode jitter in the browser.
                            # The browser ws.onmessage ArrayBuffer branch handles this.
                            if self.ws and not self.ws.closed:
                                try:
                                    await self.ws.send_bytes(part.inline_data.data)
                                except Exception:
                                    pass
                        if part.text:
                            self._transcript_buffer.append(part.text)
                            await self._send_json({
                                "type": "transcript",
                                "role": "model",
                                "text": part.text,
                            })

                if sc.input_transcription:
                    t = sc.input_transcription
                    if hasattr(t, "text") and t.text:
                        self.transcript_history.append(f"User: {t.text}")
                        await self._send_json({
                            "type": "transcript",
                            "role": "user",
                            "text": t.text,
                        })

                if sc.output_transcription:
                    t = sc.output_transcription
                    if hasattr(t, "text") and t.text:
                        self._transcript_buffer.append(t.text)
                        await self._send_json({
                            "type": "transcript",
                            "role": "model",
                            "text": t.text,
                        })

                if sc.turn_complete:
                    full_text = "".join(self._transcript_buffer).strip()
                    self._transcript_buffer.clear()
                    
                    if full_text:
                        self.transcript_history.append(f"Assistant: {full_text}")
                        logger.info(f"[{self.session_id}] Turn complete. Text: {full_text[:250]}")
                        await self._send_json({"type": "turn_complete", "role": "model"})

                        if _TASK_STATUS_TOKEN in full_text:
                            await self._handle_task_status_check()
                        elif _TASK_CANCELLED_TOKEN in full_text:
                            await self._handle_task_cancel()
                        else:
                            ready_type, ready_content = _ready_intent(full_text, self.interaction_mode)
                            if ready_type == "ui_request":
                                await self._send_json({"type": "ui_request", "content": ready_content})
                            elif ready_type == "network_task":
                                await self._dispatch_agent(ready_content)
                            elif self.interaction_mode == "network" and "[SEARCH_SESSIONS]" in full_text:
                                query = full_text.split("[SEARCH_SESSIONS]", 1)[1].strip()
                                await self._dispatch_session_search(query)
                            elif any(phrase in full_text.lower() for phrase in ("check task status", "task status", "check status", "what is the status")):
                                await self._handle_task_status_check()

        except Exception as e:
            if not self._closed:
                # Break out to trigger reconnect loop on 1008
                if "1008" in str(e):
                    pass
                else:
                    logger.error(f"[{self.session_id}] _gemini_to_browser error: {e}", exc_info=True)
                    await self._send_json({"type": "error", "message": str(e)})

    async def _dispatch_session_search(self, query: str):
        logger.info(f"[{self.session_id}] Dispatching session search. Query: {query}")
        await self._send_json({"type": "status", "state": "agent_working", "task": f"Searching past sessions for: {query}"})

        async def _run():
            try:
                results = await self.agent_service.search_saved_sessions(query, authz=self.authz)
                prompt = (
                    f"Here are the search results from past sessions for '{query}':\n\n{results}\n\n"
                    "Please summarize the findings naturally to the user."
                )
                class _MockMsg:
                    def __init__(self, data):
                        self.type = WSMsgType.TEXT
                        self.data = data

                await self.browser_in_q.put(_MockMsg(json.dumps({
                    "type": "system_prompt",
                    "text": prompt
                })))
                logger.info(f"[{self.session_id}] Session search complete.")
            except Exception as e:
                logger.error(f"[{self.session_id}] Session search failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Search error: {e}"})

        self._agent_task = asyncio.create_task(_run())

    # ── Task status / cancel helpers (shared by all relay classes) ────────────

    async def _handle_task_status_check(self):
        """Query TraceDB for current agent task status, steps, and artifacts."""
        from services.trace_db import get_trace_db
        from services.trace_listener import get_trace_listener

        listener = get_trace_listener()
        # Reverse-lookup: find trace_id associated with this session_id (most recent first)
        trace_id = next(
            (tid for tid, sid in reversed(list(listener._trace_session_map.items())) if sid == self.session_id),
            listener.active_trace_id,
        )

        if self._agent_task is None or self._agent_task.done():
            status_msg = (
                "No agent task is currently running. "
                "The last task has completed or no task has been started yet."
            )
        else:
            db = get_trace_db()
            trace = await db.get_trace(trace_id) if trace_id else None
            elapsed = int(time.time() - getattr(self, "_active_task_start_time", time.time()))
            task_desc = getattr(self, "_active_task_description", "")
            task_label = f"The task '{task_desc[:60]}'" if task_desc else "The agent task"
            if trace:
                spans = trace.get("spans", [])
                span_count = len(spans)
                active_step_info = ""
                running_spans = [s for s in spans if s.get("status") == "running"]
                target_span = running_spans[-1] if running_spans else (spans[-1] if spans else None)
                if target_span:
                    s_name = target_span.get("name", "")
                    s_kind = target_span.get("kind", "")
                    s_agent = target_span.get("agent_name", "")
                    if s_kind == "tool" or s_agent == "tools":
                        active_step_info = f"It is currently executing the tool: {s_name}."
                    elif s_agent and s_agent not in ("model", "unknown", "LangGraph"):
                        active_step_info = f"The active sub-agent is {s_agent}."
                    elif s_name and s_name not in ("model", "LangGraph", "ChatOpenAI"):
                        active_step_info = f"It is currently working on {s_name}."
                    else:
                        active_step_info = "It is currently thinking and reasoning."

                artifact_names = [
                    s.get("name") for s in spans
                    if s.get("kind") == "artifact" and s.get("name")
                ]
                artifact_str = f" Artifacts produced so far: {', '.join(artifact_names)}." if artifact_names else ""
                status_msg = (
                    f"{task_label} is still running and has been active for {elapsed} seconds. "
                    f"It has completed {span_count} internal steps so far. {active_step_info}{artifact_str}"
                )
            else:
                status_msg = f"{task_label} is still running and has been active for {elapsed} seconds."

        await self._inject_status_to_voice_model(status_msg)

    async def _handle_task_cancel(self):
        """Cancel the running agent asyncio.Task if one exists."""
        if self._agent_task and not self._agent_task.done():
            self._agent_task.cancel()
            logger.info(f"[{self.session_id}] Agent task cancelled by voice model request.")
            cancel_msg = "Understood. I have cancelled the running task. What would you like to do next?"
        else:
            cancel_msg = "There is no active task running to cancel."
        await self._inject_status_to_voice_model(cancel_msg)
        await self._send_json({"type": "status", "state": "cancelled"})

    async def _inject_status_to_voice_model(self, status_msg: str):
        """Inject a status message back into the Gemini Live session via browser_in_q."""
        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        prompt = (
            f"[TASK STATUS UPDATE]: {status_msg} "
            "Please summarize this status update to the operator naturally in one or two short spoken sentences."
        )
        await self.browser_in_q.put(_MockMsg(json.dumps({
            "type": "system_prompt",
            "text": prompt,
        })))

    # ── Agent dispatch ────────────────────────────────────────────────────────

    async def _dispatch_agent(self, task_description: str):
        self._active_task_description = task_description
        self._active_task_start_time = time.time()
        session_data = self.agent_service.session_manager.get_session(self.session_id) or {}
        session_meta = session_data.get("metadata", {})
        existing_cfg = self.agent_service._agent_configs.get(self.session_id, {})
        target_main = existing_cfg.get("main_model") or session_meta.get("main_model") or self.agent_service.default_main_model
        target_sub = existing_cfg.get("subagent_model") or session_meta.get("subagent_model") or self.agent_service.default_subagent_model
        logger.info(
            f"[voice_task_dispatch] Session '{self.session_id}' dispatching task: '{task_description[:120]}' "
            f"params: [main_model='{target_main}', subagent_model='{target_sub}']"
        )
        await self._send_json({"type": "status", "state": "agent_working", "task": task_description})

        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(
                    task_description, self.session_id, authz=self.authz
                )
                await self._send_json({"type": "response", "text": result["text"], "artifacts": result["artifacts"]})

                prompt = (
                    "The task is complete. Here is the final response from the DeepAgent. "
                    "Please read this summary aloud to the user in a natural, conversational tone. "
                    f"Do not read out the code blocks, just summarize it:\n\n{result['text']}"
                )

                await self.browser_in_q.put(_MockMsg(json.dumps({
                    "type": "system_prompt",
                    "text": prompt
                })))
                logger.info(f"[{self.session_id}] Agent complete.")
            except asyncio.CancelledError:
                logger.info(f"[{self.session_id}] Agent task was cancelled.")
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent error: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})

        self._agent_task = asyncio.create_task(_run())


# ---------------------------------------------------------------------------
# OpenAI Realtime relay — one persistent instance per session
# ---------------------------------------------------------------------------

class OpenAILiveRelay:
    def __init__(
        self,
        session_id: str,
        agent_service: Any,
        model: str,
        search_past: bool = False,
        authz: Any = None,
        interaction_mode: str = "network",
        voice: str = DEFAULT_VOICE_CHARACTER,
    ):
        self.session_id = session_id
        self.agent_service = agent_service
        self.authz = authz
        self.interaction_mode = interaction_mode
        self._model = model
        self.voice_character = voice
        self.voice_name = resolve_voice(voice, "openai")
        self._search_past = search_past
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
        self._run_task: Optional[asyncio.Task] = None
        self._closed = False
        
        self.ws: Optional[web.WebSocketResponse] = None
        self.browser_in_q = asyncio.Queue()
        
        self.transcript_history: list[str] = []
        # Pre-fill LLM context with existing session history
        existing_msgs = self.agent_service.session_manager.get_messages(self.session_id)
        for msg in existing_msgs:
            if msg["role"] == "user":
                self.transcript_history.append(f"User: {msg['content']}")
            elif msg["role"] == "assistant":
                self.transcript_history.append(f"Assistant: {msg['content']}")
            elif msg["role"] == "system":
                self.transcript_history.append(f"System: {msg['content']}")

    def close(self):
        self._closed = True
        self.ws = None
        self.browser_in_q.put_nowait(None)
        if getattr(self, "_run_task", None) and not self._run_task.done():
            self._run_task.cancel()
        if getattr(self, "_agent_task", None) and not self._agent_task.done():
            self._agent_task.cancel()

    async def _send_json(self, payload: dict):
        if self.ws and not self.ws.closed:
            try:
                await self.ws.send_json(payload)
            except Exception:
                pass

    def _build_session_update(self):
        from ui.voice_intake_prompt import voice_intake_prompt
        instructions = voice_intake_prompt(self.interaction_mode)
        
        if self.transcript_history:
            history_str = "\n".join(self.transcript_history)
            instructions += f"\n\n[SYSTEM NOTE: Your connection was reset due to timeout. Here is a transcript of the conversation so far. Resume the interaction exactly where you left off in your consistent persona:]\n{history_str}"
            
        if self._search_past:
            instructions += "\n\n[SYSTEM NOTE: The user has enabled Past Session Search. If the user asks about a past conversation, you must output EXACTLY the token [SEARCH_SESSIONS] followed by a 1-5 word keyword search query. Do NOT output [TASK_READY]. Example: [SEARCH_SESSIONS] router IP address]"

        session_config = {
            "type": "realtime",
            "instructions": instructions,
        }
        if getattr(self, "voice_name", None):
            session_config["audio"] = {
                "output": {
                    "voice": self.voice_name,
                }
            }
            
        return {
            "type": "session.update",
            "session": session_config
        }

    async def run(self):
        from utils.credentials_helper import get_credential
        api_key = (
            get_credential("OPENAI_API_KEY")
            or get_credential("OPENAI_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )
        if not api_key:
            logger.error("OPENAI_API_KEY not set")
            return

        url = f"wss://api.openai.com/v1/realtime?model={self._model}"
        headers = {"Authorization": f"Bearer {api_key}"}

        while not self._closed:
            logger.info(f"[{self.session_id}] Connecting to OpenAI Realtime: {self._model}")
            try:
                async with websockets.connect(url, additional_headers=headers) as openai_ws:
                    logger.info(f"[{self.session_id}] OpenAI Realtime session opened")
                    
                    await openai_ws.send(json.dumps(self._build_session_update()))
                    await self._send_json({"type": "status", "state": "connected"})
                    
                    t1 = asyncio.create_task(self._browser_to_openai(openai_ws))
                    t2 = asyncio.create_task(self._openai_to_browser(openai_ws))
                    done, pending = await asyncio.wait(
                        [t1, t2],
                        return_when=asyncio.FIRST_COMPLETED
                    )
                    for p in pending:
                        p.cancel()
                    for d in done:
                        d.result()
            except asyncio.CancelledError:
                logger.info(f"[{self.session_id}] OpenAI Live relay task cancelled.")
                break
            except Exception as e:
                if not self._closed:
                    # If gather breaks, we check if we should reconnect
                    logger.info(f"[{self.session_id}] OpenAI connection closed/error. Reconnecting in 1s...")
                    await asyncio.sleep(1)

    async def _browser_to_openai(self, openai_ws):
        try:
            while not self._closed:
                msg = await self.browser_in_q.get()
                if msg is None:
                    break
                
                if msg.type == WSMsgType.BINARY:
                    audio_b64 = base64.b64encode(msg.data).decode("utf-8")
                    if not getattr(self, '_first_audio_logged', False):
                        logger.debug(f"[{self.session_id}] Sending first input_audio_buffer.append chunk ({len(audio_b64)} bytes)")
                        self._first_audio_logged = True
                    await openai_ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": audio_b64
                    }))
                elif msg.type == WSMsgType.TEXT:
                    try:
                        frame = json.loads(msg.data)
                        if frame.get("type") == "text_input":
                            text = frame.get("text", "").strip()
                            if text:
                                self.transcript_history.append(f"User: {text}")
                                await self._send_json({"type": "transcript", "role": "user", "text": text})
                                await openai_ws.send(json.dumps({
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [{"type": "input_text", "text": text}]
                                    }
                                }))
                                await openai_ws.send(json.dumps({"type": "response.create"}))
                        elif frame.get("type") == "system_prompt":
                            text = frame.get("text", "").strip()
                            if text:
                                logger.info(f"[{self.session_id}] System prompt: {text[:80]}")
                                self.transcript_history.append(f"System: {text}")
                                await openai_ws.send(json.dumps({
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [{"type": "input_text", "text": text}]
                                    }
                                }))
                                await openai_ws.send(json.dumps({"type": "response.create"}))
                        elif frame.get("type") == "ping":
                            await self._send_json({"type": "pong"})
                    except Exception:
                        pass
        except Exception as e:
            logger.error(f"[{self.session_id}] _browser_to_openai error: {e}", exc_info=True)

    async def _openai_to_browser(self, openai_ws):
        try:
            async for message in openai_ws:
                if self._closed:
                    break
                
                event = json.loads(message)
                etype = event.get("type")
                
                if etype != "response.output_audio.delta":
                    logger.debug(f"[{self.session_id}] Received from OpenAI: {json.dumps(event)[:500]}")

                if etype == "error":
                    error_data = event.get("error", {})
                    if error_data.get("code") == "session_expired":
                        logger.info(f"[{self.session_id}] OpenAI session expired. Auto-reconnecting silently...")
                        break  # Break out to trigger reconnect loop
                    else:
                        logger.error(f"[{self.session_id}] OpenAI returned error: {json.dumps(event)}")
                        await self._send_json({"type": "error", "message": error_data.get("message", "Unknown OpenAI Error")})

                elif etype in ("input_audio_buffer.speech_started", "output_audio.interrupted"):
                    logger.info(f"[{self.session_id}] OpenAI speech_started / user interruption detected")
                    self._transcript_buffer.clear()
                    await self._send_json({"type": "interrupted"})

                elif etype == "response.output_audio.delta":
                    audio_b64 = event.get("delta", "")
                    if audio_b64 and self.ws and not self.ws.closed:
                        try:
                            await self.ws.send_bytes(base64.b64decode(audio_b64))
                        except Exception:
                            pass
                
                elif etype == "conversation.item.input_audio_transcription.completed":
                    transcript = event.get("transcript", "")
                    if transcript:
                        self.transcript_history.append(f"User: {transcript}")
                        await self._send_json({
                            "type": "transcript",
                            "role": "user",
                            "text": transcript
                        })

                elif etype == "response.output_audio_transcript.delta":
                    delta = event.get("delta", "")
                    if delta:
                        self._transcript_buffer.append(delta)
                        await self._send_json({
                            "type": "transcript",
                            "role": "model",
                            "text": delta
                        })
                
                elif etype == "response.output_audio_transcript.done":
                    full_text = "".join(self._transcript_buffer).strip()
                    self._transcript_buffer.clear()
                    if full_text:
                        self.transcript_history.append(f"Assistant: {full_text}")
                        logger.info(f"[{self.session_id}] Full transcript from GPT model: {full_text}")
                        await self._send_json({"type": "turn_complete", "role": "model"})
                        if _TASK_STATUS_TOKEN in full_text:
                            await self._handle_task_status_check()
                        elif _TASK_CANCELLED_TOKEN in full_text:
                            await self._handle_task_cancel()
                        else:
                            ready_type, ready_content = _ready_intent(full_text, self.interaction_mode)
                            if ready_type == "ui_request":
                                await self._send_json({"type": "ui_request", "content": ready_content})
                            elif ready_type == "network_task":
                                await self._dispatch_agent(ready_content)
                            elif self.interaction_mode == "network" and "[SEARCH_SESSIONS]" in full_text:
                                query = full_text.split("[SEARCH_SESSIONS]", 1)[1].strip()
                                await self._dispatch_session_search(query)
                            elif any(phrase in full_text.lower() for phrase in ("check task status", "task status", "check status", "what is the status")):
                                await self._handle_task_status_check()

        except Exception as e:
            if not self._closed:
                logger.error(f"[{self.session_id}] _openai_to_browser error: {e}", exc_info=True)

    async def _dispatch_session_search(self, query: str):
        logger.info(f"[{self.session_id}] Dispatching session search. Query: {query}")
        await self._send_json({"type": "status", "state": "agent_working", "task": f"Searching past sessions for: {query}"})

        async def _run():
            try:
                results = await self.agent_service.search_saved_sessions(query, authz=self.authz)
                prompt = (
                    f"Here are the search results from past sessions for '{query}':\n\n{results}\n\n"
                    "Please summarize the findings naturally to the user."
                )
                class _MockMsg:
                    def __init__(self, data):
                        self.type = WSMsgType.TEXT
                        self.data = data

                await self.browser_in_q.put(_MockMsg(json.dumps({
                    "type": "system_prompt",
                    "text": prompt
                })))
                logger.info(f"[{self.session_id}] Session search complete.")
            except Exception as e:
                logger.error(f"[{self.session_id}] Session search failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Search error: {e}"})

        self._agent_task = asyncio.create_task(_run())

    async def _inject_status_to_voice_model(self, status_msg: str):
        """Inject status into the OpenAI Realtime session via conversation.item.create."""
        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        prompt = (
            f"[TASK STATUS UPDATE]: {status_msg} "
            "Please summarize this status update to the operator naturally in one or two short spoken sentences."
        )
        await self.browser_in_q.put(_MockMsg(json.dumps({
            "type": "system_prompt",
            "text": prompt
        })))

    async def _dispatch_agent(self, task_description: str):
        self._active_task_description = task_description
        self._active_task_start_time = time.time()
        session_data = self.agent_service.session_manager.get_session(self.session_id) or {}
        session_meta = session_data.get("metadata", {})
        existing_cfg = self.agent_service._agent_configs.get(self.session_id, {})
        target_main = existing_cfg.get("main_model") or session_meta.get("main_model") or self.agent_service.default_main_model
        target_sub = existing_cfg.get("subagent_model") or session_meta.get("subagent_model") or self.agent_service.default_subagent_model
        logger.info(
            f"[voice_task_dispatch] Session '{self.session_id}' dispatching task: '{task_description[:120]}' "
            f"params: [main_model='{target_main}', subagent_model='{target_sub}']"
        )
        await self._send_json({"type": "status", "state": "agent_working", "task": task_description})

        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(
                    task_description, self.session_id, authz=self.authz
                )
                await self._send_json({"type": "response", "text": result["text"], "artifacts": result["artifacts"]})

                prompt = (
                    "The task is complete. Here is the final response from the DeepAgent. "
                    "Please read this summary aloud to the user in a natural, conversational tone. "
                    f"Do not read out the code blocks, just summarize it:\n\n{result['text']}"
                )

                await self.browser_in_q.put(_MockMsg(json.dumps({
                    "type": "system_prompt",
                    "text": prompt
                })))

                logger.info(f"[{self.session_id}] Agent complete.")
            except asyncio.CancelledError:
                logger.info(f"[{self.session_id}] Agent task was cancelled (OpenAI relay).")
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})
            finally:
                self._active_task_end_time = time.time()

        self._agent_task = asyncio.create_task(_run())

    async def _handle_task_status_check(self):
        """Query TraceDB for current agent task status, steps, and artifacts."""
        from services.trace_db import get_trace_db
        from services.trace_listener import get_trace_listener

        listener = get_trace_listener()
        # Reverse-lookup: find trace_id associated with this session_id (most recent first)
        trace_id = next(
            (tid for tid, sid in reversed(list(listener._trace_session_map.items())) if sid == self.session_id),
            listener.active_trace_id,
        )

        if self._agent_task is None or self._agent_task.done():
            status_msg = (
                "No agent task is currently running. "
                "The last task has completed or no task has been started yet."
            )
        else:
            db = get_trace_db()
            trace = await db.get_trace(trace_id) if trace_id else None
            elapsed = int(time.time() - getattr(self, "_active_task_start_time", time.time()))
            task_desc = getattr(self, "_active_task_description", "")
            task_label = f"The task '{task_desc[:60]}'" if task_desc else "The agent task"
            if trace:
                spans = trace.get("spans", [])
                span_count = len(spans)
                active_step_info = ""
                running_spans = [s for s in spans if s.get("status") == "running"]
                target_span = running_spans[-1] if running_spans else (spans[-1] if spans else None)
                if target_span:
                    s_name = target_span.get("name", "")
                    s_kind = target_span.get("kind", "")
                    s_agent = target_span.get("agent_name", "")
                    if s_kind == "tool" or s_agent == "tools":
                        active_step_info = f"It is currently executing the tool: {s_name}."
                    elif s_agent and s_agent not in ("model", "unknown", "LangGraph"):
                        active_step_info = f"The active sub-agent is {s_agent}."
                    elif s_name and s_name not in ("model", "LangGraph", "ChatOpenAI"):
                        active_step_info = f"It is currently working on {s_name}."
                    else:
                        active_step_info = "It is currently thinking and reasoning."

                artifact_names = [
                    s.get("name") for s in spans
                    if s.get("kind") == "artifact" and s.get("name")
                ]
                artifact_str = f" Artifacts produced so far: {', '.join(artifact_names)}." if artifact_names else ""
                status_msg = (
                    f"{task_label} is still running and has been active for {elapsed} seconds. "
                    f"It has completed {span_count} internal steps so far. {active_step_info}{artifact_str}"
                )
            else:
                status_msg = f"{task_label} is still running and has been active for {elapsed} seconds."

        await self._inject_status_to_voice_model(status_msg)

    async def _handle_task_cancel(self):
        """Cancel the running agent asyncio.Task if one exists."""
        if self._agent_task and not self._agent_task.done():
            self._agent_task.cancel()
            logger.info(f"[{self.session_id}] Agent task cancelled by voice model request (OpenAI relay).")
            cancel_msg = "Understood. I have cancelled the running task. What would you like to do next?"
        else:
            cancel_msg = "There is no active task running to cancel."
        await self._inject_status_to_voice_model(cancel_msg)
        await self._send_json({"type": "status", "state": "cancelled"})


# ---------------------------------------------------------------------------
# GPT-Live-1 relay — Responses Delegation mode
# ---------------------------------------------------------------------------

class GPTLive1Relay:
    """
    Relay for OpenAI GPT-Live-1 using the Responses Delegation protocol.

    Architecture:
        Browser ↕ WebSocket relay
            ↕  wss://api.openai.com/v1/live?model=gpt-live-1
        GPT-Live-1 (voice frontend)
            ↕  Responses Delegation → gpt-5.6-terra / gpt-5.6-luna (backend)
    """

    # Allowed delegation backend models
    DELEGATION_MODELS = {"gpt-5.6-terra", "gpt-5.6-luna"}
    DEFAULT_DELEGATION_MODEL = "gpt-5.6-terra"

    def __init__(
        self,
        session_id: str,
        agent_service: Any,
        delegation_model: str = DEFAULT_DELEGATION_MODEL,
        search_past: bool = False,
        authz: Any = None,
        interaction_mode: str = "network",
        voice: str = DEFAULT_VOICE_CHARACTER,
    ):
        self.session_id = session_id
        self.agent_service = agent_service
        self.authz = authz
        self.interaction_mode = interaction_mode
        self._delegation_model = (
            delegation_model if delegation_model in self.DELEGATION_MODELS
            else self.DEFAULT_DELEGATION_MODEL
        )
        self.voice_character = voice
        self.voice_name = resolve_voice(voice, "openai")
        self._search_past = search_past
        self._model_transcript_buffer: list[str] = []
        self._user_transcript_buffer: list[str] = []
        self._task_dispatched: bool = False
        self._agent_task: Optional[asyncio.Task] = None
        self._run_task: Optional[asyncio.Task] = None
        self._closed = False
        self._live_ws = None  # GPT-Live-1 WebSocket connection
        # Function calls are collected for the whole delegated Responses turn.
        # GPT-Live rejects response.create until every call from that turn has an output.
        self._pending_delegation_calls: list[tuple[str, str, dict]] = []
        self._delegated_response_in_progress = False
        self._response_create_queued = False

        self.ws: Optional[web.WebSocketResponse] = None
        self.browser_in_q: asyncio.Queue = asyncio.Queue()

        self.transcript_history: list[str] = []
        existing_msgs = self.agent_service.session_manager.get_messages(self.session_id)
        for msg in existing_msgs:
            if msg["role"] == "user":
                self.transcript_history.append(f"User: {msg['content']}")
            elif msg["role"] == "assistant":
                self.transcript_history.append(f"Assistant: {msg['content']}")
            elif msg["role"] == "system":
                self.transcript_history.append(f"System: {msg['content']}")

    @property
    def _transcript_buffer(self) -> list[str]:
        return self._model_transcript_buffer

    @_transcript_buffer.setter
    def _transcript_buffer(self, val: list[str]) -> None:
        self._model_transcript_buffer = val

    def close(self):
        self._closed = True
        self.ws = None
        self.browser_in_q.put_nowait(None)
        if getattr(self, "_run_task", None) and not self._run_task.done():
            self._run_task.cancel()
        if getattr(self, "_agent_task", None) and not self._agent_task.done():
            self._agent_task.cancel()

    async def _send_json(self, payload: dict):
        if self.ws and not self.ws.closed:
            try:
                await self.ws.send_json(payload)
            except Exception:
                pass

    def _get_delegation_tools(self) -> list[dict]:
        """Return native tool declarations for the backend reasoning model (gpt-5.6-terra)."""
        if self.interaction_mode == "ui_control":
            return [
                {
                    "type": "function",
                    "name": "ui_command",
                    "description": "Adjust or modify the NOC workspace interface in Control UI mode.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {
                                "type": "string",
                                "description": "The interface change requested by the operator.",
                            }
                        },
                        "required": ["command"],
                    },
                }
            ]

        tools = [
            {
                "type": "function",
                "name": "dispatch_task",
                "description": (
                    "Dispatch a network automation task or troubleshooting command to the "
                    "WorkerXY NetworkDeepAgent for execution. Call this tool as soon as you have "
                    "enough information from the user (e.g., target IP/hostname, command, or action)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "task_description": {
                            "type": "string",
                            "description": "The complete, detailed description of the network task in plain prose to be executed by WorkerXY DeepAgent.",
                        }
                    },
                    "required": ["task_description"],
                },
            },
            {
                "type": "function",
                "name": "check_task_status",
                "description": (
                    "Check the current status, progress, or active step of the running background task."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "type": "function",
                "name": "cancel_task",
                "description": (
                    "Cancel or abort the currently running network task upon user request."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            },
        ]
        if self._search_past:
            tools.append({
                "type": "function",
                "name": "search_past_sessions",
                "description": "Search past conversation sessions by keywords.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "1-5 word keyword search query.",
                        }
                    },
                    "required": ["query"],
                },
            })
        return tools

    def _build_session_start(self) -> dict:
        from ui.voice_intake_prompt import gpt_live_backend_prompt, gpt_live_frontend_prompt
        instructions = gpt_live_frontend_prompt(self.interaction_mode)
        backend_instructions = gpt_live_backend_prompt(self.interaction_mode, self._search_past)

        if self.transcript_history:
            history_str = "\n".join(self.transcript_history)
            backend_instructions += (
                "\n\n[SYSTEM NOTE: Your connection was reset due to timeout. "
                "Here is a transcript of the conversation so far. "
                f"Resume the interaction exactly where you left off in your consistent persona:]\n{history_str}"
            )

        tools = self._get_delegation_tools()

        return {
            "type": "session.start",
            "event_id": f"start_{int(time.time() * 1000)}",
            "session": {
                "model": "gpt-live-1",
                "instructions": instructions,
                "audio": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "output": {"voice": self.voice_name},
                },
                "delegation": {
                    "type": "responses",
                    "responses": {
                        "model": self._delegation_model,
                        "instructions": backend_instructions,
                        "tools": tools,
                        "tool_choice": "auto",
                    },
                },
            },
        }

    def _build_session_update(self) -> dict:
        from ui.voice_intake_prompt import gpt_live_backend_prompt
        instructions = gpt_live_backend_prompt(self.interaction_mode, self._search_past)

        if self.transcript_history:
            history_str = "\n".join(self.transcript_history)
            instructions += (
                "\n\n[SYSTEM NOTE: Your connection was reset due to timeout. "
                "Here is a transcript of the conversation so far. "
                f"Resume the interaction exactly where you left off in your consistent persona:]\n{history_str}"
            )

        tools = self._get_delegation_tools()

        return {
            "type": "session.update",
            "session": {
                "delegation": {
                    "type": "responses",
                    "responses": {
                        "model": self._delegation_model,
                        "instructions": instructions,
                        "tools": tools,
                        "tool_choice": "auto",
                    },
                },
            },
        }

    async def run(self):
        """Connect to GPT-Live-1 and run send/receive loops."""
        from utils.credentials_helper import get_credential
        api_key = (
            get_credential("OPENAI_API_KEY")
            or get_credential("OPENAI_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )
        if not api_key:
            logger.error("OPENAI_API_KEY not set; GPT-Live-1 relay cannot start")
            return

        url = "wss://api.openai.com/v1/live/sessions"
        headers = {
            "Authorization": f"Bearer {api_key}",
        }

        while not self._closed:
            logger.info(
                f"[{self.session_id}] Connecting to GPT-Live-1 "
                f"(delegation: {self._delegation_model})"
            )
            try:
                async with websockets.connect(url, additional_headers=headers) as live_ws:
                    self._live_ws = live_ws
                    logger.info(f"[{self.session_id}] GPT-Live-1 session opened")

                    # Send initial session start configuration with delegation
                    await live_ws.send(json.dumps(self._build_session_start()))

                    t1 = asyncio.create_task(self._browser_to_gpt_live1(live_ws))
                    t2 = asyncio.create_task(self._gpt_live1_to_browser(live_ws))
                    done, pending = await asyncio.wait(
                        [t1, t2], return_when=asyncio.FIRST_COMPLETED
                    )
                    for p in pending:
                        p.cancel()
                    for d in done:
                        d.result()
            except asyncio.CancelledError:
                self._live_ws = None
                logger.info(f"[{self.session_id}] GPT-Live-1 relay task cancelled.")
                break
            except Exception as e:
                self._live_ws = None
                if not self._closed:
                    logger.info(
                        f"[{self.session_id}] GPT-Live-1 connection error: {e}. Reconnecting in 1s…"
                    )
                    await asyncio.sleep(1)

    async def _browser_to_gpt_live1(self, live_ws):
        """Forward browser frames to GPT-Live-1."""
        try:
            while not self._closed:
                msg = await self.browser_in_q.get()
                if msg is None:
                    break

                if msg.type == WSMsgType.BINARY:
                    # Raw PCM audio — wrap in session.input_audio.append
                    audio_b64 = base64.b64encode(msg.data).decode("utf-8")
                    await live_ws.send(json.dumps({
                        "type": "session.input_audio.append",
                        "audio": audio_b64,
                    }))

                elif msg.type == WSMsgType.TEXT:
                    try:
                        frame = json.loads(msg.data)
                        ftype = frame.get("type")

                        if ftype == "text_input":
                            text = frame.get("text", "").strip()
                            if text:
                                self.transcript_history.append(f"User: {text}")
                                await self._send_json({"type": "transcript", "role": "user", "text": text})
                                # Queue typed text as a user message for the backend
                                await live_ws.send(json.dumps({
                                    "type": "response.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [{"type": "input_text", "text": text}],
                                    },
                                }))
                                await self._request_response_create(live_ws, "typed input")

                        elif ftype == "system_prompt":
                            text = frame.get("text", "").strip()
                            if text:
                                logger.info(f"[{self.session_id}] GPT-Live-1 system prompt: {text[:80]}")
                                self.transcript_history.append(f"System: {text}")
                                # Use session.thinking.append so the model absorbs it silently
                                await live_ws.send(json.dumps({
                                    "type": "session.thinking.append",
                                    "event_id": f"sys_{int(time.time()*1000)}",
                                    "delegation_id": None,
                                    "content": text,
                                }))

                        elif ftype == "set_delegation_model":
                            new_model = frame.get("model", "")
                            if new_model in self.DELEGATION_MODELS:
                                self._delegation_model = new_model
                                logger.info(f"[{self.session_id}] Delegation model updated to: {new_model}")
                                # Re-send session update with new backend model
                                await live_ws.send(json.dumps(self._build_session_update()))

                        elif ftype == "ping":
                            await self._send_json({"type": "pong"})

                    except json.JSONDecodeError:
                        logger.warning(f"[{self.session_id}] GPT-Live-1 bad JSON: {msg.data[:80]}")

        except Exception as e:
            logger.error(f"[{self.session_id}] _browser_to_gpt_live1 error: {e}", exc_info=True)

    async def _gpt_live1_to_browser(self, live_ws):
        """Receive events from GPT-Live-1 and forward to the browser."""
        try:
            async for message in live_ws:
                if self._closed:
                    break

                event = json.loads(message)
                etype = event.get("type", "")

                if etype not in ("session.output_audio.delta", "response.output_audio.delta"):
                    logger.debug(f"[{self.session_id}] GPT-Live-1 event: {json.dumps(event)[:400]}")

                # ── Session lifecycle ─────────────────────────────────────────
                if etype == "session.started":
                    logger.info(f"[{self.session_id}] GPT-Live-1 session started: id={event.get('session', {}).get('id')}")
                    self._task_dispatched = False
                    self._model_transcript_buffer.clear()
                    self._user_transcript_buffer.clear()
                    self._pending_delegation_calls.clear()
                    self._delegated_response_in_progress = False
                    self._response_create_queued = False
                    await self._send_json({"type": "status", "state": "connected"})

                elif etype == "session.closed":
                    logger.info(f"[{self.session_id}] GPT-Live-1 session closed by server")
                    break

                # ── Audio output & Interruption ──────────────────────────────
                elif etype in (
                    "input_audio_buffer.speech_started",
                    "session.input_audio.speech_started",
                    "output_audio.interrupted",
                    "session.output_transcript.interrupted",
                ):
                    logger.info(f"[{self.session_id}] GPT-Live-1 speech_started / user interruption detected")
                    # If model text already contained [TASK_READY] sentinel before interruption,
                    # dispatch it now so the task is not lost to room noise or speaker feedback!
                    current_model_text = "".join(self._model_transcript_buffer).strip()
                    if _TASK_READY_TOKEN in current_model_text and not self._task_dispatched:
                        logger.info(
                            f"[{self.session_id}] Interruption with pending task sentinel; dispatching: "
                            f"{current_model_text[:120]}"
                        )
                        await self._handle_model_turn_complete(current_model_text)
                    self._model_transcript_buffer.clear()
                    self._user_transcript_buffer.clear()
                    await self._send_json({"type": "interrupted"})

                elif etype in ("session.output_audio.delta", "response.output_audio.delta"):
                    audio_b64 = event.get("delta", "")
                    if audio_b64 and self.ws and not self.ws.closed:
                        try:
                            await self.ws.send_bytes(base64.b64decode(audio_b64))
                        except Exception:
                            pass

                # ── Input transcript (user speech) ────────────────────────────
                elif etype in (
                    "session.input_transcript.delta",
                    "conversation.item.input_audio_transcription.delta",
                ):
                    delta = event.get("delta", "")
                    if delta:
                        self._user_transcript_buffer.append(delta)
                        await self._send_json({
                            "type": "transcript",
                            "role": "user",
                            "text": delta,
                        })

                elif etype in (
                    "session.input_transcript.done",
                    "conversation.item.input_audio_transcription.completed",
                ):
                    full_text = event.get("transcript") or "".join(self._user_transcript_buffer).strip()
                    self._user_transcript_buffer.clear()
                    if full_text:
                        # Acoustic echo filter: if user transcript is merely an echo of recent assistant speech
                        def _norm(s: str) -> str:
                            return re.sub(r"[^\w\s]", "", s).lower().strip()

                        norm_user = _norm(full_text)
                        is_echo = False
                        if len(norm_user) > 5:
                            recent_assistant = [
                                m[11:] for m in self.transcript_history[-3:]
                                if m.startswith("Assistant: ")
                            ]
                            for a in recent_assistant:
                                norm_a = _norm(a)
                                if len(norm_a) > 5 and (norm_user in norm_a or norm_a in norm_user):
                                    is_echo = True
                                    break
                            if not is_echo:
                                norm_curr = _norm("".join(self._model_transcript_buffer))
                                if len(norm_curr) > 5 and (norm_user in norm_curr or norm_curr in norm_user):
                                    is_echo = True

                        if is_echo:
                            logger.info(f"[{self.session_id}] Suppressed acoustic echo transcript: {full_text[:80]}")
                        else:
                            self.transcript_history.append(f"User: {full_text}")
                            if etype == "conversation.item.input_audio_transcription.completed":
                                await self._send_json({
                                    "type": "transcript",
                                    "role": "user",
                                    "text": full_text,
                                })

                # ── Output transcript (model speech - top-level) ──────────────
                elif etype in (
                    "session.output_transcript.delta",
                    "response.output_audio_transcript.delta",
                    "response.audio_transcript.delta",
                ):
                    delta = event.get("delta", "")
                    if delta:
                        self._model_transcript_buffer.append(delta)
                        await self._send_json({
                            "type": "transcript",
                            "role": "model",
                            "text": delta,
                        })

                elif etype in (
                    "session.output_transcript.done",
                    "response.output_audio_transcript.done",
                    "response.audio_transcript.done",
                ):
                    full_text = "".join(self._model_transcript_buffer).strip()
                    self._model_transcript_buffer.clear()
                    await self._handle_model_turn_complete(full_text)

                # ── Delegation lifecycle ──────────────────────────────────────
                elif etype in ("session.delegation.created", "response.created"):
                    self._task_dispatched = False
                    delegation = event.get("delegation", {})
                    if delegation:
                        if delegation.get("target") == "responses":
                            self._delegated_response_in_progress = True
                        logger.info(
                            f"[{self.session_id}] GPT-Live-1 delegation started: "
                            f"id={delegation.get('id')} target={delegation.get('target')}"
                        )

                # ── Responses delegation events (nested backend events) ────────
                elif etype == "response.event":
                    nested = event.get("event", {})
                    nested_type = nested.get("type", "")
                    logger.debug(
                        f"[{self.session_id}] GPT-Live-1 nested response event: {nested_type}"
                    )
                    if nested_type == "response.created":
                        self._delegated_response_in_progress = True

                    # Stream delegated model text deltas to UI and accumulate in buffer
                    elif nested_type in ("response.output_text.delta", "response.text.delta"):
                        delta = nested.get("delta", "")
                        if delta:
                            self._model_transcript_buffer.append(delta)
                            await self._send_json({
                                "type": "transcript",
                                "role": "model",
                                "text": delta,
                            })

                    # Delegated text turn complete -> sentinel detection & agent dispatch
                    elif nested_type in ("response.output_text.done", "response.text.done"):
                        text = nested.get("text", "")
                        full_text = text or "".join(self._model_transcript_buffer).strip()
                        self._model_transcript_buffer.clear()
                        await self._handle_model_turn_complete(full_text)

                    # Handle client-actionable function calls or completed message fallback
                    elif nested_type == "response.output_item.done":
                        item = nested.get("item", {})
                        if item.get("type") == "function_call":
                            call_id = item.get("call_id")
                            fn_name = item.get("name")
                            raw_args = item.get("arguments", "{}")
                            try:
                                fn_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                            except Exception:
                                fn_args = {}

                            logger.info(
                                f"[{self.session_id}] GPT-Live-1 function call: "
                                f"{fn_name}({str(fn_args)[:120]})"
                            )
                            # Forward the tool call to the browser for UI display
                            await self._send_json({
                                "type": "tool_call",
                                "call_id": call_id,
                                "name": fn_name,
                                "arguments": raw_args if isinstance(raw_args, str) else json.dumps(fn_args),
                            })
                            if not call_id:
                                logger.error(
                                    f"[{self.session_id}] GPT-Live-1 function call missing call_id: "
                                    f"{json.dumps(item)[:400]}"
                                )
                            else:
                                # Do not continue yet: one delegated response may contain
                                # several calls and all outputs are required as one batch.
                                self._pending_delegation_calls.append((call_id, fn_name, fn_args))
                        elif item.get("type") == "message":
                            parts = [
                                p.get("text", "")
                                for p in item.get("content", [])
                                if p.get("type") in ("output_text", "text")
                            ]
                            msg_text = "".join(parts).strip()
                            if msg_text:
                                await self._handle_model_turn_complete(msg_text)

                    elif nested_type == "response.completed":
                        self._delegated_response_in_progress = False
                        await self._complete_pending_delegation_calls(live_ws)
                        if self._response_create_queued and not self._pending_delegation_calls:
                            self._response_create_queued = False
                            await self._request_response_create(live_ws, "deferred input")

                    elif nested_type in ("response.failed", "response.cancelled", "response.incomplete"):
                        self._delegated_response_in_progress = False
                        if self._pending_delegation_calls:
                            logger.warning(
                                f"[{self.session_id}] Dropping {len(self._pending_delegation_calls)} "
                                f"pending GPT-Live-1 calls after {nested_type}"
                            )
                            self._pending_delegation_calls.clear()
                        if self._response_create_queued:
                            self._response_create_queued = False
                            await self._request_response_create(live_ws, "deferred input after terminal response")

                # ── Errors ────────────────────────────────────────────────────
                elif etype == "error":
                    error_data = event.get("error", {})
                    code = error_data.get("code", "")
                    if code == "session_expired":
                        logger.info(f"[{self.session_id}] GPT-Live-1 session expired; reconnecting…")
                        break
                    else:
                        logger.error(f"[{self.session_id}] GPT-Live-1 error: {json.dumps(event)}")
                        await self._send_json({
                            "type": "error",
                            "message": error_data.get("message", "Unknown GPT-Live-1 error"),
                        })

        except Exception as e:
            if not self._closed:
                logger.warning(f"[{self.session_id}] _gpt_live1_to_browser error: {e}")

    async def _request_response_create(self, live_ws, reason: str) -> bool:
        """Start delegated work only when no earlier response still owns tool calls."""
        if self._delegated_response_in_progress or self._pending_delegation_calls:
            self._response_create_queued = True
            logger.info(
                f"[{self.session_id}] Deferring GPT-Live-1 response.create for {reason}; "
                "a delegated response is still in progress"
            )
            return False
        await live_ws.send(json.dumps({
            "type": "response.create",
            "event_id": f"response_{int(time.time() * 1000)}",
        }))
        return True

    async def _complete_pending_delegation_calls(self, live_ws) -> None:
        """Submit all tool outputs for one delegated response, then continue once."""
        if not self._pending_delegation_calls:
            return

        calls = self._pending_delegation_calls
        self._pending_delegation_calls = []
        logger.info(
            f"[{self.session_id}] Completing GPT-Live-1 tool batch with {len(calls)} call(s)"
        )
        outputs_sent = True
        for call_id, fn_name, fn_args in calls:
            outputs_sent = (
                await self._handle_delegation_function_call(live_ws, call_id, fn_name, fn_args)
                and outputs_sent
            )

        # Exactly one continuation after every required result has been appended.
        if outputs_sent:
            self._response_create_queued = False
            await self._request_response_create(live_ws, "completed tool batch")
        else:
            logger.error(
                f"[{self.session_id}] GPT-Live-1 tool batch was not continued because "
                "one or more function outputs could not be submitted"
            )

    async def _handle_delegation_function_call(self, live_ws, call_id: str, fn_name: str, fn_args: dict) -> bool:
        """Execute one delegated function and append its output without continuing."""
        output_payload = {}
        try:
            if fn_name == "dispatch_task":
                task_desc = fn_args.get("task_description", "").strip()
                if task_desc and not self._task_dispatched:
                    self._task_dispatched = True
                    logger.info(f"[{self.session_id}] GPT-Live-1 dispatching task via function call: {task_desc}")
                    await self._dispatch_agent(task_desc)
                    output_payload = {
                        "status": "success",
                        "message": f"Task '{task_desc}' successfully dispatched to WorkerXY DeepAgent.",
                    }
                elif self._task_dispatched:
                    output_payload = {
                        "status": "already_dispatched",
                        "message": "Task has already been dispatched and is executing.",
                    }
                else:
                    output_payload = {
                        "status": "error",
                        "message": "No task description provided.",
                    }

            elif fn_name == "check_task_status":
                status_msg = await self._get_task_status_msg()
                output_payload = {
                    "status": "success",
                    "task_status": status_msg,
                }

            elif fn_name == "cancel_task":
                if self._agent_task and not self._agent_task.done():
                    self._agent_task.cancel()
                    logger.info(f"[{self.session_id}] GPT-Live-1 agent task cancelled via function call.")
                    output_payload = {
                        "status": "success",
                        "message": "Running task cancelled successfully.",
                    }
                    await self._send_json({"type": "status", "state": "cancelled"})
                else:
                    output_payload = {
                        "status": "no_active_task",
                        "message": "No active task was running to cancel.",
                    }

            elif fn_name == "ui_command":
                cmd = fn_args.get("command", "").strip()
                if cmd:
                    await self._send_json({"type": "ui_request", "content": cmd})
                    output_payload = {
                        "status": "success",
                        "message": f"UI command '{cmd}' sent to NOC interface.",
                    }
                else:
                    output_payload = {"status": "error", "message": "Command was empty."}

            elif fn_name == "search_past_sessions":
                query = fn_args.get("query", "").strip()
                if query:
                    await self._dispatch_session_search(query)
                    output_payload = {
                        "status": "success",
                        "message": f"Searching past sessions for '{query}'.",
                    }
                else:
                    output_payload = {"status": "error", "message": "Query was empty."}

            else:
                output_payload = {"status": "error", "message": f"Unknown tool: {fn_name}"}

        except Exception as e:
            logger.error(f"[{self.session_id}] Error handling tool {fn_name}: {e}", exc_info=True)
            output_payload = {"status": "error", "error": str(e)}

        if live_ws:
            try:
                await live_ws.send(json.dumps({
                    "type": "response.item.create",
                    "event_id": f"tool_result_{int(time.time() * 1000)}_{call_id}",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(output_payload),
                    },
                }))
                return True
            except Exception as e:
                logger.warning(f"[{self.session_id}] Failed to send function_call_output: {e}")
        return False

    async def _handle_model_turn_complete(self, full_text: str):
        """Process model turn text, emit turn_complete, and handle sentinels."""
        full_text = (full_text or "").strip()
        if not full_text:
            return
        # Deduplicate if consecutive events report identical turn text
        if self.transcript_history and self.transcript_history[-1] == f"Assistant: {full_text}":
            return

        self.transcript_history.append(f"Assistant: {full_text}")
        logger.info(f"[{self.session_id}] GPT-Live-1 turn: {full_text[:200]}")
        await self._send_json({"type": "turn_complete", "role": "model"})

        # ── Sentinel detection ────────────────────────────────
        if _TASK_STATUS_TOKEN in full_text:
            await self._handle_task_status_check()
        elif _TASK_CANCELLED_TOKEN in full_text:
            await self._handle_task_cancel()
        else:
            ready_type, ready_content = _ready_intent(full_text, self.interaction_mode)
            if ready_type == "ui_request":
                await self._send_json({"type": "ui_request", "content": ready_content})
            elif ready_type == "network_task":
                if not self._task_dispatched:
                    self._task_dispatched = True
                    await self._dispatch_agent(ready_content)
            elif self.interaction_mode == "network" and "[SEARCH_SESSIONS]" in full_text:
                query = full_text.split("[SEARCH_SESSIONS]", 1)[1].strip()
                await self._dispatch_session_search(query)
            elif any(phrase in full_text.lower() for phrase in ("check task status", "task status", "check status", "what is the status")):
                await self._handle_task_status_check()

    # ── Task status / cancel helpers ──────────────────────────────────────────

    async def _get_task_status_msg(self) -> str:
        """Query TraceDB and format human-readable task status message."""
        from services.trace_db import get_trace_db
        from services.trace_listener import get_trace_listener

        listener = get_trace_listener()
        # Reverse-lookup: find trace_id associated with this session_id (most recent first)
        trace_id = next(
            (tid for tid, sid in reversed(list(listener._trace_session_map.items())) if sid == self.session_id),
            listener.active_trace_id,
        )

        if self._agent_task is None or self._agent_task.done():
            return (
                "No agent task is currently running. "
                "The last task has completed or no task has been started yet."
            )

        db = get_trace_db()
        trace = await db.get_trace(trace_id) if trace_id else None
        elapsed = int(time.time() - getattr(self, "_active_task_start_time", time.time()))
        task_desc = getattr(self, "_active_task_description", "")
        task_label = f"The task '{task_desc[:60]}'" if task_desc else "The agent task"
        if trace:
            spans = trace.get("spans", [])
            span_count = len(spans)
            active_step_info = ""
            running_spans = [s for s in spans if s.get("status") == "running"]
            target_span = running_spans[-1] if running_spans else (spans[-1] if spans else None)
            if target_span:
                s_name = target_span.get("name", "")
                s_kind = target_span.get("kind", "")
                s_agent = target_span.get("agent_name", "")
                if s_kind == "tool" or s_agent == "tools":
                    active_step_info = f"It is currently executing the tool: {s_name}."
                elif s_agent and s_agent not in ("model", "unknown", "LangGraph"):
                    active_step_info = f"The active sub-agent is {s_agent}."
                elif s_name and s_name not in ("model", "LangGraph", "ChatOpenAI"):
                    active_step_info = f"It is currently working on {s_name}."
                else:
                    active_step_info = "It is currently thinking and reasoning."

            artifact_names = [
                s.get("name") for s in spans
                if s.get("kind") == "artifact" and s.get("name")
            ]
            artifact_str = f" Artifacts produced so far: {', '.join(artifact_names)}." if artifact_names else ""
            return (
                f"{task_label} is still running and has been active for {elapsed} seconds. "
                f"It has completed {span_count} internal steps so far. {active_step_info}{artifact_str}"
            )
        else:
            return f"{task_label} is still running and has been active for {elapsed} seconds."

    async def _handle_task_status_check(self):
        """Query TraceDB and inject task status into GPT-Live-1 so the model speaks it."""
        status_msg = await self._get_task_status_msg()
        await self._inject_status_to_voice_model(status_msg)

    async def _handle_task_cancel(self):
        """Cancel the running agent asyncio.Task if one exists."""
        if self._agent_task and not self._agent_task.done():
            self._agent_task.cancel()
            logger.info(f"[{self.session_id}] GPT-Live-1 agent task cancelled by user.")
            cancel_msg = "Understood. I have cancelled the running task. What would you like to do next?"
        else:
            cancel_msg = "There is no active task running to cancel."
        await self._inject_status_to_voice_model(cancel_msg)
        await self._send_json({"type": "status", "state": "cancelled"})

    async def _inject_status_to_voice_model(self, status_msg: str):
        """Append hearable application context without starting backend work."""
        if self._live_ws:
            try:
                await self._live_ws.send(json.dumps({
                    "type": "session.commentary.append",
                    "event_id": f"commentary_{int(time.time() * 1000)}",
                    "delegation_id": None,
                    "content": status_msg,
                }))
            except Exception as e:
                logger.warning(f"[{self.session_id}] Failed to inject status to GPT-Live-1: {e}")

    # ── Agent dispatch ────────────────────────────────────────────────────────

    async def _dispatch_session_search(self, query: str):
        logger.info(f"[{self.session_id}] GPT-Live-1 session search. Query: {query}")
        await self._send_json({
            "type": "status",
            "state": "agent_working",
            "task": f"Searching past sessions for: {query}",
        })

        async def _run():
            try:
                results = await self.agent_service.search_saved_sessions(query, authz=self.authz)
                prompt = (
                    f"Here are the search results from past sessions for '{query}':\n\n{results}\n\n"
                    "Please summarize the findings naturally to the user."
                )
                await self._inject_status_to_voice_model(prompt)
                logger.info(f"[{self.session_id}] GPT-Live-1 session search complete.")
            except Exception as e:
                logger.error(f"[{self.session_id}] GPT-Live-1 session search failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Search error: {e}"})

        self._agent_task = asyncio.create_task(_run())

    async def _dispatch_agent(self, task_description: str):
        self._active_task_description = task_description
        self._active_task_start_time = time.time()
        self._task_dispatched = True
        session_data = self.agent_service.session_manager.get_session(self.session_id) or {}
        session_meta = session_data.get("metadata", {})
        existing_cfg = self.agent_service._agent_configs.get(self.session_id, {})
        target_main = existing_cfg.get("main_model") or session_meta.get("main_model") or self.agent_service.default_main_model
        target_sub = existing_cfg.get("subagent_model") or session_meta.get("subagent_model") or self.agent_service.default_subagent_model
        logger.info(
            f"[voice_task_dispatch] Session '{self.session_id}' dispatching task: '{task_description[:120]}' "
            f"params: [main_model='{target_main}', subagent_model='{target_sub}']"
        )
        await self._send_json({"type": "status", "state": "agent_working", "task": task_description})

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(
                    task_description, self.session_id, authz=self.authz
                )
                await self._send_json({
                    "type": "response",
                    "text": result["text"],
                    "artifacts": result["artifacts"],
                })

                summary = (
                    "Task complete. Here is the summary: "
                    + result["text"][:800]
                )
                await self._inject_status_to_voice_model(summary)
                logger.info(f"[{self.session_id}] GPT-Live-1 agent complete.")
            except asyncio.CancelledError:
                logger.info(f"[{self.session_id}] GPT-Live-1 agent task was cancelled.")
            except Exception as e:
                logger.error(f"[{self.session_id}] GPT-Live-1 agent error: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})
            finally:
                self._task_dispatched = False
                self._active_task_end_time = time.time()

        self._agent_task = asyncio.create_task(_run())


# ---------------------------------------------------------------------------
# aiohttp app factory & Handlers
# ---------------------------------------------------------------------------

def _authenticate_request(request: web.Request) -> tuple[bool, Optional[dict], str]:
    """
    Authenticate HTTP / WebSocket request using voice tokens.
    Returns (is_authenticated, payload, error_message).
    """
    token = request.query.get("token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()

    if not token:
        return False, None, "Authentication required: missing token parameter."

    from rbac import verify_voice_token, resolve_permissions
    payload = verify_voice_token(token)
    if not payload:
        return False, None, "Authentication failed: invalid or expired token."

    roles = payload.get("roles", [])
    username = payload.get("username") or payload.get("sub")
    
    has_voice_cap = False
    if username:
        authz = resolve_permissions(username)
        if authz.is_admin or "*" in authz.capability_ids or "cap_voice" in authz.capability_ids:
            has_voice_cap = True

    if any(r for r in roles if r != "viewer") or "admin" in roles:
        has_voice_cap = True

    if not has_voice_cap:
        return False, payload, "Access denied: Voice interface is disabled for Viewer role."

    return True, payload, "OK"


async def _serve_voice_html(request: web.Request) -> web.Response:
    is_authed, payload, err_msg = _authenticate_request(request)
    if not is_authed:
        status_code = 403 if "Access denied" in err_msg else 401
        return web.Response(
            status=status_code,
            body=f"<html><body style='font-family:sans-serif;background:#1a202c;color:#fff;display:flex;align-items:center;justify-content:center;height:100vh;'><div style='text-align:center;padding:2rem;background:#2d3748;border-radius:8px;'><h2>⛔ {err_msg}</h2><p>Please authenticate via WorkerXY UI first.</p></div></body></html>",
            content_type="text/html",
            charset="utf-8",
        )

    html_path = _UI_DIR / "voice.html"
    if not html_path.exists():
        return web.Response(status=404, text="voice.html not found")

    session_id = request.query.get("session", "")
    agent_service = request.app.get("agent_service")
    if agent_service and session_id:
        if not agent_service.session_manager.session_exists(session_id):
            agent_service.session_manager.load_from_disk(session_id)
        s_data = agent_service.session_manager.get_session(session_id) or {}
        s_meta = s_data.get("metadata", {})
        s_cfg = agent_service._agent_configs.get(session_id, {})
        main_m = s_cfg.get("main_model") or s_meta.get("main_model") or agent_service.default_main_model
        sub_m = s_cfg.get("subagent_model") or s_meta.get("subagent_model") or agent_service.default_subagent_model
        logger.info(
            f"[voice_launch] Voice UI opened (HTTP): session='{session_id}', "
            f"user='{payload.get('username') if payload else 'unknown'}', "
            f"main_model='{main_m}', subagent_model='{sub_m}'"
        )
    return web.Response(
        body=html_path.read_bytes(),
        content_type="text/html",
        charset="utf-8",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


async def _ws_handler(request: web.Request) -> web.WebSocketResponse:
    """Handle WebSocket connections from the voice chat UI."""
    is_authed, payload, err_msg = _authenticate_request(request)
    if not is_authed:
        status_code = 403 if "Access denied" in err_msg else 401
        return web.Response(status=status_code, text=f"WebSocket authentication error: {err_msg}")

    session_id = request.match_info["session_id"]
    session_key = _voice_session_key(payload, session_id)
    if session_key is None:
        return web.Response(status=403, text="WebSocket authentication error: token session does not match request path")
    agent_service = request.app["agent_service"]
    provider = request.query.get("provider", "gemini")
    search_past = request.query.get("search_past", "false") == "true"
    delegation_model = request.query.get("delegation_model", GPTLive1Relay.DEFAULT_DELEGATION_MODEL)
    interaction_mode = request.query.get("interaction_mode", "network")
    voice_character = request.query.get("voice", DEFAULT_VOICE_CHARACTER)
    if interaction_mode not in {"network", "ui_control"}:
        return web.Response(status=400, text="Unsupported interaction mode")

    # Ensure session is loaded from disk into memory
    if not agent_service.session_manager.session_exists(session_id):
        agent_service.session_manager.load_from_disk(session_id)

    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)

    session_data = agent_service.session_manager.get_session(session_id) or {}
    session_meta = session_data.get("metadata", {})
    existing_cfg = agent_service._agent_configs.get(session_id, {})
    resolved_main = existing_cfg.get("main_model") or session_meta.get("main_model") or agent_service.default_main_model
    resolved_sub = existing_cfg.get("subagent_model") or session_meta.get("subagent_model") or agent_service.default_subagent_model

    logger.info(
        f"[voice_launch] Voice WebSocket connected: session='{session_id}', user='{payload.get('username')}', "
        f"provider='{provider}', voice='{voice_character}', "
        f"main_model='{resolved_main}', subagent_model='{resolved_sub}'"
    )

    # Check for existing persistent relay
    username = session_key[0]
    from rbac import resolve_permissions
    authz = resolve_permissions(username)
    
    existing_relay = _ACTIVE_RELAYS.get(session_key)
    needs_new_relay = (
        existing_relay is None
        or getattr(existing_relay, "_provider", "") != provider
        or getattr(existing_relay, "voice_character", "") != voice_character
        or getattr(existing_relay, "interaction_mode", "") != interaction_mode
        or (provider == "gpt-live-1" and getattr(existing_relay, "_delegation_model", "") != delegation_model)
        or (getattr(existing_relay, "_closed", False))
    )

    if needs_new_relay:
        if existing_relay:
            existing_relay.close()

        if provider == "gpt-live-1":
            relay = GPTLive1Relay(
                session_id, agent_service,
                delegation_model=delegation_model,
                search_past=search_past,
                authz=authz,
                interaction_mode=interaction_mode,
                voice=voice_character,
            )
        elif provider.startswith("gpt-realtime"):
            relay = OpenAILiveRelay(
                session_id, agent_service, model=provider,
                search_past=search_past, authz=authz,
                interaction_mode=interaction_mode,
                voice=voice_character,
            )
        else:
            relay = GeminiLiveRelay(
                session_id, agent_service,
                search_past=search_past, authz=authz,
                interaction_mode=interaction_mode,
                voice=voice_character,
            )
        
        relay._provider = provider
        _ACTIVE_RELAYS[session_key] = relay
        run_task = asyncio.create_task(relay.run())
        relay._run_task = run_task
    else:
        relay = existing_relay
        # Re-resolve permissions on every authenticated reconnect instead of
        # retaining the authorization object captured by an older voice token.
        relay.authz = authz

    # Attach the new browser WebSocket
    relay.ws = ws

    # Send existing session history to the browser UI
    existing_session = agent_service.session_manager.get_session(session_id)
    if existing_session:
        messages = existing_session.get("messages", [])
        artifacts = existing_session.get("artifacts", [])
        if messages or artifacts:
            try:
                await ws.send_json({"type": "history", "messages": messages, "artifacts": artifacts})
            except Exception:
                pass

    try:
        async for msg in ws:
            await relay.browser_in_q.put(msg)
    except Exception as e:
        logger.error(f"WS read error for session {session_id}: {e}")
    finally:
        logger.info(f"WS closed: session={session_id}")
        # Only detach if we are still the active ws (prevents race conditions on rapid reconnect)
        if relay.ws == ws:
            relay.ws = None

    return ws


async def _sync_handler(request: web.Request) -> web.Response:
    try:
        is_authed, payload, err_msg = _authenticate_request(request)
        if not is_authed:
            status_code = 403 if "Access denied" in err_msg else 401
            return web.json_response({"ok": False, "error": err_msg}, status=status_code)

        body = await request.json()
        session_id = body.get("session_id", "")
        if _voice_session_key(payload, session_id) is None:
            return web.json_response({"ok": False, "error": "Token session does not match request"}, status=403)
        text = body.get("text", "")
        agent_service = request.app["agent_service"]

        if session_id and text:
            agent_service.session_manager.add_message(session_id, "user", body.get("task", "(voice task)"))
            agent_service.session_manager.add_message(session_id, "assistant", text)
            for artifact in body.get("artifacts", []):
                agent_service.session_manager.add_artifact(session_id, artifact)

        return web.json_response({"ok": True})
    except Exception as e:
        logger.error(f"sync_to_session error: {e}", exc_info=True)
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def _health_handler(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "ts": time.time()})


async def _list_sessions_handler(request: web.Request) -> web.Response:
    try:
        is_authed, payload, err_msg = _authenticate_request(request)
        if not is_authed:
            status_code = 403 if "Access denied" in err_msg else 401
            return web.json_response({"error": err_msg}, status=status_code)

        agent_service = request.app["agent_service"]
        username = payload.get("username") or payload.get("sub")
        from rbac import resolve_permissions
        authz = resolve_permissions(username)
        limit = int(request.query.get("limit", 20))
        sessions = await agent_service.list_saved_sessions(owner=username, is_admin=authz.is_admin)
        sessions = sessions[:max(0, min(limit, 100))]
        return web.json_response({"sessions": sessions})
    except Exception as e:
        logger.error(f"list_sessions error: {e}", exc_info=True)
        return web.json_response({"error": str(e)}, status=500)


async def _delete_session_handler(request: web.Request) -> web.Response:
    try:
        is_authed, payload, err_msg = _authenticate_request(request)
        if not is_authed:
            status_code = 403 if "Access denied" in err_msg else 401
            return web.json_response({"error": err_msg}, status=status_code)

        session_id = request.match_info["session_id"]
        session_key = _voice_session_key(payload, session_id)
        if session_key is None:
            return web.json_response({"error": "Token session does not match request"}, status=403)
        agent_service = request.app["agent_service"]
        
        # Cleanup active relay if running
        if session_key in _ACTIVE_RELAYS:
            _ACTIVE_RELAYS[session_key].close()
            del _ACTIVE_RELAYS[session_key]

        success = agent_service.session_manager.delete_from_disk(session_id)
        if success:
            return web.json_response({"ok": True})
        else:
            return web.json_response({"error": "Failed to delete session"}, status=400)
    except Exception as e:
        logger.error(f"delete_session error: {e}", exc_info=True)
        return web.json_response({"error": str(e)}, status=500)

def create_app(agent_service: Any) -> web.Application:
    app = web.Application()
    app["agent_service"] = agent_service
    app.router.add_get("/", _serve_voice_html)
    app.router.add_get("/voice", _serve_voice_html)
    app.router.add_get("/ws/{session_id}", _ws_handler)
    app.router.add_post("/api/sync_to_session", _sync_handler)
    app.router.add_get("/api/sessions", _list_sessions_handler)
    app.router.add_delete("/api/sessions/{session_id}", _delete_session_handler)
    app.router.add_get("/health", _health_handler)
    return app

# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

async def run_server(agent_service: Any, host: str = HOST, port: int = PORT):
    app = create_app(agent_service)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    logger.info(f"Voice server running at http://{host}:{port}")
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    import argparse
    from services.agent_service import AgentService

    parser = argparse.ArgumentParser(description="WorkerXY Voice Server")
    parser.add_argument("--host", default=HOST, help="Host to bind")
    parser.add_argument("--port", type=int, default=PORT, help="Port to bind")
    args = parser.parse_args()

    svc = AgentService()
    asyncio.run(run_server(svc, host=args.host, port=args.port))
