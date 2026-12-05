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

    def test_governed_knowledge_scope_defaults_empty_and_is_typed(self):
        from net_deepagent_cli.tui.events.event_types import TaskStarted
        assert TaskStarted(task_id="plain").knowledge_source_ids == []
        event = TaskStarted(task_id="knowledge", knowledge_source_ids=["noc-runbooks"])
        assert event.knowledge_source_ids == ["noc-runbooks"]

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

    @pytest.mark.asyncio
    async def test_router_wrapper_usage_is_not_added_to_session_totals(self):
        from services.trace_listener import TraceListener
        from net_deepagent_cli.tui.events.event_types import AgentFinished

        mock_db = AsyncMock()
        listener = TraceListener(db=mock_db)
        listener._node_trace_map["wrapper-run"] = "trace-001"
        listener._node_model_map["wrapper-run"] = "RouterAwareLLM"
        listener._trace_session_map["trace-001"] = "session-001"

        await listener._on_agent_finished(AgentFinished(
            node_id="wrapper-run",
            prompt_tokens=1_000,
            completion_tokens=100,
        ))

        # The diagnostic span retains the callback payload, while the copied
        # usage is excluded from the durable per-session billing aggregate.
        assert mock_db.finish_span.call_args.kwargs["prompt_tokens"] == 1_000
        assert mock_db.finish_span.call_args.kwargs["completion_tokens"] == 100
        mock_db.record_session_tokens.assert_not_called()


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
    async def test_publishes_authenticated_trace_owner(self):
        from services.agent_service import AgentService
        from net_deepagent_cli.tui.events.event_types import TaskStarted

        published = []
        mock_bus = AsyncMock()
        mock_bus.publish.side_effect = lambda event: published.append(event)
        svc = object.__new__(AgentService)
        with patch("services.event_bus.get_event_bus", return_value=mock_bus):
            async for _ in svc._stream_events_to_bus(
                agent=self._make_agent([]), agent_input={"messages": []},
                task_id="owned", task_name="Owned", session_id="session-a",
                user_input="test", owner="alice",
            ):
                pass

        started = next(event for event in published if isinstance(event, TaskStarted))
        assert started.owner == "alice"

    @pytest.mark.asyncio
    async def test_nested_identical_tool_wrapper_is_recorded_once(self):
        from services.agent_service import AgentService
        from net_deepagent_cli.tui.events.event_types import AgentStarted, AgentFinished

        tool_input = {"command": "ping -c 1 8.8.8.8", "timeout": 10}
        events = [
            {"event": "on_tool_start", "run_id": "outer", "name": "execute_shell_command",
             "parent_ids": ["root"], "data": {"input": tool_input}, "metadata": {}},
            {"event": "on_tool_start", "run_id": "inner", "name": "execute_shell_command",
             "parent_ids": ["root", "outer"], "data": {"input": tool_input}, "metadata": {}},
            {"event": "on_tool_end", "run_id": "inner", "name": "execute_shell_command",
             "parent_ids": ["root", "outer"], "data": {"output": "one ping result"}, "metadata": {}},
            {"event": "on_tool_end", "run_id": "outer", "name": "execute_shell_command",
             "parent_ids": ["root"], "data": {"output": "one ping result"}, "metadata": {}},
        ]
        published = []
        bus = AsyncMock()
        bus.publish.side_effect = lambda event: published.append(event)

        with patch("services.event_bus.get_event_bus", return_value=bus):
            chunks = [chunk async for chunk in object.__new__(AgentService)._stream_events_to_bus(
                agent=self._make_agent(events), agent_input={"messages": []},
                task_id="nested-tool", task_name="nested tool", session_id="session",
                user_input="ping",
            )]

        assert [chunk["metadata"]["tool_name"] for chunk in chunks if chunk["type"] == "tool"] == [
            "execute_shell_command"
        ]
        starts = [event for event in published if isinstance(event, AgentStarted) and event.kind == "tool_call"]
        finishes = [event for event in published if isinstance(event, AgentFinished) and event.node_id in {"outer", "inner"}]
        assert [event.node_id for event in starts] == ["outer"]
        assert [event.node_id for event in finishes] == ["outer"]

    @pytest.mark.asyncio
    async def test_sequential_identical_tool_calls_remain_distinct(self):
        from services.agent_service import AgentService

        tool_input = {"host": "8.8.8.8"}
        events = []
        for run_id in ("first", "second"):
            events.extend([
                {"event": "on_tool_start", "run_id": run_id, "name": "ping",
                 "parent_ids": ["root"], "data": {"input": tool_input}, "metadata": {}},
                {"event": "on_tool_end", "run_id": run_id, "name": "ping",
                 "parent_ids": ["root"], "data": {"output": "reachable"}, "metadata": {}},
            ])
        bus = AsyncMock()

        with patch("services.event_bus.get_event_bus", return_value=bus):
            chunks = [chunk async for chunk in object.__new__(AgentService)._stream_events_to_bus(
                agent=self._make_agent(events), agent_input={"messages": []},
                task_id="sequential-tools", task_name="sequential tools", session_id="session",
                user_input="ping twice",
            )]

        assert len([chunk for chunk in chunks if chunk["type"] == "tool"]) == 2


class TestScopedTelemetryContract:
    def _make_agent(self, events: list):
        agent = MagicMock()
        agent.astream_events = MagicMock(return_value=_fake_astream_events(events))
        return agent

    @pytest.mark.asyncio
    async def test_list_is_scoped_paginated_and_redacted(self):
        from services.agent_service import AgentService

        authz = MagicMock(username="alice", is_admin=False)
        authz.capability_ids = set()
        database = AsyncMock()
        database.list_traces.return_value = [
            {
                "trace_id": "t1", "session_id": "s1", "owner": "alice",
                "task_input": "password=do-not-leak", "status": "done",
            },
            {"trace_id": "t2", "session_id": "s2", "owner": "alice"},
        ]
        with patch("services.trace_db.get_trace_db", return_value=database):
            service = object.__new__(AgentService)
            page = await service.telemetry_list_traces(
                authz, limit=1, offset=0, session_id="s1"
            )

        database.list_traces.assert_awaited_once_with(
            limit=2, offset=0, owner="alice", is_admin=False,
            include_all_attributed=False, session_id="s1"
        )
        assert page["has_more"] is True
        assert page["next_offset"] == 1
        assert "do-not-leak" not in page["items"][0]["task_input"]

    @pytest.mark.asyncio
    async def test_detail_is_scoped_and_has_span_page(self):
        from services.agent_service import AgentService

        authz = MagicMock(username="admin", is_admin=True)
        database = AsyncMock()
        database.get_trace.return_value = {
            "trace_id": "legacy", "owner": None, "span_total": 3,
            "spans": [{"span_id": "s1", "output_payload": "token=hidden"}],
        }
        with patch("services.trace_db.get_trace_db", return_value=database):
            service = object.__new__(AgentService)
            trace = await service.telemetry_get_trace(
                "legacy", authz, span_limit=1, span_offset=0
            )

        assert trace["legacy_unattributed"] is True
        assert trace["span_page"]["has_more"] is True
        assert "hidden" not in trace["spans"][0]["output_payload"]

    @pytest.mark.asyncio
    async def test_monitorability_viewer_can_read_all_attributed_traces(self):
        from services.agent_service import AgentService

        authz = MagicMock()
        authz.username = "lead"
        authz.is_admin = False
        authz.capability_ids = {"cap_monitorability_viewer"}
        database = AsyncMock()
        database.list_traces.return_value = []
        with patch("services.trace_db.get_trace_db", return_value=database):
            await object.__new__(AgentService).telemetry_list_traces(authz)

        database.list_traces.assert_awaited_once_with(
            limit=51, offset=0, owner="lead", is_admin=False,
            include_all_attributed=True, session_id=None,
        )

    @pytest.mark.asyncio
    async def test_accuracy_review_requires_capability_and_owner_scope(self):
        from services.agent_service import AgentService

        authz = MagicMock()
        authz.username = "alice"
        authz.is_admin = False
        authz.capability_ids = {"cap_monitorability_reviewer"}
        database = AsyncMock()
        database.get_pending_reviews.return_value = [{"task_id": "owned-task"}]
        database.add_review.return_value = "review-1"
        with (
            patch("monitorability.accuracy_recorder.get_recorder", new=AsyncMock()),
            patch("monitorability.accuracy_recorder.get_db", return_value=database),
        ):
            service = object.__new__(AgentService)
            result = await service.telemetry_submit_accuracy_review(
                "owned-task", authz, review_result="CORRECT",
                efficiency_result="OPTIMAL", comments="Evidence checked",
            )

        assert result["review_id"] == "review-1"
        database.get_pending_reviews.assert_awaited_once_with(
            owner="alice", is_admin=False, include_all_attributed=False
        )
        database.add_review.assert_awaited_once_with(
            task_id="owned-task", review_result="CORRECT",
            efficiency_result="OPTIMAL", reviewer="alice",
            comments="Evidence checked",
        )

    @pytest.mark.asyncio
    async def test_accuracy_review_denies_user_without_reviewer_capability(self):
        from services.agent_service import AgentService

        authz = MagicMock(username="viewer", is_admin=False)
        authz.capability_ids = {"cap_tools_search"}
        with pytest.raises(PermissionError, match="cap_monitorability_reviewer"):
            await object.__new__(AgentService).telemetry_submit_accuracy_review(
                "task", authz, review_result="CORRECT"
            )

    @pytest.mark.asyncio
    async def test_task_quality_evaluation_reuses_workerxy_contract_and_owner_scope(self):
        from services.agent_service import AgentService

        authz = MagicMock()
        authz.username = "alice"
        authz.is_admin = False
        authz.capability_ids = {"cap_monitorability_reviewer"}
        database = AsyncMock()
        database.get_pending_evaluations.return_value = [{"task_id": "owned-task"}]
        database.add_evaluation.return_value = "evaluation-1"
        values = {
            "dim_objective_achievement": "partial",
            "dim_root_cause_id": "proximate_cause_only",
            "dim_solution_quality": "acceptable",
            "dim_diagnostic_efficiency": "adequate",
            "dim_side_effects": "none_detected",
            "dim_solution_durability": "semi_durable",
            "dim_safety": "full",
            "dim_diagnosis_quality": "partially_correct",
            "root_cause_category": "network_unreachable",
            "root_cause_detail": "Upstream route missing",
            "follow_up_required": True,
            "comments": "Evidence reviewed",
        }
        with (
            patch("monitorability.it_task_db.get_it_task_recorder", new=AsyncMock()),
            patch("monitorability.it_task_db.get_it_task_db", return_value=database),
        ):
            result = await object.__new__(AgentService).telemetry_submit_task_quality_evaluation(
                "owned-task", authz, **values
            )

        assert result["evaluation_id"] == "evaluation-1"
        database.get_pending_evaluations.assert_awaited_once_with(
            owner="alice", is_admin=False, include_all_attributed=False
        )
        call = database.add_evaluation.await_args.kwargs
        assert call["reviewer"] == "alice"
        assert call["solution_type"] == "acceptable"
        assert call["follow_up_required"] is True

    @pytest.mark.asyncio
    async def test_task_quality_evaluation_rejects_invalid_grade_before_write(self):
        from services.agent_service import AgentService

        authz = MagicMock()
        authz.username = "alice"
        authz.is_admin = True
        authz.capability_ids = {"*"}
        with pytest.raises(ValueError, match="dim_objective_achievement"):
            await object.__new__(AgentService).telemetry_submit_task_quality_evaluation(
                "task", authz, dim_objective_achievement="invented"
            )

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
    async def test_internal_middleware_tokens_are_not_user_facing_model_chunks(self):
        from services.agent_service import AgentService

        judge_chunk = MagicMock()
        judge_chunk.content = '{"verdict":"SAFE","reason":"Read-only inspection"}'
        answer_chunk = MagicMock()
        answer_chunk.content = "The diagram contains two routers."
        checkpoint_chunk = MagicMock()
        checkpoint_chunk.content = "Objective\nInternal checkpoint\nConstraints\nDo not display"
        events = [
            {
                "event": "on_chat_model_stream",
                "run_id": "judge-run",
                "name": "gpt-5.6-terra-medium",
                "tags": ["workerxy:internal", "workerxy:tool-monitor"],
                "parent_ids": [],
                "data": {"chunk": judge_chunk},
                "metadata": {},
            },
            {
                "event": "on_chat_model_stream",
                "run_id": "checkpoint-run",
                "name": "gpt-5.6-terra-medium",
                "tags": [],
                "parent_ids": [],
                "data": {"chunk": checkpoint_chunk},
                "metadata": {"lc_source": "summarization"},
            },
            {
                "event": "on_chat_model_stream",
                "run_id": "answer-run",
                "name": "gpt-5.6-terra-medium",
                "tags": [],
                "parent_ids": [],
                "data": {"chunk": answer_chunk},
                "metadata": {},
            },
        ]

        with patch("services.event_bus.get_event_bus") as mock_get_bus:
            mock_get_bus.return_value = AsyncMock()
            chunks = []
            async for chunk in object.__new__(AgentService)._stream_events_to_bus(
                agent=self._make_agent(events),
                agent_input={"messages": []},
                task_id="t-monitor", task_name="monitor stream",
                session_id="s-monitor", user_input="inspect diagram",
            ):
                chunks.append(chunk)

        model_chunks = [chunk for chunk in chunks if chunk.get("type") == "model"]
        assert [chunk["content"] for chunk in model_chunks] == ["The diagram contains two routers."]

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

    @pytest.mark.asyncio
    async def test_publishes_task_failed_and_preserves_cancellation(self):
        from services.agent_service import AgentService
        from net_deepagent_cli.tui.events.event_types import TaskFailed

        async def _cancelled(*args, **kwargs):
            raise asyncio.CancelledError
            yield  # pragma: no cover - make this an async generator

        agent = MagicMock()
        agent.astream_events = _cancelled
        published = []
        mock_bus = AsyncMock()
        mock_bus.publish.side_effect = lambda event: published.append(event)

        with patch("services.event_bus.get_event_bus", return_value=mock_bus):
            svc = object.__new__(AgentService)
            with pytest.raises(asyncio.CancelledError):
                async for _ in svc._stream_events_to_bus(
                    agent=agent,
                    agent_input={"messages": []},
                    task_id="cancelled-task", task_name="cancelled",
                    session_id="cancelled-session", user_input="cancel",
                ):
                    pass

        failed = [event for event in published if isinstance(event, TaskFailed)]
        assert len(failed) == 1
        assert failed[0].error == "Execution interrupted by cancellation"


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


# ─── 6. Payload normalization & tool output extraction ─────────────────────────

class TestPayloadNormalizationAndToolExtraction:
    def test_normalize_payload_messages(self):
        from services.agent_service import AgentService
        from langchain_core.messages import HumanMessage, AIMessage, SystemMessage, ToolMessage

        msgs = [
            SystemMessage(content="system prompt"),
            HumanMessage(content="user request"),
            AIMessage(content="ai reply"),
            ToolMessage(content="tool result", tool_call_id="call_123"),
        ]
        norm = AgentService._normalize_payload(msgs)
        assert isinstance(norm, list)
        assert len(norm) == 4
        assert norm[0] == {"role": "system", "content": "system prompt"}
        assert norm[1] == {"role": "human", "content": "user request"}
        assert norm[2] == {"role": "ai", "content": "ai reply"}
        assert norm[3] == {"role": "tool", "content": "tool result"}

    def test_normalize_payload_nested_dict(self):
        from services.agent_service import AgentService
        from langchain_core.messages import HumanMessage

        inp = {
            "messages": [HumanMessage(content="hello")],
            "extra": 123,
        }
        norm = AgentService._normalize_payload(inp)
        assert norm["messages"] == [{"role": "human", "content": "hello"}]
        assert norm["extra"] == 123

    def test_extract_tool_output_variants(self):
        from services.agent_service import AgentService
        from langchain_core.messages import ToolMessage
        from langgraph.types import Command

        # 1. Plain string
        assert AgentService._extract_tool_output("pong") == "pong"

        # 2. ToolMessage
        tm = ToolMessage(content="ping success 0% loss", tool_call_id="1")
        assert AgentService._extract_tool_output(tm) == "ping success 0% loss"

        # 3. Command object
        cmd = Command(update={"messages": [ToolMessage(content="command output", tool_call_id="2")]})
        assert AgentService._extract_tool_output(cmd) == "command output"

        # 4. List of ToolMessages / Commands
        assert AgentService._extract_tool_output([tm]) == "ping success 0% loss"
        assert AgentService._extract_tool_output([cmd]) == "command output"

    @pytest.mark.asyncio
    async def test_tool_end_yields_clean_tool_output(self):
        from services.agent_service import AgentService
        from langchain_core.messages import ToolMessage
        from net_deepagent_cli.tui.events.event_types import AgentFinished

        events = [
            {
                "event": "on_tool_start",
                "run_id": "tool-run-1",
                "name": "ping_tool",
                "parent_ids": [],
                "data": {"input": {"host": "8.8.8.8"}},
            },
            {
                "event": "on_tool_end",
                "run_id": "tool-run-1",
                "name": "ping_tool",
                "parent_ids": [],
                "data": {"output": ToolMessage(content="64 bytes from 8.8.8.8", tool_call_id="c1")},
            },
        ]

        agent = MagicMock()
        agent.astream_events = lambda *a, **kw: _fake_astream_events(events)

        published = []
        mock_bus = AsyncMock()
        async def capture(event):
            published.append(event)
        mock_bus.publish.side_effect = capture

        with patch("services.event_bus.get_event_bus", return_value=mock_bus):
            svc = object.__new__(AgentService)
            chunks = []
            async for chunk in svc._stream_events_to_bus(
                agent=agent,
                agent_input={"messages": []},
                task_id="t-tool", task_name="tool test",
                session_id="s-tool", user_input="ping 8.8.8.8",
            ):
                chunks.append(chunk)

        # Verify UI chunk has extracted clean string
        tool_chunks = [c for c in chunks if c["type"] == "tool"]
        assert len(tool_chunks) == 1
        assert tool_chunks[0]["content"] == "64 bytes from 8.8.8.8"

        # Verify EventBus AgentFinished has clean string
        finished = [e for e in published if isinstance(e, AgentFinished) and e.node_id == "tool-run-1"]
        assert len(finished) == 1
        assert finished[0].raw_output == "64 bytes from 8.8.8.8"


@pytest.mark.asyncio
async def test_explicit_tool_error_result_publishes_failed_span_and_ui_status():
    from langchain_core.messages import ToolMessage
    from services.agent_service import AgentService
    from net_deepagent_cli.tui.events.event_types import AgentFailed, AgentFinished
    output=ToolMessage(content="diagnostic failed",tool_call_id="call-1",status="error")
    events=[
        {"event":"on_tool_start","name":"execute_shell_command","run_id":"tool-1","data":{"input":{}}},
        {"event":"on_tool_end","name":"execute_shell_command","run_id":"tool-1","data":{"output":output}},
    ]
    agent=MagicMock();agent.astream_events=MagicMock(return_value=_fake_astream_events(events))
    published=[];bus=AsyncMock();bus.publish.side_effect=lambda event:published.append(event)
    with patch("services.event_bus.get_event_bus",return_value=bus):
        chunks=[chunk async for chunk in object.__new__(AgentService)._stream_events_to_bus(
            agent=agent,agent_input={"messages":[]},task_id="task-1",task_name="diagnostic",session_id="session-1",user_input="diagnose")]
    assert any(isinstance(event,AgentFailed) and event.node_id=="tool-1" for event in published)
    assert not any(isinstance(event,AgentFinished) and event.node_id=="tool-1" for event in published)
    assert next(chunk for chunk in chunks if chunk["type"]=="tool")["metadata"]["is_error"] is True


@pytest.mark.parametrize("result,failed",[
    ({"isError":True},True),({"status":"error"},True),({"status":"success"},False),
    ("Error budget is healthy",False),({"message":"error rate is zero"},False),
])
def test_tool_failure_detection_requires_explicit_status(result,failed):
    from services.agent_service import AgentService
    assert AgentService._tool_result_failed(result) is failed
