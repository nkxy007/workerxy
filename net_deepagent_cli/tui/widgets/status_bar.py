"""
WorkerXY TUI — Status Bar Widget
Top bar displaying version, models, MCP servers, CPU/RAM, tokens, cost, time.
Pill-style badges with background shading per metric category.
"""
from __future__ import annotations

import time
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Label
from textual.reactive import reactive

try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False

from net_deepagent_cli.tui.services.ui_state import get_ui_state

_VERSION = "v0.2.3"


class StatusBar(Widget):
    """
    Single-line top bar.
    Updates every second via set_interval.
    """

    DEFAULT_CSS = """
    StatusBar {
        height: 1;
        layout: horizontal;
        background: #161b22;
        border-bottom: tall #21262d;
        align: left middle;
        padding: 0 1;
    }
    """

    _tick: reactive[int] = reactive(0)

    def compose(self) -> ComposeResult:
        yield Label(id="sb-logo")
        yield Label(id="sb-models")
        yield Label(id="sb-mcp")
        yield Label(id="sb-tasks")
        yield Label(id="sb-cpu")
        yield Label(id="sb-tokens")
        yield Label(id="sb-cost")
        yield Label(id="sb-elapsed")
        yield Label(id="sb-clock")

    def on_mount(self) -> None:
        self.set_interval(1.0, self._tick_update)
        self._update_labels()

    def _tick_update(self) -> None:
        self._tick += 1
        self._update_labels()

    def _mk(self, text: str, fg: str = "#e6edf3", bg: str = "#21262d") -> str:
        """Build a pill badge. Uses [/] to safely close any open tag."""
        return f"[on {bg}][{fg}] {text} [/][/]  "

    def _update_labels(self) -> None:
        state = get_ui_state()

        # Logo — plain text, no color close issues
        self.query_one("#sb-logo", Label).update(
            "[bold][#58a6ff]WorkerXY[/][/bold] [#484f58]" + _VERSION + "[/]  [#21262d]│[/]  "
        )

        # Active tasks
        active_progs = sum(
            1 for p in state.tasks.values()
            if p.status.value == "running"
        )
        prog_fg = "#3fb950" if active_progs > 0 else "#484f58"
        prog_bg = "#0d2818" if active_progs > 0 else "#161b22"
        self.query_one("#sb-tasks", Label).update(
            self._mk(f"◉ {active_progs} prog", fg=prog_fg, bg=prog_bg)
        )

        # Nodes / errors
        err_fg = "#f85149" if state.total_error_count > 0 else "#8b949e"
        self.query_one("#sb-models", Label).update(
            self._mk(f"⬡ {state.total_node_count} nodes") +
            self._mk(f"✗ {state.total_error_count} err", fg=err_fg, bg="#1a0a00" if state.total_error_count > 0 else "#161b22")
        )

        # MCP placeholder
        self.query_one("#sb-mcp", Label).update(
            self._mk("MCP", fg="#8b949e")
        )

        # CPU / RAM
        if _HAS_PSUTIL:
            cpu = psutil.cpu_percent(interval=None)
            ram = psutil.virtual_memory().percent
            cpu_fg = "#f85149" if cpu > 80 else "#8b949e"
            self.query_one("#sb-cpu", Label).update(
                self._mk(f"CPU {cpu:.0f}%", fg=cpu_fg) +
                self._mk(f"RAM {ram:.0f}%", fg="#8b949e")
            )
        else:
            self.query_one("#sb-cpu", Label).update("")

        # Tokens
        tok = state.total_tokens
        tok_str = f"{tok:,}" if tok < 1_000_000 else f"{tok/1e6:.1f}M"
        self.query_one("#sb-tokens", Label).update(
            self._mk(f"⚡ {tok_str} tok", fg="#58a6ff", bg="#1c2e4a")
        )

        # Cost
        cost = state.total_cost
        cost_str = f"${cost:.4f}" if cost < 1.0 else f"${cost:.2f}"
        self.query_one("#sb-cost", Label).update(
            self._mk(f"$ {cost_str}", fg="#f0a500", bg="#2a1f00")
        )

        # Elapsed
        self.query_one("#sb-elapsed", Label).update(
            self._mk(f"⏱ {state.session_elapsed()}", fg="#8b949e")
        )

        # Clock
        clock = time.strftime("%H:%M:%S")
        self.query_one("#sb-clock", Label).update(
            f"[#8b949e]{clock}[/]"
        )
