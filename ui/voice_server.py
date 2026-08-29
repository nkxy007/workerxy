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
    if _TASK_READY_TOKEN in text:
        task = text.split(_TASK_READY_TOKEN, 1)[1].strip()[:10_000]
        return ("network_task", task) if task else (None, None)
    return None, None


# ---------------------------------------------------------------------------
# Gemini Live relay — one persistent instance per session
# ---------------------------------------------------------------------------

class GeminiLiveRelay:
    def __init__(self, session_id: str, agent_service: Any, search_past: bool = False, authz: Any = None, interaction_mode: str = "network"):
        self.session_id = session_id
        self.agent_service = agent_service
        self.authz = authz
        self.interaction_mode = interaction_mode
        self._model = DEFAULT_MODEL
        self._search_past = search_past
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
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
            system_prompt += f"\n\n[SYSTEM NOTE: Your connection was reset due to timeout. Here is a transcript of the conversation so far. Resume the interaction exactly where you left off:]\n{history_str}"

        if self._search_past:
            system_prompt += "\n\n[SYSTEM NOTE: The user has enabled Past Session Search. If the user asks about a past conversation, you must output EXACTLY the token [SEARCH_SESSIONS] followed by a 1-5 word keyword search query. Do NOT output [TASK_READY]. Example: [SEARCH_SESSIONS] router IP address]"

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=system_prompt,
        )

    async def run(self):
        """Open Gemini Live session and run send/receive loops in the background."""
        from google import genai
        from google.genai import types

        api_key = os.environ.get("GEMINI_API_KEY")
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
                            audio_b64 = base64.b64encode(part.inline_data.data).decode()
                            await self._send_json({
                                "type": "audio_chunk",
                                "data": audio_b64,
                                "sample_rate": 24000,
                            })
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

                        ready_type, ready_content = _ready_intent(full_text, self.interaction_mode)
                        if ready_type == "ui_request":
                            await self._send_json({"type": "ui_request", "content": ready_content})
                        elif ready_type == "network_task":
                            await self._dispatch_agent(ready_content)
                        elif self.interaction_mode == "network" and "[SEARCH_SESSIONS]" in full_text:
                            query = full_text.split("[SEARCH_SESSIONS]", 1)[1].strip()
                            await self._dispatch_session_search(query)
                        elif _TASK_CANCELLED_TOKEN in full_text:
                            await self._send_json({"type": "status", "state": "cancelled"})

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

    async def _dispatch_agent(self, task_description: str):
        logger.info(f"[{self.session_id}] Dispatching agent. Task: {task_description[:120]}")
        await self._send_json({"type": "status", "state": "agent_working", "task": task_description})

        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(task_description, self.session_id, authz=self.authz)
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
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent error: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})

        self._agent_task = asyncio.create_task(_run())


# ---------------------------------------------------------------------------
# OpenAI Realtime relay — one persistent instance per session
# ---------------------------------------------------------------------------

class OpenAILiveRelay:
    def __init__(self, session_id: str, agent_service: Any, model: str, search_past: bool = False, authz: Any = None, interaction_mode: str = "network"):
        self.session_id = session_id
        self.agent_service = agent_service
        self.authz = authz
        self.interaction_mode = interaction_mode
        self._model = model
        self._search_past = search_past
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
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
            instructions += f"\n\n[SYSTEM NOTE: Your connection was reset due to timeout. Here is a transcript of the conversation so far. Resume the interaction exactly where you left off:]\n{history_str}"
            
        if self._search_past:
            instructions += "\n\n[SYSTEM NOTE: The user has enabled Past Session Search. If the user asks about a past conversation, you must output EXACTLY the token [SEARCH_SESSIONS] followed by a 1-5 word keyword search query. Do NOT output [TASK_READY]. Example: [SEARCH_SESSIONS] router IP address]"

        session_config = {
            "type": "realtime",
            "instructions": instructions
        }
            
        return {
            "type": "session.update",
            "session": session_config
        }

    async def run(self):
        api_key = os.environ.get("OPENAI_API_KEY")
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

                elif etype == "response.output_audio.delta":
                    audio_b64 = event.get("delta", "")
                    if audio_b64:
                        await self._send_json({
                            "type": "audio_chunk",
                            "data": audio_b64,
                            "sample_rate": 24000
                        })
                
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
                        ready_type, ready_content = _ready_intent(full_text, self.interaction_mode)
                        if ready_type == "ui_request":
                            await self._send_json({"type": "ui_request", "content": ready_content})
                        elif ready_type == "network_task":
                            await self._dispatch_agent(ready_content)
                        elif self.interaction_mode == "network" and "[SEARCH_SESSIONS]" in full_text:
                            query = full_text.split("[SEARCH_SESSIONS]", 1)[1].strip()
                            await self._dispatch_session_search(query)
                        elif _TASK_CANCELLED_TOKEN in full_text:
                            await self._send_json({"type": "status", "state": "cancelled"})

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

    async def _dispatch_agent(self, task_description: str):
        logger.info(f"[{self.session_id}] Dispatching agent. Task: {task_description[:120]}")
        await self._send_json({"type": "status", "state": "agent_working", "task": task_description})

        class _MockMsg:
            def __init__(self, data):
                self.type = WSMsgType.TEXT
                self.data = data

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(task_description, self.session_id, authz=self.authz)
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
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})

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
    return web.Response(
        body=html_path.read_bytes(),
        content_type="text/html",
        charset="utf-8",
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
    interaction_mode = request.query.get("interaction_mode", "network")
    if interaction_mode not in {"network", "ui_control"}:
        return web.Response(status=400, text="Unsupported interaction mode")

    # Ensure session is loaded from disk into memory
    if not agent_service.session_manager.session_exists(session_id):
        agent_service.session_manager.load_from_disk(session_id)

    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    logger.info(f"WS connected: user={payload.get('username')}, session={session_id}, provider={provider}")

    # Check for existing persistent relay
    username = session_key[0]
    relay_key = (*session_key, interaction_mode)
    from rbac import resolve_permissions
    authz = resolve_permissions(username)
    relay = _ACTIVE_RELAYS.get(relay_key)
    if relay is None or getattr(relay, "_provider", "") != provider:
        if relay:
            relay.close() # cleanup old
        
        if provider.startswith("gpt-realtime"):
            relay = OpenAILiveRelay(session_id, agent_service, model=provider, search_past=search_past, authz=authz, interaction_mode=interaction_mode)
        else:
            relay = GeminiLiveRelay(session_id, agent_service, search_past=search_past, authz=authz, interaction_mode=interaction_mode)
        
        relay._provider = provider
        _ACTIVE_RELAYS[relay_key] = relay
        asyncio.create_task(relay.run())
    else:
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
        for relay_key in [key for key in _ACTIVE_RELAYS if key[:2] == session_key]:
            _ACTIVE_RELAYS[relay_key].close()
            del _ACTIVE_RELAYS[relay_key]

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
