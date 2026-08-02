"""
WorkerXY TUI — UI Data Models
Merged from tui_revamp_option1 (TraceNode structure) and tui_revamp_option2 (rich fields).
Single source of truth shared by all widgets.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import time


class NodeStatus(Enum):
    PENDING   = "pending"
    RUNNING   = "running"
    DONE      = "done"
    ERROR     = "error"
    PAUSED    = "paused"
    CANCELLED = "cancelled"


class NodeKind(Enum):
    AGENT_CALL     = "agent_call"
    TOOL_CALL      = "tool_call"
    PARALLEL_GROUP = "parallel_group"
    LOOP           = "loop"


@dataclass
class TraceNode:
    """
    Represents a single invocation in the live execution trace.
    Keyed by invocation (run_id), NOT by agent name — the same subagent
    can be visited multiple times and each call is a distinct node.
    """
    id: str                        # unique per invocation (LangChain run_id)
    parent_id: Optional[str]       # LangChain parent_run_id — defines call tree
    label: str                     # e.g. "deep-codebase-research:reader:1"
    kind: NodeKind = NodeKind.AGENT_CALL
    agent_type: Optional[str] = None   # "planner" | "reader" | "evaluator" etc.
    model: Optional[str] = None        # model routing this node
    status: NodeStatus = NodeStatus.PENDING
    started_at: float = field(default_factory=time.monotonic)
    ended_at: Optional[float] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost: float = 0.0
    retry_count: int = 0
    annotation: Optional[str] = None   # "parallel", "for const result of…"
    error_message: Optional[str] = None
    raw_input: Optional[str] = None
    raw_output: Optional[str] = None
    metadata: dict = field(default_factory=dict)

    @property
    def duration(self) -> Optional[float]:
        if self.ended_at is not None:
            return self.ended_at - self.started_at
        if self.status == NodeStatus.RUNNING:
            return time.monotonic() - self.started_at
        return None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def format_duration(self) -> str:
        d = self.duration
        if d is None:
            return "—"
        if d < 60:
            return f"{d:.1f}s"
        m, s = divmod(int(d), 60)
        return f"{m}m {s:02d}s"

    def format_cost(self) -> str:
        if self.estimated_cost == 0:
            return "—"
        if self.estimated_cost < 0.01:
            return f"${self.estimated_cost:.4f}"
        return f"${self.estimated_cost:.3f}"


@dataclass
class TaskRecord:
    """Represents a running or completed task (deep-agent run or automata job)."""
    id: str
    name: str
    source: str          # "deep_agent" | "automata"
    status: NodeStatus = NodeStatus.RUNNING
    started_at: float = field(default_factory=time.monotonic)
    ended_at: Optional[float] = None
    current_stage: str = ""
    active_agent_count: int = 0
    total_tokens: int = 0
    estimated_cost: float = 0.0
    node_count: int = 0
    error_count: int = 0
    root_node_id: Optional[str] = None    # links into TraceNode tree
    user_input: str = ""
    final_output: str = ""
    error_message: Optional[str] = None

    @property
    def runtime(self) -> float:
        end = self.ended_at or time.monotonic()
        return end - self.started_at

    def format_runtime(self) -> str:
        t = self.runtime
        if t < 60:
            return f"{t:.0f}s"
        m, s = divmod(int(t), 60)
        return f"{m}m {s:02d}s"


@dataclass
class LogEntry:
    """Single entry in the chronological event log."""
    timestamp: float = field(default_factory=time.time)
    level: str = "info"          # "info" | "warn" | "error" | "debug"
    source: str = ""             # agent/tool label
    message: str = ""
    node_id: Optional[str] = None   # link back to TraceNode if relevant

    def format_time(self) -> str:
        import datetime
        return datetime.datetime.fromtimestamp(self.timestamp).strftime("%H:%M:%S")
