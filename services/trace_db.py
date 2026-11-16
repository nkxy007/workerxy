"""
WorkerXY — Trace Database Store (workerxy_traces.db)

ARCHITECTURE: Single-writer, multi-reader.

  WRITES — A daemon thread (_TraceWriter) owns the only sqlite3 write
  connection.  Callers enqueue jobs (SQL + params, or a callable) via a
  thread-safe queue.Queue and return immediately.  No asyncio event loop
  involved, no aiosqlite, no locking possible.

  READS — synchronous sqlite3 with WAL mode (concurrent reads are safe).
  Read methods are declared `async def` so existing TUI code can still
  `await db.list_traces()` / `await db.get_trace()` without changes.
  They contain no `await` internally — they just return the result.

This design eliminates:
  • SQLite "database is locked" (single writer, serialised queue)
  • "Event loop is closed" / "coroutine ignored GeneratorExit"
    (no aiosqlite background threads tied to any event loop)
  • Multi-user Streamlit contention (all sessions share one writer thread)
"""
from __future__ import annotations

import json
import hashlib
import logging
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("workerxy.services.trace_db")

_DEFAULT_DB_DIR = Path.home() / ".workerxy_monitor" / "db"
_DEFAULT_DB_PATH = _DEFAULT_DB_DIR / "workerxy_traces.db"

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS traces (
    trace_id         TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL,
    owner            TEXT,
    task_input       TEXT,
    task_output      TEXT,
    error_message    TEXT,
    source           TEXT DEFAULT 'workerxy',
    status           TEXT NOT NULL,
    start_time       REAL NOT NULL,
    end_time         REAL,
    duration_seconds REAL,
    total_spans      INTEGER DEFAULT 0,
    total_tokens     INTEGER DEFAULT 0,
    total_cost_usd   REAL DEFAULT 0.0,
    error_count      INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS spans (
    span_id           TEXT PRIMARY KEY,
    trace_id          TEXT NOT NULL,
    parent_span_id    TEXT,
    name              TEXT NOT NULL,
    kind              TEXT NOT NULL,
    agent_name        TEXT,
    model             TEXT,
    status            TEXT NOT NULL,
    start_time        REAL NOT NULL,
    end_time          REAL,
    duration_seconds  REAL,
    prompt_tokens     INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens      INTEGER DEFAULT 0,
    cost_usd          REAL DEFAULT 0.0,
    input_payload     TEXT,
    output_payload    TEXT,
    error_message     TEXT,
    metadata_json     TEXT,
    FOREIGN KEY(trace_id) REFERENCES traces(trace_id)
);

CREATE TABLE IF NOT EXISTS evaluations (
    score_id        TEXT PRIMARY KEY,
    trace_id        TEXT NOT NULL,
    span_id         TEXT,
    metric_name     TEXT NOT NULL,
    score           REAL NOT NULL,
    evaluator_name  TEXT DEFAULT 'llm-judge',
    evaluator_model TEXT,
    rationale       TEXT,
    timestamp       REAL NOT NULL,
    metadata_json   TEXT,
    FOREIGN KEY(trace_id) REFERENCES traces(trace_id)
);

CREATE TABLE IF NOT EXISTS session_token_usage (
    session_id          TEXT NOT NULL,
    model               TEXT NOT NULL,
    agent_name          TEXT NOT NULL DEFAULT 'main_agent',
    prompt_tokens       INTEGER DEFAULT 0,
    completion_tokens   INTEGER DEFAULT 0,
    total_tokens        INTEGER DEFAULT 0,
    cost_usd            REAL DEFAULT 0.0,
    calls_count         INTEGER DEFAULT 0,
    last_updated        REAL NOT NULL,
    PRIMARY KEY (session_id, model, agent_name)
);
CREATE INDEX IF NOT EXISTS idx_session_token_usage_session ON session_token_usage(session_id);
CREATE INDEX IF NOT EXISTS idx_traces_session_started ON traces(session_id, start_time DESC);
CREATE INDEX IF NOT EXISTS idx_spans_trace_id ON spans(trace_id);

CREATE TABLE IF NOT EXISTS trace_store_metadata (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_trace_events (
 event_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL,
 timestamp TEXT NOT NULL, branch TEXT NOT NULL, sequence INTEGER NOT NULL,
 event_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS context_trace_events_trace ON context_trace_events(trace_id,timestamp,branch,sequence);
"""

# Type alias for writer jobs
_Job = Union[Tuple[str, tuple], Callable[[sqlite3.Connection], None]]


# ─── Single-writer background thread ─────────────────────────────────────────

class _TraceWriter:
    """
    Daemon thread that owns the only write connection to SQLite.

    Callers enqueue jobs via put() and return immediately (fire-and-forget).
    Each job is either:
      • (sql: str, params: tuple)  — executed directly
      • callable(conn)             — for multi-step read-then-write operations
                                     (e.g. finish_span needs start_time first)
    """

    def __init__(self, db_path: Path) -> None:
        self._q: queue.Queue[Optional[_Job]] = queue.Queue()
        self._db_path = db_path
        self._ready = threading.Event()
        self._t = threading.Thread(
            target=self._run, daemon=True, name="workerxy-trace-writer"
        )
        self._t.start()
        # Wait for schema creation before returning (max 5s)
        if not self._ready.wait(timeout=5):
            logger.warning("[TraceWriter] schema init timed out — DB may not be ready")

    def _run(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False, timeout=30)
        conn.executescript(_SCHEMA_SQL)
        try:
            conn.execute("ALTER TABLE traces ADD COLUMN error_message TEXT;")
        except sqlite3.OperationalError:
            pass  # column already exists
        try:
            conn.execute("ALTER TABLE traces ADD COLUMN owner TEXT;")
        except sqlite3.OperationalError:
            pass  # column already exists
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traces_owner_started "
            "ON traces(owner, start_time DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traces_session_started "
            "ON traces(session_id, start_time DESC)"
        )
        migration_key = "router_wrapper_usage_v2"
        migrated = conn.execute(
            "SELECT 1 FROM trace_store_metadata WHERE key = ?", (migration_key,)
        ).fetchone()
        if not migrated:
            # RouterAwareLLM is a transparent callback wrapper. Older releases
            # persisted its copied provider usage as if it were another model
            # invocation. Repair those derived aggregates once; the concrete
            # provider spans remain the durable billing evidence.
            conn.execute(
                "DELETE FROM session_token_usage "
                "WHERE lower(replace(model, '-', '')) = 'routerawarellm'"
            )
            conn.execute(
                """
                UPDATE traces
                SET total_tokens = COALESCE((
                        SELECT SUM(CASE
                            WHEN lower(replace(COALESCE(s.name, ''), '-', '')) = 'routerawarellm'
                              OR lower(replace(COALESCE(s.model, ''), '-', '')) = 'routerawarellm'
                            THEN 0 ELSE s.total_tokens END)
                        FROM spans AS s WHERE s.trace_id = traces.trace_id
                    ), 0),
                    total_cost_usd = COALESCE((
                        SELECT SUM(CASE
                            WHEN lower(replace(COALESCE(s.name, ''), '-', '')) = 'routerawarellm'
                              OR lower(replace(COALESCE(s.model, ''), '-', '')) = 'routerawarellm'
                            THEN 0.0 ELSE s.cost_usd END)
                        FROM spans AS s WHERE s.trace_id = traces.trace_id
                    ), 0.0)
                """
            )
            conn.execute(
                "INSERT INTO trace_store_metadata (key, value) VALUES (?, ?)",
                (migration_key, "complete"),
            )
        conn.commit()
        logger.debug(f"[TraceWriter] ready at {self._db_path}")
        self._ready.set()

        while True:
            job = self._q.get()
            if job is None:          # sentinel — stop the thread
                conn.close()
                break
            try:
                if callable(job):
                    job(conn)        # multi-step callable (does its own commit)
                else:
                    sql, params = job
                    conn.execute(sql, params)
                    conn.commit()
            except Exception as exc:
                logger.error(f"[TraceWriter] write error: {exc}", exc_info=True)

    def put(self, job: _Job) -> None:
        """Enqueue a write job.  Thread-safe.  Never blocks.  Never raises."""
        self._q.put(job)

    def flush(self, timeout: float = 10.0) -> None:
        """Block until all currently enqueued write jobs have been processed."""
        # Enqueue a sentinel marker function and wait for it to execute
        done_evt = threading.Event()
        def _marker(conn):
            done_evt.set()
        self._q.put(_marker)
        done_evt.wait(timeout=timeout)

    def stop(self) -> None:
        """Signal the writer thread to drain and exit cleanly."""
        self._q.put(None)


# ─── TraceDB ──────────────────────────────────────────────────────────────────

class TraceDB:
    """
    Trace store backed by a synchronous single-writer thread.

    Write methods  — synchronous, fire-and-forget (queue.put, returns in < 1µs).
    Read  methods  — declared async def for TUI backward compatibility
                     (TUI uses `await db.get_trace()`), but implemented with
                     synchronous sqlite3 so they are safe on any event loop.
    """

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else _DEFAULT_DB_PATH
        self._writer = _get_writer(self.db_path)

    async def initialize(self) -> None:
        """No-op: schema is guaranteed by _TraceWriter.__init__."""
        pass

    def flush(self, timeout: float = 10.0) -> None:
        """Flush any pending background writes to disk."""
        self._writer.flush(timeout=timeout)

    def close(self) -> None:
        """Flush and stop background writer thread."""
        self._writer.stop()

    # ── Write Operations (fire-and-forget to single writer queue) ─────────────

    async def save_trace(
        self,
        trace_id: str,
        session_id: str = "default",
        task_input: Any = "",
        source: str = "workerxy",
        status: str = "running",
        start_time: Optional[float] = None,
        owner: Optional[str] = None,
    ) -> None:
        """Create or upsert a trace record. Returns immediately."""
        start = start_time if start_time is not None else time.time()
        input_str = (
            json.dumps(task_input, default=str)
            if isinstance(task_input, (dict, list))
            else (str(task_input) if task_input is not None else "")
        )
        logger.info(f"📊 [TraceDB] Trace saved: trace_id={trace_id}, session_id={session_id}, source={source}")
        self._writer.put((
            """
            INSERT INTO traces
                (trace_id, session_id, owner, task_input, task_output, source, status,
                 start_time, end_time, duration_seconds, total_spans, total_tokens,
                 total_cost_usd, error_count)
            VALUES (?, ?, ?, ?, NULL, ?, ?, ?, NULL, NULL, 0, 0, 0.0, 0)
            ON CONFLICT(trace_id) DO UPDATE SET
                task_input = excluded.task_input,
                status     = excluded.status,
                owner      = COALESCE(excluded.owner, traces.owner)
            """,
            (trace_id, session_id, owner or None, input_str, source, status, start),
        ))

    async def save_span(
        self,
        span_id: str,
        trace_id: str,
        name: str,
        kind: str = "agent",
        parent_span_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        model: Optional[str] = None,
        status: str = "running",
        start_time: Optional[float] = None,
        input_payload: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Create or upsert a span record. Returns immediately."""
        start = start_time if start_time is not None else time.time()
        input_str = (
            json.dumps(input_payload, default=str)
            if isinstance(input_payload, (dict, list))
            else (str(input_payload) if input_payload is not None else None)
        )
        meta_str = json.dumps(metadata, default=str) if metadata else None

        def _job(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO spans
                    (span_id, trace_id, parent_span_id, name, kind, agent_name,
                     model, status, start_time, end_time, duration_seconds,
                     prompt_tokens, completion_tokens, total_tokens, cost_usd,
                     input_payload, output_payload, error_message, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, 0, 0, 0.0, ?, NULL, NULL, ?)
                ON CONFLICT(span_id) DO UPDATE SET
                    status       = excluded.status,
                    model        = COALESCE(excluded.model,       spans.model),
                    agent_name   = COALESCE(excluded.agent_name,  spans.agent_name),
                    input_payload= COALESCE(excluded.input_payload, spans.input_payload),
                    metadata_json= COALESCE(excluded.metadata_json, spans.metadata_json)
                """,
                (span_id, trace_id, parent_span_id, name, kind, agent_name,
                 model, status, start, input_str, meta_str),
            )
            conn.commit()
            _update_trace_totals(conn, trace_id)

        self._writer.put(_job)

    async def finish_span(
        self,
        span_id: str,
        trace_id: str,
        status: str = "done",
        output_payload: Optional[Any] = None,
        error_message: Optional[Any] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        end_time: Optional[float] = None,
    ) -> None:
        """Finalise a span with metrics and output. Returns immediately."""
        end = end_time if end_time is not None else time.time()
        output_str = (
            json.dumps(output_payload, default=str)
            if isinstance(output_payload, (dict, list))
            else (str(output_payload) if output_payload is not None else None)
        )
        err_str = str(error_message) if error_message is not None else None
        total_tokens = prompt_tokens + completion_tokens
        logger.info(f"📊 [TraceDB] Span finished: span_id={span_id}, trace_id={trace_id}, prompt_tokens={prompt_tokens}, completion_tokens={completion_tokens}, cost_usd=${cost_usd:.6f}")

        def _job(conn: sqlite3.Connection) -> None:
            # Read start_time (writer thread — no locking issue, single connection)
            row = conn.execute(
                "SELECT start_time FROM spans WHERE span_id = ?", (span_id,)
            ).fetchone()
            start_t = row[0] if row else end
            duration = max(0.0, end - start_t)
            conn.execute(
                """
                UPDATE spans SET
                    status            = ?,
                    end_time          = ?,
                    duration_seconds  = ?,
                    prompt_tokens     = ?,
                    completion_tokens = ?,
                    total_tokens      = ?,
                    cost_usd          = ?,
                    output_payload    = COALESCE(?, output_payload),
                    error_message     = ?
                WHERE span_id = ?
                """,
                (status, end, duration, prompt_tokens, completion_tokens,
                 total_tokens, cost_usd, output_str, err_str, span_id),
            )
            conn.commit()
            _update_trace_totals(conn, trace_id)

        self._writer.put(_job)

    async def finish_trace(
        self,
        trace_id: str,
        status: str = "done",
        task_output: Optional[Any] = None,
        error_message: Optional[Any] = None,
        end_time: Optional[float] = None,
    ) -> None:
        """Mark a trace as completed/failed. Returns immediately."""
        end = end_time if end_time is not None else time.time()
        output_str = (
            json.dumps(task_output, default=str)
            if isinstance(task_output, (dict, list))
            else (str(task_output) if task_output is not None else None)
        )
        err_str = str(error_message) if error_message is not None else None
        logger.info(f"📊 [TraceDB] Trace finished: trace_id={trace_id}, status={status}")

        def _job(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT start_time FROM traces WHERE trace_id = ?", (trace_id,)
            ).fetchone()
            start_t = row[0] if row else end
            duration = max(0.0, end - start_t)
            conn.execute(
                """
                UPDATE traces SET
                    status           = ?,
                    end_time         = ?,
                    duration_seconds = ?,
                    task_output      = COALESCE(?, task_output),
                    error_message    = COALESCE(?, error_message)
                WHERE trace_id = ?
                """,
                (status, end, duration, output_str, err_str, trace_id),
            )
            conn.commit()
            _update_trace_totals(conn, trace_id)

        self._writer.put(_job)

    async def record_session_tokens(
        self,
        session_id: str,
        model: str,
        agent_name: str = "main_agent",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> None:
        """Record/accumulate token usage and cost for a session, model, and agent."""
        if not session_id or not model:
            return
        t = timestamp if timestamp is not None else time.time()
        total_tokens = max(0, prompt_tokens) + max(0, completion_tokens)
        prompt_tok = max(0, prompt_tokens)
        comp_tok = max(0, completion_tokens)
        cost = max(0.0, cost_usd)
        agent = agent_name or "main_agent"
        logger.info(f"📊 [TraceDB] Recording session tokens: session_id={session_id}, model={model}, agent={agent}, prompt_tokens={prompt_tok}, completion_tokens={comp_tok}, cost_usd=${cost:.6f}")

        def _job(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO session_token_usage (
                    session_id, model, agent_name, prompt_tokens,
                    completion_tokens, total_tokens, cost_usd, calls_count, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(session_id, model, agent_name) DO UPDATE SET
                    prompt_tokens     = session_token_usage.prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = session_token_usage.completion_tokens + excluded.completion_tokens,
                    total_tokens      = session_token_usage.total_tokens + excluded.total_tokens,
                    cost_usd          = session_token_usage.cost_usd + excluded.cost_usd,
                    calls_count       = session_token_usage.calls_count + 1,
                    last_updated      = excluded.last_updated
                """,
                (session_id, model, agent, prompt_tok, comp_tok, total_tokens, cost, t),
            )
            conn.commit()

        self._writer.put(_job)

    def ingest_context_events(self, events: list[dict]) -> list[str]:
        """Commit safe outbox events through the existing single writer, then ACK."""
        from custom_middleware.context_journal import EVENTS, runtime_context, safe_payload
        import re
        from datetime import datetime

        accepted, failures = [], []
        done = threading.Event()
        def write(connection):
            try:
                connection.execute('BEGIN IMMEDIATE')
                for event in events[:1000]:
                    if (not re.fullmatch(r'ctxevt-[a-f0-9]{64}', str(event.get('event_id', '')))
                            or not re.fullmatch(r'ctxop-[a-f0-9]{32}', str(event.get('context_operation_id', '')))
                            or not re.fullmatch(r'[a-f0-9]{64}', str(event.get('branch', '')))
                            or event.get('event_type') not in EVENTS
                            or type(event.get('sequence')) is not int or event['sequence'] < 1):
                        continue
                    context = runtime_context(event)
                    row = connection.execute('SELECT owner,session_id FROM traces WHERE trace_id=?',
                        (context.get('trace_id'),)).fetchone()
                    if row is None or context.get('session_id') != row[1]:
                        continue
                    if context.get('owner_hash') != hashlib.sha256((row[0] or '').encode()).hexdigest():
                        continue
                    timestamp = str(event.get('timestamp', ''))
                    datetime.fromisoformat(timestamp)
                    clean = {key:event[key] for key in ('event_id','context_operation_id','branch','sequence','event_type')}
                    clean.update(context)
                    clean.update(timestamp=timestamp, summary=safe_payload(event.get('summary')))
                    encoded = json.dumps(clean, sort_keys=True)
                    previous = connection.execute('SELECT event_json FROM context_trace_events WHERE event_id=?', (clean['event_id'],)).fetchone()
                    if previous is not None and previous[0] != encoded:
                        continue
                    connection.execute('INSERT OR IGNORE INTO context_trace_events VALUES(?,?,?,?,?,?)', (
                        clean['event_id'], context['trace_id'], timestamp, clean['branch'],clean['sequence'],encoded))
                    accepted.append(clean['event_id'])
                connection.commit()
            except Exception as exc:
                connection.rollback()
                failures.append(type(exc).__name__)
                accepted.clear()
            finally:
                done.set()
        self._writer.put(write)
        if not done.wait(10):
            raise TimeoutError('Context trace delivery has not acknowledged commit')
        if failures:
            raise RuntimeError('Context trace delivery did not commit')
        return accepted

    # ── Read Operations ───────────────────────────────────────────────────────
    # Declared async def for TUI backward compat (TaskManager does `await db.get_trace()`).
    # Implemented with synchronous sqlite3 — safe on any event loop, no aiosqlite.

    async def get_trace(
        self,
        trace_id: str,
        *,
        owner: Optional[str] = None,
        is_admin: bool = True,
        include_all_attributed: bool = False,
        span_limit: Optional[int] = None,
        span_offset: int = 0,
        context_limit: int = 100,
        context_offset: int = 0,
    ) -> Optional[Dict[str, Any]]:
        """Fetch a trace, optionally enforcing owner scope and bounding spans.

        ``is_admin=True`` remains the default for compatibility with existing
        Streamlit, CLI and TUI callers. Multi-user surfaces must pass their
        authenticated owner and explicit administrator state.
        """
        self.flush()
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            if is_admin:
                row = conn.execute(
                    "SELECT * FROM traces WHERE trace_id = ?", (trace_id,)
                ).fetchone()
            elif include_all_attributed:
                row = conn.execute(
                    "SELECT * FROM traces WHERE trace_id = ? AND COALESCE(owner, '') <> ''",
                    (trace_id,),
                ).fetchone()
            elif owner:
                row = conn.execute(
                    "SELECT * FROM traces WHERE trace_id = ? AND owner = ?",
                    (trace_id, owner),
                ).fetchone()
            else:
                row = None
            if not row:
                return None
            trace = dict(row)
            span_total = int(conn.execute(
                "SELECT COUNT(*) FROM spans WHERE trace_id = ?", (trace_id,)
            ).fetchone()[0])
            if span_limit is None:
                span_rows = conn.execute(
                    "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_time ASC",
                    (trace_id,),
                ).fetchall()
            else:
                bounded_limit = max(1, min(int(span_limit), 200))
                bounded_offset = max(0, int(span_offset))
                span_rows = conn.execute(
                    "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_time ASC LIMIT ? OFFSET ?",
                    (trace_id, bounded_limit, bounded_offset),
                ).fetchall()
            trace["spans"] = [dict(s) for s in span_rows]
            trace["span_total"] = span_total
            total = conn.execute('SELECT count(*) FROM context_trace_events WHERE trace_id=?', (trace_id,)).fetchone()[0]
            offset, limit = max(0, int(context_offset)), max(1, min(200, int(context_limit)))
            rows = conn.execute('SELECT event_json FROM context_trace_events WHERE trace_id=? ORDER BY timestamp,branch,sequence LIMIT ? OFFSET ?',
                (trace_id, limit, offset)).fetchall()
            trace['context_lifecycle'] = {'events':[json.loads(item[0]) for item in rows],
                'offset':offset, 'limit':limit, 'total':total, 'has_more':offset + len(rows) < total,
                'next_offset':offset + len(rows) if offset + len(rows) < total else None,
                'status':'available'}
            return trace
        finally:
            conn.close()

    async def get_session_token_summary(self, session_id: str) -> Dict[str, Any]:
        """Return aggregated token and cost breakdown for a session."""
        self.flush()
        if not self.db_path.exists():
            return {
                "session_id": session_id,
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated_cost_usd": 0.0,
                "by_model": {},
                "by_agent": {},
            }
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT model, agent_name, prompt_tokens, completion_tokens, total_tokens, cost_usd, calls_count
                FROM session_token_usage
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchall()

            total_tokens = 0
            prompt_tokens = 0
            completion_tokens = 0
            total_cost_usd = 0.0
            by_model: Dict[str, Dict[str, Any]] = {}
            by_agent: Dict[str, Dict[str, Any]] = {}

            for r in rows:
                m = r["model"]
                a = r["agent_name"]
                p = r["prompt_tokens"]
                c = r["completion_tokens"]
                tot = r["total_tokens"]
                cost = r["cost_usd"]
                calls = r["calls_count"]

                total_tokens += tot
                prompt_tokens += p
                completion_tokens += c
                total_cost_usd += cost

                # Aggregate by_model
                if m not in by_model:
                    by_model[m] = {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "estimated_cost_usd": 0.0,
                        "calls_count": 0,
                    }
                by_model[m]["prompt_tokens"] += p
                by_model[m]["completion_tokens"] += c
                by_model[m]["total_tokens"] += tot
                by_model[m]["estimated_cost_usd"] = round(by_model[m]["estimated_cost_usd"] + cost, 6)
                by_model[m]["calls_count"] += calls

                # Aggregate by_agent
                if a not in by_agent:
                    by_agent[a] = {
                        "model": m,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                        "calls_count": 0,
                    }
                by_agent[a]["prompt_tokens"] += p
                by_agent[a]["completion_tokens"] += c
                by_agent[a]["total_tokens"] += tot
                by_agent[a]["cost_usd"] = round(by_agent[a]["cost_usd"] + cost, 6)
                by_agent[a]["calls_count"] += calls

            return {
                "session_id": session_id,
                "total_tokens": total_tokens,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "estimated_cost_usd": round(total_cost_usd, 6),
                "by_model": by_model,
                "by_agent": by_agent,
            }
        finally:
            conn.close()

    async def list_traces(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        owner: Optional[str] = None,
        is_admin: bool = True,
        include_all_attributed: bool = False,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List trace summaries with an optional explicit authorization scope."""
        self.flush()
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            # Keep the low-level local API backward compatible. Multi-user
            # callers are bounded by AgentService.telemetry_list_traces().
            bounded_limit = max(1, int(limit))
            bounded_offset = max(0, int(offset))
            clauses: List[str] = []
            params: List[Any] = []
            if not is_admin and include_all_attributed:
                clauses.append("COALESCE(owner, '') <> ''")
            elif not is_admin:
                if not owner:
                    return []
                clauses.append("owner = ?")
                params.append(owner)
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM traces{where} ORDER BY start_time DESC LIMIT ? OFFSET ?",
                (*params, bounded_limit, bounded_offset),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ─── Module-level helpers ─────────────────────────────────────────────────────

def _update_trace_totals(conn: sqlite3.Connection, trace_id: str) -> None:
    """Recalculate trace aggregate metrics.  Called inside the writer thread.

    ``RouterAwareLLM`` is a transparent LangChain wrapper around the concrete
    provider model.  LangChain reports the provider response (including its
    usage metadata) for both callback runs, so counting the wrapper would bill
    the same model invocation twice.  Keep the wrapper span for diagnostics,
    but only concrete model spans contribute usage and cost to trace totals.
    """
    row = conn.execute(
        """
        SELECT
            COUNT(*),
            COALESCE(SUM(
                CASE WHEN lower(replace(COALESCE(name, ''), '-', '')) = 'routerawarellm'
                           OR lower(replace(COALESCE(model, ''), '-', '')) = 'routerawarellm'
                     THEN 0 ELSE total_tokens END
            ), 0),
            COALESCE(SUM(
                CASE WHEN lower(replace(COALESCE(name, ''), '-', '')) = 'routerawarellm'
                           OR lower(replace(COALESCE(model, ''), '-', '')) = 'routerawarellm'
                     THEN 0.0 ELSE cost_usd END
            ), 0.0),
            SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END)
        FROM spans WHERE trace_id = ?
        """,
        (trace_id,),
    ).fetchone()
    if row:
        count, tokens, cost, errors = row
        conn.execute(
            """
            UPDATE traces SET
                total_spans    = ?,
                total_tokens   = ?,
                total_cost_usd = ?,
                error_count    = ?
            WHERE trace_id = ?
            """,
            (count, tokens, cost, errors or 0, trace_id),
        )
        conn.commit()
        logger.info(f"📊 [TraceDB] Trace totals updated: trace_id={trace_id}, total_spans={count}, total_tokens={tokens}, total_cost_usd=${cost:.6f}")


# ─── Process-level singletons ─────────────────────────────────────────────────

_writers: Dict[Path, _TraceWriter] = {}
_db_singleton: Optional[TraceDB] = None


def _get_writer(db_path: Path) -> _TraceWriter:
    resolved = db_path.resolve()
    if resolved not in _writers:
        _writers[resolved] = _TraceWriter(resolved)
    return _writers[resolved]


def get_trace_db(db_path: Optional[Path | str] = None) -> TraceDB:
    global _db_singleton
    if _db_singleton is None or db_path is not None:
        _db_singleton = TraceDB(db_path)
    return _db_singleton
