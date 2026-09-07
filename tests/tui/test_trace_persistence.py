"""
Unit tests for WorkerXY persistent trace database (TraceDB) and EventBus TraceListener.
Verifies end-to-end telemetry recording, database persistence, parent-child tree mapping,
and trace graph reconstruction.
"""
import pytest
import asyncio
import tempfile
import time
from pathlib import Path

from services.trace_db import TraceDB
from services.trace_listener import TraceListener
from services.event_bus import EventBus, get_event_bus
from net_deepagent_cli.tui.events.event_types import (
    TaskStarted, TaskCompleted, AgentStarted, AgentFinished, ToolStarted, ToolCompleted
)
from net_deepagent_cli.tui.services.ui_state import UIState


@pytest.fixture
def temp_db_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir) / "test_traces.db"


@pytest.mark.asyncio
async def test_trace_db_operations(temp_db_path):
    db = TraceDB(temp_db_path)
    await db.initialize()

    # Create trace
    await db.save_trace(
        trace_id="task-123",
        session_id="session-1",
        task_input="Diagnose network latency on router R1",
        source="deep_agent",
        status="running",
    )

    # Save parent agent span
    await db.save_span(
        span_id="run-root",
        trace_id="task-123",
        name="network_agent",
        kind="agent",
        model="gpt-4o",
        input_payload={"prompt": "Diagnose network latency"},
    )

    # Save child tool span
    await db.save_span(
        span_id="run-tool-1",
        trace_id="task-123",
        name="ping_device",
        kind="tool",
        parent_span_id="run-root",
        input_payload={"target": "10.0.0.1"},
    )

    # Complete child tool span
    await db.finish_span(
        span_id="run-tool-1",
        trace_id="task-123",
        status="done",
        output_payload="5 packets transmitted, 0% packet loss, avg rtt 2.4ms",
    )

    # Complete parent agent span
    await db.finish_span(
        span_id="run-root",
        trace_id="task-123",
        status="done",
        output_payload="Latency is normal on R1.",
        prompt_tokens=150,
        completion_tokens=45,
        cost_usd=0.002,
    )

    # Finish trace
    await db.finish_trace(
        trace_id="task-123",
        status="done",
        task_output="Latency is normal on R1.",
    )

    # Fetch and verify
    trace = await db.get_trace("task-123")
    assert trace is not None
    assert trace["trace_id"] == "task-123"
    assert trace["status"] == "done"
    assert trace["task_input"] == "Diagnose network latency on router R1"
    assert trace["total_spans"] == 2
    assert trace["total_tokens"] == 195
    assert len(trace["spans"]) == 2

    # Check child span hierarchy
    spans_by_id = {s["span_id"]: s for s in trace["spans"]}
    assert spans_by_id["run-tool-1"]["parent_span_id"] == "run-root"
    assert "avg rtt 2.4ms" in spans_by_id["run-tool-1"]["output_payload"]


@pytest.mark.asyncio
async def test_cross_user_trace_scope_excludes_legacy_records(temp_db_path):
    db = TraceDB(temp_db_path)
    await db.initialize()
    for trace_id, owner in (("alice-trace", "alice"), ("bob-trace", "bob"), ("legacy", None)):
        await db.save_trace(
            trace_id=trace_id,
            session_id=f"session-{trace_id}",
            task_input=trace_id,
            source="test",
            status="done",
            owner=owner,
        )
    db.flush()

    rows = await db.list_traces(
        owner="lead", is_admin=False, include_all_attributed=True
    )
    assert {row["trace_id"] for row in rows} == {"alice-trace", "bob-trace"}
    assert await db.get_trace(
        "bob-trace", owner="lead", is_admin=False, include_all_attributed=True
    ) is not None
    assert await db.get_trace(
        "legacy", owner="lead", is_admin=False, include_all_attributed=True
    ) is None


@pytest.mark.asyncio
async def test_trace_listener_event_recording(temp_db_path):
    db = TraceDB(temp_db_path)
    listener = TraceListener(db)
    listener.start()

    bus = get_event_bus()

    # Emit TaskStarted
    await bus.publish_and_wait(TaskStarted(
        task_id="task-456",
        task_name="Check BGP Neighbors",
        source="deep_agent",
        user_input="show ip bgp summary",
    ))

    # Emit AgentStarted
    await bus.publish_and_wait(AgentStarted(
        node_id="node-agent-1",
        task_id="task-456",
        label="bgp_inspector",
        kind="agent_call",
        model="gpt-4o",
        raw_input="Inspect BGP session state",
    ))

    # Emit ToolStarted
    await bus.publish_and_wait(ToolStarted(
        node_id="node-tool-1",
        parent_id="node-agent-1",
        tool_name="cisco_cli",
        args={"command": "show ip bgp summary"},
        task_id="task-456",
    ))

    # Emit ToolCompleted
    await bus.publish_and_wait(ToolCompleted(
        node_id="node-tool-1",
        output_preview="BGP router identifier 1.1.1.1, 2 neighbors established",
    ))

    # Emit AgentFinished
    await bus.publish_and_wait(AgentFinished(
        node_id="node-agent-1",
        prompt_tokens=200,
        completion_tokens=50,
        estimated_cost=0.003,
        raw_output="BGP session is established.",
    ))

    # Emit TaskCompleted
    await bus.publish_and_wait(TaskCompleted(
        task_id="task-456",
        total_tokens=250,
        estimated_cost=0.003,
        final_output="BGP session is established.",
    ))

    # Small delay for async tasks to persist
    await asyncio.sleep(0.1)

    trace = await db.get_trace("task-456")
    assert trace is not None
    assert trace["task_input"] == "show ip bgp summary"
    assert trace["task_output"] == "BGP session is established."
    assert len(trace["spans"]) == 2

    # Verify UIState reconstruction from TraceDB record
    ui_state = UIState()
    ui_state.load_trace_from_db(trace)

    assert "task-456" in ui_state.tasks
    assert "node-agent-1" in ui_state.nodes
    assert "node-tool-1" in ui_state.nodes
    assert ui_state.nodes["node-tool-1"].parent_id == "node-agent-1"
    assert ui_state.nodes["node-agent-1"].total_tokens == 250
