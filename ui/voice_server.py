"""
Voice WebSocket relay server for WorkerXY.

Serves the voice.html chat interface and manages bidirectional streaming
between the browser and the Gemini Live API.

Architecture:
    Browser (voice.html)
        ↕ WebSocket  ws://localhost:8765/ws/{session_id}
    GeminiLiveRelay (this module)
        ↕ google-genai Live session
    Gemini Live API  (models/gemini-2.5-flash-live-preview)
        → transcript / audio chunks
    AgentService.process_message_for_voice()
        → text result + artifact cards
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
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
# Constants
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

# ---------------------------------------------------------------------------
# Gemini Live relay — one instance per WebSocket connection
# ---------------------------------------------------------------------------

class GeminiLiveRelay:
    """Bridges a single browser WebSocket connection to Gemini Live."""

    def __init__(
        self,
        ws: web.WebSocketResponse,
        session_id: str,
        agent_service: Any,
    ):
        self.ws = ws
        self.session_id = session_id
        self.agent_service = agent_service
        self._model = DEFAULT_MODEL
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
        self._phase2_audio: bool = False  # Phase 2: enable when ready
        self._closed = False

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self):
        """Open Gemini Live session and run send/receive loops."""
        from google import genai
        from google.genai import types

        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            await self._send_json({"type": "error", "message": "GEMINI_API_KEY not set"})
            return

        client = genai.Client(api_key=api_key)  # no forced api_version — SDK default works

        config = self._build_config(types)

        logger.info(f"[{self.session_id}] Connecting to Gemini Live model: {self._model}")
        try:
            async with client.aio.live.connect(model=self._model, config=config) as session:
                logger.info(f"[{self.session_id}] Gemini Live session opened")
                await self._send_json({"type": "status", "state": "connected"})
                await asyncio.gather(
                    self._browser_to_gemini(session),
                    self._gemini_to_browser(session),
                )
        except Exception as e:
            err_msg = str(e)
            logger.warning(f"[{self.session_id}] Model {self._model} failed: {e}")
            # Try fallback model
            if self._model != FALLBACK_MODEL:
                logger.info(f"[{self.session_id}] Retrying with fallback: {FALLBACK_MODEL}")
                self._model = FALLBACK_MODEL
                await self._send_json({
                    "type": "status",
                    "state": "reconnecting",
                    "message": f"Switching to fallback model…",
                })
                await self.run()
            else:
                await self._send_json({"type": "error", "message": f"Gemini Live error: {err_msg}"})

    # ------------------------------------------------------------------
    # Config builder
    # ------------------------------------------------------------------

    def _build_config(self, types):
        from ui.voice_intake_prompt import VOICE_INTAKE_SYSTEM_PROMPT

        # gemini-3.1-flash-live-preview (and all native-audio live models) require
        # AUDIO response modality — TEXT alone causes a 1011 internal error.
        # We enable both transcriptions so the chat panel always has text alongside
        # the audio stream (input = user speech, output = model speech).
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=VOICE_INTAKE_SYSTEM_PROMPT,
        )

    # ------------------------------------------------------------------
    # Browser → Gemini  (audio PCM chunks)
    # ------------------------------------------------------------------

    async def _browser_to_gemini(self, session):
        """Read binary PCM frames from the browser WebSocket and forward to Gemini."""
        from google.genai import types

        try:
            async for msg in self.ws:
                if self._closed:
                    break

                if msg.type == WSMsgType.BINARY:
                    # Raw 16-bit PCM, 24 kHz, mono from AudioWorklet
                    await session.send_realtime_input(
                        audio=types.Blob(
                            data=msg.data,
                            mime_type="audio/pcm;rate=24000",
                        )
                    )

                elif msg.type == WSMsgType.TEXT:
                    # JSON control frame from browser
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

                elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    logger.info(f"[{self.session_id}] Browser WS closed/error")
                    self._closed = True
                    break

        except Exception as e:
            logger.error(f"[{self.session_id}] browser_to_gemini error: {e}", exc_info=True)
            self._closed = True

    async def _handle_browser_control(self, frame: dict, session):
        """Handle JSON control frames from the browser."""
        from google.genai import types

        ftype = frame.get("type")

        if ftype == "text_input":
            # User typed a message — send as text turn
            text = frame.get("text", "").strip()
            if text:
                logger.info(f"[{self.session_id}] Text input: {text[:80]}")
                await self._send_json({"type": "transcript", "role": "user", "text": text})
                await session.send_client_content(
                    turns=types.Content(
                        role="user",
                        parts=[types.Part(text=text)],
                    ),
                    turn_complete=True,
                )

        elif ftype == "set_model":
            # Browser requesting a specific model
            self._model = frame.get("model", self._model)
            logger.info(f"[{self.session_id}] Model set to: {self._model}")

        elif ftype == "ping":
            await self._send_json({"type": "pong"})

    # ------------------------------------------------------------------
    # Gemini → Browser  (transcript + audio + control events)
    # ------------------------------------------------------------------

    async def _gemini_to_browser(self, session):
        """Iterate Gemini Live responses and dispatch to browser."""
        try:
            while not self._closed:
                async for response in session.receive():
                    if self._closed:
                        break

                    sc = response.server_content
                    if sc is None:
                        continue

                    # ---- Interrupted: user spoke while model was talking ----
                    if getattr(sc, "interrupted", False):
                        await self._send_json({"type": "interrupted"})
                        self._transcript_buffer.clear()
                        logger.info(f"[{self.session_id}] Model interrupted by user")
                        continue

                    # ---- Model turn: audio chunks + any inline text ----
                    if sc.model_turn:
                        for part in sc.model_turn.parts:
                            # Forward audio bytes to browser (always on for native-audio model)
                            if part.inline_data:
                                audio_b64 = base64.b64encode(part.inline_data.data).decode()
                                await self._send_json({
                                    "type": "audio_chunk",
                                    "data": audio_b64,
                                    "sample_rate": 24000,
                                })

                            # Inline text parts (rare for audio model, but handle it)
                            if part.text:
                                self._transcript_buffer.append(part.text)
                                await self._send_json({
                                    "type": "transcript",
                                    "role": "model",
                                    "text": part.text,
                                })

                    # ---- Input transcription (user speech → text) ----
                    if sc.input_transcription:
                        t = sc.input_transcription
                        if hasattr(t, "text") and t.text:
                            await self._send_json({
                                "type": "transcript",
                                "role": "user",
                                "text": t.text,
                            })

                    # ---- Output transcription: text of what the model is saying ----
                    # This is the primary source of model text for the chat panel
                    # and for TASK_READY sentinel detection.
                    if sc.output_transcription:
                        t = sc.output_transcription
                        if hasattr(t, "text") and t.text:
                            self._transcript_buffer.append(t.text)
                            await self._send_json({
                                "type": "transcript",
                                "role": "model",
                                "text": t.text,
                            })

                    # ---- Turn complete ----
                    if sc.turn_complete:
                        full_text = "".join(self._transcript_buffer).strip()
                        self._transcript_buffer.clear()
                        
                        if full_text:
                            logger.info(f"[{self.session_id}] Turn complete. Text: {full_text[:120]}")
                            
                            await self._send_json({"type": "turn_complete", "role": "model"})

                            if _TASK_READY_TOKEN in full_text:
                                task_desc = full_text.split(_TASK_READY_TOKEN, 1)[1].strip()
                                await self._dispatch_agent(task_desc, session)

                            elif _TASK_CANCELLED_TOKEN in full_text:
                                await self._send_json({"type": "status", "state": "cancelled"})

        except Exception as e:
            if not self._closed:
                error_str = str(e)
                if "1008" in error_str and "GoAway" in error_str:
                    logger.info(f"[{self.session_id}] Gemini session expired (duration limit reached).")
                    await self._send_json({
                        "type": "status", 
                        "state": "offline",
                        "message": "Click on microphone to go online"
                    })
                else:
                    logger.error(f"[{self.session_id}] gemini_to_browser error: {e}", exc_info=True)
                    await self._send_json({"type": "error", "message": error_str})

    # ------------------------------------------------------------------
    # Agent dispatch
    # ------------------------------------------------------------------

    async def _dispatch_agent(self, task_description: str, session):
        """Spawn the DeepAgent for the confirmed task."""
        logger.info(f"[{self.session_id}] Dispatching agent. Task: {task_description[:120]}")
        await self._send_json({
            "type": "status",
            "state": "agent_working",
            "task": task_description,
        })

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(
                    task_description,
                    self.session_id,
                )
                await self._send_json({
                    "type": "response",
                    "text": result["text"],
                    "artifacts": result["artifacts"],
                })

                # --- NEW: Ask Gemini Live to read the response out loud ---
                prompt = (
                    "The task is complete. Here is the final response from the DeepAgent. "
                    "Please read this summary aloud to the user in a natural, conversational tone. "
                    f"Do not read out the code blocks, just summarize it:\n\n{result['text']}"
                )
                from google.genai import types
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=prompt)]),
                    turn_complete=True,
                )

                logger.info(f"[{self.session_id}] Agent complete. Result length: {len(result['text'])}")
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent error: {e}", exc_info=True)
                await self._send_json({
                    "type": "error",
                    "message": f"Agent error: {e}",
                })

        self._agent_task = asyncio.create_task(_run())

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _send_json(self, payload: dict):
        """Send a JSON frame to the browser (safe — ignores if WS closed)."""
        if not self.ws.closed:
            try:
                await self.ws.send_str(json.dumps(payload))
            except Exception:
                pass  # WS was closed concurrently


# ---------------------------------------------------------------------------
# aiohttp app factory
# ---------------------------------------------------------------------------

def create_app(agent_service: Any) -> web.Application:
    """Create the aiohttp application."""

    app = web.Application()
    app["agent_service"] = agent_service

    app.router.add_get("/", _serve_voice_html)
    app.router.add_get("/voice", _serve_voice_html)
    app.router.add_get("/ws/{session_id}", _ws_handler)
    app.router.add_post("/api/sync_to_session", _sync_handler)
    app.router.add_get("/health", _health_handler)

    return app
# ---------------------------------------------------------------------------
# OpenAI Realtime relay
# ---------------------------------------------------------------------------

class OpenAILiveRelay:
    def __init__(self, ws: web.WebSocketResponse, session_id: str, agent_service: Any, model: str):
        self.ws = ws
        self.session_id = session_id
        self.agent_service = agent_service
        self._model = model
        self._transcript_buffer: list[str] = []
        self._agent_task: Optional[asyncio.Task] = None
        self._closed = False

    async def run(self):
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            await self._send_json({"type": "error", "message": "OPENAI_API_KEY not set"})
            return

        url = f"wss://api.openai.com/v1/realtime?model={self._model}"
        headers = {
            "Authorization": f"Bearer {api_key}"
        }

        logger.info(f"[{self.session_id}] Connecting to OpenAI Realtime: {self._model}")
        try:
            async with websockets.connect(url, additional_headers=headers) as openai_ws:
                logger.info(f"[{self.session_id}] OpenAI Realtime session opened")
                
                from ui.voice_intake_prompt import VOICE_INTAKE_SYSTEM_PROMPT
                
                # Configure the session
                await openai_ws.send(json.dumps({
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "instructions": VOICE_INTAKE_SYSTEM_PROMPT
                    }
                }))

                await self._send_json({"type": "status", "state": "connected"})
                
                await asyncio.gather(
                    self._browser_to_openai(openai_ws),
                    self._openai_to_browser(openai_ws),
                )
        except Exception as e:
            logger.error(f"[{self.session_id}] OpenAI Realtime error: {e}", exc_info=True)
            await self._send_json({"type": "error", "message": f"OpenAI error: {str(e)}"})

    async def _send_json(self, data: dict):
        if not self._closed and not self.ws.closed:
            try:
                await self.ws.send_json(data)
            except:
                pass

    async def _browser_to_openai(self, openai_ws):
        try:
            async for msg in self.ws:
                if self._closed:
                    break
                if msg.type == WSMsgType.BINARY:
                    # Browser sends 24kHz PCM.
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
                        elif frame.get("type") == "ping":
                            await self._send_json({"type": "pong"})
                    except Exception:
                        pass
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    self._closed = True
                    break
        except Exception as e:
            logger.error(f"[{self.session_id}] _browser_to_openai error: {e}", exc_info=True)
            self._closed = True

    async def _openai_to_browser(self, openai_ws):
        try:
            async for message in openai_ws:
                if self._closed:
                    break
                
                event = json.loads(message)
                etype = event.get("type")
                
                if etype != "response.output_audio.delta":
                    logger.debug(f"[{self.session_id}] Received from OpenAI: {json.dumps(event)[:300]}")

                if etype == "error":
                    error_data = event.get("error", {})
                    if error_data.get("code") == "session_expired":
                        logger.info(f"[{self.session_id}] OpenAI session expired (duration limit reached).")
                        await self._send_json({
                            "type": "status", 
                            "state": "offline",
                            "message": "Click on microphone to go online"
                        })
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
                        await self._send_json({"type": "turn_complete", "role": "model"})
                        if _TASK_READY_TOKEN in full_text:
                            task_desc = full_text.split(_TASK_READY_TOKEN, 1)[1].strip()
                            await self._dispatch_agent(task_desc, openai_ws)
                        elif _TASK_CANCELLED_TOKEN in full_text:
                            await self._send_json({"type": "status", "state": "cancelled"})

        except Exception as e:
            logger.error(f"[{self.session_id}] _openai_to_browser error: {e}", exc_info=True)
            if not self._closed:
                await self._send_json({"type": "status", "state": "offline", "message": "Connection lost"})

    async def _dispatch_agent(self, task_description: str, openai_ws):
        logger.info(f"[{self.session_id}] Dispatching agent. Task: {task_description[:120]}")
        await self._send_json({
            "type": "status",
            "state": "agent_working",
            "task": task_description,
        })

        async def _run():
            try:
                result = await self.agent_service.process_message_for_voice(
                    task_description,
                    self.session_id,
                )
                await self._send_json({
                    "type": "response",
                    "text": result["text"],
                    "artifacts": result["artifacts"],
                })

                prompt = (
                    "The task is complete. Here is the final response from the DeepAgent. "
                    "Please read this summary aloud to the user in a natural, conversational tone. "
                    f"Do not read out the code blocks, just summarize it:\n\n{result['text']}"
                )
                
                await openai_ws.send(json.dumps({
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": prompt}]
                    }
                }))
                await openai_ws.send(json.dumps({"type": "response.create"}))

                logger.info(f"[{self.session_id}] Agent complete.")
            except Exception as e:
                logger.error(f"[{self.session_id}] Agent failed: {e}", exc_info=True)
                await self._send_json({"type": "error", "message": f"Agent error: {e}"})

        self._agent_task = asyncio.create_task(_run())

async def _serve_voice_html(request: web.Request) -> web.Response:
    """Serve the voice.html file."""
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
    session_id = request.match_info["session_id"]
    agent_service = request.app["agent_service"]
    provider = request.query.get("provider", "gemini")

    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    logger.info(f"WS connected: session={session_id}, provider={provider}")

    if provider.startswith("gpt-realtime"):
        relay = OpenAILiveRelay(ws, session_id, agent_service, model=provider)
    else:
        relay = GeminiLiveRelay(ws, session_id, agent_service)
    try:
        await relay.run()
    except Exception as e:
        logger.error(f"Relay error for session {session_id}: {e}", exc_info=True)
    finally:
        logger.info(f"WS closed: session={session_id}")

    return ws


async def _sync_handler(request: web.Request) -> web.Response:
    """
    POST /api/sync_to_session
    Body: {"session_id": str, "text": str, "artifacts": list}
    Writes the voice result into the shared session store so Streamlit
    picks it up on next interaction.
    """
    try:
        body = await request.json()
        session_id = body.get("session_id", "")
        text = body.get("text", "")
        agent_service = request.app["agent_service"]

        if session_id and text:
            # Record the user task and agent response in session history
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


# ---------------------------------------------------------------------------
# Standalone runner (for the daemon thread)
# ---------------------------------------------------------------------------

async def run_server(agent_service: Any, host: str = HOST, port: int = PORT):
    """
    Run the aiohttp voice server.
    Called from a daemon thread in app.py via asyncio.run().
    """
    app = create_app(agent_service)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    logger.info(f"Voice server running at http://{host}:{port}")
    # Keep alive forever (daemon thread)
    while True:
        await asyncio.sleep(3600)
