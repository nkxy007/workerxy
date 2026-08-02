"""
WorkerXY TUI — Automata Task Control Center Screen
Opens when typing /automata, /automata list, or selecting Automata from command palette.
Displays active scheduled background tasks, log outputs, interactive action menu, and CLI prompt.
"""
from __future__ import annotations

import datetime
from typing import Optional, Any
from pathlib import Path

from textual.app import ComposeResult
from textual.screen import Screen, ModalScreen
from textual.widgets import DataTable, Button, Label, Input, RichLog, Static
from textual.containers import Vertical, Horizontal, Container
from textual.binding import Binding
from textual import on

from net_deepagent_cli.automata import AutomataManager, process_automata_command


class LogViewModal(ModalScreen):
    """Sub-modal for viewing an execution log file."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("q",      "dismiss", "Close"),
    ]

    def __init__(self, filename: str, content: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.filename = filename
        self.content = content

    def compose(self) -> ComposeResult:
        with Vertical(id="log-view-modal"):
            yield Label(f"[bold][#58a6ff] Log Content: {self.filename} [/][/bold]")
            log = RichLog(id="log-view-content", wrap=True, highlight=True, markup=True)
            yield log
            with Horizontal():
                yield Button("Close [Esc]", id="btn-log-close", variant="primary")

    def on_mount(self) -> None:
        log = self.query_one("#log-view-content", RichLog)
        from rich.markdown import Markdown
        log.write(Markdown(self.content))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss()


class TUIConsoleAdapter:
    """Adapter to route rich console prints from process_automata_command to notifications/logs."""

    def __init__(self, screen: AutomataScreen) -> None:
        self.screen = screen
        self.console = self

    def print(self, *args, **kwargs) -> None:
        # Format rich text to plain or notify string
        msg_parts = []
        for arg in args:
            msg_parts.append(str(arg))
        msg = " ".join(msg_parts)
        # Strip rich tags for notification or keep for log
        import re
        clean_msg = re.sub(r"\[/?[a-zA-Z0-9_\s#]+\]", "", msg)
        if clean_msg.strip():
            self.screen.notify(clean_msg.strip(), title="Automata")
            self.screen.append_output_log(msg)


class AutomataScreen(Screen):
    """Full-screen modal for managing Automata background tasks."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close Window"),
        Binding("a",      "add_task_dialog", "Add Task"),
        Binding("s",      "stop_selected", "Stop Task"),
        Binding("r",      "resume_selected", "Resume Task"),
        Binding("d",      "remove_selected", "Delete Task"),
        Binding("c",      "change_interval_dialog", "Change Interval"),
        Binding("v",      "view_logs_selected", "View Logs"),
        Binding("l",      "view_logs_selected", "View Logs"),
        Binding("question", "show_help", "Help"),
    ]

    DEFAULT_CSS = """
    AutomataScreen {
        background: $surface;
    }

    #automata-modal {
        padding: 1 2;
        height: 100%;
        width: 100%;
    }

    #automata-title {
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

    #action-menu-label {
        text-style: bold;
        color: #58a6ff;
        padding: 0 1;
    }

    .menu-btn {
        min-width: 12;
        margin-right: 1;
    }

    #automata-table {
        height: 1fr;
        border: round $primary;
    }

    #output-log-container {
        height: 8;
        border: round $accent;
        margin-top: 1;
    }

    #command-input-container {
        height: auto;
        margin-top: 1;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.console_adapter = TUIConsoleAdapter(self)
        self._mode: str = "normal"  # normal, prompt_add, prompt_change

    def compose(self) -> ComposeResult:
        with Vertical(id="automata-modal"):
            yield Label(
                "[bold][#58a6ff]── Automata Task Control Center ─────────────────────────────────────[/][/bold]",
                id="automata-title"
            )

            # Prominent Action Menu & Legend Bar
            with Horizontal(id="action-menu-bar"):
                yield Button(" \\[a\\] Add Task ", id="btn-add", variant="success", classes="menu-btn")
                yield Button(" \\[s\\] Stop ", id="btn-stop", variant="warning", classes="menu-btn")
                yield Button(" \\[r\\] Resume ", id="btn-resume", variant="primary", classes="menu-btn")
                yield Button(" \\[d\\] Remove ", id="btn-remove", variant="error", classes="menu-btn")
                yield Button(" \\[c\\] Interval ", id="btn-change", variant="default", classes="menu-btn")
                yield Button(" \\[v\\] Logs ", id="btn-logs", variant="default", classes="menu-btn")
                yield Button(" \\[Esc\\] Close ", id="btn-close", variant="default", classes="menu-btn")

            # Main Tasks DataTable
            tbl = DataTable(id="automata-table", cursor_type="row")
            tbl.border_title = " Scheduled Background Tasks "
            tbl.add_columns("ID", "Prompt", "Interval", "End Time", "Last Run", "Status")
            yield tbl

            # Output log view for CLI feedback
            with Vertical(id="output-log-container"):
                yield RichLog(id="automata-output-log", wrap=True, highlight=True, markup=True)

            # Command Input Bar
            with Horizontal(id="command-input-container"):
                yield Label("[bold][#58a6ff]automata>[/bold] ", id="prompt-label")
                yield Input(
                    placeholder=" Type command e.g. 'add check ping every 5m', 'stop <id>', 'logs <id>', 'help'...",
                    id="automata-input",
                )
            from textual.widgets import Footer
            yield Footer()

    def on_mount(self) -> None:
        self.refresh_tasks()
        self.set_interval(2.0, self.refresh_tasks)
        self.query_one("#automata-input", Input).focus()

    def get_manager(self) -> Optional[AutomataManager]:
        if hasattr(self.app, "automata_manager") and self.app.automata_manager:
            return self.app.automata_manager
        # Fallback tool manager check
        from tools_helpers.automata_tools import get_automata_manager
        return get_automata_manager()

    def refresh_tasks(self) -> None:
        manager = self.get_manager()
        tbl = self.query_one("#automata-table", DataTable)

        # Preserve selection
        selected_id = None
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    selected_id = str(row_key.value)
            except Exception:
                pass

        tbl.clear()

        if not manager:
            tbl.add_row(
                "[dim][#8b949e]AutomataManager not attached[/][/dim]",
                "", "", "", "", "",
                key="_empty"
            )
            return

        tasks = manager.list_tasks()
        if not tasks:
            tbl.add_row(
                "[dim][#8b949e]No scheduled automata tasks[/][/dim]",
                "", "", "", "", "",
                key="_empty"
            )
            return

        target_row_idx = 0
        for idx, t in enumerate(tasks):
            t_id = str(t.get("id", "—"))
            if selected_id and t_id == selected_id:
                target_row_idx = idx

            prompt = str(t.get("prompt", ""))
            if len(prompt) > 60:
                prompt = prompt[:57] + "..."

            interval_s = t.get("interval_seconds", 0)
            if interval_s >= 3600:
                interval_str = f"{interval_s/3600:.1f}h"
            elif interval_s >= 60:
                interval_str = f"{interval_s/60:.1f}m"
            else:
                interval_str = f"{interval_s}s"

            end_time_raw = t.get("end_time")
            end_time_str = "[dim]Forever[/dim]"
            if end_time_raw:
                try:
                    dt = datetime.datetime.fromisoformat(end_time_raw)
                    if dt.tzinfo:
                        dt = dt.astimezone()
                    end_time_str = dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    end_time_str = str(end_time_raw)

            status = str(t.get("last_status", "Unknown"))
            status_style = "magenta"
            if not t.get("enabled", True):
                if t.get("stale", False):
                    status = "STALE (Stopped)"
                    status_style = "dim yellow"
                    if t.get("last_status") == "Expired":
                        status = "EXPIRED"
                        status_style = "dim red"
                else:
                    status = "DISABLED"
                    status_style = "dim"
            elif status == "success":
                status = "ACTIVE (Success)"
                status_style = "bold green"

            last_run_str = str(t.get("last_run", "Never"))
            if last_run_str != "Never":
                try:
                    lr_dt = datetime.datetime.fromisoformat(last_run_str)
                    if lr_dt.tzinfo:
                        lr_dt = lr_dt.astimezone()
                    last_run_str = lr_dt.strftime("%H:%M:%S")
                except Exception:
                    pass

            tbl.add_row(
                f"[bold cyan]{t_id}[/bold cyan]",
                prompt,
                f"[green]{interval_str}[/green]",
                end_time_str,
                f"[yellow]{last_run_str}[/yellow]",
                f"[{status_style}]{status}[/{status_style}]",
                key=t_id,
            )

        if selected_id and tbl.row_count > target_row_idx:
            tbl.move_cursor(row=target_row_idx)

    def append_output_log(self, text: str) -> None:
        log = self.query_one("#automata-output-log", RichLog)
        log.write(text)

    def get_selected_task_id(self) -> Optional[str]:
        tbl = self.query_one("#automata-table", DataTable)
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    return str(row_key.value)
            except Exception:
                pass
        return None

    # ──────────────────────────────────────────────────────────────────────────
    # Action handlers (Buttons & Keyboard Shortcuts)
    # ──────────────────────────────────────────────────────────────────────────

    def action_add_task_dialog(self) -> None:
        inp = self.query_one("#automata-input", Input)
        inp.value = "add "
        inp.cursor_position = len(inp.value)
        inp.focus()

    async def action_stop_selected(self) -> None:
        task_id = self.get_selected_task_id()
        if not task_id:
            self.notify("No task selected to stop", severity="warning")
            return
        manager = self.get_manager()
        if manager and manager.stop_task(task_id):
            self.notify(f"Stopped task {task_id}", severity="information")
            self.refresh_tasks()
        else:
            self.notify(f"Failed to stop task {task_id}", severity="error")

    async def action_resume_selected(self) -> None:
        task_id = self.get_selected_task_id()
        if not task_id:
            self.notify("No task selected to resume", severity="warning")
            return
        manager = self.get_manager()
        if manager and manager.resume_task(task_id):
            self.notify(f"Resumed task {task_id}", severity="information")
            self.refresh_tasks()
        else:
            self.notify(f"Failed to resume task {task_id}", severity="error")

    async def action_remove_selected(self) -> None:
        task_id = self.get_selected_task_id()
        if not task_id:
            self.notify("No task selected to remove", severity="warning")
            return
        manager = self.get_manager()
        if manager and manager.remove_task(task_id):
            self.notify(f"Removed task {task_id}", severity="information")
            self.refresh_tasks()
        else:
            self.notify(f"Failed to remove task {task_id}", severity="error")

    def action_change_interval_dialog(self) -> None:
        task_id = self.get_selected_task_id()
        inp = self.query_one("#automata-input", Input)
        if task_id:
            inp.value = f"change {task_id} every "
        else:
            inp.value = "change <id> every "
        inp.cursor_position = len(inp.value)
        inp.focus()

    def action_view_logs_selected(self) -> None:
        task_id = self.get_selected_task_id()
        if not task_id:
            self.notify("No task selected to view logs", severity="warning")
            return
        manager = self.get_manager()
        if not manager:
            return

        logs = manager.get_task_logs(task_id)
        if not logs:
            self.notify(f"No log files found for task {task_id}", severity="warning")
            return

        latest_log = logs[0]
        content = manager.read_log(latest_log.name)
        self.app.push_screen(LogViewModal(filename=latest_log.name, content=content))

    def action_show_help(self) -> None:
        manager = self.get_manager()
        if manager:
            self.run_worker(process_automata_command(manager, "help", self.console_adapter))

    def action_dismiss(self) -> None:
        self.dismiss()

    # ──────────────────────────────────────────────────────────────────────────
    # Event Handlers
    # ──────────────────────────────────────────────────────────────────────────

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-add":
            self.action_add_task_dialog()
        elif btn_id == "btn-stop":
            self.run_worker(self.action_stop_selected())
        elif btn_id == "btn-resume":
            self.run_worker(self.action_resume_selected())
        elif btn_id == "btn-remove":
            self.run_worker(self.action_remove_selected())
        elif btn_id == "btn-change":
            self.action_change_interval_dialog()
        elif btn_id == "btn-logs":
            self.action_view_logs_selected()
        elif btn_id == "btn-close":
            self.action_dismiss()

    @on(Input.Submitted, "#automata-input")
    async def on_command_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return

        if text.lower() in ("exit", "back", "quit", "close"):
            self.dismiss()
            return

        manager = self.get_manager()
        if not manager:
            self.notify("AutomataManager unavailable", severity="error")
            return

        self.append_output_log(f"[bold cyan]automata>[/bold cyan] {text}")

        # Check if command is a view command to show modal viewer
        parts = text.split()
        if parts and parts[0].lower() in ("view", "/view") and len(parts) > 1:
            filename = parts[1]
            content = manager.read_log(filename)
            self.app.push_screen(LogViewModal(filename=filename, content=content))
            return

        handled = await process_automata_command(manager, text, self.console_adapter)
        if not handled:
            self.notify(f"Unknown command: {text}. Type 'help'.", severity="warning")
            self.append_output_log(f"[red]Unknown command: {text}[/red]")

        self.refresh_tasks()
