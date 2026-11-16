"""
WorkerXY TUI — Typed Event Definitions
All events emitted on the shared EventBus (services/event_bus.py).
No widget or agent code imports directly from each other — only from here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
import time


@dataclass
class _BaseEvent:
    timestamp: float = field(default_factory=time.time)


# ─── Task Lifecycle ──────────────────────────────────────────────────────

@dataclass
class TaskStarted(_BaseEvent):
    task_id: str = ""
    task_name: str = ""
    source: str = "deep_agent"   # "deep_agent" | "automata" | "streamlit_ui"
    user_input: str = ""
    session_id: str = ""         # Streamlit session_id or "tui_session" for TUI tasks
    owner: str = ""              # Authenticated owner; blank legacy traces are admin-only
    knowledge_source_ids: list[str] = field(default_factory=list)


@dataclass
class TaskCompleted(_BaseEvent):
    task_id: str = ""
    total_tokens: int = 0
    estimated_cost: float = 0.0
    final_output: str = ""


@dataclass
class TaskFailed(_BaseEvent):
    task_id: str = ""
    error: str = ""


@dataclass
class TaskPaused(_BaseEvent):
    task_id: str = ""


@dataclass
class TaskCancelled(_BaseEvent):
    task_id: str = ""


@dataclass
class TaskStageChanged(_BaseEvent):
    task_id: str = ""
    stage: str = ""


# ─── Agent Lifecycle ─────────────────────────────────────────────────────────

@dataclass
class AgentStarted(_BaseEvent):
    node_id: str = ""
    parent_id: Optional[str] = None
    label: str = ""
    kind: str = "agent_call"
    agent_type: Optional[str] = None
    model: Optional[str] = None
    task_id: Optional[str] = None
    annotation: Optional[str] = None
    raw_input: Optional[str] = None


@dataclass
class AgentFinished(_BaseEvent):
    node_id: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost: float = 0.0
    raw_output: Optional[str] = None
    model: Optional[str] = None
    agent_name: Optional[str] = None


@dataclass
class AgentFailed(_BaseEvent):
    node_id: str = ""
    error: str = ""


@dataclass
class AgentPaused(_BaseEvent):
    node_id: str = ""


@dataclass
class SubAgentSpawned(_BaseEvent):
    parent_id: str = ""
    child_id: str = ""
    label: str = ""


# ─── Tool Lifecycle ───────────────────────────────────────────────────────────

@dataclass
class ToolStarted(_BaseEvent):
    node_id: str = ""
    parent_id: Optional[str] = None
    tool_name: str = ""
    args: dict = field(default_factory=dict)
    task_id: Optional[str] = None


@dataclass
class ToolCompleted(_BaseEvent):
    node_id: str = ""
    output_preview: str = ""


@dataclass
class ToolFailed(_BaseEvent):
    node_id: str = ""
    error: str = ""


# ─── Memory ───────────────────────────────────────────────────────────────────

@dataclass
class MemoryRead(_BaseEvent):
    node_id: Optional[str] = None
    collection: str = ""
    query: str = ""
    result_count: int = 0


@dataclass
class MemoryWrite(_BaseEvent):
    node_id: Optional[str] = None
    collection: str = ""
    document_preview: str = ""


# ─── Human-in-the-Loop ────────────────────────────────────────────────────────

@dataclass
class HumanApprovalRequested(_BaseEvent):
    request_id: str = ""
    tool_name: str = ""
    args: dict = field(default_factory=dict)
    node_id: Optional[str] = None


@dataclass
class HumanApprovalGranted(_BaseEvent):
    request_id: str = ""


@dataclass
class HumanApprovalDenied(_BaseEvent):
    request_id: str = ""


# ─── Metrics ──────────────────────────────────────────────────────────────────

@dataclass
class TokenUsageUpdated(_BaseEvent):
    node_id: Optional[str] = None
    task_id: Optional[str] = None
    session_id: Optional[str] = None
    model: Optional[str] = None
    agent_name: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    delta_cost: float = 0.0


@dataclass
class CostUpdated(_BaseEvent):
    task_id: Optional[str] = None
    total_cost: float = 0.0


# ─── Conversation ─────────────────────────────────────────────────────────────

@dataclass
class UserMessageReceived(_BaseEvent):
    content: str = ""


@dataclass
class AssistantMessageReceived(_BaseEvent):
    content: str = ""
    task_id: Optional[str] = None


@dataclass
class PlanningStarted(_BaseEvent):
    task_id: Optional[str] = None
    summary: str = ""
