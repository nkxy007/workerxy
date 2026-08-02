"""
WorkerXY TUI — Main Textual Application
Entry point when --tui-enhanced flag is used.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional, Any

from textual.app import App
from textual.binding import Binding
from textual import work

from net_deepagent_cli.tui.screens.dashboard import DashboardScreen
from net_deepagent_cli.tui.widgets.command_palette import CommandPaletteScreen
from net_deepagent_cli.tui.bindings import BINDINGS as GLOBAL_BINDINGS

_CSS_PATH = Path(__file__).parent / "themes" / "default.tcss"


class WorkerXYApp(App):
    """
    WorkerXY Next-Gen TUI Application.
    Mounts the dashboard and handles global keyboard actions.
    """

    CSS = _CSS_PATH.read_text()
    TITLE = "WorkerXY DeepAgent"
    SUB_TITLE = "Next-Gen Operational Cockpit"
    BINDINGS = GLOBAL_BINDINGS

    def __init__(
        self,
        agent: Optional[Any] = None,
        automata_manager: Optional[Any] = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.agent = agent
        self.automata_manager = automata_manager
        
        # Initialize the TaskManager for async LLM tracking
        from net_deepagent_cli.tui.services.task_manager import TaskManager
        self.task_manager = TaskManager()

    def on_mount(self) -> None:
        self.push_screen(DashboardScreen())

    # ──────────────────────────────────────────────────────────────────────────
    # Global actions
    # ──────────────────────────────────────────────────────────────────────────

    def action_automata(self) -> None:
        """Open the Automata Task Control Center modal screen."""
        from net_deepagent_cli.tui.screens.automata import AutomataScreen
        self.push_screen(AutomataScreen())

    def action_agents(self) -> None:
        """Open the Agent-to-Agent (A2A) Registry modal screen."""
        from net_deepagent_cli.tui.screens.agents import AgentsScreen
        self.push_screen(AgentsScreen())

    def action_context(self) -> None:
        """Open the Context Depth & Token Analytics modal screen."""
        from net_deepagent_cli.tui.screens.context import ContextScreen
        self.push_screen(ContextScreen())

    def action_middlewares(self) -> None:
        """Open the Custom Middleware Manager modal screen."""
        from net_deepagent_cli.tui.screens.middlewares import MiddlewaresScreen
        self.push_screen(MiddlewaresScreen())

    def action_command_palette(self) -> None:
        """Open the command palette overlay."""
        def handle_result(result: str | None) -> None:
            if result:
                screen = self.screen
                if hasattr(screen, "populate_command_input"):
                    screen.populate_command_input(result)
                elif hasattr(screen, "_dispatch_input"):
                    import asyncio
                    asyncio.create_task(screen._dispatch_input(result))

        self.push_screen(CommandPaletteScreen(), callback=handle_result)

    def action_quit(self) -> None:
        self.exit()

    def action_help(self) -> None:
        self.notify(
            "Ctrl+P: Palette  │  1-4: Focus panels  │  "
            "j/k: Navigate graph  │  Enter: Inspect node  │  "
            "A/D/E: Approve/Deny/Edit  │  q: Quit",
            title="WorkerXY TUI — Keyboard Help",
            timeout=8,
        )

    def action_focus_next(self) -> None:
        self.screen.focus_next()

    def action_focus_previous(self) -> None:
        self.screen.focus_previous()

    def action_focus_conversation(self) -> None:
        if hasattr(self.screen, "action_focus_conversation"):
            self.screen.action_focus_conversation()

    def action_focus_graph(self) -> None:
        if hasattr(self.screen, "action_focus_graph"):
            self.screen.action_focus_graph()

    def action_focus_tasks(self) -> None:
        if hasattr(self.screen, "action_focus_tasks"):
            self.screen.action_focus_tasks()

    def action_focus_logs(self) -> None:
        if hasattr(self.screen, "action_focus_logs"):
            self.screen.action_focus_logs()

    def action_focus_input(self) -> None:
        """Return focus to the command input (Esc from any pane)."""
        if hasattr(self.screen, "action_focus_input"):
            self.screen.action_focus_input()
