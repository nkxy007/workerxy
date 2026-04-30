"""
test_automata_list_colors.py
----------------------------
Validates that the `/automata list` table uses high-visibility column styles.

Does NOT require a live agent or MCP server.

Run with:
    conda run -n test_langchain_env python -m pytest tests/test_automata_list_colors.py -v
"""

import sys
import asyncio
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch

# Add project root to sys.path so imports resolve
sys.path.insert(0, str(Path(__file__).parent.parent))

from net_deepagent_cli.automata import process_automata_command


# ---------------------------------------------------------------------------
# Expected column styles (high-visibility palette)
# ---------------------------------------------------------------------------
EXPECTED_STYLES = {
    "ID": "bold cyan",
    "Prompt": "bright_white",
    "Interval": "bright_green",
    "End Time": "bright_cyan",
    "Last Run": "bright_yellow",
    "Status": "bold bright_magenta",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mock_manager(tasks=None):
    """Return a mock AutomataManager with a populated task list."""
    mgr = MagicMock()
    mgr.list_tasks.return_value = tasks or [
        {
            "id": "test0001",
            "prompt": "check interface status",
            "interval_seconds": 300,
            "end_time": None,
            "last_run": "Never",
            "enabled": True,
            "last_status": "success",
        }
    ]
    return mgr


def _make_mock_ui():
    """Return a mock UI object that captures the Rich Table."""
    ui = MagicMock()
    ui.console = MagicMock()
    return ui


# ---------------------------------------------------------------------------
# Test: Column styles match the high-visibility palette
# ---------------------------------------------------------------------------

def test_list_table_uses_bright_column_styles():
    """Ensure each column in the list table has the expected bright style."""
    mgr = _make_mock_manager()
    ui = _make_mock_ui()

    # process_automata_command is async, run it synchronously
    asyncio.get_event_loop().run_until_complete(
        process_automata_command(mgr, "list", ui)
    )

    # The Table object is the first positional arg to console.print()
    ui.console.print.assert_called_once()
    table = ui.console.print.call_args[0][0]

    # Build a {header: style} mapping from the table's columns
    actual_styles = {}
    for col in table.columns:
        # Rich stores style as a Style object; str() gives us the string form
        actual_styles[col.header] = str(col.style)

    for header, expected_style in EXPECTED_STYLES.items():
        assert header in actual_styles, f"Missing column: {header}"
        assert actual_styles[header] == expected_style, (
            f"Column '{header}': expected style '{expected_style}', "
            f"got '{actual_styles[header]}'"
        )

    print("[PASS] test_list_table_uses_bright_column_styles")


# ---------------------------------------------------------------------------
# Test: Empty task list does NOT produce a table
# ---------------------------------------------------------------------------

def test_list_empty_no_table():
    """When there are no tasks, a dim message is printed instead of a table."""
    mgr = MagicMock()
    mgr.list_tasks.return_value = []
    ui = _make_mock_ui()

    asyncio.get_event_loop().run_until_complete(
        process_automata_command(mgr, "list", ui)
    )

    ui.console.print.assert_called_once()
    printed_arg = ui.console.print.call_args[0][0]
    # Rich markup string, not a Table object
    from rich.table import Table
    assert not isinstance(printed_arg, Table), "Expected dim message, not a Table"
    assert "No tasks" in printed_arg


# ---------------------------------------------------------------------------
# Test: list brief truncates long prompts to 100 chars
# ---------------------------------------------------------------------------

def test_list_brief_truncates_prompt():
    """list brief should truncate prompts longer than 100 characters."""
    long_prompt = "A" * 200
    short_prompt = "short task"
    mgr = _make_mock_manager(tasks=[
        {
            "id": "long0001",
            "prompt": long_prompt,
            "interval_seconds": 60,
            "end_time": None,
            "last_run": "Never",
            "enabled": True,
            "last_status": "success",
        },
        {
            "id": "shrt0002",
            "prompt": short_prompt,
            "interval_seconds": 120,
            "end_time": None,
            "last_run": "Never",
            "enabled": True,
            "last_status": "success",
        },
    ])
    ui = _make_mock_ui()

    asyncio.get_event_loop().run_until_complete(
        process_automata_command(mgr, "list brief", ui)
    )

    ui.console.print.assert_called_once()
    table = ui.console.print.call_args[0][0]

    # Extract prompt column values from the rendered rows
    prompt_col_idx = next(
        i for i, col in enumerate(table.columns) if col.header == "Prompt"
    )
    rows = [[cell for cell in col._cells] for col in table.columns]
    prompt_cells = rows[prompt_col_idx]

    # Long prompt should be truncated to 100 chars + ellipsis
    assert len(prompt_cells[0]) == 101, (
        f"Expected 101 chars (100 + …), got {len(prompt_cells[0])}"
    )
    assert prompt_cells[0].endswith("\u2026"), "Truncated prompt should end with …"

    # Short prompt should be unchanged
    assert prompt_cells[1] == short_prompt


def test_list_full_does_not_truncate():
    """Plain list (no brief) should NOT truncate long prompts."""
    long_prompt = "B" * 200
    mgr = _make_mock_manager(tasks=[
        {
            "id": "full0001",
            "prompt": long_prompt,
            "interval_seconds": 60,
            "end_time": None,
            "last_run": "Never",
            "enabled": True,
            "last_status": "success",
        },
    ])
    ui = _make_mock_ui()

    asyncio.get_event_loop().run_until_complete(
        process_automata_command(mgr, "list", ui)
    )

    table = ui.console.print.call_args[0][0]
    prompt_col_idx = next(
        i for i, col in enumerate(table.columns) if col.header == "Prompt"
    )
    rows = [[cell for cell in col._cells] for col in table.columns]
    prompt_cells = rows[prompt_col_idx]

    assert prompt_cells[0] == long_prompt, "Full list should not truncate"


# ---------------------------------------------------------------------------
# Test: Tab-completion offers 'brief' after typing 'list ' (automata mode)
# ---------------------------------------------------------------------------

def test_list_brief_tab_completion():
    """HierarchicalCompleter should suggest 'brief' after 'list ' (2-level, automata mode)."""
    from prompt_toolkit.document import Document
    from prompt_toolkit.completion import CompleteEvent
    from net_deepagent_cli.ui import HierarchicalCompleter

    # Replicate the automata-mode structure from handle_automata_ui
    structure = {
        "list": {
            "desc": "List all scheduled tasks",
            "subs": {
                "brief": "List tasks (truncated prompts)"
            }
        },
        "add": {"desc": "Add a new background task"},
    }

    completer = HierarchicalCompleter(structure)

    # Simulate user having typed "list " (with trailing space)
    doc = Document("list ", cursor_position=5)
    completions = list(completer.get_completions(doc, CompleteEvent()))

    texts = [c.text for c in completions]
    assert "brief" in texts, f"Expected 'brief' in completions, got: {texts}"


# ---------------------------------------------------------------------------
# Test: Tab-completion offers 'brief' after '/automata list ' (main CLI)
# ---------------------------------------------------------------------------

def test_automata_list_brief_3level_completion():
    """HierarchicalCompleter should suggest 'brief' after '/automata list ' (3-level, main CLI)."""
    from prompt_toolkit.document import Document
    from prompt_toolkit.completion import CompleteEvent
    from net_deepagent_cli.ui import HierarchicalCompleter

    # Replicate the main CLI COMMAND_STRUCTURE for /automata
    structure = {
        "/automata": {
            "desc": "Manage background tasks",
            "subs": {
                "list": {
                    "desc": "List all scheduled tasks",
                    "subs": {
                        "brief": "List tasks (truncated prompts)"
                    }
                },
                "add": "Add a new background task",
            }
        },
    }

    completer = HierarchicalCompleter(structure)

    # Simulate user having typed "/automata list " (with trailing space)
    doc = Document("/automata list ", cursor_position=15)
    completions = list(completer.get_completions(doc, CompleteEvent()))

    texts = [c.text for c in completions]
    assert "brief" in texts, f"Expected 'brief' in completions, got: {texts}"

    # Also test partial typing: "/automata list br"
    doc2 = Document("/automata list br", cursor_position=17)
    completions2 = list(completer.get_completions(doc2, CompleteEvent()))

    texts2 = [c.text for c in completions2]
    assert "brief" in texts2, f"Expected 'brief' in partial completions, got: {texts2}"


# ---------------------------------------------------------------------------
# Run directly
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    test_list_table_uses_bright_column_styles()
    test_list_empty_no_table()
    test_list_brief_truncates_prompt()
    test_list_full_does_not_truncate()
    test_list_brief_tab_completion()
    test_automata_list_brief_3level_completion()
    print("\n✅ All automata list color tests passed!")

