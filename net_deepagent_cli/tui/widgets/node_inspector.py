"""
WorkerXY TUI — Node Inspector Modal Screen
Opens when pressing Enter on a graph node.
Shows full input, raw tool output, timestamps, duration, tokens, cost, error trace.
Includes inline config diff viewer for config-push nodes.
"""
from __future__ import annotations

import difflib
from typing import Optional

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import RichLog, Button, Label
from textual.containers import Vertical, Horizontal
from textual.binding import Binding

from net_deepagent_cli.tui.models.ui_models import TraceNode, NodeStatus
from net_deepagent_cli.tui.services.ui_state import get_ui_state


class NodeInspectorScreen(Screen):
    """Full-screen modal showing a single TraceNode's details."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("q",      "dismiss", "Close"),
    ]

    def __init__(self, node_id: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self._node_id = node_id

    def compose(self) -> ComposeResult:
        with Vertical(id="node-inspector"):
            yield Label(id="inspector-title")
            yield RichLog(
                id="inspector-content",
                highlight=True,
                markup=True,
                wrap=True,
            )
            with Horizontal():
                yield Button("Close  [Esc]", id="btn-close", variant="default")

    def on_mount(self) -> None:
        state = get_ui_state()
        node = state.get_node(self._node_id)
        if node is None:
            self.dismiss()
            return
        self._render_node(node)

    def _render_node(self, node: TraceNode) -> None:
        from datetime import datetime

        title_lbl = self.query_one("#inspector-title", Label)
        log = self.query_one("#inspector-content", RichLog)

        status_colors = {
            NodeStatus.RUNNING:   "#f0a500",
            NodeStatus.DONE:      "#3fb950",
            NodeStatus.ERROR:     "#f85149",
            NodeStatus.PENDING:   "#484f58",
            NodeStatus.PAUSED:    "#a371f7",
            NodeStatus.CANCELLED: "#484f58",
        }
        color = status_colors.get(node.status, "#8b949e")
        title_lbl.update(
            f"  [bold][#58a6ff]Node Inspector[/][/bold]  │  "
            f"[bold {color}]{node.label}[/bold {color}]  "
            f"[dim]({node.status.value})[/dim]  "
        )

        # ── Metadata summary ────────────────────────────────────────────────
        log.write("[bold][#58a6ff]── Metadata ─────────────────────────────────[/][/bold]")
        log.write(f"  [dim]ID:[/dim]         {node.id}")
        log.write(f"  [dim]Parent:[/dim]     {node.parent_id or '(root)'}")
        log.write(f"  [dim]Kind:[/dim]       {node.kind.value}")
        log.write(f"  [dim]Agent type:[/dim] {node.agent_type or '—'}")
        log.write(f"  [dim]Model:[/dim]      {node.model or '—'}")
        started = datetime.fromtimestamp(node.started_at).strftime("%H:%M:%S.%f")[:-3]
        log.write(f"  [dim]Started:[/dim]    {started}")
        log.write(f"  [dim]Duration:[/dim]   {node.format_duration()}")
        log.write(f"  [dim]Tokens:[/dim]     {node.prompt_tokens}p + {node.completion_tokens}c = {node.total_tokens}")
        log.write(f"  [dim]Cost:[/dim]       {node.format_cost()}")
        if node.retry_count:
            log.write(f"  [dim]Retries:[/dim]    [{node.retry_count}]")
        if node.annotation:
            log.write(f"  [dim]Annotation:[/dim] {node.annotation}")
        log.write("")

        # ── Input ────────────────────────────────────────────────────────────
        if node.raw_input:
            log.write("[bold][#58a6ff]── Input ─────────────────────────────────────[/][/bold]")
            log.write(node.raw_input[:4000])
            log.write("")

        # ── Output / tool result ─────────────────────────────────────────────
        if node.raw_output:
            log.write("[bold][#58a6ff]── Output ────────────────────────────────────[/][/bold]")
            log.write(node.raw_output[:4000])
            log.write("")

        # ── Config diff (if present in metadata) ─────────────────────────────
        before = node.metadata.get("config_before")
        after  = node.metadata.get("config_after")
        if before and after:
            log.write("[bold][#58a6ff]── Config Diff ───────────────────────────────[/][/bold]")
            diff = list(difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile="before",
                tofile="after",
                n=3,
            ))
            for line in diff:
                line = line.rstrip("\n")
                if line.startswith("+"):
                    log.write(f"[#3fb950]{line}[/#3fb950]")
                elif line.startswith("-"):
                    log.write(f"[#f85149]{line}[/#f85149]")
                elif line.startswith("@@"):
                    log.write(f"[#58a6ff]{line}[/#58a6ff]")
                else:
                    log.write(f"[dim]{line}[/dim]")
            log.write("")

        # ── Error trace ───────────────────────────────────────────────────────
        if node.error_message:
            log.write("[bold][#f85149]── Error ─────────────────────────────────────[/][/bold]")
            log.write(f"[#f85149]{node.error_message}[/#f85149]")
            log.write("")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss()

    def action_dismiss(self) -> None:
        self.dismiss()
