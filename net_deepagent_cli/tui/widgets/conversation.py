"""
WorkerXY TUI — Conversation Panel Widget
Displays user requests, assistant responses, planning messages, task launches.
Not a simple chat window — styled to show the full operational context.
"""
from __future__ import annotations

from rich.markdown import Markdown
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import RichLog

from net_deepagent_cli.tui.services.ui_state import get_ui_state, normalize_content


_ROLE_STYLE = {
    "user":      ("[bold][#58a6ff]▶ You[/][/bold]",      "#e6edf3"),
    "assistant": ("[bold][#3fb950]◈ WorkerXY[/][/bold]", "#e6edf3"),
    "system":    ("[dim][#f0a500]● System[/][/dim]",      "#8b949e"),
}


class ConversationPanel(Widget):
    """Scrollable conversation + operational status stream."""

    DEFAULT_CSS = """
    ConversationPanel {
        height: 1fr;
        overflow: hidden;
    }
    ConversationPanel RichLog {
        height: 1fr;
    }
    """

    def compose(self) -> ComposeResult:
        log = RichLog(
            id="conversation-log",
            highlight=True,
            markup=True,
            wrap=True,
            auto_scroll=False,  # We manage scrolling ourselves for smart follow
        )
        log.border_title = "  Conversation  "
        yield log

    def on_mount(self) -> None:
        state = get_ui_state()
        state.register_change_callback(self._refresh_from_state)
        # Render existing messages (e.g. when TUI is opened mid-session)
        self._full_render()

    def _is_at_bottom(self, log: RichLog) -> bool:
        """Returns True if the user is within 3 lines of the bottom."""
        virtual_height = log.virtual_size.height
        visible_height = log.size.height
        if virtual_height <= visible_height:
            return True  # Content fits on screen, always at bottom
        return log.scroll_y >= (virtual_height - visible_height - 3)

    def _full_render(self) -> None:
        log = self.query_one("#conversation-log", RichLog)
        log.clear()
        state = get_ui_state()
        for msg in state.conversation:
            self._render_message(log, msg, force_scroll=False)
        self._rendered_count = len(state.conversation)
        # Always scroll to end on initial render
        log.scroll_end(animate=False)

    def _render_message(self, log: RichLog, msg: dict, force_scroll: bool = False) -> None:
        role = msg.get("role", "system")
        content = normalize_content(msg.get("content", ""))
        prefix, _ = _ROLE_STYLE.get(role, _ROLE_STYLE["system"])

        # Capture whether user is at the bottom BEFORE we write
        at_bottom = force_scroll or self._is_at_bottom(log)

        log.write(f"{prefix}", scroll_end=False)
        if role == "assistant" and content:
            try:
                log.write(Markdown(content), scroll_end=False)
            except Exception:
                log.write(f"  {content}", scroll_end=False)
        else:
            log.write(f"  {content}", scroll_end=False)
        log.write("", scroll_end=False)  # blank line separator

        # Only scroll down if the user was already following the bottom
        if at_bottom:
            log.scroll_end(animate=False)

    def _refresh_from_state(self) -> None:
        """Called when UIState changes — append only new messages."""
        state = get_ui_state()
        log = self.query_one("#conversation-log", RichLog)
        if not hasattr(self, "_rendered_count"):
            self._rendered_count = 0
        if len(state.conversation) < self._rendered_count:
            self._full_render()
            return
        new_msgs = state.conversation[self._rendered_count:]
        for msg in new_msgs:
            self._render_message(log, msg)
        self._rendered_count = len(state.conversation)
