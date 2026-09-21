"""
WorkerXY TUI — Task Inspector Modal Screen
Opens when pressing Enter on a task row in the Tasks panel.
Shows full user prompt, final output, runtime, token breakdown, cost, and task cancellation control.
"""
from __future__ import annotations

from typing import Optional

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import RichLog, Button, Label
from textual.containers import Vertical, Horizontal
from textual.binding import Binding

from net_deepagent_cli.tui.models.ui_models import TaskRecord, NodeStatus
from net_deepagent_cli.tui.services.ui_state import get_ui_state, normalize_content


class TaskInspectorScreen(Screen):
    """Full-screen modal showing a single TaskRecord's details."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("q",      "dismiss", "Close"),
        Binding("c",      "cancel_task", "Cancel Task"),
    ]

    def __init__(self, task_id: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self._task_id = task_id

    def compose(self) -> ComposeResult:
        with Vertical(id="task-inspector"):
            yield Label(id="inspector-title")
            yield RichLog(
                id="inspector-content",
                highlight=True,
                markup=True,
                wrap=True,
            )
            with Horizontal():
                yield Button("Cancel Task  [c]", id="btn-cancel", variant="error")
                yield Button("Close  [Esc]", id="btn-close", variant="default")

    def on_mount(self) -> None:
        state = get_ui_state()
        task = state.tasks.get(self._task_id)
        if task is None:
            self.dismiss()
            return
        self._render_task(task)

    def _render_task(self, task: TaskRecord) -> None:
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
        color = status_colors.get(task.status, "#8b949e")
        title_lbl.update(
            f"  [bold][#58a6ff]Task Inspector[/][/bold]  │  "
            f"[bold {color}]{task.name}[/bold {color}]  "
            f"[dim]({task.status.value})[/dim]  "
        )

        # ── Summary Metadata ────────────────────────────────────────────────
        log.write("[bold][#58a6ff]── Task Details ──────────────────────────────[/][/bold]")
        log.write(f"  [dim]Task ID:[/dim]       {task.id}")
        log.write(f"  [dim]Source:[/dim]        {task.source}")
        log.write(f"  [dim]Status:[/dim]        [{color}]{task.status.value}[/{color}]")
        log.write(f"  [dim]Runtime:[/dim]       {task.format_runtime()}")
        log.write(f"  [dim]Current Stage:[/dim] {task.current_stage or '—'}")
        log.write(f"  [dim]Total Tokens:[/dim]  {task.total_tokens:,}" if task.total_tokens else "  [dim]Total Tokens:[/dim]  —")
        log.write(f"  [dim]Est. Cost:[/dim]     ${task.estimated_cost:.4f}" if task.estimated_cost else "  [dim]Est. Cost:[/dim]     —")
        log.write("")

        # ── User Prompt ──────────────────────────────────────────────────────
        if task.user_input:
            log.write("[bold][#58a6ff]── Original User Prompt ──────────────────────[/][/bold]")
            log.write(task.user_input)
            log.write("")

        # ── Final Output / Output Preview ─────────────────────────────────────
        if task.final_output:
            log.write("[bold][#58a6ff]── Final Output ──────────────────────────────[/][/bold]")
            log.write(normalize_content(task.final_output))
            log.write("")

        # ── Error Message ─────────────────────────────────────────────────────
        if task.error_message:
            log.write("[bold][#f85149]── Error ─────────────────────────────────────[/][/bold]")
            log.write(f"[#f85149]{task.error_message}[/#f85149]")
            log.write("")

        # Toggle cancel button based on task state
        btn_cancel = self.query_one("#btn-cancel", Button)
        if task.status != NodeStatus.RUNNING:
            btn_cancel.disabled = True

    async def action_cancel_task(self) -> None:
        if hasattr(self.app, "task_manager"):
            await self.app.task_manager.cancel_task(self._task_id)
        self.dismiss()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cancel":
            self.run_worker(self.action_cancel_task())
        else:
            self.dismiss()

    def action_dismiss(self) -> None:
        self.dismiss()
