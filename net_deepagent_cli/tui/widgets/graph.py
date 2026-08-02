"""
WorkerXY TUI — Live Agent Graph Widget
Hand-rolled vertical tree renderer.
Nodes are appended as they are visited (append-only, non-deterministic).
No predetermined topology — graph grows with actual execution.

Node rendering:
  ╭─ [STATUS ICON] label  (model)  duration  cost ─╮
  │                                                  │
  ╰──────────────────────────────────────────────────╯

Border color = status (amber=running, emerald=done, coral=error, grey=pending)
Up/Down keyboard navigation within pane; Enter → node inspector (emits OpenNodeInspector message).
"""
from __future__ import annotations

from typing import Optional
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import RichLog
from textual.message import Message
from textual import events

from net_deepagent_cli.tui.models.ui_models import TraceNode, NodeStatus, NodeKind
from net_deepagent_cli.tui.services.ui_state import get_ui_state


# ─── Status icons & colors ────────────────────────────────────────────────────
_STATUS = {
    NodeStatus.RUNNING:   ("⟳", "#f0a500"),
    NodeStatus.DONE:      ("✓", "#3fb950"),
    NodeStatus.ERROR:     ("✗", "#f85149"),
    NodeStatus.PENDING:   ("○", "#484f58"),
    NodeStatus.PAUSED:    ("⏸", "#a371f7"),
    NodeStatus.CANCELLED: ("⊘", "#484f58"),
}

_KIND_LABEL = {
    NodeKind.AGENT_CALL:     "",
    NodeKind.TOOL_CALL:      "⚙",
    NodeKind.PARALLEL_GROUP: "⫶",
    NodeKind.LOOP:           "↻",
}


class GraphView(Widget):
    """
    Live call-tree renderer.
    Redraws from UIState on every change notification.
    """

    can_focus = True  # Allows GraphView to own Up/Down/Enter bindings

    DEFAULT_CSS = """
    GraphView {
        height: 1fr;
        overflow: hidden;
    }
    GraphView RichLog {
        height: 1fr;
    }
    """

    BINDINGS = [
        ("down", "next_node", "Next node"),
        ("up", "prev_node", "Prev node"),
        ("g", "first_node", "First node"),
        ("G", "last_node", "Last node"),
        ("enter", "inspect", "Inspect node"),
    ]

    class OpenNodeInspector(Message):
        """Request to open the node inspector for a given node."""
        def __init__(self, node_id: str) -> None:
            super().__init__()
            self.node_id = node_id

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._node_order: list[str] = []   # rendered order for nav
        self._selected_idx: int = 0
        self._selected_node_id: Optional[str] = None
        self._force_scroll: bool = False

    def compose(self) -> ComposeResult:
        log = RichLog(
            id="graph-view",
            highlight=False,
            markup=True,
            wrap=False,
            auto_scroll=False,
        )
        log.can_focus = False  # GraphView owns keyboard events, not the inner RichLog
        log.border_title = "  Live Agent Graph  "
        yield log

    def on_mount(self) -> None:
        state = get_ui_state()
        state.register_change_callback(self._redraw)
        # Tick running-node durations every second
        self.set_interval(1.0, self._redraw)

    def _redraw(self) -> None:
        """Full redraw from UIState — called on change or tick."""
        state = get_ui_state()
        log = self.query_one("#graph-view", RichLog)
        
        # Save exact scroll position before clearing
        current_scroll = log.scroll_offset

        log.clear()
        self._node_order = []
        self._current_y = 0
        self._selected_y = 0

        if not state.nodes:
            log.write("\n  [dim][#8b949e]No agent activity yet…[/][/dim]")
            return

        root_nodes = state.root_nodes()
        for root in root_nodes:
            self._render_subtree(log, state, root, depth=0, prefix="")

        # Restore selection index by node_id if possible
        if self._selected_node_id and self._selected_node_id in self._node_order:
            self._selected_idx = self._node_order.index(self._selected_node_id)
            
        # Handle scrolling
        if getattr(self, "_force_scroll", False):
            # User manually navigated; snap to the newly selected node
            log.scroll_to(y=self._selected_y, animate=False)
            self._force_scroll = False
        else:
            # Tick redraw; stay exactly where the user was looking
            log.scroll_to(x=current_scroll.x, y=current_scroll.y, animate=False)

    def _render_subtree(
        self,
        log: RichLog,
        state,
        node: TraceNode,
        depth: int,
        prefix: str,
    ) -> None:
        self._node_order.append(node.id)
        is_selected = (
            self._node_order.index(node.id) == self._selected_idx
            if node.id in self._node_order else False
        )
        if is_selected:
            self._selected_y = getattr(self, "_current_y", 0)

        icon, color = _STATUS.get(node.status, ("?", "#8b949e"))
        kind_glyph = _KIND_LABEL.get(node.kind, "")
        duration = node.format_duration()
        cost = node.format_cost()
        model_tag = f"[dim]{node.model}[/dim]  " if node.model else ""

        indent = "  " * depth
        connector = "├─" if depth > 0 else ""

        # Selection highlight
        sel_open = f"[on #1c2e4a]" if is_selected else ""
        sel_close = "[/on #1c2e4a]" if is_selected else ""

        label_color = color if node.status == NodeStatus.RUNNING else "#e6edf3"

        # Annotation badge (parallel / loop)
        anno = f"  [dim][#a371f7][{node.annotation}][/][/dim]" if node.annotation else ""

        line = (
            f"{indent}{connector}"
            f"[{color}]{icon}[/{color}] "
            f"{sel_open}"
            f"[bold {label_color}]{kind_glyph}{node.label}[/bold {label_color}]"
            f"{sel_close}"
            f"  {model_tag}"
            f"[dim][#8b949e]{duration}[/][/dim]"
            f"  [dim][#484f58]{cost}[/][/dim]"
            f"{anno}"
        )
        log.write(line)
        self._current_y += 1

        # Error trace
        if node.status == NodeStatus.ERROR and node.error_message:
            log.write(f"{indent}   [dim][#f85149]↳ {node.error_message[:80]}[/][/dim]")
            self._current_y += 1

        # Render children
        children = state.children_of(node.id)
        # Detect parallel groups by checking whether siblings' time windows overlap.
        # Sequential nodes wait for the prior one to finish before starting.
        if len(children) > 1 and self._are_parallel(children):
            log.write(
                f"{indent}  [dim][#a371f7]⫶ parallel × {len(children)}[/][/dim]"
            )
            self._current_y += 1
        for child in children:
            self._render_subtree(log, state, child, depth + 1, prefix)

    # ──────────────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _are_parallel(nodes: list) -> bool:
        """
        True if any sibling node started before the previous sibling finished.
        Sequential nodes always wait for the prior one to end before starting.
        Uses only started_at (reliable) and ended_at of the *earlier* node
        (to ask: was A still running when B started?).
        """
        sorted_nodes = sorted(nodes, key=lambda n: n.started_at)
        for i in range(1, len(sorted_nodes)):
            prev = sorted_nodes[i - 1]
            curr = sorted_nodes[i]
            # If prev hasn't finished, treat its end as infinity → always parallel
            prev_end = prev.ended_at if prev.ended_at is not None else float("inf")
            if curr.started_at < prev_end:
                return True
        return False

    # ──────────────────────────────────────────────────────────────────────────
    # Keyboard actions
    # ──────────────────────────────────────────────────────────────────────────

    def action_next_node(self) -> None:
        if self._node_order:
            self._selected_idx = min(self._selected_idx + 1, len(self._node_order) - 1)
            self._selected_node_id = self._node_order[self._selected_idx]
            self._force_scroll = True
            self._redraw()

    def action_prev_node(self) -> None:
        if self._node_order:
            self._selected_idx = max(self._selected_idx - 1, 0)
            self._selected_node_id = self._node_order[self._selected_idx]
            self._force_scroll = True
            self._redraw()

    def action_first_node(self) -> None:
        if self._node_order:
            self._selected_idx = 0
            self._selected_node_id = self._node_order[0]
            self._force_scroll = True
            self._redraw()

    def action_last_node(self) -> None:
        if self._node_order:
            self._selected_idx = len(self._node_order) - 1
            self._selected_node_id = self._node_order[-1]
            self._force_scroll = True
            self._redraw()

    def action_inspect(self) -> None:
        if self._node_order and self._selected_idx < len(self._node_order):
            node_id = self._node_order[self._selected_idx]
            self.post_message(self.OpenNodeInspector(node_id))
