"""
WorkerXY TUI — UI State (Reactive Singleton)
Single source of truth for both panels.  Mutated by event subscribers.
Textual widgets watch reactive attributes on this object.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional
from collections import OrderedDict

from net_deepagent_cli.tui.models.ui_models import (
    TraceNode, NodeStatus, NodeKind, TaskRecord, LogEntry,
)
from net_deepagent_cli.tui.events.event_types import (
    AgentStarted, AgentFinished, AgentFailed, AgentPaused,
    ToolStarted, ToolCompleted, ToolFailed,
    TaskStarted, TaskCompleted, TaskFailed,
    TaskPaused, TaskCancelled, TaskStageChanged,
    MemoryRead, MemoryWrite,
    TokenUsageUpdated, CostUpdated,
    UserMessageReceived, AssistantMessageReceived, PlanningStarted,
    HumanApprovalRequested,
)
from services.event_bus import get_event_bus

logger = logging.getLogger("workerxy.tui")

def normalize_content(message: Any) -> str:
    """
    Normalizes message content (string, list of blocks, or dict) to clean text.
    Handles OpenAI Responses API, Anthropic, and Google content block structures.
    """
    if message is None:
        return ""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        text_parts = []
        for block in message:
            if isinstance(block, dict):
                if block.get("type") == "text" and "text" in block:
                    text_parts.append(str(block["text"]))
                elif "text" in block:
                    text_parts.append(str(block["text"]))
                elif "content" in block:
                    text_parts.append(normalize_content(block["content"]))
            elif isinstance(block, str):
                text_parts.append(block)
        return "\n".join(text_parts) if text_parts else str(message)
    if isinstance(message, dict):
        if "text" in message:
            return str(message["text"])
        if "content" in message:
            return normalize_content(message["content"])
        return str(message)
    return str(message)


class UIState:
    """
    Append-only execution trace + live task/log state.
    All mutations happen via event handlers subscribed to the EventBus.
    Widgets call register_change_callback() to be notified on any mutation.
    """

    MAX_LOG_ENTRIES = 2000

    def __init__(self) -> None:
        # ── Execution trace (append-only, keyed by invocation id) ─────────────
        self.nodes: OrderedDict[str, TraceNode] = OrderedDict()

        # ── Tasks (automata jobs + current deep-agent run) ─────────────────
        self.tasks: OrderedDict[str, TaskRecord] = OrderedDict()

        # ── Chronological log ─────────────────────────────────────────────────
        self.log_entries: list[LogEntry] = []

        # ── Conversation messages ─────────────────────────────────────────────
        # List of {"role": "user"/"assistant"/"system", "content": str}
        self.conversation: list[dict] = []
        self.session_name: str = "Unsaved Session"

        # ── Session-wide metrics ──────────────────────────────────────────────
        self.session_start: float = time.time()
        self.total_tokens: int = 0
        self.total_cost: float = 0.0
        self.total_node_count: int = 0
        self.total_error_count: int = 0

        # ── Pending approval gate ─────────────────────────────────────────────
        self.pending_approval: Optional[HumanApprovalRequested] = None

        # ── Change callbacks (for Textual widget refresh) ──────────────────────
        self._callbacks: list[Callable[[], None]] = []
        self._lock = asyncio.Lock()

        # ── Subscribe to EventBus ─────────────────────────────────────────────
        self._subscribe()

    # ──────────────────────────────────────────────────────────────────────────
    # Public helpers
    # ──────────────────────────────────────────────────────────────────────────

    def register_change_callback(self, cb: Callable[[], None]) -> None:
        self._callbacks.append(cb)

    def children_of(self, parent_id: str) -> list[TraceNode]:
        return [n for n in self.nodes.values() if n.parent_id == parent_id]

    def root_nodes(self) -> list[TraceNode]:
        return [n for n in self.nodes.values() if n.parent_id is None]

    def get_node(self, node_id: str) -> Optional[TraceNode]:
        return self.nodes.get(node_id)

    def running_nodes(self) -> list[TraceNode]:
        return [n for n in self.nodes.values() if n.status == NodeStatus.RUNNING]

    def session_elapsed(self) -> str:
        t = time.time() - self.session_start
        m, s = divmod(int(t), 60)
        h, m = divmod(m, 60)
        if h:
            return f"{h}h {m:02d}m {s:02d}s"
        return f"{m}m {s:02d}s"

    def new_session_state(self, session_name: str = "Unsaved Session") -> None:
        self.session_name = session_name
        self.conversation.clear()
        self.conversation.append({
            "role": "system",
            "content": f"─────── ◈ Session Started: {session_name} ───────"
        })
        self._notify()

    def load_session_state(self, session_name: str, messages: list) -> None:
        self.session_name = session_name
        self.conversation.clear()
        self.conversation.append({
            "role": "system",
            "content": f"─────── ◈ Resumed Session: {session_name} ({len(messages)} messages) ───────"
        })
        for msg in messages:
            role = getattr(msg, "type", "system")
            if role == "human":
                role = "user"
            elif role == "ai":
                role = "assistant"
            elif role in ("tool", "system"):
                role = "system"
            else:
                continue

            content = getattr(msg, "content", "")
            if content:
                if isinstance(content, list):
                    text_parts = [item.get("text", "") for item in content if isinstance(item, dict) and item.get("type") == "text"]
                    content = "\n".join(text_parts)
                self.conversation.append({"role": role, "content": str(content)})
        self._notify()

    def load_trace_from_db(self, trace_data: dict) -> None:
        """Populate UIState.nodes and UIState.tasks from a persistent TraceDB trace record."""
        import json
        if not trace_data:
            return

        trace_id = trace_data.get("trace_id", "historical")
        self.tasks[trace_id] = TaskRecord(
            id=trace_id,
            name=trace_data.get("task_input", "Saved Task")[:35],
            source=trace_data.get("source", "workerxy"),
            status=NodeStatus(trace_data.get("status", "done")) if trace_data.get("status") in NodeStatus._value2member_map_ else NodeStatus.DONE,
            started_at=trace_data.get("start_time", time.time()),
            ended_at=trace_data.get("end_time"),
            total_tokens=trace_data.get("total_tokens", 0),
            estimated_cost=trace_data.get("total_cost_usd", 0.0),
            user_input=trace_data.get("task_input", ""),
            final_output=trace_data.get("task_output", "") or "",
        )

        for span in trace_data.get("spans", []):
            span_id = span.get("span_id")
            if not span_id:
                continue

            raw_kind = span.get("kind", "agent")
            kind = NodeKind.TOOL_CALL if raw_kind == "tool" else NodeKind.AGENT_CALL

            raw_status = span.get("status", "done")
            status = NodeStatus(raw_status) if raw_status in NodeStatus._value2member_map_ else NodeStatus.DONE

            meta_json = span.get("metadata_json")
            metadata = {}
            if meta_json:
                try:
                    metadata = json.loads(meta_json) if isinstance(meta_json, str) else meta_json
                except Exception:
                    metadata = {}

            node = TraceNode(
                id=span_id,
                parent_id=span.get("parent_span_id"),
                label=span.get("name", span_id),
                kind=kind,
                agent_type=span.get("agent_name"),
                model=span.get("model"),
                status=status,
                started_at=span.get("start_time", time.time()),
                ended_at=span.get("end_time"),
                prompt_tokens=span.get("prompt_tokens", 0),
                completion_tokens=span.get("completion_tokens", 0),
                estimated_cost=span.get("cost_usd", 0.0),
                error_message=span.get("error_message"),
                raw_input=span.get("input_payload"),
                raw_output=span.get("output_payload"),
                metadata=metadata,
            )
            self.nodes[span_id] = node
            self.total_node_count += 1

        self._notify()


    # ──────────────────────────────────────────────────────────────────────────
    # Event subscription
    # ──────────────────────────────────────────────────────────────────────────

    def _subscribe(self) -> None:
        bus = get_event_bus()
        pairs = [
            (AgentStarted,           self._on_agent_started),
            (AgentFinished,          self._on_agent_finished),
            (AgentFailed,            self._on_agent_failed),
            (AgentPaused,            self._on_agent_paused),
            (ToolStarted,            self._on_tool_started),
            (ToolCompleted,          self._on_tool_completed),
            (ToolFailed,             self._on_tool_failed),
            (TaskStarted,         self._on_program_started),
            (TaskCompleted,       self._on_program_completed),
            (TaskFailed,          self._on_program_failed),
            (TaskPaused,          self._on_program_paused),
            (TaskCancelled,       self._on_program_cancelled),
            (TaskStageChanged,    self._on_program_stage),
            (TokenUsageUpdated,      self._on_token_usage),
            (CostUpdated,            self._on_cost_updated),
            (UserMessageReceived,    self._on_user_msg),
            (AssistantMessageReceived, self._on_assistant_msg),
            (PlanningStarted,        self._on_planning),
            (HumanApprovalRequested, self._on_approval_requested),
            (MemoryRead,             self._on_memory_read),
            (MemoryWrite,            self._on_memory_write),
        ]
        for event_type, handler in pairs:
            bus.subscribe_sync(event_type, handler)

    def _notify(self) -> None:
        for cb in self._callbacks:
            try:
                cb()
            except Exception:
                pass

    def _add_log(self, level: str, source: str, message: str,
                 node_id: Optional[str] = None) -> None:
        entry = LogEntry(level=level, source=source, message=message, node_id=node_id)
        self.log_entries.append(entry)
        if len(self.log_entries) > self.MAX_LOG_ENTRIES:
            self.log_entries.pop(0)

    # ──────────────────────────────────────────────────────────────────────────
    # Event handlers
    # ──────────────────────────────────────────────────────────────────────────

    async def _on_agent_started(self, e: AgentStarted) -> None:
        node = TraceNode(
            id=e.node_id,
            parent_id=e.parent_id,
            label=e.label,
            kind=NodeKind(e.kind) if e.kind in NodeKind._value2member_map_ else NodeKind.AGENT_CALL,
            agent_type=e.agent_type,
            model=e.model,
            status=NodeStatus.RUNNING,
            started_at=e.timestamp,
            annotation=e.annotation,
            raw_input=e.raw_input,
        )
        self.nodes[e.node_id] = node
        self.total_node_count += 1
        self._add_log("info", e.label, f"Agent started [{e.model or '?'}]", e.node_id)
        if e.task_id and e.task_id in self.tasks:
            self.tasks[e.task_id].node_count += 1
            self.tasks[e.task_id].active_agent_count += 1
        self._notify()

    async def _on_agent_finished(self, e: AgentFinished) -> None:
        node = self.nodes.get(e.node_id)
        if node:
            node.status = NodeStatus.DONE
            node.ended_at = e.timestamp
            node.prompt_tokens = e.prompt_tokens
            node.completion_tokens = e.completion_tokens
            node.estimated_cost = e.estimated_cost
            node.raw_output = e.raw_output
        self._add_log("info", node.label if node else e.node_id,
                      f"Done — {node.format_duration() if node else ''}", e.node_id)
        self._notify()

    async def _on_agent_failed(self, e: AgentFailed) -> None:
        node = self.nodes.get(e.node_id)
        if node:
            node.status = NodeStatus.ERROR
            node.ended_at = e.timestamp
            node.error_message = e.error
        self.total_error_count += 1
        self._add_log("error", node.label if node else e.node_id,
                      f"Failed: {e.error}", e.node_id)
        self._notify()

    async def _on_agent_paused(self, e: AgentPaused) -> None:
        node = self.nodes.get(e.node_id)
        if node:
            node.status = NodeStatus.PAUSED
        self._notify()

    async def _on_tool_started(self, e: ToolStarted) -> None:
        node = TraceNode(
            id=e.node_id,
            parent_id=e.parent_id,
            label=e.tool_name,
            kind=NodeKind.TOOL_CALL,
            status=NodeStatus.RUNNING,
            started_at=e.timestamp,
            metadata={"args": e.args},
        )
        self.nodes[e.node_id] = node
        self.total_node_count += 1
        self._add_log("info", e.tool_name, f"Tool started {list(e.args.keys())}", e.node_id)
        self._notify()

    async def _on_tool_completed(self, e: ToolCompleted) -> None:
        node = self.nodes.get(e.node_id)
        if node:
            node.status = NodeStatus.DONE
            node.ended_at = e.timestamp
            node.raw_output = e.output_preview
        self._add_log("info", node.label if node else e.node_id, "Tool completed", e.node_id)
        self._notify()

    async def _on_tool_failed(self, e: ToolFailed) -> None:
        node = self.nodes.get(e.node_id)
        if node:
            node.status = NodeStatus.ERROR
            node.ended_at = e.timestamp
            node.error_message = e.error
        self.total_error_count += 1
        self._add_log("error", node.label if node else e.node_id, f"Tool failed: {e.error}", e.node_id)
        self._notify()

    async def _on_program_started(self, e: TaskStarted) -> None:
        prog = TaskRecord(
            id=e.task_id,
            name=e.task_name,
            source=e.source,
            status=NodeStatus.RUNNING,
            started_at=e.timestamp,
            user_input=e.user_input,
        )
        self.tasks[e.task_id] = prog
        self._add_log("info", "tasks", f"Task started: {e.task_name}")
        #self.conversation.append({"role": "system",
        #                           "content": f"🚀 Launching task **{e.task_name}**"})
        self._notify()

    async def _on_program_completed(self, e: TaskCompleted) -> None:
        prog = self.tasks.get(e.task_id)
        if prog:
            prog.status = NodeStatus.DONE
            prog.ended_at = e.timestamp
            prog.total_tokens = e.total_tokens
            prog.estimated_cost = e.estimated_cost
            if e.final_output:
                prog.final_output = normalize_content(e.final_output)
        self._add_log("info", "tasks", f"Task completed: {prog.name if prog else e.task_id}")
        self._notify()

    async def _on_program_failed(self, e: TaskFailed) -> None:
        prog = self.tasks.get(e.task_id)
        if prog:
            prog.status = NodeStatus.ERROR
            prog.ended_at = e.timestamp
            prog.error_message = e.error
        self._add_log("error", "tasks", f"Task failed: {e.error}")
        self._notify()

    async def _on_program_paused(self, e: TaskPaused) -> None:
        prog = self.tasks.get(e.task_id)
        if prog:
            prog.status = NodeStatus.PAUSED
        self._notify()

    async def _on_program_cancelled(self, e: TaskCancelled) -> None:
        prog = self.tasks.get(e.task_id)
        if prog:
            prog.status = NodeStatus.CANCELLED
            prog.ended_at = e.timestamp
        self._notify()

    async def _on_program_stage(self, e: TaskStageChanged) -> None:
        prog = self.tasks.get(e.task_id)
        if prog:
            prog.current_stage = e.stage
        self._notify()

    async def _on_token_usage(self, e: TokenUsageUpdated) -> None:
        self.total_tokens += e.prompt_tokens + e.completion_tokens
        self.total_cost += e.delta_cost
        if e.task_id and e.task_id in self.tasks:
            self.tasks[e.task_id].total_tokens += e.prompt_tokens + e.completion_tokens
        self._notify()

    async def _on_cost_updated(self, e: CostUpdated) -> None:
        if e.task_id and e.task_id in self.tasks:
            self.tasks[e.task_id].estimated_cost = e.total_cost
        self._notify()

    async def _on_user_msg(self, e: UserMessageReceived) -> None:
        self.conversation.append({"role": "user", "content": normalize_content(e.content)})
        self._notify()

    async def _on_assistant_msg(self, e: AssistantMessageReceived) -> None:
        self.conversation.append({"role": "assistant", "content": normalize_content(e.content)})
        self._notify()

    async def _on_planning(self, e: PlanningStarted) -> None:
        self.conversation.append({"role": "system",
                                   "content": f"💭 Planning… {e.summary}"})
        self._notify()

    async def _on_approval_requested(self, e: HumanApprovalRequested) -> None:
        self.pending_approval = e
        self._add_log("warn", e.tool_name, "⚠ Approval required", e.node_id)
        self._notify()

    async def _on_memory_read(self, e: MemoryRead) -> None:
        self._add_log("debug", "memory", f"Read {e.collection}: {e.result_count} results", e.node_id)
        self._notify()

    async def _on_memory_write(self, e: MemoryWrite) -> None:
        self._add_log("debug", "memory", f"Write → {e.collection}", e.node_id)
        self._notify()


# ─── Process-level singleton ──────────────────────────────────────────────────
_state: UIState | None = None


def get_ui_state() -> UIState:
    global _state
    if _state is None:
        _state = UIState()
    return _state
