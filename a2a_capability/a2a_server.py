"""
A2A v1.0 Server — Full HTTP+JSON/REST protocol binding.

Implements all operations from the A2A specification v1.0:
- Agent Card discovery
- SendMessage (sync/async)
- SendStreamingMessage (SSE)
- GetTask, ListTasks, CancelTask
- SubscribeToTask (SSE)
- Push Notification Config CRUD
- Health check
"""

import asyncio
import json
import uuid
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
import httpx

from a2a_capability.task_store import (
    TaskStore,
    TASK_STATE_SUBMITTED,
    TASK_STATE_WORKING,
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED,
    TASK_STATE_CANCELED,
    TERMINAL_STATES,
)
from a2a_capability.agent_adapter import A2AAgentAdapter

logger = logging.getLogger("a2a_server_v1")

# ============================================================================
# Error Helpers (google.rpc.Status style per A2A spec Section 11.6)
# ============================================================================

def _a2a_error(status_code: int, reason: str, message: str, metadata: Optional[Dict] = None) -> JSONResponse:
    """Build an A2A-compliant error response using google.rpc.Status structure."""
    error_info: Dict[str, Any] = {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": reason,
        "domain": "a2a-protocol.org",
    }
    if metadata:
        error_info["metadata"] = metadata

    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": status_code,
                "message": message,
                "details": [error_info],
            }
        },
        media_type="application/a2a+json",
    )


def _task_not_found(task_id: str) -> JSONResponse:
    return _a2a_error(404, "TASK_NOT_FOUND", f"Task '{task_id}' not found", {"taskId": task_id})


def _task_not_cancelable(task_id: str, state: str) -> JSONResponse:
    return _a2a_error(
        400,
        "TASK_NOT_CANCELABLE",
        f"Task '{task_id}' is in state '{state}' and cannot be canceled",
        {"taskId": task_id, "currentState": state},
    )


def _push_not_supported() -> JSONResponse:
    return _a2a_error(400, "PUSH_NOTIFICATION_NOT_SUPPORTED", "Push notifications are not supported by this agent")


def _unsupported_operation(msg: str) -> JSONResponse:
    return _a2a_error(400, "UNSUPPORTED_OPERATION", msg)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ============================================================================
# A2A Server Class
# ============================================================================

class A2AServerV1:
    """Full A2A v1.0 server implementation with async task processing."""

    def __init__(
        self,
        agent_adapter: A2AAgentAdapter,
        task_store: TaskStore,
        agent_name: str = "WorkerXY Network Agent",
        agent_description: str = "AI-powered network engineering agent with MCP tools, A2A subagent delegation, and skill-based automation.",
        host: str = "0.0.0.0",
        port: int = 5001,
    ):
        self.adapter = agent_adapter
        self.store = task_store
        self.agent_name = agent_name
        self.agent_description = agent_description
        self.host = host
        self.port = port

        # Per-task event queues for SSE streaming subscribers
        self._task_subscribers: Dict[str, List[asyncio.Queue]] = {}
        # Lock for subscriber management
        self._sub_lock = asyncio.Lock()

    # ── Agent Card ──────────────────────────────────────────────────

    def build_agent_card(self) -> Dict[str, Any]:
        """Build an A2A v1.0 compliant AgentCard."""
        skills = self.adapter.get_skills_info()

        card: Dict[str, Any] = {
            "name": self.agent_name,
            "description": self.agent_description,
            "version": "1.0.0",
            "supportedInterfaces": [
                {
                    "url": f"http://{self.host}:{self.port}",
                    "protocolBinding": "HTTP+JSON",
                    "protocolVersion": "1.0",
                }
            ],
            "capabilities": {
                "streaming": True,
                "pushNotifications": True,
                "stateTransitionHistory": True,
            },
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "skills": skills,
        }
        return card

    # ── Event Broadcasting ──────────────────────────────────────────

    async def _subscribe(self, task_id: str) -> asyncio.Queue:
        """Register a subscriber queue for task events."""
        q: asyncio.Queue = asyncio.Queue()
        async with self._sub_lock:
            if task_id not in self._task_subscribers:
                self._task_subscribers[task_id] = []
            self._task_subscribers[task_id].append(q)
        return q

    async def _unsubscribe(self, task_id: str, q: asyncio.Queue):
        """Remove a subscriber queue."""
        async with self._sub_lock:
            if task_id in self._task_subscribers:
                try:
                    self._task_subscribers[task_id].remove(q)
                except ValueError:
                    pass
                if not self._task_subscribers[task_id]:
                    del self._task_subscribers[task_id]

    async def _broadcast(self, task_id: str, event: Dict[str, Any]):
        """Broadcast an event to all subscribers of a task."""
        async with self._sub_lock:
            queues = self._task_subscribers.get(task_id, [])
            for q in queues:
                await q.put(event)

    # ── Push Notification Delivery ──────────────────────────────────

    async def _deliver_push_notifications(self, task_id: str, event: Dict[str, Any]):
        """POST event to all configured webhook URLs for this task."""
        configs = await self.store.list_push_configs(task_id)
        if not configs:
            return

        async with httpx.AsyncClient(timeout=30.0) as client:
            for config in configs:
                url = config["url"]
                headers: Dict[str, str] = {"Content-Type": "application/a2a+json"}
                if config.get("token"):
                    headers["X-A2A-Notification-Token"] = config["token"]
                auth_info = config.get("authentication", {})
                if auth_info.get("credentials"):
                    schemes = auth_info.get("schemes", ["Bearer"])
                    headers["Authorization"] = f"{schemes[0]} {auth_info['credentials']}"

                # Retry with exponential backoff (3 attempts)
                for attempt in range(3):
                    try:
                        resp = await client.post(url, json=event, headers=headers)
                        if 200 <= resp.status_code < 300:
                            logger.info(f"Push notification delivered to {url} for task {task_id}")
                            break
                        else:
                            logger.warning(f"Push notification to {url} returned {resp.status_code}")
                    except Exception as e:
                        logger.warning(f"Push notification to {url} failed (attempt {attempt+1}): {e}")
                    if attempt < 2:
                        await asyncio.sleep(2 ** attempt)

    # ── Task Processing ─────────────────────────────────────────────

    async def _process_task_background(self, task_id: str, content: str, history: Optional[List] = None):
        """Process a task in the background (async)."""
        try:
            # Transition to WORKING
            await self.store.update_task_state(task_id, TASK_STATE_WORKING)
            working_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {"state": TASK_STATE_WORKING, "timestamp": _now_iso()},
                }
            }
            await self._broadcast(task_id, working_event)
            await self._deliver_push_notifications(task_id, working_event)

            # Invoke agent
            response_text = await self.adapter.process_message(content, history)

            # Store response message
            await self.store.add_message(
                task_id,
                "ROLE_AGENT",
                [{"text": response_text}],
            )

            # Store artifact
            artifact = await self.store.add_artifact(
                task_id,
                parts=[{"text": response_text}],
                name="response",
            )

            # Broadcast artifact update
            artifact_event = {
                "artifactUpdate": {
                    "taskId": task_id,
                    "artifact": artifact,
                }
            }
            await self._broadcast(task_id, artifact_event)
            await self._deliver_push_notifications(task_id, artifact_event)

            # Transition to COMPLETED
            await self.store.update_task_state(task_id, TASK_STATE_COMPLETED)
            completed_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {"state": TASK_STATE_COMPLETED, "timestamp": _now_iso()},
                }
            }
            await self._broadcast(task_id, completed_event)
            await self._deliver_push_notifications(task_id, completed_event)

        except Exception as e:
            logger.error(f"Task {task_id} failed: {e}", exc_info=True)
            error_msg = str(e)
            await self.store.update_task_state(
                task_id,
                TASK_STATE_FAILED,
                status_message={
                    "role": "ROLE_AGENT",
                    "parts": [{"text": f"Task failed: {error_msg}"}],
                },
            )
            failed_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {
                        "state": TASK_STATE_FAILED,
                        "timestamp": _now_iso(),
                        "message": {
                            "role": "ROLE_AGENT",
                            "parts": [{"text": f"Task failed: {error_msg}"}],
                        },
                    },
                }
            }
            await self._broadcast(task_id, failed_event)
            await self._deliver_push_notifications(task_id, failed_event)

    async def _process_task_streaming(self, task_id: str, content: str, history: Optional[List] = None):
        """Process a task with streaming, broadcasting events as they arrive."""
        try:
            await self.store.update_task_state(task_id, TASK_STATE_WORKING)
            working_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {"state": TASK_STATE_WORKING, "timestamp": _now_iso()},
                }
            }
            await self._broadcast(task_id, working_event)

            final_text = ""
            async for chunk in self.adapter.process_message_streaming(content, history):
                if chunk["type"] == "text_chunk":
                    # Broadcast partial artifact updates
                    partial_event = {
                        "artifactUpdate": {
                            "taskId": task_id,
                            "artifact": {
                                "parts": [{"text": chunk["content"]}],
                                "index": 0,
                                "lastChunk": False,
                            },
                        }
                    }
                    await self._broadcast(task_id, partial_event)
                elif chunk["type"] == "tool_call":
                    tool_event = {
                        "statusUpdate": {
                            "taskId": task_id,
                            "status": {
                                "state": TASK_STATE_WORKING,
                                "timestamp": _now_iso(),
                                "message": {
                                    "role": "ROLE_AGENT",
                                    "parts": [{"text": f"Executing tool: {chunk['name']}"}],
                                },
                            },
                        }
                    }
                    await self._broadcast(task_id, tool_event)
                elif chunk["type"] == "final_response":
                    final_text = chunk["content"]

            # Store final message and artifact
            if final_text:
                await self.store.add_message(task_id, "ROLE_AGENT", [{"text": final_text}])
                artifact = await self.store.add_artifact(
                    task_id, parts=[{"text": final_text}], name="response"
                )
                final_artifact_event = {
                    "artifactUpdate": {"taskId": task_id, "artifact": artifact}
                }
                await self._broadcast(task_id, final_artifact_event)

            # Complete
            await self.store.update_task_state(task_id, TASK_STATE_COMPLETED)
            completed_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {"state": TASK_STATE_COMPLETED, "timestamp": _now_iso()},
                }
            }
            await self._broadcast(task_id, completed_event)

        except Exception as e:
            logger.error(f"Streaming task {task_id} failed: {e}", exc_info=True)
            await self.store.update_task_state(
                task_id, TASK_STATE_FAILED,
                status_message={"role": "ROLE_AGENT", "parts": [{"text": str(e)}]},
            )
            failed_event = {
                "statusUpdate": {
                    "taskId": task_id,
                    "status": {"state": TASK_STATE_FAILED, "timestamp": _now_iso()},
                }
            }
            await self._broadcast(task_id, failed_event)

    # ── SSE Generator ───────────────────────────────────────────────

    async def _sse_generator(self, task_id: str, queue: asyncio.Queue):
        """Generate SSE events from a subscriber queue."""
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=60.0)
                except asyncio.TimeoutError:
                    # Send keepalive comment
                    yield ": keepalive\n\n"
                    continue

                yield f"data: {json.dumps(event)}\n\n"

                # Check if this is a terminal event
                status_update = event.get("statusUpdate", {})
                state = status_update.get("status", {}).get("state", "")
                if state in TERMINAL_STATES:
                    break
        finally:
            await self._unsubscribe(task_id, queue)


# ============================================================================
# FastAPI Application Factory
# ============================================================================

def create_a2a_v1_app(
    wrapped_agent: Any,
    agent_name: str = "WorkerXY Network Agent",
    agent_description: str = "AI-powered network engineering agent with MCP tools, A2A subagent delegation, and skill-based automation.",
    host: str = "0.0.0.0",
    port: int = 5001,
    db_path=None,
) -> FastAPI:
    """Create a FastAPI A2A v1.0 application that shares the given WrappedAgent."""

    store = TaskStore(db_path=db_path)
    adapter = A2AAgentAdapter(wrapped_agent)
    server = A2AServerV1(adapter, store, agent_name, agent_description, host, port)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Startup
        await store.initialize()
        logger.info(f"🚀 A2A v1.0 Server starting: {agent_name}")
        logger.info(f"📡 Endpoint: http://{host}:{port}")
        logger.info(f"🔍 Agent Card: http://{host}:{port}/.well-known/agent-card.json")
        yield
        # Shutdown
        await store.close()
        logger.info(f"🛑 A2A v1.0 Server shutting down: {agent_name}")

    app = FastAPI(
        title=f"{agent_name} — A2A v1.0 Server",
        description=agent_description,
        version="1.0.0",
        lifespan=lifespan,
    )

    # ── Agent Card Discovery ────────────────────────────────────────

    @app.get("/.well-known/agent-card.json")
    async def get_agent_card():
        """A2A Agent Card discovery (Section 8.2)."""
        return JSONResponse(
            content=server.build_agent_card(),
            media_type="application/a2a+json",
        )

    # ── Send Message (sync/async) ───────────────────────────────────

    @app.post("/message:send")
    async def send_message(request: Request):
        """A2A SendMessage operation (Section 11.3.1)."""
        body = await request.json()
        message = body.get("message", {})
        config = body.get("configuration", {})

        # Extract content from parts
        parts = message.get("parts", [])
        content = ""
        for part in parts:
            if "text" in part:
                content += part["text"]
            elif "content" in part:
                content += part["content"]

        if not content:
            return _a2a_error(400, "INVALID_ARGUMENT", "Message must contain at least one text part")

        # Handle taskId for multi-turn
        task_id = message.get("taskId")
        context_id = message.get("contextId")
        return_immediately = config.get("returnImmediately", False)

        # Push notification config from the request
        push_config = config.get("pushNotificationConfig")

        task_data: Dict[str, Any]
        if task_id:
            # Continue existing task
            existing = await store.get_task(task_id)
            if not existing:
                return _task_not_found(task_id)
            state = existing["status"]["state"]
            if state in TERMINAL_STATES:
                return _unsupported_operation(f"Task '{task_id}' is in terminal state '{state}'")
            context_id = existing["contextId"]
            task_data = existing
        else:
            # Create new task
            task_data = await store.create_task(context_id=context_id)
            task_id = task_data["id"]

        # Store the incoming user message
        await store.add_message(task_id, "ROLE_USER", parts)

        # Set up push notification if provided
        if push_config:
            await store.create_push_config(
                task_id,
                url=push_config.get("url", ""),
                token=push_config.get("token"),
                auth_schemes=push_config.get("authentication", {}).get("schemes"),
                auth_credentials=push_config.get("authentication", {}).get("credentials"),
            )

        # Get history for context
        history = await store._get_messages(task_id)

        if return_immediately:
            # Non-blocking: return SUBMITTED and process in background
            asyncio.create_task(server._process_task_background(task_id, content, history))
            task_data = await store.get_task(task_id)
            return JSONResponse(
                content={"task": task_data},
                media_type="application/a2a+json",
            )
        else:
            # Blocking: process and return completed task
            await server._process_task_background(task_id, content, history)
            task_data = await store.get_task(task_id)
            return JSONResponse(
                content={"task": task_data},
                media_type="application/a2a+json",
            )

    # ── Send Streaming Message (SSE) ────────────────────────────────

    @app.post("/message:stream")
    async def send_streaming_message(request: Request):
        """A2A SendStreamingMessage operation (Section 11.3.1)."""
        body = await request.json()
        message = body.get("message", {})

        parts = message.get("parts", [])
        content = ""
        for part in parts:
            if "text" in part:
                content += part["text"]
            elif "content" in part:
                content += part["content"]

        if not content:
            return _a2a_error(400, "INVALID_ARGUMENT", "Message must contain at least one text part")

        task_id = message.get("taskId")
        context_id = message.get("contextId")

        if task_id:
            existing = await store.get_task(task_id)
            if not existing:
                return _task_not_found(task_id)
            state = existing["status"]["state"]
            if state in TERMINAL_STATES:
                return _unsupported_operation(f"Task '{task_id}' is in terminal state '{state}'")
        else:
            task_data = await store.create_task(context_id=context_id)
            task_id = task_data["id"]

        await store.add_message(task_id, "ROLE_USER", parts)

        # Subscribe before starting processing
        queue = await server._subscribe(task_id)

        # Get history
        history = await store._get_messages(task_id)

        # Start processing in background
        asyncio.create_task(server._process_task_streaming(task_id, content, history))

        # Send initial task event, then stream
        task_data = await store.get_task(task_id)

        async def sse_stream():
            # First event: the task object
            yield f"data: {json.dumps({'task': task_data})}\n\n"
            # Subsequent events from the queue
            async for event_line in server._sse_generator(task_id, queue):
                yield event_line

        return StreamingResponse(
            sse_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ── Get Task ────────────────────────────────────────────────────

    @app.get("/tasks/{task_id}")
    async def get_task(task_id: str, historyLength: Optional[int] = None):
        """A2A GetTask operation (Section 11.3.2)."""
        task = await store.get_task(task_id, history_length=historyLength)
        if not task:
            return _task_not_found(task_id)
        return JSONResponse(content={"task": task}, media_type="application/a2a+json")

    # ── List Tasks ──────────────────────────────────────────────────

    @app.get("/tasks")
    async def list_tasks(
        contextId: Optional[str] = None,
        status: Optional[str] = None,
        pageSize: int = 50,
        pageToken: Optional[str] = None,
        historyLength: Optional[int] = 0,
        includeArtifacts: bool = False,
    ):
        """A2A ListTasks operation (Section 11.3.2)."""
        if pageSize < 1 or pageSize > 100:
            return _a2a_error(400, "INVALID_ARGUMENT", "pageSize must be between 1 and 100")

        result = await store.list_tasks(
            context_id=contextId,
            state=status,
            page_size=pageSize,
            page_token=pageToken if pageToken else None,
            history_length=historyLength,
            include_artifacts=includeArtifacts,
        )
        return JSONResponse(content=result, media_type="application/a2a+json")

    # ── Cancel Task ─────────────────────────────────────────────────

    @app.post("/tasks/{task_id}:cancel")
    async def cancel_task(task_id: str):
        """A2A CancelTask operation (Section 11.3.2)."""
        current_state = await store.get_task_state(task_id)
        if current_state is None:
            return _task_not_found(task_id)
        if current_state in TERMINAL_STATES:
            return _task_not_cancelable(task_id, current_state)

        task = await store.update_task_state(task_id, TASK_STATE_CANCELED)

        # Broadcast cancellation
        cancel_event = {
            "statusUpdate": {
                "taskId": task_id,
                "status": {"state": TASK_STATE_CANCELED, "timestamp": _now_iso()},
            }
        }
        await server._broadcast(task_id, cancel_event)
        await server._deliver_push_notifications(task_id, cancel_event)

        return JSONResponse(content={"task": task}, media_type="application/a2a+json")

    # ── Subscribe to Task (SSE) ─────────────────────────────────────

    @app.post("/tasks/{task_id}:subscribe")
    async def subscribe_to_task(task_id: str):
        """A2A SubscribeToTask operation (Section 11.3.2)."""
        task = await store.get_task(task_id)
        if not task:
            return _task_not_found(task_id)
        state = task["status"]["state"]
        if state in TERMINAL_STATES:
            return _unsupported_operation(f"Task '{task_id}' is in terminal state '{state}'")

        queue = await server._subscribe(task_id)

        async def sse_stream():
            # First event: current task state
            yield f"data: {json.dumps({'task': task})}\n\n"
            async for event_line in server._sse_generator(task_id, queue):
                yield event_line

        return StreamingResponse(
            sse_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ── Push Notification Config CRUD ───────────────────────────────

    @app.post("/tasks/{task_id}/pushNotificationConfigs")
    async def create_push_notification_config(task_id: str, request: Request):
        """A2A CreateTaskPushNotificationConfig (Section 11.3.3)."""
        if not await store.task_exists(task_id):
            return _task_not_found(task_id)

        body = await request.json()
        config = await store.create_push_config(
            task_id,
            url=body.get("url", ""),
            token=body.get("token"),
            auth_schemes=body.get("authentication", {}).get("schemes"),
            auth_credentials=body.get("authentication", {}).get("credentials"),
        )
        return JSONResponse(content=config, status_code=201, media_type="application/a2a+json")

    @app.get("/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    async def get_push_notification_config(task_id: str, config_id: str):
        """A2A GetTaskPushNotificationConfig (Section 11.3.3)."""
        if not await store.task_exists(task_id):
            return _task_not_found(task_id)

        config = await store.get_push_config(task_id, config_id)
        if not config:
            return _a2a_error(404, "TASK_NOT_FOUND", f"Push notification config '{config_id}' not found")
        return JSONResponse(content=config, media_type="application/a2a+json")

    @app.get("/tasks/{task_id}/pushNotificationConfigs")
    async def list_push_notification_configs(task_id: str):
        """A2A ListTaskPushNotificationConfigs (Section 11.3.3)."""
        if not await store.task_exists(task_id):
            return _task_not_found(task_id)

        configs = await store.list_push_configs(task_id)
        return JSONResponse(content={"configs": configs}, media_type="application/a2a+json")

    @app.delete("/tasks/{task_id}/pushNotificationConfigs/{config_id}")
    async def delete_push_notification_config(task_id: str, config_id: str):
        """A2A DeleteTaskPushNotificationConfig (Section 11.3.3)."""
        if not await store.task_exists(task_id):
            return _task_not_found(task_id)

        deleted = await store.delete_push_config(task_id, config_id)
        if not deleted:
            return _a2a_error(404, "TASK_NOT_FOUND", f"Push notification config '{config_id}' not found")
        return JSONResponse(content={}, status_code=200, media_type="application/a2a+json")

    # ── Health Check ────────────────────────────────────────────────

    @app.get("/health")
    async def health_check():
        """Health check endpoint."""
        return JSONResponse(
            content={"status": "healthy", "agent": agent_name, "protocol": "A2A v1.0"},
        )

    # Attach server instance to app for external access
    app.state.a2a_server = server

    return app
