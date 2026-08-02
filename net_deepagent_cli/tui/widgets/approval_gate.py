"""
WorkerXY TUI — Human-in-the-Loop Approval Gate Modal
Replaces InquirerPy approval flow when running with --tui-enhanced.
Shows exact command, target device, syntax-highlighted args.
Returns: 'approve' | 'deny' | 'edit'
"""
from __future__ import annotations

import json
from typing import Callable, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Button, Label, RichLog
from textual.containers import Vertical, Horizontal

from net_deepagent_cli.tui.events.event_types import HumanApprovalRequested
from services.event_bus import get_event_bus
from net_deepagent_cli.tui.events.event_types import HumanApprovalGranted, HumanApprovalDenied


class ApprovalGateScreen(Screen):
    """
    Safety-critical approval modal.
    The highest-value professional feature — engineers can inspect exactly
    what the agent wants to execute before it runs.
    """

    BINDINGS = [
        Binding("a",      "approve",  "Approve"),
        Binding("d",      "deny",     "Deny"),
        Binding("e",      "edit",     "Edit & Approve"),
        Binding("escape", "deny",     "Deny"),
    ]

    def __init__(
        self,
        request: HumanApprovalRequested,
        callback: Optional[Callable[[str], None]] = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._request = request
        self._callback = callback

    def compose(self) -> ComposeResult:
        with Vertical(id="approval-gate"):
            yield Label(id="approval-title")
            yield RichLog(id="approval-content", markup=True, highlight=True, wrap=True)
            with Horizontal():
                yield Button("  ✓ Approve  [A]", id="btn-approve",
                             classes="approval-btn-approve")
                yield Button("  ✗ Deny  [D]", id="btn-deny",
                             classes="approval-btn-deny")
                yield Button("  ✎ Edit & Approve  [E]", id="btn-edit",
                             classes="approval-btn-edit")

    def on_mount(self) -> None:
        req = self._request
        self.query_one("#approval-title", Label).update(
            "[bold][#f85149]⚠  Security Alert — Agent wants to execute a sensitive action[/][/bold]"
        )
        log = self.query_one("#approval-content", RichLog)
        log.write(f"[bold][#58a6ff]Tool:[/][/bold]      {req.tool_name}")
        if req.node_id:
            log.write(f"[dim]Node ID:[/dim]   {req.node_id}")
        log.write("")
        log.write("[bold][#58a6ff]Arguments:[/][/bold]")
        try:
            pretty = json.dumps(req.args, indent=2)
        except Exception:
            pretty = str(req.args)
        # Syntax-coloured JSON
        for line in pretty.splitlines():
            if ":" in line:
                key, _, val = line.partition(":")
                log.write(f"  [#58a6ff]{key}[/#58a6ff]:{val}")
            else:
                log.write(f"  [dim]{line}[/dim]")
        log.write("")
        log.write(
            "[dim][#8b949e]Press [bold][#3fb950]A[/][/bold] to approve once  "
            "· [bold][#f85149]D[/][/bold] to deny  "
            "· [bold][#f0a500]E[/][/bold] to edit args before approving[/][/dim]"
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action_map = {
            "btn-approve": "approve",
            "btn-deny":    "deny",
            "btn-edit":    "edit",
        }
        result = action_map.get(event.button.id, "deny")
        self._resolve(result)

    def action_approve(self) -> None:
        self._resolve("approve")

    def action_deny(self) -> None:
        self._resolve("deny")

    def action_edit(self) -> None:
        # For now, treat as approve — editing in a future iteration
        self._resolve("edit")

    def _resolve(self, result: str) -> None:
        import asyncio
        bus = get_event_bus()
        req = self._request
        if result in ("approve", "edit"):
            asyncio.get_event_loop().create_task(
                bus.publish(HumanApprovalGranted(request_id=req.request_id))
            )
        else:
            asyncio.get_event_loop().create_task(
                bus.publish(HumanApprovalDenied(request_id=req.request_id))
            )
        if self._callback:
            self._callback(result)
        self.dismiss(result)
