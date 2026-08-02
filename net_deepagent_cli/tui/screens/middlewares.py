"""
WorkerXY TUI — Custom Middleware Manager Screen
Opens when typing /middlewares or selecting Middlewares from command palette.
Displays custom middlewares (context pruning, NetPII, credential suppressor, security guard, tool monitor)
and allows interactive toggling and configuration.
"""
from __future__ import annotations

from typing import Optional, Any
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Button, Label, RichLog, Footer
from textual.containers import Vertical, Horizontal
from textual.binding import Binding

from net_deepagent_cli.middleware_manager import MiddlewareManager


class MiddlewaresScreen(Screen):
    """Full-screen modal for toggling and configuring custom agent middlewares."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close Window"),
        Binding("space",  "toggle_selected", "Toggle Enabled/Disabled"),
        Binding("e",      "toggle_selected", "Toggle Enabled/Disabled"),
        Binding("r",      "refresh_middlewares", "Refresh"),
    ]

    DEFAULT_CSS = """
    MiddlewaresScreen {
        background: $surface;
    }

    #middlewares-modal {
        padding: 1 2;
        height: 100%;
        width: 100%;
    }

    #middlewares-title {
        text-align: center;
        padding-bottom: 1;
    }

    #action-menu-bar {
        height: auto;
        margin-bottom: 1;
        background: $panel;
        padding: 0 1;
        border: solid $accent;
    }

    .menu-btn {
        min-width: 12;
        margin-right: 1;
    }

    #middlewares-table {
        height: 1fr;
        border: round $primary;
    }

    #middleware-details-container {
        height: 7;
        border: round $accent;
        margin-top: 1;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.manager: Optional[MiddlewareManager] = None

    def compose(self) -> ComposeResult:
        with Vertical(id="middlewares-modal"):
            yield Label(
                "[bold][#58a6ff]── Custom Middleware Manager ──────────────────────────────────────────[/][/bold]",
                id="middlewares-title"
            )

            # Prominent Action Menu Bar
            with Horizontal(id="action-menu-bar"):
                yield Button(" \\[Space/e\\] Toggle State ", id="btn-toggle", variant="primary", classes="menu-btn")
                yield Button(" \\[r\\] Refresh ", id="btn-reload", variant="default", classes="menu-btn")
                yield Button(" \\[Esc\\] Close ", id="btn-close", variant="default", classes="menu-btn")

            # Main Middlewares Table
            tbl = DataTable(id="middlewares-table", cursor_type="row")
            tbl.border_title = " Registered Custom Middlewares "
            tbl.add_columns("ID", "Middleware Name", "Status", "Description")
            yield tbl

            # Details Panel
            with Vertical(id="middleware-details-container"):
                yield RichLog(id="middleware-details-log", wrap=True, highlight=True, markup=True)

            yield Footer()

    def on_mount(self) -> None:
        agent_name = "default"
        if hasattr(self.app, "agent") and self.app.agent and hasattr(self.app.agent, "agent_name"):
            agent_name = self.app.agent.agent_name
        self.manager = MiddlewareManager(agent_name)
        self.refresh_table()

    def refresh_table(self) -> None:
        if not self.manager:
            return

        tbl = self.query_one("#middlewares-table", DataTable)

        selected_id = None
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    selected_id = str(row_key.value)
            except Exception:
                pass

        tbl.clear()

        target_row_idx = 0
        for idx, (key, mw_info) in enumerate(self.manager.available_middlewares.items()):
            if selected_id and key == selected_id:
                target_row_idx = idx

            is_enabled = mw_info.get("enabled", False)
            status_str = "[bold green]● Enabled[/bold green]" if is_enabled else "[dim red]○ Disabled[/dim red]"

            tbl.add_row(
                f"[bold cyan]{key}[/bold cyan]",
                mw_info.get("name", key),
                status_str,
                mw_info.get("description", ""),
                key=key,
            )

        if selected_id and tbl.row_count > target_row_idx:
            tbl.move_cursor(row=target_row_idx)

        self.update_details()

    def update_details(self) -> None:
        if not self.manager:
            return

        tbl = self.query_one("#middlewares-table", DataTable)
        log = self.query_one("#middleware-details-log", RichLog)
        log.clear()

        selected_id = None
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    selected_id = str(row_key.value)
            except Exception:
                pass

        if not selected_id:
            log.write("[dim]Select a middleware to view parameters and class path.[/dim]")
            return

        mw_info = self.manager.available_middlewares.get(selected_id)
        if not mw_info:
            return

        is_enabled = mw_info.get("enabled", False)
        status_color = "green" if is_enabled else "red"

        log.write(f"[bold][#58a6ff]── {mw_info.get('name')} Details ──────────────────────────────────[/][/bold]")
        log.write(f"  [dim]Key ID:[/dim]       [cyan]{selected_id}[/cyan]")
        log.write(f"  [dim]Status:[/dim]       [{status_color}]{'Enabled' if is_enabled else 'Disabled'}[/{status_color}]")
        log.write(f"  [dim]Class Path:[/dim]   {mw_info.get('class_path', '—')}")
        log.write(f"  [dim]Parameters:[/dim]   {mw_info.get('params', {})}")

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.update_details()

    def action_toggle_selected(self) -> None:
        if not self.manager:
            return

        tbl = self.query_one("#middlewares-table", DataTable)
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    key = str(row_key.value)
                    mw = self.manager.available_middlewares.get(key)
                    if mw:
                        new_state = not mw.get("enabled", False)
                        self.manager.toggle_middleware(key, new_state)
                        state_str = "Enabled" if new_state else "Disabled"
                        self.notify(f"Middleware '{key}' is now {state_str}", severity="information")
                        self.refresh_table()
            except Exception as e:
                self.notify(f"Failed to toggle middleware: {e}", severity="error")

    def action_refresh_middlewares(self) -> None:
        if self.manager:
            self.manager.load_config()
        self.refresh_table()
        self.notify("Middlewares reloaded", severity="information")

    def action_dismiss(self) -> None:
        self.dismiss()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-toggle":
            self.action_toggle_selected()
        elif event.button.id == "btn-reload":
            self.action_refresh_middlewares()
        elif event.button.id == "btn-close":
            self.action_dismiss()
