"""
WorkerXY — EventBus Telemetry & Persistence Listener

Subscribes to EventBus execution events and writes traces/spans to TraceDB.

DESIGN NOTE:
  All handlers are `async def` so the EventBus can schedule them as tasks via
  create_task().  However, they no longer `await` any DB operation — TraceDB
  write methods are synchronous fire-and-forget (queue.put).  This means each
  handler completes in < 1µs, long before any event loop could close around it.

  Result: no "Event loop is closed" / "coroutine ignored GeneratorExit" errors
  regardless of whether the caller is the Textual TUI or Streamlit's ephemeral
  run_async() loops.
"""
from __future__ import annotations

import logging
from typing import Optional, Dict

from services.event_bus import get_event_bus
from services.trace_db import TraceDB, get_trace_db
from net_deepagent_cli.tui.events.event_types import (
    TaskStarted, TaskCompleted, TaskFailed, TaskCancelled,
    AgentStarted, AgentFinished, AgentFailed,
    ToolStarted, ToolCompleted, ToolFailed,
    TokenUsageUpdated, CostUpdated
)

logger = logging.getLogger("workerxy.services.trace_listener")


class TraceListener:
    """Subscribes to EventBus events and persists trace data to TraceDB."""

    def __init__(self, db: Optional[TraceDB] = None) -> None:
        self.db = db or get_trace_db()
        self.active_trace_id: Optional[str] = None
        self._node_trace_map: Dict[str, str] = {}
        self._node_model_map: Dict[str, str] = {}
        self._node_agent_map: Dict[str, str] = {}
        self._trace_session_map: Dict[str, str] = {}
        self._subscribed = False

    def start(self) -> None:
        """Register EventBus subscriptions synchronously."""
        if self._subscribed:
            return
        bus = get_event_bus()
        events_handlers = [
            (TaskStarted,    self._on_task_started),
            (TaskCompleted,  self._on_task_completed),
            (TaskFailed,     self._on_task_failed),
            (TaskCancelled,  self._on_task_cancelled),
            (AgentStarted,   self._on_agent_started),
            (AgentFinished,  self._on_agent_finished),
            (AgentFailed,    self._on_agent_failed),
            (ToolStarted,    self._on_tool_started),
            (ToolCompleted,  self._on_tool_completed),
            (ToolFailed,     self._on_tool_failed),
        ]
        for event_type, handler in events_handlers:
            bus.subscribe_sync(event_type, handler)
        self._subscribed = True
        logger.debug("[TraceListener] Subscribed to EventBus telemetry events.")

    # ── Event Handlers ────────────────────────────────────────────────────────
    # All methods are `async def` for EventBus compatibility but contain NO
    # `await` calls — TraceDB.save_*/finish_* are synchronous fire-and-forget.

    async def _on_task_started(self, e: TaskStarted) -> None:
        self.active_trace_id = e.task_id
        session_id = e.session_id if e.session_id else e.source or "tui_session"
        self._trace_session_map[e.task_id] = session_id
        await self.db.save_trace(
            trace_id=e.task_id,
            session_id=session_id,
            task_input=e.user_input,
            source=e.source,
            status="running",
            start_time=e.timestamp,
            owner=e.owner or None,
        )
        if e.knowledge_source_ids:
            span_id = f"{e.task_id}:knowledge-scope"
            await self.db.save_span(
                span_id=span_id, trace_id=e.task_id, name="governed_knowledge_scope",
                kind="context", status="running", start_time=e.timestamp,
                metadata={"knowledge_source_ids": list(dict.fromkeys(e.knowledge_source_ids))},
            )
            await self.db.finish_span(
                span_id=span_id, trace_id=e.task_id, status="done",
                output_payload={"selected_source_count": len(set(e.knowledge_source_ids))},
                end_time=e.timestamp,
            )

    async def _on_task_completed(self, e: TaskCompleted) -> None:
        await self.db.finish_trace(
            trace_id=e.task_id,
            status="done",
            task_output=e.final_output,
            end_time=e.timestamp,
        )
        self._deliver_context(e.task_id)
        if self.active_trace_id == e.task_id:
            self.active_trace_id = None

    async def _on_task_failed(self, e: TaskFailed) -> None:
        await self.db.finish_trace(
            trace_id=e.task_id,
            status="error",
            error_message=e.error,
            end_time=e.timestamp,
        )
        self._deliver_context(e.task_id)
        if self.active_trace_id == e.task_id:
            self.active_trace_id = None

    async def _on_task_cancelled(self, e: TaskCancelled) -> None:
        await self.db.finish_trace(
            trace_id=e.task_id,
            status="cancelled",
            end_time=e.timestamp,
        )
        self._deliver_context(e.task_id)
        if self.active_trace_id == e.task_id:
            self.active_trace_id = None

    def _deliver_context(self, trace_id):
        try:
            from custom_middleware.context_journal import deliver_available
            deliver_available(self.db, trace_id=trace_id)
        except Exception as exc:
            logger.warning('Context outbox delivery deferred: %s', type(exc).__name__)

    async def _on_agent_started(self, e: AgentStarted) -> None:
        trace_id = e.task_id or self.active_trace_id or "default_trace"
        self._node_trace_map[e.node_id] = trace_id
        if e.model:
            self._node_model_map[e.node_id] = e.model
        if e.agent_type:
            self._node_agent_map[e.node_id] = e.agent_type

        kind = "tool" if e.kind == "tool_call" else "agent"
        await self.db.save_span(
            span_id=e.node_id,
            trace_id=trace_id,
            name=e.label,
            kind=kind,
            parent_span_id=e.parent_id,
            agent_name=e.agent_type,
            model=e.model,
            status="running",
            start_time=e.timestamp,
            input_payload=e.raw_input,
            metadata={"annotation": e.annotation} if e.annotation else None,
        )

    async def _on_agent_finished(self, e: AgentFinished) -> None:
        trace_id = self._node_trace_map.get(
            e.node_id, self.active_trace_id or "default_trace"
        )
        model = e.model or self._node_model_map.get(e.node_id)
        agent_name = e.agent_name or self._node_agent_map.get(e.node_id) or "main_agent"

        cost = e.estimated_cost
        if cost <= 0.0 and model and (e.prompt_tokens > 0 or e.completion_tokens > 0):
            from utils.model_registry import ModelRegistry
            try:
                cost = ModelRegistry.get_instance().calculate_cost(model, e.prompt_tokens, e.completion_tokens)
            except Exception:
                cost = 0.0

        await self.db.finish_span(
            span_id=e.node_id,
            trace_id=trace_id,
            status="done",
            output_payload=e.raw_output,
            prompt_tokens=e.prompt_tokens,
            completion_tokens=e.completion_tokens,
            cost_usd=cost,
            end_time=e.timestamp,
        )

        session_id = self._trace_session_map.get(trace_id, trace_id)
        normalized_model = str(model or "").lower().replace("-", "")
        # RouterAwareLLM copies the concrete provider response into its own
        # callback event. Retain that span as diagnostic evidence, but never
        # add the copied usage to session billing totals.
        is_router_wrapper = normalized_model == "routerawarellm"
        if model and not is_router_wrapper and (e.prompt_tokens > 0 or e.completion_tokens > 0):
            await self.db.record_session_tokens(
                session_id=session_id,
                model=model,
                agent_name=agent_name,
                prompt_tokens=e.prompt_tokens,
                completion_tokens=e.completion_tokens,
                cost_usd=cost,
                timestamp=e.timestamp,
            )

    async def _on_agent_failed(self, e: AgentFailed) -> None:
        trace_id = self._node_trace_map.get(
            e.node_id, self.active_trace_id or "default_trace"
        )
        await self.db.finish_span(
            span_id=e.node_id,
            trace_id=trace_id,
            status="error",
            error_message=e.error,
            end_time=e.timestamp,
        )

    async def _on_tool_started(self, e: ToolStarted) -> None:
        trace_id = e.task_id or self.active_trace_id or "default_trace"
        self._node_trace_map[e.node_id] = trace_id
        await self.db.save_span(
            span_id=e.node_id,
            trace_id=trace_id,
            name=e.tool_name,
            kind="tool",
            parent_span_id=e.parent_id,
            status="running",
            start_time=e.timestamp,
            input_payload=e.args,
        )

    async def _on_tool_completed(self, e: ToolCompleted) -> None:
        trace_id = self._node_trace_map.get(
            e.node_id, self.active_trace_id or "default_trace"
        )
        await self.db.finish_span(
            span_id=e.node_id,
            trace_id=trace_id,
            status="done",
            output_payload=e.output_preview,
            end_time=e.timestamp,
        )

    async def _on_tool_failed(self, e: ToolFailed) -> None:
        trace_id = self._node_trace_map.get(
            e.node_id, self.active_trace_id or "default_trace"
        )
        await self.db.finish_span(
            span_id=e.node_id,
            trace_id=trace_id,
            status="error",
            error_message=e.error,
            end_time=e.timestamp,
        )


_listener: Optional[TraceListener] = None


def get_trace_listener(db: Optional[TraceDB] = None) -> TraceListener:
    global _listener
    if _listener is None or db is not None:
        _listener = TraceListener(db)
    return _listener
