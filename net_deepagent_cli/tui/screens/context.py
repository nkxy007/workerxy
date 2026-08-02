"""
WorkerXY TUI — Context Analytics Screen
Opens when typing /context or selecting Context Analysis from command palette.
Displays current conversation message composition, token depth estimates, and context health.
"""
from __future__ import annotations

from typing import Optional, Any
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Button, Label, RichLog, Footer
from textual.containers import Vertical, Horizontal
from textual.binding import Binding

from net_deepagent_cli.tui.services.ui_state import get_ui_state


class ContextScreen(Screen):
    """Full-screen modal for analyzing session context depth and composition."""

    BINDINGS = [
        Binding("escape", "dismiss", "Close Window"),
        Binding("r",      "refresh_context", "Refresh Analysis"),
    ]

    DEFAULT_CSS = """
    ContextScreen {
        background: $surface;
    }

    #context-modal {
        padding: 1 2;
        height: 100%;
        width: 100%;
    }

    #context-title {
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

    #context-table {
        height: 1fr;
        border: round $primary;
    }

    #context-summary-container {
        height: 8;
        border: round $accent;
        margin-top: 1;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="context-modal"):
            yield Label(
                "[bold][#58a6ff]── Context Depth & Token Analytics ───────────────────────────────────[/][/bold]",
                id="context-title"
            )

            # Prominent Action Menu Bar
            with Horizontal(id="action-menu-bar"):
                yield Button(" \\[r\\] Refresh Analysis ", id="btn-refresh", variant="primary", classes="menu-btn")
                yield Button(" \\[Esc\\] Close ", id="btn-close", variant="default", classes="menu-btn")

            # Main Context Breakdown Table
            tbl = DataTable(id="context-table", cursor_type="row")
            tbl.border_title = " Message Breakdown & Token Depth "
            tbl.add_columns("Message Role", "Count", "Characters", "Estimated Tokens", "Share %")
            yield tbl

            # Summary Panel
            with Vertical(id="context-summary-container"):
                yield RichLog(id="context-summary-log", wrap=True, highlight=True, markup=True)

            yield Footer()

    def on_mount(self) -> None:
        self.analyze_context()

    def analyze_context(self) -> None:
        state = get_ui_state()
        tbl = self.query_one("#context-table", DataTable)
        log = self.query_one("#context-summary-log", RichLog)

        tbl.clear()
        log.clear()

        messages = state.conversation
        total_messages = len(messages)

        stats = {
            "user": {"count": 0, "chars": 0},
            "assistant": {"count": 0, "chars": 0},
            "tool": {"count": 0, "chars": 0},
            "system": {"count": 0, "chars": 0},
            "other": {"count": 0, "chars": 0},
        }

        for m in messages:
            role = m.get("role", "other").lower()
            if role not in stats:
                role = "other"

            content = str(m.get("content", ""))
            stats[role]["count"] += 1
            stats[role]["chars"] += len(content)

        total_chars = sum(s["chars"] for s in stats.values())
        total_est_tokens = total_chars // 4

        roles_config = [
            ("User", "green", "user"),
            ("Assistant", "yellow", "assistant"),
            ("Tool", "magenta", "tool"),
            ("System", "blue", "system"),
            ("Other", "dim", "other"),
        ]

        for label, color, key in roles_config:
            count = stats[key]["count"]
            chars = stats[key]["chars"]
            est_tokens = chars // 4
            pct = (chars / total_chars * 100) if total_chars > 0 else 0.0

            if count > 0:
                tbl.add_row(
                    f"[{color}]{label}[/{color}]",
                    str(count),
                    f"{chars:,}",
                    f"{est_tokens:,}",
                    f"{pct:.1f}%",
                    key=key,
                )

        # Render summary log
        log.write("[bold][#58a6ff]── Context Health Summary ──────────────────────────────────────────[/][/bold]")
        log.write(f"  [dim]Total Messages:[/dim]      {total_messages}")
        log.write(f"  [dim]Total Characters:[/dim]    {total_chars:,}")
        log.write(f"  [dim]Estimated Token Depth:[/dim] [bold cyan]~{total_est_tokens:,} tokens[/bold cyan] (estimation ~4 chars/token)")

        pruning_limit = 128000
        usage_ratio = total_est_tokens / pruning_limit if pruning_limit else 0
        status_style = "bold green" if usage_ratio < 0.7 else ("bold yellow" if usage_ratio < 0.85 else "bold red")

        log.write(f"  [dim]Context Window Load:[/dim]  [{status_style}]{usage_ratio*100:.1f}% of {pruning_limit:,} max tokens[/{status_style}]")

    def action_refresh_context(self) -> None:
        self.analyze_context()
        self.notify("Context analysis refreshed", severity="information")

    def action_dismiss(self) -> None:
        self.dismiss()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-refresh":
            self.action_refresh_context()
        elif event.button.id == "btn-close":
            self.action_dismiss()
