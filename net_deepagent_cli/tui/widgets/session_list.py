"""
WorkerXY TUI — Session List Modal Screen
Opens when typing /sessions or selecting session load from the palette.
Lists saved sessions with metadata, allowing arrow navigation and Enter to load.
"""
from __future__ import annotations

from typing import Optional

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Button, Label
from textual.containers import Vertical, Horizontal
from textual.binding import Binding

from net_deepagent_cli.tui.services.ui_state import get_ui_state


class SessionListScreen(Screen):
    """Full-screen modal listing saved conversation sessions."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("q",      "dismiss", "Close"),
    ]

    class SessionSelected(Screen):
        """Message emitted when user picks a session."""

    def compose(self) -> ComposeResult:
        with Vertical(id="session-list-modal"):
            yield Label("[bold][#58a6ff]  Saved Conversation Sessions  [/][/bold]", id="session-modal-title")
            tbl = DataTable(id="sessions-table", cursor_type="row")
            tbl.add_columns("Session Name", "Messages", "Last Modified", "Size")
            yield tbl
            with Horizontal():
                yield Button("Load Session  [Enter]", id="btn-load", variant="primary")
                yield Button("Close  [Esc]", id="btn-close", variant="default")

    def on_mount(self) -> None:
        tbl = self.query_one("#sessions-table", DataTable)
        tbl.clear()

        if hasattr(self.app, "task_manager"):
            sessions = self.app.task_manager.list_sessions()
            if not sessions:
                tbl.add_row(
                    "[dim][#8b949e]No saved sessions found[/][/dim]",
                    "", "", "",
                    key="_empty"
                )
                return

            for s in sessions:
                tbl.add_row(
                    f"[bold cyan]{s['name']}[/bold cyan]",
                    f"[green]{s['count']}[/green]",
                    f"[dim]{s['mtime']}[/dim]",
                    f"[dim]{s['size']}[/dim]",
                    key=s['name']
                )

    def _load_selected(self) -> None:
        tbl = self.query_one("#sessions-table", DataTable)
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    session_name = str(row_key.value)
                    if hasattr(self.app, "task_manager"):
                        messages = self.app.task_manager.load_session(session_name)
                        state = get_ui_state()
                        state.load_session_state(session_name, messages)
                    self.dismiss()
            except Exception as e:
                self.app.notify(f"Failed to load session: {e}", severity="error")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value != "_empty":
            self._load_selected()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-load":
            self._load_selected()
        else:
            self.dismiss()

    def action_dismiss(self) -> None:
        self.dismiss()
