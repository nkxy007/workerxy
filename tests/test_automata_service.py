"""
tests/test_automata_service.py
==============================
Tests for the Automata feature integration inside AgentService.

Run with:
    conda activate test_langchain_env
    cd /home/toffe/workspace/workerxy
    python -m pytest tests/test_automata_service.py -v

All tests use mocks — no real agent or APScheduler instance is required.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

# Ensure the package root is on the path when running from any directory
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_agent_service_singleton(packaging_test_state):
    """Reset the AgentService singleton before and after every test."""
    from services import agent_service as _module

    _module.AgentService._instance = None
    _module.AgentService._initialized = False
    yield
    instance = _module.AgentService._instance
    loop = getattr(instance, "_automata_loop", None)
    thread = getattr(instance, "_automata_thread", None)
    if loop is not None and thread is not None and thread.is_alive():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=3)
        assert not thread.is_alive(), "Automata test thread did not stop"
    _module.AgentService._instance = None
    _module.AgentService._initialized = False


@pytest.fixture()
def agent_service():
    """Return a fresh AgentService instance with heavyweight deps mocked out."""
    with (
        patch("services.agent_service.creds"),
        patch("services.agent_service.SessionManager"),
        patch("services.agent_service.FileHandler"),
        patch("services.agent_service.SessionPersistence"),
        patch("services.agent_service.A2AHTTPMiddleware"),
    ):
        from services.agent_service import AgentService

        svc = AgentService()
        # Give it a fake agent so start_automata_background does not bail
        svc.agent = MagicMock()
        return svc


@pytest.fixture()
def mock_manager():
    """A fully-configured MagicMock that pretends to be an AutomataManager."""
    mgr = MagicMock()
    mgr.list_tasks.return_value = []
    mgr.add_task.return_value = "abc12345"
    mgr.stop_task.return_value = True
    mgr.resume_task.return_value = True
    mgr.remove_task.return_value = True
    mgr.update_task_interval.return_value = True
    mgr.get_task_logs.return_value = []
    mgr.read_log.return_value = "Log file not found."
    # Async LLM parser — returns a coroutine that resolves to a dict
    async def _fake_parse(user_input):  # noqa: RUF029
        return {
            "prompt": "ping test",
            "interval_seconds": 300,
            "end_time": None,
            "run_immediately": True,
        }
    mgr.get_agent_help_for_parsing = _fake_parse
    return mgr


@pytest.fixture()
def wired_service(agent_service, mock_manager):
    """AgentService with a running background loop and mock manager already wired."""
    loop = asyncio.new_event_loop()
    agent_service.automata_manager = mock_manager
    agent_service._automata_loop = loop

    t = threading.Thread(target=loop.run_forever, daemon=True, name="test-automata-loop")
    ready = threading.Event()
    loop.call_soon(ready.set)
    t.start()
    assert ready.wait(timeout=3), "Automata test loop did not become ready"
    try:
        yield agent_service
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=3)
        assert not t.is_alive(), "Automata test loop did not stop"
        loop.close()


# ---------------------------------------------------------------------------
# 1. start_automata_background
# ---------------------------------------------------------------------------


class TestStartAutomataBackground:
    def test_wires_manager(self, agent_service, mock_manager):
        """`set_automata_manager` is called with the created manager."""
        with (
            patch("services.agent_service.AutomataManager", return_value=mock_manager),
            patch("services.agent_service.set_automata_manager") as mock_set,
            patch("services.agent_service._AUTOMATA_AVAILABLE", True),
        ):
            agent_service.start_automata_background()
            mock_set.assert_called_once_with(mock_manager)

    def test_idempotent(self, agent_service, mock_manager):
        """Calling start_automata_background twice does not spawn a second thread."""
        with (
            patch("services.agent_service.AutomataManager", return_value=mock_manager),
            patch("services.agent_service.set_automata_manager"),
            patch("services.agent_service._AUTOMATA_AVAILABLE", True),
        ):
            agent_service.start_automata_background()
            first_thread = agent_service._automata_thread
            agent_service.start_automata_background()  # second call — should no-op
            assert agent_service._automata_thread is first_thread

    def test_does_nothing_when_agent_is_none(self, agent_service):
        """If ``agent`` is None the manager must NOT be created."""
        agent_service.agent = None
        with (
            patch("services.agent_service.AutomataManager") as mock_cls,
            patch("services.agent_service._AUTOMATA_AVAILABLE", True),
        ):
            agent_service.start_automata_background()
            mock_cls.assert_not_called()
            assert agent_service.automata_manager is None

    def test_does_nothing_when_automata_unavailable(self, agent_service):
        """If the Automata imports failed, start should bail gracefully."""
        with (
            patch("services.agent_service._AUTOMATA_AVAILABLE", False),
            patch("services.agent_service.AutomataManager") as mock_cls,
        ):
            agent_service.start_automata_background()
            mock_cls.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Read-only proxy methods
# ---------------------------------------------------------------------------


class TestReadOnlyProxies:
    def test_list_tasks_empty(self, wired_service, mock_manager):
        mock_manager.list_tasks.return_value = []
        assert wired_service.automata_list_tasks() == []

    def test_list_tasks_with_data(self, wired_service, mock_manager):
        tasks = [{"id": "abc12345", "prompt": "ping test", "enabled": True}]
        mock_manager.list_tasks.return_value = tasks
        assert wired_service.automata_list_tasks() == tasks

    def test_list_tasks_forwards_optional_owner_scope(self, wired_service, mock_manager):
        wired_service.automata_list_tasks(owner="alice", is_admin=False)
        mock_manager.list_tasks.assert_called_with(owner="alice", is_admin=False)

    def test_get_logs_empty(self, wired_service, mock_manager):
        mock_manager.get_task_logs.return_value = []
        assert wired_service.automata_get_logs("abc12345") == []

    def test_read_log_not_found(self, wired_service, mock_manager):
        mock_manager.read_log.return_value = "Log file not found."
        result = wired_service.automata_read_log("nonexistent.md")
        assert "not found" in result.lower()


# ---------------------------------------------------------------------------
# 3. Mutating proxy methods (submitted to background loop)
# ---------------------------------------------------------------------------


class TestMutatingProxies:
    def test_add_task_returns_id(self, wired_service, mock_manager):
        mock_manager.add_task.return_value = "abc12345"
        result = wired_service.automata_add_task("ping test", 300)
        assert result == "abc12345"

    def test_add_task_forwards_optional_noc_attribution(self, wired_service, mock_manager):
        wired_service.automata_add_task("ping test", 300, owner="alice", session_id="session-a")
        mock_manager.add_task.assert_called_with(
            prompt="ping test", interval_seconds=300, end_time=None,
            run_immediately=True, owner="alice", session_id="session-a",
        )

    def test_stop_task_success(self, wired_service, mock_manager):
        mock_manager.stop_task.return_value = True
        assert wired_service.automata_stop_task("abc12345") is True

    def test_stop_task_not_found(self, wired_service, mock_manager):
        mock_manager.stop_task.return_value = False
        assert wired_service.automata_stop_task("unknown_id") is False

    def test_resume_task_success(self, wired_service, mock_manager):
        mock_manager.resume_task.return_value = True
        assert wired_service.automata_resume_task("abc12345") is True

    def test_remove_task_success(self, wired_service, mock_manager):
        mock_manager.remove_task.return_value = True
        assert wired_service.automata_remove_task("abc12345") is True

    def test_update_interval_success(self, wired_service, mock_manager):
        mock_manager.update_task_interval.return_value = True
        assert wired_service.automata_update_interval("abc12345", 600) is True

    def test_mutations_forward_optional_owner_scope(self, wired_service, mock_manager):
        assert wired_service.automata_stop_task("abc12345", owner="alice", is_admin=False) is True
        mock_manager.stop_task.assert_called_with("abc12345", "alice", False)


def test_automata_manager_filters_and_protects_attributed_tasks():
    from net_deepagent_cli.automata import AutomataManager

    manager = AutomataManager.__new__(AutomataManager)
    manager.tasks = {
        "alice-task": {"id": "alice-task", "owner": "alice", "enabled": True},
        "bob-task": {"id": "bob-task", "owner": "bob", "enabled": True},
        "legacy-task": {"id": "legacy-task", "enabled": True},
    }
    manager.scheduler = MagicMock()
    manager.save_tasks = MagicMock()

    assert [task["id"] for task in manager.list_tasks(owner="alice", is_admin=False)] == ["alice-task"]
    assert manager.stop_task("bob-task", owner="alice", is_admin=False) is False
    assert manager.tasks["bob-task"]["enabled"] is True
    assert manager.stop_task("alice-task", owner="alice", is_admin=False) is True
    assert manager.tasks["alice-task"]["enabled"] is False
    assert {task["id"] for task in manager.list_tasks()} == {"alice-task", "bob-task", "legacy-task"}


# ---------------------------------------------------------------------------
# 4. Methods return safe defaults when manager is not started
# ---------------------------------------------------------------------------


class TestNoManagerDefaults:
    def test_list_tasks_without_manager(self, agent_service):
        assert agent_service.automata_list_tasks() == []

    def test_add_task_without_manager(self, agent_service):
        result = agent_service.automata_add_task("ping test", 60)
        assert "Error" in result or "not started" in result.lower()

    def test_stop_task_without_manager(self, agent_service):
        assert agent_service.automata_stop_task("abc12345") is False

    def test_resume_task_without_manager(self, agent_service):
        assert agent_service.automata_resume_task("abc12345") is False

    def test_remove_task_without_manager(self, agent_service):
        assert agent_service.automata_remove_task("abc12345") is False

    def test_get_logs_without_manager(self, agent_service):
        assert agent_service.automata_get_logs("abc12345") == []

    def test_parse_nlp_without_manager(self, agent_service):
        result = agent_service.automata_parse_natural_language("ping every 5 minutes")
        assert result == {}


# ---------------------------------------------------------------------------
# 5. Thread safety — mutations run on the automata loop thread
# ---------------------------------------------------------------------------


class TestThreadSafety:
    def test_add_task_executes_on_automata_loop_thread(self, agent_service, mock_manager):
        """``automata_add_task`` must dispatch work to the background loop thread,
        not execute it on the calling (Streamlit/test) thread."""
        called_from: list[str] = []

        def _track_thread(*args, **kwargs):
            called_from.append(threading.current_thread().name)
            return "abc12345"

        mock_manager.add_task.side_effect = _track_thread

        loop = asyncio.new_event_loop()
        agent_service.automata_manager = mock_manager
        agent_service._automata_loop = loop

        t = threading.Thread(
            target=loop.run_forever,
            daemon=True,
            name="test-automata-loop",
        )
        t.start()

        try:
            agent_service.automata_add_task("ping test", 300)
            assert called_from, "add_task was never called"
            assert called_from[0] == "test-automata-loop", (
                f"Expected call on 'test-automata-loop', got '{called_from[0]}'"
            )
        finally:
            loop.call_soon_threadsafe(loop.stop)
            t.join(timeout=2)


# ---------------------------------------------------------------------------
# 6. NLP parsing (automata_parse_natural_language)
# ---------------------------------------------------------------------------


class TestNLPParsing:
    def test_parse_nlp_success(self, wired_service, mock_manager):
        """Happy path: parse returns the correct dict from the mock manager."""
        result = wired_service.automata_parse_natural_language("ping 8.8.8.8 every 5 minutes")
        assert result == {
            "prompt": "ping test",
            "interval_seconds": 300,
            "end_time": None,
            "run_immediately": True,
        }

    def test_parse_nlp_returns_empty_on_llm_failure(self, wired_service, mock_manager):
        """When get_agent_help_for_parsing raises, the service returns {}."""

        async def _raise(user_input):
            raise RuntimeError("LLM timeout")

        mock_manager.get_agent_help_for_parsing = _raise
        result = wired_service.automata_parse_natural_language("ping every 5 minutes")
        assert result == {}

    def test_parse_nlp_list_content_normalization(self):
        """Regression: raw_llm returning list-of-blocks content must be normalised.

        This directly exercises the fixed code path in get_agent_help_for_parsing
        where result.content is a list of dicts (Gemini-style content blocks)
        instead of a plain string.
        """
        import asyncio
        from unittest.mock import MagicMock, AsyncMock, patch
        from net_deepagent_cli.automata import AutomataManager

        # Build a minimal fake agent whose raw_llm returns list-block content
        fake_llm = MagicMock()
        list_block_content = [
            {
                "type": "text",
                "text": (
                    '{"prompt": "ping 8.8.8.8", "interval_seconds": 300,'
                    ' "end_time": null, "run_immediately": true}'
                ),
            }
        ]
        llm_result = MagicMock()
        llm_result.content = list_block_content
        fake_llm.ainvoke = AsyncMock(return_value=llm_result)

        fake_agent = MagicMock()
        fake_agent.raw_llm = fake_llm

        # Construct AutomataManager without triggering __init__ so we can
        # inject all dependencies directly.
        mgr = AutomataManager.__new__(AutomataManager)
        mgr.agent = fake_agent
        mgr.config_dir = MagicMock()
        mgr.tasks_file = MagicMock()
        mgr.tasks_file.exists.return_value = False
        mgr.tasks = {}
        mgr.logs_dir = MagicMock()
        mgr.scheduler = MagicMock()

        parsed = asyncio.run(mgr.get_agent_help_for_parsing("ping 8.8.8.8 every 5 minutes"))
        assert parsed.get("interval_seconds") == 300
        assert parsed.get("prompt") == "ping 8.8.8.8"
