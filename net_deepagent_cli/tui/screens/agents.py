"""
WorkerXY TUI — Agent-to-Agent (A2A) Registry Screen
Opens when typing /agents, /agents list, or selecting Agents from command palette.
Displays registered A2A subagents, live session status, interactive actions, and CLI prompt.
"""
from __future__ import annotations

from typing import Optional, Any, List
from pathlib import Path

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Button, Label, Input, RichLog, Footer
from textual.containers import Vertical, Horizontal
from textual.binding import Binding
from textual import on

from a2a_capability.registry_manager import (
    get_default_registry_path,
    load_registry,
    add_agent as registry_add,
    remove_agent as registry_remove,
)


class AgentsConsoleAdapter:
    """Console adapter to capture rich prints and route to TUI notifications/logs."""

    def __init__(self, screen: AgentsScreen) -> None:
        self.screen = screen
        self.console = self

    def print(self, *args, **kwargs) -> None:
        msg_parts = [str(arg) for arg in args]
        msg = " ".join(msg_parts)
        import re
        clean_msg = re.sub(r"\[/?[a-zA-Z0-9_\s#]+\]", "", msg)
        if clean_msg.strip():
            self.screen.notify(clean_msg.strip(), title="A2A Agents")
            self.screen.append_output_log(msg)

    def print_message(self, text: str, role: str = "system") -> None:
        self.print(text)


class AgentsScreen(Screen):
    """Full-screen modal for managing Agent-to-Agent (A2A) registrations."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close Window"),
        Binding("a",      "add_agent_dialog", "Add Agent"),
        Binding("r",      "remove_selected", "Remove Agent"),
        Binding("u",      "unload_selected", "Unload Agent"),
        Binding("l",      "reload_all", "Reload All"),
        Binding("question", "show_help", "Help"),
    ]

    DEFAULT_CSS = """
    AgentsScreen {
        background: $surface;
    }

    #agents-modal {
        padding: 1 2;
        height: 100%;
        width: 100%;
    }

    #agents-title {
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

    #agents-table {
        height: 1fr;
        border: round $primary;
    }

    #output-log-container {
        height: 7;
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
        self.console_adapter = AgentsConsoleAdapter(self)

    def compose(self) -> ComposeResult:
        with Vertical(id="agents-modal"):
            yield Label(
                "[bold][#58a6ff]── Agent-to-Agent (A2A) Registry Control ─────────────────────────────[/][/bold]",
                id="agents-title"
            )

            # Prominent Action Menu Bar
            with Horizontal(id="action-menu-bar"):
                yield Button(" \\[a\\] Add Agent ", id="btn-add", variant="success", classes="menu-btn")
                yield Button(" \\[r\\] Remove ", id="btn-remove", variant="error", classes="menu-btn")
                yield Button(" \\[u\\] Unload ", id="btn-unload", variant="warning", classes="menu-btn")
                yield Button(" \\[l\\] Reload All ", id="btn-load", variant="primary", classes="menu-btn")
                yield Button(" \\[Esc\\] Close ", id="btn-close", variant="default", classes="menu-btn")

            # Main Agents Table
            tbl = DataTable(id="agents-table", cursor_type="row")
            tbl.border_title = " Registered A2A Agents "
            tbl.add_columns("Agent Name", "Endpoint URL", "Registry", "Session Status")
            yield tbl

            # Output log view for CLI feedback
            with Vertical(id="output-log-container"):
                yield RichLog(id="agents-output-log", wrap=True, highlight=True, markup=True)

            # Command Input Bar
            with Horizontal(id="command-input-container"):
                yield Label("[bold][#58a6ff]agents>[/bold] ", id="prompt-label")
                yield Input(
                    placeholder=" Type command e.g. 'add dns http://localhost:8003', 'remove dns', 'unload dns', 'load'...",
                    id="agents-input",
                )
            yield Footer()

    def on_mount(self) -> None:
        self.refresh_agents()
        self.query_one("#agents-input", Input).focus()

    def refresh_agents(self) -> None:
        tbl = self.query_one("#agents-table", DataTable)

        selected_name = None
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    selected_name = str(row_key.value)
            except Exception:
                pass

        tbl.clear()

        registry_path = get_default_registry_path()
        registry = load_registry(registry_path)

        if not registry:
            tbl.add_row(
                "[dim][#8b949e]No registered A2A agents[/][/dim]",
                "", "", "",
                key="_empty"
            )
            return

        live_agents = set()
        if hasattr(self.app, "agent") and self.app.agent and hasattr(self.app.agent, "a2a_middleware"):
            live_agents = set(self.app.agent.a2a_middleware.remote_agents.keys())

        target_row_idx = 0
        for idx, (name, url) in enumerate(registry.items()):
            if selected_name and name == selected_name:
                target_row_idx = idx

            in_session = name in live_agents
            session_status = "[bold green]Loaded[/bold green]" if in_session else "[dim]Unloaded[/dim]"

            tbl.add_row(
                f"[bold cyan]{name}[/bold cyan]",
                url,
                "[green]✓ Saved[/green]",
                session_status,
                key=name,
            )

        if selected_name and tbl.row_count > target_row_idx:
            tbl.move_cursor(row=target_row_idx)

    def append_output_log(self, text: str) -> None:
        log = self.query_one("#agents-output-log", RichLog)
        log.write(text)

    def get_selected_agent_name(self) -> Optional[str]:
        tbl = self.query_one("#agents-table", DataTable)
        if tbl.cursor_row is not None and tbl.row_count > 0:
            try:
                row_key, _ = tbl.coordinate_to_cell_key(tbl.cursor_coordinate)
                if row_key and row_key.value != "_empty":
                    return str(row_key.value)
            except Exception:
                pass
        return None

    # ──────────────────────────────────────────────────────────────────────────
    # Action handlers
    # ──────────────────────────────────────────────────────────────────────────

    def action_add_agent_dialog(self) -> None:
        inp = self.query_one("#agents-input", Input)
        inp.value = "add "
        inp.cursor_position = len(inp.value)
        inp.focus()

    async def action_remove_selected(self) -> None:
        name = self.get_selected_agent_name()
        if not name:
            self.notify("No agent selected to remove", severity="warning")
            return
        from net_deepagent_cli.agents_ui import handle_agents_remove
        agent_obj = getattr(self.app, "agent", None)
        await handle_agents_remove(["/agents", "remove", name], self.console_adapter, agent_obj)
        self.refresh_agents()

    async def action_unload_selected(self) -> None:
        name = self.get_selected_agent_name()
        if not name:
            self.notify("No agent selected to unload", severity="warning")
            return
        from net_deepagent_cli.agents_ui import handle_agents_unload
        agent_obj = getattr(self.app, "agent", None)
        await handle_agents_unload(["/agents", "unload", name], self.console_adapter, agent_obj)
        self.refresh_agents()

    async def action_reload_all(self) -> None:
        from net_deepagent_cli.agents_ui import handle_agents_load
        agent_obj = getattr(self.app, "agent", None)
        await handle_agents_load(["/agents", "load"], self.console_adapter, agent_obj)
        self.refresh_agents()

    def action_show_help(self) -> None:
        self.append_output_log(
            "[bold cyan]A2A Commands:[/bold cyan]\n"
            "  [green]add <name> <url>[/green]   Add agent to registry and session\n"
            "  [green]remove <name>[/green]      Remove agent from registry and unload\n"
            "  [green]unload <name>[/green]      Unload from current session only\n"
            "  [green]load[/green]               Reload all registered agents\n"
        )

    def action_dismiss(self) -> None:
        self.dismiss()

    # ──────────────────────────────────────────────────────────────────────────
    # Event Handlers
    # ──────────────────────────────────────────────────────────────────────────

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-add":
            self.action_add_agent_dialog()
        elif btn_id == "btn-remove":
            self.run_worker(self.action_remove_selected())
        elif btn_id == "btn-unload":
            self.run_worker(self.action_unload_selected())
        elif btn_id == "btn-load":
            self.run_worker(self.action_reload_all())
        elif btn_id == "btn-close":
            self.action_dismiss()

    @on(Input.Submitted, "#agents-input")
    async def on_command_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return

        if text.lower() in ("exit", "back", "quit", "close"):
            self.dismiss()
            return

        parts = text.split()
        if parts[0].startswith("/"):
            parts[0] = parts[0][1:]

        op = parts[0].lower()
        cmd_parts = ["/agents"] + parts if op != "agents" else parts

        self.append_output_log(f"[bold cyan]agents>[/bold cyan] {text}")

        from net_deepagent_cli.agents_ui import (
            handle_agents_list, handle_agents_add, handle_agents_remove,
            handle_agents_unload, handle_agents_load
        )
        agent_obj = getattr(self.app, "agent", None)

        if op in ("list", "show"):
            await handle_agents_list(cmd_parts, self.console_adapter, agent_obj)
        elif op == "add":
            await handle_agents_add(cmd_parts, self.console_adapter, agent_obj)
        elif op in ("remove", "delete"):
            await handle_agents_remove(cmd_parts, self.console_adapter, agent_obj)
        elif op == "unload":
            await handle_agents_unload(cmd_parts, self.console_adapter, agent_obj)
        elif op == "load":
            await handle_agents_load(cmd_parts, self.console_adapter, agent_obj)
        else:
            self.notify(f"Unknown command: {text}. Type 'help'.", severity="warning")

        self.refresh_agents()
