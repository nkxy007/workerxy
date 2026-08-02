"""
WorkerXY — Async Trace Database Store (`workerxy_traces.db`)
Provides persistent SQLite storage for execution traces, spans (graph nodes), and telemetry.
Fully schema-compatible with workerxy_monitor.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite

logger = logging.getLogger("workerxy.services.trace_db")

_DEFAULT_DB_DIR = Path.home() / ".workerxy_monitor" / "db"
_DEFAULT_DB_PATH = _DEFAULT_DB_DIR / "workerxy_traces.db"



class TraceDB:
    """Async SQLite database manager for traces and execution spans."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else _DEFAULT_DB_PATH

    async def initialize(self) -> None:
        """Create database directory and table schemas if not already created."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id         TEXT PRIMARY KEY,
                    session_id       TEXT NOT NULL,
                    task_input       TEXT,
                    task_output      TEXT,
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
            """)
            await conn.commit()
        logger.debug(f"[TraceDB] Initialized database at {self.db_path}")

    # ── Write Operations ──────────────────────────────────────────────────────

    async def save_trace(
        self,
        trace_id: str,
        session_id: str = "default",
        task_input: str = "",
        source: str = "workerxy",
        status: str = "running",
        start_time: Optional[float] = None,
    ) -> None:
        """Create or update high-level trace record."""
        now = time.time()
        start = start_time if start_time is not None else now
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO traces
                    (trace_id, session_id, task_input, task_output, source, status,
                     start_time, end_time, duration_seconds, total_spans, total_tokens,
                     total_cost_usd, error_count)
                VALUES (?, ?, ?, NULL, ?, ?, ?, NULL, NULL, 0, 0, 0.0, 0)
                ON CONFLICT(trace_id) DO UPDATE SET
                    task_input=excluded.task_input,
                    status=excluded.status
                """,
                (trace_id, session_id, task_input, source, status, start),
            )
            await conn.commit()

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
        """Create or update span record."""
        now = time.time()
        start = start_time if start_time is not None else now
        input_str = json.dumps(input_payload) if isinstance(input_payload, (dict, list)) else (str(input_payload) if input_payload is not None else None)
        meta_str = json.dumps(metadata) if metadata else None

        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO spans
                    (span_id, trace_id, parent_span_id, name, kind, agent_name, model,
                     status, start_time, end_time, duration_seconds, prompt_tokens,
                     completion_tokens, total_tokens, cost_usd, input_payload,
                     output_payload, error_message, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, 0, 0, 0.0, ?, NULL, NULL, ?)
                ON CONFLICT(span_id) DO UPDATE SET
                    status=excluded.status,
                    model=COALESCE(excluded.model, spans.model),
                    agent_name=COALESCE(excluded.agent_name, spans.agent_name),
                    input_payload=COALESCE(excluded.input_payload, spans.input_payload),
                    metadata_json=COALESCE(excluded.metadata_json, spans.metadata_json)
                """,
                (
                    span_id,
                    trace_id,
                    parent_span_id,
                    name,
                    kind,
                    agent_name,
                    model,
                    status,
                    start,
                    input_str,
                    meta_str,
                ),
            )
            await conn.commit()
            await self._update_trace_totals(conn, trace_id)

    async def finish_span(
        self,
        span_id: str,
        trace_id: str,
        status: str = "done",
        output_payload: Optional[Any] = None,
        error_message: Optional[str] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        end_time: Optional[float] = None,
    ) -> None:
        """Complete a span record with final metrics, outputs, or error info."""
        now = time.time()
        end = end_time if end_time is not None else now
        output_str = json.dumps(output_payload) if isinstance(output_payload, (dict, list)) else (str(output_payload) if output_payload is not None else None)
        total_tokens = prompt_tokens + completion_tokens

        async with aiosqlite.connect(self.db_path) as conn:
            # Fetch start_time to calculate duration
            async with conn.execute("SELECT start_time FROM spans WHERE span_id = ?", (span_id,)) as cursor:
                row = await cursor.fetchone()
                start_time = row[0] if row else end

            duration = max(0.0, end - start_time)

            await conn.execute(
                """
                UPDATE spans SET
                    status = ?,
                    end_time = ?,
                    duration_seconds = ?,
                    prompt_tokens = ?,
                    completion_tokens = ?,
                    total_tokens = ?,
                    cost_usd = ?,
                    output_payload = COALESCE(?, output_payload),
                    error_message = ?
                WHERE span_id = ?
                """,
                (
                    status,
                    end,
                    duration,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    cost_usd,
                    output_str,
                    error_message,
                    span_id,
                ),
            )
            await conn.commit()
            await self._update_trace_totals(conn, trace_id)

    async def finish_trace(
        self,
        trace_id: str,
        status: str = "done",
        task_output: Optional[str] = None,
        error_message: Optional[str] = None,
        end_time: Optional[float] = None,
    ) -> None:
        """Mark a trace as completed, cancelled, or failed and compute total stats."""
        now = time.time()
        end = end_time if end_time is not None else now

        async with aiosqlite.connect(self.db_path) as conn:
            async with conn.execute("SELECT start_time FROM traces WHERE trace_id = ?", (trace_id,)) as cursor:
                row = await cursor.fetchone()
                start_time = row[0] if row else end

            duration = max(0.0, end - start_time)

            await conn.execute(
                """
                UPDATE traces SET
                    status = ?,
                    end_time = ?,
                    duration_seconds = ?,
                    task_output = COALESCE(?, task_output)
                WHERE trace_id = ?
                """,
                (status, end, duration, task_output, trace_id),
            )
            await conn.commit()
            await self._update_trace_totals(conn, trace_id)

    async def _update_trace_totals(self, conn: aiosqlite.Connection, trace_id: str) -> None:
        """Recalculate total_spans, total_tokens, total_cost_usd, and error_count for a trace."""
        async with conn.execute(
            """
            SELECT
                COUNT(*),
                COALESCE(SUM(total_tokens), 0),
                COALESCE(SUM(cost_usd), 0.0),
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END)
            FROM spans WHERE trace_id = ?
            """,
            (trace_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                count, tokens, cost, errors = row
                await conn.execute(
                    """
                    UPDATE traces SET
                        total_spans = ?,
                        total_tokens = ?,
                        total_cost_usd = ?,
                        error_count = ?
                    WHERE trace_id = ?
                    """,
                    (count, tokens, cost, errors or 0, trace_id),
                )
                await conn.commit()

    # ── Read Operations ───────────────────────────────────────────────────────

    async def get_trace(self, trace_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a full trace by ID including all spans."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return None
                trace = dict(row)

            async with conn.execute(
                "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_time ASC", (trace_id,)
            ) as cursor:
                span_rows = await cursor.fetchall()
                trace["spans"] = [dict(s) for s in span_rows]

            return trace

    async def list_traces(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """List summary trace records ordered by start_time descending."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM traces ORDER BY start_time DESC LIMIT ? OFFSET ?", (limit, offset)
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]


# Process-level singleton instance
_instance: Optional[TraceDB] = None


def get_trace_db(db_path: Optional[Path | str] = None) -> TraceDB:
    global _instance
    if _instance is None or db_path is not None:
        _instance = TraceDB(db_path)
    return _instance
