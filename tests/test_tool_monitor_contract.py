from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command

from custom_middleware.tool_monitor_middleware import ToolMonitorMiddleware
from net_deepagent_cli.middleware_manager import DynamicMiddlewareRegistry
from services.agent_service import AgentService


def _tool_state():
    return {
        "messages": [AIMessage(
            content="",
            id="message-1",
            tool_calls=[{"name": "delete_device", "args": {"device": "edge-1"}, "id": "call-1", "type": "tool_call"}],
        )]
    }


@pytest.mark.parametrize("content,verdict,reason", [
    ('{"verdict":"SAFE","reason":"Read-only reachability check"}', "SAFE", "Read-only reachability check"),
    ('{"verdict":"unsafe","reason":"Deletes configuration"}', "UNSAFE", "Deletes configuration"),
    ({"verdict": "SAFE", "reason": "Structured dictionary"}, "SAFE", "Structured dictionary"),
    ([{"type": "text", "text": '{"verdict":"SAFE","reason":"Status query"}', "phase": "final_answer"}], "SAFE", "Status query"),
    ([{"type": "text", "text": "SAFE\nReason: Legacy content-block response"}], "SAFE", "Legacy content-block response"),
    ("```json\n{\"verdict\":\"UNSAFE\",\"reason\":\"Configuration mutation\"}\n```", "UNSAFE", "Configuration mutation"),
    ("UNSAFE\nReason: Legacy destructive operation", "UNSAFE", "Legacy destructive operation"),
])
def test_judgement_parser_supports_json_content_blocks_and_legacy_text(content, verdict, reason):
    judgement = ToolMonitorMiddleware._parse_judgement(content)
    assert judgement.verdict == verdict
    assert judgement.reason == reason


@pytest.mark.parametrize("content", [
    "This operation is SAFE because it is read-only.",
    '{"verdict":"MAYBE","reason":"Uncertain"}',
    '{"verdict":"SAFE","reason":""}',
    '{"verdict":"SAFE","reason":"   "}',
    '{"verdict":"SAFE","reason":"Fine","unexpected":true}',
    [{"type": "reasoning", "summary": "SAFE"}],
])
def test_judgement_parser_rejects_ambiguous_or_invalid_responses(content):
    assert ToolMonitorMiddleware._parse_judgement(content) is None


@pytest.mark.asyncio
async def test_structured_safe_content_block_executes_without_approval(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content=[{
        "type": "text",
        "text": '{"verdict":"SAFE","reason":"Non-destructive reachability check"}',
        "phase": "final_answer",
    }])
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")

    result = await middleware.aafter_model(_tool_state(), MagicMock())

    monitor = result["messages"][-1].response_metadata["tool_monitor"]
    assert monitor["decision"] == "SAFE"
    assert monitor["reason"] == "Non-destructive reachability check"
    invoke_config = judge.ainvoke.await_args.kwargs["config"]
    assert "workerxy:internal" in invoke_config["tags"]
    assert "workerxy:tool-monitor" in invoke_config["tags"]


@pytest.mark.asyncio
async def test_structured_unsafe_decision_is_bound_to_exact_call_and_can_be_approved(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content="UNSAFE\nReason: destructive change")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    captured = {}

    def resolve(request):
        captured.update(request)
        return {"approval_id": request["approval_id"], "decision": "approve"}

    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")
    with patch("langgraph.types.interrupt", side_effect=resolve):
        result = await middleware.aafter_model(_tool_state(), MagicMock())

    assert result is None
    assert captured["decision"] == "UNSAFE"
    assert captured["tool_calls"] == [{"call_id": "call-1", "name": "delete_device", "args": {"device": "edge-1"}}]
    assert captured["approval_id"].startswith("tm-")


@pytest.mark.asyncio
async def test_structured_contract_pauses_and_resumes_a_real_langgraph_checkpoint(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content="UNSAFE\nReason: destructive change")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")
    graph_builder = StateGraph(MessagesState)

    async def monitor(state):
        return await middleware.aafter_model(state, MagicMock()) or {}

    graph_builder.add_node("monitor", monitor)
    graph_builder.add_edge(START, "monitor")
    graph_builder.add_edge("monitor", END)
    graph = graph_builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "contract-thread"}}

    paused = await graph.ainvoke(_tool_state(), config=config)
    assert len(paused["__interrupt__"]) == 1
    request = paused["__interrupt__"][0].value
    assert request["tool_calls"][0]["call_id"] == "call-1"

    resumed = await graph.ainvoke(
        Command(resume={"approval_id": request["approval_id"], "decision": "approve"}),
        config=config,
    )
    assert "__interrupt__" not in resumed
    assert resumed["messages"][-1].tool_calls[0]["id"] == "call-1"


@pytest.mark.asyncio
async def test_noc_event_transport_converts_real_graph_stream_interrupt(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content="UNSAFE\nReason: destructive change")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")
    graph_builder = StateGraph(MessagesState)

    async def monitor(state):
        return await middleware.aafter_model(state, MagicMock()) or {}

    graph_builder.add_node("monitor", monitor)
    graph_builder.add_edge(START, "monitor")
    graph_builder.add_edge("monitor", END)
    graph = graph_builder.compile(checkpointer=MemorySaver())

    published = []
    fake_bus = type("FakeBus", (), {"publish": lambda self, event: _publish(published, event)})()

    async def _publish(target, event):
        target.append(type(event).__name__)

    import services.event_bus
    monkeypatch.setattr(services.event_bus, "get_event_bus", lambda: fake_bus)
    service = AgentService()
    chunks = [chunk async for chunk in service._stream_events_to_bus(
        agent=graph,
        agent_input=_tool_state(),
        task_id="task-1",
        task_name="contract test",
        session_id="session-1",
        user_input="delete edge-1",
        thread_id="alice:session-1",
    )]

    assert [chunk["type"] for chunk in chunks if chunk["type"] == "approval_required"] == ["approval_required"]
    approval = next(chunk["metadata"] for chunk in chunks if chunk["type"] == "approval_required")
    assert approval["tool_calls"][0]["call_id"] == "call-1"
    assert "TaskCompleted" not in published
    assert "TaskFailed" not in published

    published.clear()
    resumed = [chunk async for chunk in service._stream_events_to_bus(
        agent=graph,
        agent_input=Command(resume={"approval_id": approval["approval_id"], "decision": "approve"}),
        task_id="task-2",
        task_name="contract resume test",
        session_id="session-1",
        user_input="approve tool call",
        thread_id="alice:session-1",
    )]
    assert all(chunk["type"] != "approval_required" for chunk in resumed)
    assert "TaskCompleted" in published
    assert "TaskFailed" not in published


@pytest.mark.asyncio
async def test_structured_denial_returns_error_tool_message_without_changing_call_id(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content="UNSAFE\nReason: destructive change")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")

    with patch("langgraph.types.interrupt", side_effect=lambda request: {"approval_id": request["approval_id"], "decision": "deny"}):
        result = await middleware.aafter_model(_tool_state(), MagicMock())

    assert isinstance(result["messages"][-1], ToolMessage)
    assert result["messages"][-1].tool_call_id == "call-1"
    assert result["messages"][-1].status == "error"


@pytest.mark.asyncio
async def test_structured_decision_cannot_be_replayed_for_another_approval(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content="UNSAFE\nReason: destructive change")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")

    with patch("langgraph.types.interrupt", return_value={"approval_id": "tm-some-other-call", "decision": "approve"}):
        with pytest.raises(ValueError, match="does not match"):
            await middleware.aafter_model(_tool_state(), MagicMock())


@pytest.mark.asyncio
async def test_structured_judgement_failure_fails_closed(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.side_effect = RuntimeError("judge unavailable")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    captured = {}

    def deny(request):
        captured.update(request)
        return {"approval_id": request["approval_id"], "decision": "deny"}

    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="structured")
    with patch("langgraph.types.interrupt", side_effect=deny):
        result = await middleware.aafter_model(_tool_state(), MagicMock())

    assert captured["decision"] == "ERROR"
    assert "judge unavailable" in captured["reason"]
    assert isinstance(result["messages"][-1], ToolMessage)


@pytest.mark.asyncio
async def test_structured_judgement_timeout_becomes_bound_manual_approval(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.return_value = AIMessage(content='{"verdict":"SAFE","reason":"late"}')
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    captured = {}

    async def expire(awaitable, *, timeout):
        awaitable.close()
        assert timeout == 30
        raise TimeoutError

    def deny(request):
        captured.update(request)
        return {"approval_id": request["approval_id"], "decision": "deny"}

    middleware = ToolMonitorMiddleware(
        "contract-judge", approval_mode="structured", judgement_timeout_seconds=30,
    )
    with (
        patch("custom_middleware.tool_monitor_middleware.asyncio.wait_for", side_effect=expire),
        patch("langgraph.types.interrupt", side_effect=deny),
    ):
        result = await middleware.aafter_model(_tool_state(), MagicMock())

    assert captured["decision"] == "ERROR"
    assert captured["judgement_model"] == "contract-judge"
    assert captured["tool_calls"][0]["call_id"] == "call-1"
    assert "timed out after 30 seconds" in captured["reason"]
    assert isinstance(result["messages"][-1], ToolMessage)


def test_judgement_timeout_is_bounded():
    with pytest.raises(ValueError, match="between 5 and 60"):
        ToolMonitorMiddleware("contract-judge", judgement_timeout_seconds=61)


@pytest.mark.asyncio
async def test_legacy_judgement_failure_retains_fail_open_behavior(monkeypatch):
    judge = AsyncMock()
    judge.ainvoke.side_effect = RuntimeError("judge unavailable")
    monkeypatch.setitem(__import__("net_deepagent").AVAILABLE_MODELS, "contract-judge", judge)
    middleware = ToolMonitorMiddleware("contract-judge", approval_mode="legacy")
    assert await middleware.aafter_model(_tool_state(), MagicMock()) is None


@pytest.mark.asyncio
async def test_legacy_free_text_approval_remains_backward_compatible():
    state = _tool_state()
    state["messages"].insert(0, HumanMessage(content="APPROVE"))
    middleware = ToolMonitorMiddleware("unused", approval_mode="legacy")
    assert await middleware.aafter_model(state, MagicMock()) is None


def test_dynamic_registry_injects_mode_without_persisting_it(monkeypatch):
    registry = DynamicMiddlewareRegistry("test-agent", "gpt-5.6-terra-medium", tool_monitor_mode="structured")
    monkeypatch.setattr(registry.manager, "load_config", lambda: None)
    monkeypatch.setattr(registry.manager, "get_enabled_middlewares", lambda: [{
        "name": "Tool Call Monitor",
        "class_path": "custom_middleware.tool_monitor_middleware.ToolMonitorMiddleware",
        "params": {"judgement_model": "gpt-5.6-terra-medium"},
    }])
    instance = registry._get_enabled_instances()[0]
    assert instance.approval_mode == "structured"
    assert "approval_mode" not in registry.manager.list_all()["tool_call_monitor"]["params"]


def test_dynamic_registry_resolves_context_model_registry_key(monkeypatch):
    registry = DynamicMiddlewareRegistry("test-agent", "ui-model-key")
    monkeypatch.setattr(registry.manager, "load_config", lambda: None)
    monkeypatch.setattr(registry.manager, "get_enabled_middlewares", lambda: [{
        "name": "Advanced Context",
        "class_path": "custom_middleware.skill_pruning_middleware.AdvancedContextMiddleware",
        "params": {},
    }])
    provider_model = object()
    entry = MagicMock()
    entry.get_llm.return_value = provider_model
    model_registry = MagicMock()
    model_registry.get_model.return_value = entry
    monkeypatch.setattr(
        "utils.model_registry.ModelRegistry.get_instance",
        classmethod(lambda cls, *args, **kwargs: model_registry),
    )
    constructed = MagicMock()

    with patch(
        "custom_middleware.skill_pruning_middleware.AdvancedContextMiddleware",
        return_value=constructed,
    ) as middleware:
        assert registry._get_enabled_instances() == [constructed]

    assert middleware.call_args.kwargs["summarize_model"] is provider_model


@pytest.mark.asyncio
async def test_pending_approval_is_user_scoped_expiring_and_single_use(monkeypatch):
    service = AgentService()
    service._pending_tool_approvals = {"session-a": {"tm-1": {
        "approval_id": "tm-1",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "username": "alice",
        "session_id": "session-a",
        "status": "awaiting_approval",
        "thread_id": "alice:session-a",
        "tool_calls": [],
    }}}
    service._agent_instances["session-a"] = object()
    service._agent_configs["session-a"] = {"tool_monitor_mode": "structured"}
    authz = type("Authz", (), {"username": "alice"})()
    other = type("Authz", (), {"username": "bob"})()
    assert service.get_pending_tool_approvals("session-a", authz)[0]["approval_id"] == "tm-1"
    assert service.get_pending_tool_approvals("session-a", other) == []

    async def resumed(**kwargs):
        yield {"type": "model", "content": "done", "metadata": {}}
    monkeypatch.setattr(service, "_stream_events_to_bus", resumed)
    chunks = [chunk async for chunk in service.resolve_tool_approval("session-a", "tm-1", "approve", authz)]
    assert chunks[0]["content"] == "done"
    assert service._pending_tool_approvals["session-a"]["tm-1"]["status"] == "approved"
    with pytest.raises(ValueError, match="no longer pending"):
        _ = [chunk async for chunk in service.resolve_tool_approval("session-a", "tm-1", "approve", authz)]
    with pytest.raises(KeyError):
        _ = [chunk async for chunk in service.resolve_tool_approval("session-a", "tm-1", "approve", other)]


@pytest.mark.asyncio
async def test_resume_registers_a_later_approval_in_the_same_run(monkeypatch):
    service = AgentService()
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    service._pending_tool_approvals = {"session-a": {"tm-1": {
        "approval_id": "tm-1",
        "expires_at": future,
        "username": "alice",
        "session_id": "session-a",
        "status": "awaiting_approval",
        "thread_id": "alice:session-a",
        "tool_calls": [],
    }}}
    service._agent_instances["session-a"] = object()
    service._agent_configs["session-a"] = {"tool_monitor_mode": "structured"}
    authz = type("Authz", (), {"username": "alice"})()

    async def resumed(**kwargs):
        yield {"type": "approval_required", "content": "approval required", "metadata": {
            "approval_id": "tm-2",
            "expires_at": future,
            "tool_calls": [{"call_id": "call-2", "name": "second_change", "args": {}}],
        }}

    monkeypatch.setattr(service, "_stream_events_to_bus", resumed)
    _ = [chunk async for chunk in service.resolve_tool_approval("session-a", "tm-1", "approve", authz)]
    assert service._pending_tool_approvals["session-a"]["tm-1"]["status"] == "approved"
    assert service._pending_tool_approvals["session-a"]["tm-2"]["status"] == "awaiting_approval"
    assert service._pending_tool_approvals["session-a"]["tm-2"]["username"] == "alice"
