"""
Tests for Automata TUI Integration — AutomataScreen, slash command routing, and task operations.
"""
import pytest
import asyncio
from unittest.mock import MagicMock, AsyncMock
from pathlib import Path

from net_deepagent_cli.automata import AutomataManager
from net_deepagent_cli.tui.app import WorkerXYApp
from net_deepagent_cli.tui.screens.automata import AutomataScreen, LogViewModal
from net_deepagent_cli.tui.screens.dashboard import DashboardScreen


@pytest.fixture
def mock_automata_manager(tmp_path):
    agent = MagicMock()
    manager = AutomataManager("test_agent", agent)
    manager.config_dir = tmp_path
    manager.tasks_file = tmp_path / "automata.json"
    manager.logs_dir = tmp_path / "automata_results"
    manager.logs_dir.mkdir(parents=True, exist_ok=True)
    return manager


@pytest.mark.asyncio
async def test_worker_xy_app_with_automata_manager(mock_automata_manager):
    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    assert app.automata_manager == mock_automata_manager


@pytest.mark.asyncio
async def test_automata_screen_mounting_and_tasks_refresh(mock_automata_manager):
    # Add a dummy task
    task_id = mock_automata_manager.add_task("check ping every 10s", interval_seconds=10)
    
    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    async with app.run_test() as pilot:
        app.push_screen(AutomataScreen())
        await pilot.pause()

        screen = app.screen
        assert isinstance(screen, AutomataScreen)
        
        table = screen.query_one("#automata-table")
        assert table.row_count == 1


@pytest.mark.asyncio
async def test_automata_screen_actions(mock_automata_manager):
    task_id = mock_automata_manager.add_task("test task every 5s", interval_seconds=5)
    
    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    async with app.run_test() as pilot:
        app.push_screen(AutomataScreen())
        await pilot.pause()

        screen = app.screen
        
        # Test stop selected task
        await screen.action_stop_selected()
        assert mock_automata_manager.tasks[task_id]["enabled"] is False

        # Test resume selected task
        await screen.action_resume_selected()
        assert mock_automata_manager.tasks[task_id]["enabled"] is True

        # Test remove selected task
        await screen.action_remove_selected()
        assert task_id not in mock_automata_manager.tasks


@pytest.mark.asyncio
async def test_automata_command_input_submission(mock_automata_manager):
    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    async with app.run_test() as pilot:
        app.push_screen(AutomataScreen())
        await pilot.pause()

        screen = app.screen
        inp = screen.query_one("#automata-input")
        
        # Submit an add command
        inp.value = "add check status every 15s"
        await pilot.press("enter")
        await pilot.pause()

        tasks = mock_automata_manager.list_tasks()
        assert len(tasks) == 1
        assert tasks[0]["interval_seconds"] == 15
        assert "check status" in tasks[0]["prompt"]


@pytest.mark.asyncio
async def test_dashboard_slash_automata_command(mock_automata_manager):
    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    async with app.run_test() as pilot:
        await pilot.pause()
        
        cmd_inp = app.screen.query_one("#command-input")
        cmd_inp.value = "/automata"
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, AutomataScreen)


@pytest.mark.asyncio
async def test_log_view_modal(mock_automata_manager):
    # Save a mock task result
    task_id = mock_automata_manager.add_task("check ping every 10s", interval_seconds=10)
    log_file_path = mock_automata_manager.save_task_result(task_id, "Ping successful. Latency 5ms.")

    app = WorkerXYApp(agent=MagicMock(), automata_manager=mock_automata_manager)
    async with app.run_test() as pilot:
        app.push_screen(AutomataScreen())
        await pilot.pause()

        screen = app.screen
        screen.action_view_logs_selected()
        await pilot.pause()

        assert isinstance(app.screen, LogViewModal)
        assert "Ping successful" in app.screen.content
