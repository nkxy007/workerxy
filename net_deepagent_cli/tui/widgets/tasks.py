"""
WorkerXY TUI — Tasks Panel Widget
Shows active automata jobs + current deep-agent run.
DataTable with live progress, runtime, cost, stage, and active agent count.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import DataTable, Static
from textual.message import Message
from textual.binding import Binding

from net_deepagent_cli.tui.models.ui_models import NodeStatus
from net_deepagent_cli.tui.services.ui_state import get_ui_state


_STATUS_STYLE = {
    NodeStatus.RUNNING:   ("⟳ Running",   "#f0a500"),
    NodeStatus.DONE:      ("✓ Done",       "#3fb950"),
    NodeStatus.ERROR:     ("✗ Error",      "#f85149"),
    NodeStatus.PENDING:   ("○ Pending",    "#484f58"),
    NodeStatus.PAUSED:    ("⏸ Paused",     "#a371f7"),
    NodeStatus.CANCELLED: ("⊘ Cancelled",  "#484f58"),
}


class TasksPanel(Widget):
    """Live table of running/completed tasks."""

    BINDINGS = [
        Binding("c", "cancel_selected", "Cancel Task"),
    ]

    class OpenTaskInspector(Message):
        def __init__(self, task_id: str) -> None:
            super().__init__()
            self.task_id = task_id

    DEFAULT_CSS = """
    TasksPanel {
        height: 1fr;
        overflow: hidden;
    }
    TasksPanel DataTable {
        height: 1fr;
    }
    """

    def compose(self) -> ComposeResult:
        art = (
            "[bold #58a6ff]"
            r" █ █ █ █▀█ █▀█ █▄▀ █▀▀ █▀█ ▀▄▀ ▀▄▀" "\n"
            r" ▀▄▀▄▀ █▄█ █▀▄ █ █ ██▄ █▀▄ █ █  █ " "\n"
            "[/]"
        )
        yield Static(art, id="branding-art")

        tbl = DataTable(id="tasks-table", cursor_type="row")
        tbl.border_title = "  Tasks  "
        tbl.add_columns("Task", "Source", "Status", "Runtime", "Stage", "Agents", "Tokens", "Cost")
        yield tbl

    def on_mount(self) -> None:
        state = get_ui_state()
        state.register_change_callback(self._refresh)
        self.set_interval(1.0, self._refresh)   # tick for runtime updates

    def _refresh(self) -> None:
        state = get_ui_state()
        tbl = self.query_one("#tasks-table", DataTable)

        # Remember currently selected task ID before wiping rows
        selected_task_id = None
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    selected_task_id = str(row_key.value)
            except Exception:
                pass

        tbl.clear()

        if not state.tasks:
            tbl.add_row(
                "[dim][#8b949e]No active tasks[/][/dim]",
                "", "", "", "", "", "", "",
                key="_empty"
            )
            return

        target_row_idx = 0
        for idx, prog in enumerate(state.tasks.values()):
            if selected_task_id and prog.id == selected_task_id:
                target_row_idx = idx

            status_text, status_color = _STATUS_STYLE.get(
                prog.status, ("?", "#8b949e")
            )
            name_col = f"[bold][#e6edf3]{prog.name}[/][/bold]"
            source_col = f"[dim]{prog.source}[/dim]"
            status_col = f"[{status_color}]{status_text}[/{status_color}]"
            runtime_col = prog.format_runtime()
            stage_col = f"[dim]{prog.current_stage or '—'}[/dim]"
            agents_col = str(prog.active_agent_count) if prog.active_agent_count else "—"
            tokens_col = f"{prog.total_tokens:,}" if prog.total_tokens else "—"
            cost_col = f"${prog.estimated_cost:.4f}" if prog.estimated_cost else "—"

            tbl.add_row(
                name_col, source_col, status_col,
                runtime_col, stage_col, agents_col,
                tokens_col, cost_col,
                key=prog.id,
            )

        if selected_task_id and tbl.row_count > target_row_idx:
            tbl.move_cursor(row=target_row_idx)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value != "_empty":
            self.post_message(self.OpenTaskInspector(str(event.row_key.value)))

    async def action_cancel_selected(self) -> None:
        tbl = self.query_one("#tasks-table", DataTable)
        if tbl.cursor_row is not None:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    task_id = str(row_key.value)
                    if hasattr(self.app, "task_manager"):
                        await self.app.task_manager.cancel_task(task_id)
            except Exception:
                pass
