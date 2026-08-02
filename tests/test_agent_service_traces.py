"""
Tests for AgentService execution trace integration.
Validates:
  1. _is_relevant_node() filtering logic
  2. TaskStarted.session_id field is populated correctly
  3. TraceListener uses session_id from event (not hardcoded)
  4. _stream_events_to_bus() publishes correct EventBus events and yields chunks
"""
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ─── Helpers ──────────────────────────────────────────────────────────────────

async def _fake_astream_events(events: list):
    """Async generator yielding pre-built event dicts."""
    for e in events:
        yield e
        await asyncio.sleep(0)


# ─── 1. _is_relevant_node ─────────────────────────────────────────────────────

class TestIsRelevantNode:
    def setup_method(self):
        from services.agent_service import AgentService
        self.fn = AgentService._is_relevant_node

    def test_tool_kinds_are_relevant(self):
        assert self.fn("on_tool_start", "my_tool") is True
        assert self.fn("on_tool_end", "my_tool") is True

    def test_chat_model_kinds_are_relevant(self):
        assert self.fn("on_chat_model_start", "gpt-4") is True
        assert self.fn("on_chat_model_end", "gpt-4") is True

    def test_langgraph_root_is_relevant(self):
        assert self.fn("on_chain_start", "LangGraph") is True

    def test_middleware_nodes_are_filtered(self):
        assert self.fn("on_chain_start", "before_model") is False
        assert self.fn("on_chain_start", "log_step") is False
        assert self.fn("on_chain_start", "announce_tool") is False

    def test_plain_model_node_is_filtered(self):
        assert self.fn("on_chain_start", "model") is False

    def test_generic_chain_node_is_relevant(self):
        assert self.fn("on_chain_start", "reader_agent") is True
        assert self.fn("on_chain_end", "planner") is True


# ─── 2. TaskStarted.session_id field ──────────────────────────────────────────

class TestTaskStartedSessionId:
    def test_session_id_field_defaults_empty(self):
        from net_deepagent_cli.tui.events.event_types import TaskStarted
        e = TaskStarted(task_id="t1", task_name="test", source="deep_agent", user_input="hi")
        assert hasattr(e, "session_id")
        assert e.session_id == ""

    def test_session_id_can_be_set(self):
        from net_deepagent_cli.tui.events.event_types import TaskStarted
        e = TaskStarted(
            task_id="t1", task_name="test",
            source="streamlit_ui", user_input="hi",
            session_id="session-abc-123",
        )
        assert e.session_id == "session-abc-123"

    def test_tui_task_started_works_without_session_id(self):
        """TUI code does not pass session_id — should not raise."""
        from net_deepagent_cli.tui.events.event_types import TaskStarted
        e = TaskStarted(task_id="t2", task_name="tui_task", source="deep_agent", user_input="ping")
        assert e.session_id == ""


# ─── 3. TraceListener uses e.session_id ───────────────────────────────────────

class TestTraceListenerSessionId:
    @pytest.mark.asyncio
    async def test_uses_session_id_when_set(self):
        from services.trace_listener import TraceListener
        from net_deepagent_cli.tui.events.event_types import TaskStarted

        mock_db = AsyncMock()
        listener = TraceListener(db=mock_db)

        event = TaskStarted(
            task_id="trace-001", task_name="UI Task",
            source="streamlit_ui", user_input="do something",
            session_id="streamlit-session-xyz",
        )
        await listener._on_task_started(event)

        mock_db.save_trace.assert_called_once()
        kwargs = mock_db.save_trace.call_args.kwargs
        assert kwargs["session_id"] == "streamlit-session-xyz"

    @pytest.mark.asyncio
    async def test_falls_back_to_source_when_session_id_empty(self):
        from services.trace_listener import TraceListener
        from net_deepagent_cli.tui.events.event_types import TaskStarted

        mock_db = AsyncMock()
        listener = TraceListener(db=mock_db)

        event = TaskStarted(
            task_id="trace-002", task_name="TUI Task",
            source="deep_agent", user_input="tui input",
            session_id="",
        )
        await listener._on_task_started(event)

        kwargs = mock_db.save_trace.call_args.kwargs
        assert kwargs["session_id"] == "deep_agent"

    @pytest.mark.asyncio
    async def test_falls_back_to_tui_session_when_both_empty(self):
        from services.trace_listener import TraceListener
        from net_deepagent_cli.tui.events.event_types import TaskStarted

        mock_db = AsyncMock()
        listener = TraceListener(db=mock_db)

        event = TaskStarted(
            task_id="trace-003", task_name="Bare Task",
            source="", user_input="bare",
            session_id="",
        )
        await listener._on_task_started(event)

        kwargs = mock_db.save_trace.call_args.kwargs
        assert kwargs["session_id"] == "tui_session"


# ─── 4. _stream_events_to_bus event publishing ───────────────────────────────

class TestStreamEventsToBus:

    def _make_agent(self, events: list):
        agent = MagicMock()
        agent.astream_events = MagicMock(return_value=_fake_astream_events(events))
        return agent

    @pytest.mark.asyncio
    async def test_publishes_task_started_with_session_id(self):
        from services.agent_service import AgentService
        from net_deepagent_cli.tui.events.event_types import TaskStarted, TaskCompleted

        published = []
        mock_bus = AsyncMock()
        async def capture(event):
            published.append(event)
        mock_bus.publish.side_effect = capture

        agent = self._make_agent([])

        with patch("services.event_bus.get_event_bus", return_value=mock_bus):
            svc = object.__new__(AgentService)
            async for _ in svc._stream_events_to_bus(
                agent=agent,
                agent_input={"messages": []},
                task_id="ui-sess-abc-1234",
                task_name="Test task",
                session_id="my-streamlit-session",
                user_input="do a thing",
            ):
                pass

        started = [e for e in published if isinstance(e, TaskStarted)]
        assert len(started) == 1
        assert started[0].session_id == "my-streamlit-session"
        assert started[0].source == "streamlit_ui"

        completed = [e for e in published if isinstance(e, TaskCompleted)]
        assert len(completed) == 1

    @pytest.mark.asyncio
    async def test_yields_model_chunk_from_on_chat_model_stream(self):
        from services.agent_service import AgentService

        chunk_msg = MagicMock()
        chunk_msg.content = "Hello world"

        events = [{
            "event": "on_chat_model_stream",
            "run_id": "run-1",
            "name": "gpt-4",
            "parent_ids": [],
            "data": {"chunk": chunk_msg},
            "metadata": {},
        }]
        agent = self._make_agent(events)

        with patch("services.event_bus.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()
            svc = object.__new__(AgentService)
            chunks = []
            async for chunk in svc._stream_events_to_bus(
                agent=agent,
                agent_input={"messages": []},
                task_id="t1", task_name="model stream",
                session_id="s1", user_input="test",
            ):
                chunks.append(chunk)

        model_chunks = [c for c in chunks if c.get("type") == "model"]
        assert len(model_chunks) == 1
        assert model_chunks[0]["content"] == "Hello world"

    @pytest.mark.asyncio
    async def test_yields_tool_chunk_from_on_tool_end(self):
        from services.agent_service import AgentService

        events = [{
            "event": "on_tool_end",
            "run_id": "run-tool-1",
            "name": "search_web",
            "parent_ids": [],
            "data": {"output": "search results here"},
            "metadata": {},
        }]
        agent = self._make_agent(events)

        with patch("services.event_bus.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()
            svc = object.__new__(AgentService)
            chunks = []
            async for chunk in svc._stream_events_to_bus(
                agent=agent,
                agent_input={"messages": []},
                task_id="t2", task_name="tool test",
                session_id="s2", user_input="search cats",
            ):
                chunks.append(chunk)

        tool_chunks = [c for c in chunks if c.get("type") == "tool"]
        assert len(tool_chunks) == 1
        assert tool_chunks[0]["metadata"]["tool_name"] == "search_web"

    @pytest.mark.asyncio
    async def test_publishes_task_failed_on_exception(self):
        from services.agent_service import AgentService
        from net_deepagent_cli.tui.events.event_types import TaskFailed

        async def _bad(*args, **kwargs):
            raise RuntimeError("agent exploded")
            yield  # make it a generator

        agent = MagicMock()
        agent.astream_events = _bad

        published = []
        mock_bus = AsyncMock()
        async def capture(event):
            published.append(event)
        mock_bus.publish.side_effect = capture

        with patch("services.event_bus.get_event_bus", return_value=mock_bus):
            svc = object.__new__(AgentService)
            with pytest.raises(RuntimeError, match="agent exploded"):
                async for _ in svc._stream_events_to_bus(
                    agent=agent,
                    agent_input={"messages": []},
                    task_id="t3", task_name="boom",
                    session_id="s3", user_input="explode",
                ):
                    pass

        failed = [e for e in published if isinstance(e, TaskFailed)]
        assert len(failed) == 1
        assert "agent exploded" in failed[0].error


# ─── 5. TUI backwards compatibility ───────────────────────────────────────────

class TestTUIBackwardsCompat:
    """TUI TaskManager does not pass session_id — the default must be accepted silently."""

    def test_task_started_default_session_id_is_empty_string(self):
        from net_deepagent_cli.tui.events.event_types import TaskStarted
        e = TaskStarted(
            task_id="tui-task-1",
            task_name="user says hello",
            source="deep_agent",
            user_input="hello",
        )
        assert e.session_id == ""
        assert isinstance(e.session_id, str)

    def test_agent_started_fields_unchanged(self):
        from net_deepagent_cli.tui.events.event_types import AgentStarted
        e = AgentStarted(node_id="n1", label="model", kind="agent_call")
        assert e.node_id == "n1"

    def test_agent_finished_fields_unchanged(self):
        from net_deepagent_cli.tui.events.event_types import AgentFinished
        e = AgentFinished(node_id="n1", prompt_tokens=10, completion_tokens=5)
        assert e.prompt_tokens == 10
