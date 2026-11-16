"""
Tests for single-writer TraceDB architecture.
Validates:
  1. Thread-safe single-writer queue writes
  2. Concurrent writes from multiple threads / loops without "database is locked" errors
  3. Async read methods work properly across different loops
  4. Span and trace totals aggregation
"""
import asyncio
import concurrent.futures
import pytest
import tempfile
import time
import json
import sqlite3
from pathlib import Path
from services.trace_db import TraceDB, _SCHEMA_SQL, _TraceWriter
from utils.model_router import RoutedModelSelections, persist_router_audit_spans


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_traces.db"
        db = TraceDB(db_path)
        yield db
        # Cleanup writer thread
        if hasattr(db, "_writer"):
            db._writer.stop()


@pytest.mark.asyncio
async def test_single_writer_basic_write_and_read(temp_db):
    db = temp_db
    await db.save_trace(
        trace_id="t1",
        session_id="s1",
        task_input="Hello world",
        source="test",
        status="running",
    )
    await db.save_span(
        span_id="sp1",
        trace_id="t1",
        name="test_span",
        kind="agent",
        agent_name="test_agent",
        status="running",
    )
    await db.finish_span(
        span_id="sp1",
        trace_id="t1",
        status="done",
        output_payload="Span output",
        prompt_tokens=10,
        completion_tokens=20,
    )
    await db.finish_trace(
        trace_id="t1",
        status="done",
        task_output="Task completed output",
    )

    # Flush writer queue to disk
    db.flush()

    # Read back (async def method)
    trace = await db.get_trace("t1")
    assert trace is not None
    assert trace["trace_id"] == "t1"
    assert trace["status"] == "done"
    assert trace["total_tokens"] == 30
    assert len(trace["spans"]) == 1
    assert trace["spans"][0]["name"] == "test_span"


@pytest.mark.asyncio
async def test_router_wrapper_usage_is_not_double_counted(temp_db):
    """The router wrapper and provider expose identical usage callbacks."""
    db = temp_db
    await db.save_trace(trace_id="routed-usage", session_id="session")
    await db.save_span(
        span_id="wrapper",
        trace_id="routed-usage",
        name="RouterAwareLLM",
        kind="agent",
        model="RouterAwareLLM",
    )
    await db.finish_span(
        span_id="wrapper",
        trace_id="routed-usage",
        prompt_tokens=1_000,
        completion_tokens=100,
        cost_usd=0.25,
    )
    await db.save_span(
        span_id="provider",
        trace_id="routed-usage",
        name="ChatGoogleGenerativeAI",
        kind="agent",
        model="gemini-3-flash",
    )
    await db.finish_span(
        span_id="provider",
        trace_id="routed-usage",
        prompt_tokens=1_000,
        completion_tokens=100,
        cost_usd=0.25,
    )
    db.flush()

    trace = await db.get_trace("routed-usage")
    assert trace["total_tokens"] == 1_100
    assert trace["total_cost_usd"] == pytest.approx(0.25)
    # Diagnostic details are retained even though they are excluded from totals.
    wrapper = next(span for span in trace["spans"] if span["span_id"] == "wrapper")
    assert wrapper["total_tokens"] == 1_100


def test_startup_migration_repairs_historical_router_wrapper_usage(tmp_path):
    db_path = tmp_path / "historical-traces.db"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_SCHEMA_SQL)
        connection.execute(
            "INSERT INTO traces (trace_id, session_id, status, start_time, total_tokens, total_cost_usd) "
            "VALUES ('historical', 'session', 'done', 1, 2200, 0.5)"
        )
        for span_id, name, model in (
            ("wrapper", "RouterAwareLLM", "RouterAwareLLM"),
            ("provider", "ChatGoogleGenerativeAI", "gemini-3-flash"),
        ):
            connection.execute(
                "INSERT INTO spans "
                "(span_id, trace_id, name, kind, model, status, start_time, "
                " prompt_tokens, completion_tokens, total_tokens, cost_usd) "
                "VALUES (?, 'historical', ?, 'agent', ?, 'done', 1, 1000, 100, 1100, 0.25)",
                (span_id, name, model),
            )
        connection.execute(
            "INSERT INTO session_token_usage "
            "(session_id, model, agent_name, prompt_tokens, completion_tokens, "
            " total_tokens, cost_usd, calls_count, last_updated) "
            "VALUES ('session', 'RouterAwareLLM', 'model', 1000, 100, 1100, 0.25, 1, 1)"
        )
        connection.commit()

    db = TraceDB(db_path)
    db.flush()
    with sqlite3.connect(db_path) as connection:
        repaired = connection.execute(
            "SELECT total_tokens, total_cost_usd FROM traces WHERE trace_id = 'historical'"
        ).fetchone()
        wrapper_rows = connection.execute(
            "SELECT COUNT(*) FROM session_token_usage WHERE model = 'RouterAwareLLM'"
        ).fetchone()[0]
        marker = connection.execute(
            "SELECT value FROM trace_store_metadata WHERE key = 'router_wrapper_usage_v2'"
        ).fetchone()
    db.close()

    assert repaired == (1_100, 0.25)
    assert wrapper_rows == 0
    assert marker == ("complete",)


@pytest.mark.asyncio
async def test_scoped_trace_reads_isolate_owners_and_legacy_records(temp_db):
    db = temp_db
    await db.save_trace(trace_id="alice-1", session_id="sa", owner="alice")
    await db.save_trace(trace_id="bob-1", session_id="sb", owner="bob")
    await db.save_trace(trace_id="legacy-1", session_id="legacy")
    db.flush()

    alice = await db.list_traces(owner="alice", is_admin=False)
    assert [item["trace_id"] for item in alice] == ["alice-1"]
    assert await db.get_trace("bob-1", owner="alice", is_admin=False) is None
    assert await db.get_trace("legacy-1", owner="alice", is_admin=False) is None

    admin = await db.list_traces(owner="admin", is_admin=True)
    assert {item["trace_id"] for item in admin} == {"alice-1", "bob-1", "legacy-1"}


@pytest.mark.asyncio
async def test_trace_span_page_is_bounded(temp_db):
    db = temp_db
    await db.save_trace(trace_id="paged", session_id="sa", owner="alice")
    for index in range(4):
        await db.save_span(span_id=f"span-{index}", trace_id="paged", name=f"Span {index}")
    db.flush()

    trace = await db.get_trace(
        "paged", owner="alice", is_admin=False, span_limit=2, span_offset=1
    )
    assert trace is not None
    assert trace["span_total"] == 4
    assert [span["span_id"] for span in trace["spans"]] == ["span-1", "span-2"]


@pytest.mark.asyncio
async def test_routing_audit_is_persisted_as_bounded_trace_span(temp_db):
    await temp_db.save_trace(trace_id="routed", session_id="session", owner="alice")
    selections = RoutedModelSelections()
    selections.routing_decisions.append({
        "event_type": "routing_decision",
        "timestamp": time.time(),
        "selected_model": "gemini-3-flash",
        "selected_tier": "fast",
        "selection_reason": "Cost-optimized capable model",
        "estimated_cost_usd": 0.001,
        "analyzer": {
            "strategy": "openai_decisions",
            "model": "gpt-6-luna",
            "outcome": "accepted",
            "fallback": None,
            "latency_ms": 125,
            "usage": {"input_tokens": 15},
        },
    })

    await persist_router_audit_spans(temp_db, "routed", selections)
    temp_db.flush()
    trace = await temp_db.get_trace("routed", owner="alice", is_admin=False)

    span = next(item for item in trace["spans"] if item["kind"] == "routing")
    metadata = json.loads(span["metadata_json"])
    assert span["name"] == "OpenAI Decisions routing"
    assert metadata["routing_decision"]["analyzer"]["outcome"] == "accepted"
    assert json.loads(span["output_payload"])["selected_model"] == "gemini-3-flash"


def test_high_concurrency_multi_thread_writes(temp_db):
    """Simulate 20 concurrent threads doing 50 write ops each without locking."""
    db = temp_db
    num_threads = 20
    ops_per_thread = 50

    def worker(thread_idx):
        async def _run_ops():
            for i in range(ops_per_thread):
                t_id = f"trace-{thread_idx}-{i}"
                sp_id = f"span-{thread_idx}-{i}"
                await db.save_trace(trace_id=t_id, session_id=f"sess-{thread_idx}", task_input=f"Input {i}")
                await db.save_span(span_id=sp_id, trace_id=t_id, name=f"Node-{i}")
                await db.finish_span(span_id=sp_id, trace_id=t_id, prompt_tokens=5, completion_tokens=5)
                await db.finish_trace(trace_id=t_id, status="done")
        asyncio.run(_run_ops())

    with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker, t) for t in range(num_threads)]
        concurrent.futures.wait(futures)

    # Flush all 4000 enqueued write jobs to disk
    db.flush(timeout=10.0)

    traces = asyncio.run(db.list_traces(limit=2000))
    assert len(traces) == num_threads * ops_per_thread
    assert all(t["status"] == "done" for t in traces)
    assert all(t["total_tokens"] == 10 for t in traces)
