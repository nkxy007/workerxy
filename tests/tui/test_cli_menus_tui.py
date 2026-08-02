"""
Tests for TUI CLI Menus — AgentsScreen (/agents), ContextScreen (/context), and MiddlewaresScreen (/middlewares).
"""
import pytest
import asyncio
from unittest.mock import MagicMock
from pathlib import Path

from net_deepagent_cli.tui.app import WorkerXYApp
from net_deepagent_cli.tui.screens.agents import AgentsScreen
from net_deepagent_cli.tui.screens.context import ContextScreen
from net_deepagent_cli.tui.screens.middlewares import MiddlewaresScreen
from net_deepagent_cli.tui.services.ui_state import get_ui_state


@pytest.fixture
def mock_agent():
    agent = MagicMock()
    agent.agent_name = "test_agent"
    middleware = MagicMock()
    middleware.remote_agents = {"dns_agent": "http://localhost:8003"}
    agent.a2a_middleware = middleware
    return agent


# ──────────────────────────────────────────────────────────────────────────────
# /agents Tests
# ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_agents_screen_mounting(mock_agent):
    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        app.push_screen(AgentsScreen())
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, AgentsScreen)
        tbl = screen.query_one("#agents-table")
        assert tbl is not None


@pytest.mark.asyncio
async def test_dashboard_slash_agents_command(mock_agent):
    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        await pilot.pause()

        cmd_inp = app.screen.query_one("#command-input")
        cmd_inp.value = "/agents"
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, AgentsScreen)


# ──────────────────────────────────────────────────────────────────────────────
# /context Tests
# ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_context_screen_analysis(mock_agent):
    state = get_ui_state()
    state.conversation = [
        {"role": "user", "content": "Hello agent, check network status"},
        {"role": "assistant", "content": "Checking network status now..."},
        {"role": "system", "content": "System prompt initial state"},
    ]

    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        app.push_screen(ContextScreen())
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, ContextScreen)

        tbl = screen.query_one("#context-table")
        assert tbl.row_count > 0


@pytest.mark.asyncio
async def test_dashboard_slash_context_command(mock_agent):
    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        await pilot.pause()

        cmd_inp = app.screen.query_one("#command-input")
        cmd_inp.value = "/context"
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, ContextScreen)


# ──────────────────────────────────────────────────────────────────────────────
# /middlewares Tests
# ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_middlewares_screen_toggle(mock_agent, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        app.push_screen(MiddlewaresScreen())
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, MiddlewaresScreen)

        tbl = screen.query_one("#middlewares-table")
        assert tbl.row_count > 0

        # Toggle first middleware
        screen.action_toggle_selected()
        await pilot.pause()

        manager = screen.manager
        assert manager is not None


@pytest.mark.asyncio
async def test_dashboard_slash_middlewares_command(mock_agent, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        await pilot.pause()

        cmd_inp = app.screen.query_one("#command-input")
        cmd_inp.value = "/middlewares"
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, MiddlewaresScreen)


@pytest.mark.asyncio
async def test_command_palette_arrow_navigation(mock_agent):
    from net_deepagent_cli.tui.widgets.command_palette import CommandPaletteScreen
    app = WorkerXYApp(agent=mock_agent)
    async with app.run_test() as pilot:
        app.push_screen(CommandPaletteScreen())
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, CommandPaletteScreen)

        # Press down arrow multiple times
        await pilot.press("down")
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()

        lv = screen.query_one("#palette-list")
        assert lv.index == 2
