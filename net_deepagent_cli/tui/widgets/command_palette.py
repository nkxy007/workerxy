"""
WorkerXY TUI — Command Palette Widget
VSCode-style fuzzy command search triggered by Ctrl+P or '/'.
Merges existing COMMAND_STRUCTURE from legacy ui.py with new TUI commands.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import Input, ListView, ListItem, Label
from textual.containers import Vertical, Horizontal
from textual import on


# ─── Merged command catalogue ─────────────────────────────────────────────────
COMMANDS: list[dict] = [
    # Legacy commands
    {"cmd": "/help",            "desc": "Show available commands"},
    {"cmd": "/clear",           "desc": "Clear conversation history"},
    {"cmd": "/save",            "desc": "Save current context to session"},
    {"cmd": "/resume",          "desc": "Resume a saved session"},
    {"cmd": "/sessions",        "desc": "List all saved sessions"},
    {"cmd": "/tokens",          "desc": "Show token usage"},
    {"cmd": "/context",         "desc": "Analyze current context"},
    {"cmd": "/skills list",     "desc": "List available skills"},
    {"cmd": "/skills add",      "desc": "Create skill from document"},
    {"cmd": "/skills update",   "desc": "Update skill from context or doc"},
    {"cmd": "/agents",          "desc": "Open A2A agent control center"},
    {"cmd": "/agents list",     "desc": "List registered A2A agents"},
    {"cmd": "/agents add",      "desc": "Add A2A agent"},
    {"cmd": "/automata",        "desc": "Open Automata task control center"},
    {"cmd": "/automata list",   "desc": "List background tasks"},
    {"cmd": "/automata add",    "desc": "Add background task"},
    {"cmd": "/automata stop",   "desc": "Stop background task by ID"},
    {"cmd": "/memory",          "desc": "Show current agent memory"},
    {"cmd": "/session new",     "desc": "Start a new session"},
    {"cmd": "/middlewares",     "desc": "Manage custom middlewares"},
    {"cmd": "/bootup",          "desc": "Wake up the agent"},
    {"cmd": "/exit",            "desc": "Exit the CLI"},
    # New TUI commands
    {"cmd": "/graph",           "desc": "Focus the live agent graph panel"},
    {"cmd": "/tasks",           "desc": "Focus the tasks panel"},
    {"cmd": "/logs",            "desc": "Focus the log panel"},
    {"cmd": "/logs filter",     "desc": "Filter logs by keyword"},
    {"cmd": "/metrics",         "desc": "Show session metrics summary"},
    {"cmd": "/settings",        "desc": "Open settings screen"},
    {"cmd": "/replay",          "desc": "Open session replay screen"},
    {"cmd": "/export trace",    "desc": "Export trace to episodic memory"},
    {"cmd": "/models",          "desc": "Show connected models"},
    {"cmd": "/config",          "desc": "Open configuration"},
    {"cmd": "/quit",            "desc": "Quit WorkerXY TUI"},
]


def _fuzzy_score(query: str, candidate: str) -> float:
    """Returns a score 0-1 for how well query matches candidate."""
    q = query.lower()
    c = candidate.lower()
    if q in c:
        return 1.0 - (c.index(q) / len(c))
    return SequenceMatcher(None, q, c).ratio()


class CommandPaletteScreen(ModalScreen[str]):
    """
    Fuzzy command search overlay.
    Dismissed on Escape or when a command is selected (Enter).
    Returns the selected command string (or None) via self.dismiss().
    """

    BINDINGS = [
        Binding("escape",   "dismiss_palette", "Close",     priority=True),
        Binding("up",       "move_up",         "Move up",   priority=True),
        Binding("down",     "move_down",       "Move down", priority=True),
        Binding("pageup",   "page_up",         "Page up",   priority=True),
        Binding("pagedown", "page_down",       "Page down", priority=True),
        Binding("enter",    "select",          "Select",    priority=True),
    ]

    DEFAULT_CSS = """
    CommandPaletteScreen {
        align: center middle;
        background: rgba(0, 0, 0, 0.6);
    }

    #palette-overlay {
        width: 84;
        height: 22;
        background: $panel;
        border: round $accent;
        padding: 1;
    }

    #palette-input {
        height: 3;
        margin-bottom: 1;
    }

    #palette-list {
        height: 1fr;
        overflow-y: auto;
    }

    #palette-legend {
        height: 1;
        margin-top: 1;
        text-align: center;
    }

    .palette-item-row {
        height: 1;
        width: 100%;
    }

    .palette-cmd {
        width: 26;
        text-style: bold;
        color: #58a6ff;
    }

    .palette-desc {
        width: 1fr;
        color: #8b949e;
    }
    """

    def __init__(self, initial: str = "", **kwargs) -> None:
        super().__init__(**kwargs)
        self._initial = initial
        self._results: list[dict] = list(COMMANDS)

    def compose(self) -> ComposeResult:
        with Vertical(id="palette-overlay"):
            yield Input(
                placeholder=" Type a command or search…",
                id="palette-input",
                value=self._initial,
            )
            yield ListView(id="palette-list")
            yield Label(
                "[bold #58a6ff]↓ / ↑[/] Navigate list   │   "
                "[bold #3fb950]Enter[/] Select   │   "
                "[bold #f85149]Esc[/] Close",
                id="palette-legend"
            )

    def on_mount(self) -> None:
        self._render_list(COMMANDS)
        self.query_one("#palette-input", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        query = event.value.strip()
        if not query:
            filtered = COMMANDS
        else:
            scored = [
                (c, max(_fuzzy_score(query, c["cmd"]),
                        _fuzzy_score(query, c["desc"])))
                for c in COMMANDS
            ]
            filtered = [c for c, s in sorted(scored, key=lambda x: -x[1]) if s > 0.3]
        self._results = filtered
        self._render_list(filtered)

    def _render_list(self, items: list[dict]) -> None:
        lv = self.query_one("#palette-list", ListView)
        lv.clear()
        for item in items:
            lv.append(
                ListItem(
                    Horizontal(
                        Label(item['cmd'], classes="palette-cmd"),
                        Label(item['desc'], classes="palette-desc"),
                        classes="palette-item-row"
                    )
                )
            )
        if items:
            lv.index = 0

    @on(Input.Submitted, "#palette-input")
    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.action_select()

    @on(ListView.Selected, "#palette-list")
    def on_list_selected(self, event: ListView.Selected) -> None:
        self.action_select()

    def action_select(self) -> None:
        lv = self.query_one("#palette-list", ListView)
        idx = lv.index
        if idx is not None and 0 <= idx < len(self._results):
            self.dismiss(self._results[idx]["cmd"])
        else:
            val = self.query_one("#palette-input", Input).value.strip()
            self.dismiss(val if val else None)

    def action_move_up(self) -> None:
        lv = self.query_one("#palette-list", ListView)
        if lv.index is not None and lv.index > 0:
            lv.index -= 1
            if 0 <= lv.index < len(lv.children):
                lv.scroll_to_widget(lv.children[lv.index])

    def action_move_down(self) -> None:
        lv = self.query_one("#palette-list", ListView)
        if lv.index is not None and lv.index < len(self._results) - 1:
            lv.index += 1
            if 0 <= lv.index < len(lv.children):
                lv.scroll_to_widget(lv.children[lv.index])

    def action_page_up(self) -> None:
        lv = self.query_one("#palette-list", ListView)
        if lv.index is not None:
            lv.index = max(0, lv.index - 5)
            if 0 <= lv.index < len(lv.children):
                lv.scroll_to_widget(lv.children[lv.index])

    def action_page_down(self) -> None:
        lv = self.query_one("#palette-list", ListView)
        if lv.index is not None:
            lv.index = min(len(self._results) - 1, lv.index + 5)
            if 0 <= lv.index < len(lv.children):
                lv.scroll_to_widget(lv.children[lv.index])

    def action_dismiss_palette(self) -> None:
        self.dismiss(None)
