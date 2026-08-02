"""
WorkerXY TUI — Dashboard Screen (4-pane layout)
Main screen composing all widgets in the 4-pane grid.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.screen import Screen
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import Input, RichLog, DataTable
from textual import on, work

from net_deepagent_cli.tui.widgets.status_bar import StatusBar
from net_deepagent_cli.tui.widgets.conversation import ConversationPanel
from net_deepagent_cli.tui.widgets.graph import GraphView
from net_deepagent_cli.tui.widgets.tasks import TasksPanel
from net_deepagent_cli.tui.widgets.node_inspector import NodeInspectorScreen
from net_deepagent_cli.tui.widgets.task_inspector import TaskInspectorScreen
from net_deepagent_cli.tui.widgets.session_list import SessionListScreen
from net_deepagent_cli.tui.widgets.approval_gate import ApprovalGateScreen
from net_deepagent_cli.tui.widgets.command_palette import CommandPaletteScreen
from net_deepagent_cli.tui.services.ui_state import get_ui_state


class DashboardScreen(Screen):
    """
    Main operational dashboard.
    Layout:
        ┌─ StatusBar ──────────────────────────────────────┐
        │ ConversationPanel │ GraphView                    │
        │─────────────────────────────────────────────────│
        │ TasksPanel     │ LogPanel                    │
        ├─ CommandBar ────────────────────────────────────-┤
        └─ FooterBar ──────────────────────────────────────┘
    """



    def compose(self) -> ComposeResult:
        from textual.widgets import Label
        yield StatusBar(id="status-bar")
        with Horizontal(id="main-grid"):
            with Vertical(id="left-pane"):
                yield ConversationPanel(id="conversation-panel")
            with Vertical(id="right-pane"):
                yield TasksPanel(id="tasks-panel")
                yield GraphView(id="graph-panel")
        with Container(id="command-bar"):
            yield Label("[bold][#58a6ff]>[/][/bold] ", id="command-prompt")
            yield Input(
                placeholder=" Type a message or /command…",
                id="command-input",
            )
        with Container(id="footer-bar"):
            yield Label(
                "[#58a6ff]Ctrl+P[/] Palette  │  "
                "[#58a6ff]/1[/] Conversation  │  "
                "[#58a6ff]/2[/] Graph  │  "
                "[#58a6ff]/3[/] Tasks  │  "
                "[#58a6ff]/4[/] Logs  │  "
                "[#58a6ff]Esc[/] Input  │  "
                "[#58a6ff]q[/] Quit"
            )

    def on_mount(self) -> None:
        # Register approval gate trigger
        state = get_ui_state()
        state.register_change_callback(self._check_approval_gate)
        # Focus the command bar so the user can type immediately
        self.query_one("#command-input", Input).focus()

    def _check_approval_gate(self) -> None:
        state = get_ui_state()
        if state.pending_approval is not None:
            req = state.pending_approval
            state.pending_approval = None

            def on_result(result: str | None) -> None:
                pass  # result already published to EventBus by ApprovalGateScreen

            self.app.push_screen(ApprovalGateScreen(request=req, callback=on_result))

    # ──────────────────────────────────────────────────────────────────────────
    # Input handling
    # ──────────────────────────────────────────────────────────────────────────

    @on(Input.Changed, "#command-input")
    def on_command_input_changed(self, event: Input.Changed) -> None:
        """Trigger the command palette immediately when '/' is typed."""
        if event.value == "/":
            # Clear the slash from the input so it doesn't linger
            event.input.value = ""
            
            def handle_result(result: str | None) -> None:
                if result:
                    self.populate_command_input(result)
            
            # Launch the palette and wait for a selection via callback
            self.app.push_screen(CommandPaletteScreen(), callback=handle_result)

    def populate_command_input(self, command: str) -> None:
        """Populate the command input with a selected command or auto-dispatch screen commands."""
        inp = self.query_one("#command-input", Input)
        needs_args = any(
            command.startswith(prefix) for prefix in (
                "/save", "/session save", "/resume", "/session resume",
                "/agents add", "/agents remove", "/agents unload",
                "/automata add", "/automata stop", "/automata remove", "/automata change"
            )
        )
        if needs_args:
            inp.value = f"{command} "
            inp.cursor_position = len(inp.value)
            inp.focus()
        else:
            inp.value = ""
            import asyncio
            asyncio.create_task(self._dispatch_input(command))

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "command-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        await self._dispatch_input(text)

    async def _dispatch_input(self, text: str) -> None:
        from services.event_bus import get_event_bus
        from net_deepagent_cli.tui.events.event_types import UserMessageReceived
        bus = get_event_bus()

        if text in ("1", "2", "3", "4", "/1", "/2", "/3", "/4", "/conversation", "/graph", "/tasks", "/logs"):
            if text in ("1", "/1", "/conversation"):
                self.action_focus_conversation()
            elif text in ("2", "/2", "/graph"):
                self.action_focus_graph()
            elif text in ("3", "/3", "/tasks"):
                self.action_focus_tasks()
            elif text in ("4", "/4", "/logs"):
                self.action_focus_logs()
            return

        if text.startswith("/"):
            await self._handle_command(text)
        else:
            await bus.publish(UserMessageReceived(content=text))
            # Route to the TaskManager
            if hasattr(self.app, "task_manager") and self.app.agent:
                await self.app.task_manager.submit_task(self.app.agent, text)

    async def _handle_command(self, cmd: str) -> None:
        parts = cmd.split()
        op = parts[0].lower()

        if op in ("/quit", "/exit"):
            self.app.exit()
        elif op in ("/1", "/conversation"):
            self.action_focus_conversation()
        elif op in ("/2", "/graph"):
            self.action_focus_graph()
        elif op in ("/3", "/tasks"):
            self.action_focus_tasks()
        elif op in ("/4", "/logs"):
            self.action_focus_logs()
        elif op == "/sessions" or (op == "/session" and len(parts) == 1):
            self.app.push_screen(SessionListScreen())
        elif op == "/new" or (op == "/session" and len(parts) > 1 and parts[1] == "new"):
            if hasattr(self.app, "task_manager"):
                self.app.task_manager.new_session()
            state = get_ui_state()
            state.new_session_state("New Session")
            self.notify("Started new session", title="Session Manager")
        elif op == "/save" or (op == "/session" and len(parts) > 1 and parts[1] == "save"):
            name_idx = 2 if op == "/session" else 1
            session_name = parts[name_idx] if len(parts) > name_idx else None
            if not session_name:
                self.notify("Usage: /save <name> or /session save <name>", severity="warning")
                return
            if hasattr(self.app, "task_manager"):
                path = self.app.task_manager.save_session(session_name)
                state = get_ui_state()
                state.session_name = session_name
                self.notify(f"Saved session to {path.name}", title="Session Saved")
        elif op == "/automata" or op.startswith("/automata"):
            from net_deepagent_cli.tui.screens.automata import AutomataScreen
            self.app.push_screen(AutomataScreen())
        elif op == "/agents" or op.startswith("/agents"):
            from net_deepagent_cli.tui.screens.agents import AgentsScreen
            self.app.push_screen(AgentsScreen())
        elif op == "/context":
            from net_deepagent_cli.tui.screens.context import ContextScreen
            self.app.push_screen(ContextScreen())
        elif op in ("/middlewares", "/middleware"):
            from net_deepagent_cli.tui.screens.middlewares import MiddlewaresScreen
            self.app.push_screen(MiddlewaresScreen())
        elif op == "/resume" or (op == "/session" and len(parts) > 1 and parts[1] == "resume"):
            name_idx = 2 if op == "/session" else 1
            session_name = parts[name_idx] if len(parts) > name_idx else None
            if not session_name:
                self.app.push_screen(SessionListScreen())
                return
            if hasattr(self.app, "task_manager"):
                try:
                    msgs = self.app.task_manager.load_session(session_name)
                    state = get_ui_state()
                    state.load_session_state(session_name, msgs)
                    self.notify(f"Resumed session {session_name} ({len(msgs)} msgs)", title="Session Resumed")
                except Exception as e:
                    self.notify(f"Failed to resume session: {e}", severity="error")

    # ──────────────────────────────────────────────────────────────────────────
    # Graph node inspector trigger
    # ──────────────────────────────────────────────────────────────────────────

    def on_graph_view_open_node_inspector(self, msg: GraphView.OpenNodeInspector) -> None:
        self.app.push_screen(NodeInspectorScreen(node_id=msg.node_id))

    def on_tasks_panel_open_task_inspector(self, msg: TasksPanel.OpenTaskInspector) -> None:
        self.app.push_screen(TaskInspectorScreen(task_id=msg.task_id))

    # ──────────────────────────────────────────────────────────────────────────
    # Focus shortcuts (keys 1-4 and Escape)
    # ──────────────────────────────────────────────────────────────────────────

    def action_focus_input(self) -> None:
        """Return focus to the command bar (Escape)."""
        self.query_one("#command-input", Input).focus()

    def action_focus_conversation(self) -> None:
        """Focus the inner RichLog so arrow keys / PgUp/PgDn scroll it."""
        try:
            self.query_one("#conversation-log", RichLog).focus()
            self.notify("Focused Conversation Panel", title="Navigation")
        except Exception:
            pass

    def action_focus_graph(self) -> None:
        try:
            self.query_one("#graph-panel").focus()
            self.notify("Focused Graph Panel", title="Navigation")
        except Exception:
            pass

    def action_focus_tasks(self) -> None:
        """Focus the inner DataTable so arrow keys scroll it."""
        try:
            self.query_one("#tasks-table", DataTable).focus()
            self.notify("Focused Tasks Panel", title="Navigation")
        except Exception:
            pass

    def action_focus_logs(self) -> None:
        """Focus the tasks and logs panel."""
        try:
            self.query_one("#tasks-table", DataTable).focus()
            self.notify("Focused Logs / Tasks Panel", title="Navigation")
        except Exception:
            pass

