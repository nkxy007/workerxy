"""
monitorability/accuracy_recorder.py
=====================================
Flight Recorder and Accuracy Database for the WorkerXY monitorability system.

- FlightRecorder: captures task completion data (output, tools used, severity)
  from the final agent response and writes it to AccuracyDB.

- AccuracyDB: wraps aiosqlite at:
    ~/.net-deepagent/db/monitorability/accuracy_reviews.db

  Tables:
    tasks           — one row per completed task
    accuracy_reviews — one row per human review

Usage:
    from monitorability.accuracy_recorder import FlightRecorder, AccuracyDB

    # Initialise once (e.g. at app start):
    db = AccuracyDB()
    await db.initialise()
    recorder = FlightRecorder(db)

    # After each task completes:
    await recorder.record(
        session_id="abc123",
        full_response="The root cause is ...",
        tool_names=["net_get_mac", "search_internet"],
        severity="normal",
    )
"""

from __future__ import annotations

import json
import logging
import random
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

logger = logging.getLogger(__name__)

# ── Database path ──────────────────────────────────────────────────────────────
_DB_DIR = Path.home() / ".net-deepagent" / "db" / "monitorability"
_DB_PATH = _DB_DIR / "accuracy_reviews.db"

# ── Accuracy weights ───────────────────────────────────────────────────────────
ACCURACY_WEIGHTS: Dict[str, float] = {
    "CORRECT": 1.0,
    "PARTIALLY_CORRECT": 0.5,
    "INCORRECT": 0.0,
    "UNKNOWN": 0.0,
}

# Fraction of normal (non-critical, non-failed) tasks to include in review queue
# Set to 1.0 as per user request to review all tasks when monitorability is enabled.
NORMAL_SAMPLE_RATE = 1.0


# ── AccuracyDB ─────────────────────────────────────────────────────────────────

class AccuracyDB:
    """Async SQLite wrapper for the monitorability accuracy database.

    Creates the database file and schema on first use.

    Args:
        db_path: Override the default database path (used in tests).
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path: Path = Path(db_path) if db_path else _DB_PATH

    async def initialise(self) -> None:
        """Create the DB directory and tables if they don't already exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id      TEXT PRIMARY KEY,
                    timestamp    TEXT NOT NULL,
                    session_id   TEXT,
                    agent_id     TEXT,
                    agent_output TEXT,
                    confidence   REAL,
                    tool_outputs TEXT,
                    severity     TEXT,
                    task_input   TEXT,
                    llm_model    TEXT
                );

                CREATE TABLE IF NOT EXISTS accuracy_reviews (
                    review_id     TEXT PRIMARY KEY,
                    task_id       TEXT NOT NULL,
                    reviewer      TEXT DEFAULT 'human',
                    review_result TEXT NOT NULL,
                    efficiency_result TEXT DEFAULT 'UNKNOWN',
                    comments      TEXT,
                    timestamp     TEXT NOT NULL,
                    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
                );
            """)
            
            try:
                await conn.execute("ALTER TABLE tasks ADD COLUMN task_input TEXT")
            except aiosqlite.OperationalError:
                pass
                
            try:
                await conn.execute("ALTER TABLE tasks ADD COLUMN llm_model TEXT")
            except aiosqlite.OperationalError:
                pass

            try:
                await conn.execute("ALTER TABLE tasks ADD COLUMN username TEXT")
            except aiosqlite.OperationalError:
                pass

            try:
                await conn.execute("ALTER TABLE tasks ADD COLUMN role TEXT")
            except aiosqlite.OperationalError:
                pass
                
            try:
                await conn.execute("ALTER TABLE accuracy_reviews ADD COLUMN efficiency_result TEXT")
            except aiosqlite.OperationalError:
                pass

            await conn.commit()
        logger.debug(f"[AccuracyDB] Database initialised at {self.db_path}")

    # ── Write operations ───────────────────────────────────────────────────────

    async def create_task_record(
        self,
        *,
        task_id: str,
        session_id: str,
        agent_output: str,
        confidence: Optional[float],
        tool_outputs: List[str],
        severity: str,
        agent_id: str = "net-agent",
        task_input: str = "",
        llm_model: str = "",
        username: str = "",
        role: str = "",
    ) -> None:
        """Insert a new task record.

        Args:
            task_id: Unique identifier (usually session_id + timestamp UUID).
            session_id: The UI/TUI session this task belongs to.
            agent_output: The final text response from the agent.
            confidence: Confidence score if extracted from the response (or None).
            tool_outputs: List of tool names called during this task.
            severity: One of 'critical', 'failed', or 'normal'.
            agent_id: Name of the agent that handled the task.
            task_input: The user's original prompt or task description.
            llm_model: The name of the LLM model used.
            username: The authenticated username (from current_authz).
            role: The primary role of the authenticated user.
        """
        ts = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO tasks
                    (task_id, timestamp, session_id, agent_id, agent_output,
                     confidence, tool_outputs, severity, task_input, llm_model,
                     username, role)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    ts,
                    session_id,
                    agent_id,
                    str(agent_output)[:4000] if not isinstance(agent_output, list) else "".join([
                        block.get("text", "") if isinstance(block, dict) and block.get("type") == "text" 
                        else str(block) if isinstance(block, str) else ""
                        for block in agent_output
                    ]),
                    confidence,
                    json.dumps(tool_outputs),
                    severity,
                    task_input,
                    llm_model,
                    username,
                    role,
                ),
            )
            await conn.commit()
        logger.debug(f"[AccuracyDB] Task recorded: {task_id} (severity={severity}, user={username})")

    async def add_review(
        self,
        *,
        task_id: str,
        review_result: str,
        efficiency_result: str = "UNKNOWN",
        reviewer: str = "human",
        comments: str = "",
    ) -> str:
        """Insert a human review for an existing task.

        Args:
            task_id: The task being reviewed.
            review_result: One of CORRECT / PARTIALLY_CORRECT / INCORRECT / UNKNOWN.
            reviewer: Identifier for the reviewer (default 'human').
            comments: Optional free-text comment.

        Returns:
            The generated review_id.

        Raises:
            ValueError: If review_result is not a valid label.
        """
        valid = set(ACCURACY_WEIGHTS.keys())
        if review_result not in valid:
            raise ValueError(f"review_result must be one of {valid}, got {review_result!r}")

        review_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO accuracy_reviews
                    (review_id, task_id, reviewer, review_result, efficiency_result, comments, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (review_id, task_id, reviewer, review_result, efficiency_result, comments, ts),
            )
            await conn.commit()
        logger.debug(f"[AccuracyDB] Review added: {review_id} → {review_result} for task {task_id}")
        return review_id

    # ── Read operations ────────────────────────────────────────────────────────

    async def get_pending_reviews(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return tasks that have not been reviewed yet.

        Sampling strategy (per blueprint):
          - ALL critical and failed tasks.
          - Stable ~10 % of normal tasks (based on task_id hash).

        Returns:
            List of task dicts with keys matching the tasks table columns.
        """
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin:
                scope, params = "", ()
            elif include_all_attributed:
                scope, params = " AND COALESCE(t.username, '') <> ''", ()
            else:
                scope, params = " AND t.username = ?", (owner or "",)
            cursor = await conn.execute(
                f"""
                SELECT t.*
                FROM tasks t
                WHERE NOT EXISTS (
                    SELECT 1 FROM accuracy_reviews r WHERE r.task_id = t.task_id
                )
                {scope}
                ORDER BY t.timestamp DESC
                """,
                params,
            )
            rows = await cursor.fetchall()

        results: List[Dict[str, Any]] = []
        for row in rows:
            task = dict(row)
            if self._is_sampled(task["task_id"], task["severity"]):
                task["tool_outputs"] = json.loads(task.get("tool_outputs") or "[]")
                results.append(task)

        return results

    async def get_all_reviews(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return all accuracy reviews joined with task data.

        Returns:
            List of dicts with review + task metadata.
        """
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin:
                scope, params = "", ()
            elif include_all_attributed:
                scope, params = " WHERE COALESCE(t.username, '') <> ''", ()
            else:
                scope, params = " WHERE t.username = ?", (owner or "",)
            cursor = await conn.execute(
                f"""
                SELECT r.*, t.severity, t.agent_id, t.tool_outputs,
                       t.username, t.timestamp as task_timestamp
                FROM accuracy_reviews r
                JOIN tasks t ON r.task_id = t.task_id
                {scope}
                ORDER BY r.timestamp DESC
                """,
                params,
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_recent_tasks(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return the most recently completed tasks from the database.
        Useful for browsing past tasks to submit for IT task evaluation.
        """
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute(
                """
                SELECT * FROM tasks
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (limit,)
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def compute_accuracy_stats(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> Dict[str, Any]:
        """Compute accuracy metrics across all reviews.

        Returns:
            Dict with:
              - overall_accuracy (float): simple correct / total_reviewed
              - weighted_accuracy (float): weighted sum / total_reviewed
              - total_reviewed (int)
              - total_pending (int): tasks without any review
              - per_agent (dict): weighted accuracy per agent_id
              - weekly_trend (list): list of {week, weighted_accuracy} dicts
        """
        reviews = await self.get_all_reviews(
            owner=owner, is_admin=is_admin,
            include_all_attributed=include_all_attributed,
        )
        total = len(reviews)

        if total == 0:
            return {
                "overall_accuracy": 0.0,
                "weighted_accuracy": 0.0,
                "total_reviewed": 0,
                "total_pending": await self._count_pending(
                    owner=owner, is_admin=is_admin,
                    include_all_attributed=include_all_attributed,
                ),
                "per_agent": {},
                "weekly_trend": [],
                "efficiency_breakdown": {},
            }

        correct = sum(1 for r in reviews if r["review_result"] == "CORRECT")
        weighted_sum = sum(ACCURACY_WEIGHTS.get(r["review_result"], 0.0) for r in reviews)

        # Per-agent breakdown
        agent_scores: Dict[str, List[float]] = {}
        for r in reviews:
            aid = r.get("agent_id", "unknown")
            agent_scores.setdefault(aid, []).append(ACCURACY_WEIGHTS.get(r["review_result"], 0.0))
        per_agent = {
            aid: round(sum(scores) / len(scores), 4)
            for aid, scores in agent_scores.items()
        }

        # Weekly trend — group by ISO week
        weekly: Dict[str, List[float]] = {}
        for r in reviews:
            try:
                dt = datetime.fromisoformat(r["timestamp"])
                week_key = dt.strftime("%G-W%V")  # ISO year-week
            except (ValueError, KeyError):
                week_key = "unknown"
            weekly.setdefault(week_key, []).append(ACCURACY_WEIGHTS.get(r["review_result"], 0.0))
        weekly_trend = [
            {"week": w, "weighted_accuracy": round(sum(s) / len(s), 4)}
            for w, s in sorted(weekly.items())
        ]

        # Efficiency breakdown
        efficiency_breakdown: Dict[str, int] = {}
        for r in reviews:
            eff = r.get("efficiency_result", "UNKNOWN")
            efficiency_breakdown[eff] = efficiency_breakdown.get(eff, 0) + 1

        return {
            "overall_accuracy": round(correct / total, 4),
            "weighted_accuracy": round(weighted_sum / total, 4),
            "total_reviewed": total,
            "total_pending": await self._count_pending(
                owner=owner, is_admin=is_admin,
                include_all_attributed=include_all_attributed,
            ),
            "per_agent": per_agent,
            "weekly_trend": weekly_trend,
            "efficiency_breakdown": efficiency_breakdown,
        }

    async def _count_pending(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> int:
        """Return number of tasks with no review yet that are sampled for review."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin:
                scope, params = "", ()
            elif include_all_attributed:
                scope, params = " AND COALESCE(t.username, '') <> ''", ()
            else:
                scope, params = " AND t.username = ?", (owner or "",)
            cursor = await conn.execute(
                f"""
                SELECT t.task_id, t.severity FROM tasks t
                WHERE NOT EXISTS (
                    SELECT 1 FROM accuracy_reviews r WHERE r.task_id = t.task_id
                )
                {scope}
                """,
                params,
            )
            rows = await cursor.fetchall()
            
        count = sum(1 for row in rows if self._is_sampled(row["task_id"], row["severity"]))
        return count

    def _is_sampled(self, task_id: str, severity: str) -> bool:
        if severity in ("critical", "failed"):
            return True
        import hashlib
        h = int(hashlib.md5(task_id.encode()).hexdigest(), 16)
        return (h % 100) < (NORMAL_SAMPLE_RATE * 100)


# ── FlightRecorder ─────────────────────────────────────────────────────────────

class FlightRecorder:
    """Records completed agent tasks into AccuracyDB.

    This is the single call-site in both ``agent_service.stream_response()``
    and ``loop.stream_agent_response()`` that captures task outcome data.

    Args:
        db: An initialised AccuracyDB instance.
    """

    def __init__(self, db: AccuracyDB) -> None:
        self.db = db

    async def record(
        self,
        *,
        session_id: str,
        full_response: str,
        tool_names: List[str],
        severity: str = "normal",
        agent_id: str = "net-agent",
        task_input: str = "",
        llm_model: str = "",
    ) -> None:
        """Parse final output and save task execution data.

        Extracts the confidence percentage from the raw agent text.
        Resolves (username, role) from current_authz context.
        """
        # Resolve identity from RBAC context
        username = ""
        role = ""
        try:
            from rbac.models import current_authz
            authz = current_authz.get()
            if authz:
                username = authz.username or ""
                role = ", ".join(authz.roles) if authz.roles else ""
        except Exception:
            pass

        try:
            confidence = _extract_confidence(full_response)
            task_id = f"{session_id}-{int(datetime.now(timezone.utc).timestamp())}"
            await self.db.create_task_record(
                task_id=task_id,
                session_id=session_id,
                agent_output=full_response,
                confidence=confidence,
                tool_outputs=tool_names,
                severity=severity,
                agent_id=agent_id,
                task_input=task_input,
                llm_model=llm_model,
                username=username,
                role=role,
            )
        except Exception as e:
            logger.error(f"[FlightRecorder] Failed to record task: {e}")

        logger.info(
            f"[FlightRecorder] Task recorded task_id={task_id} "
            f"severity={severity} tools={len(tool_names)} user={username or 'local_admin'}"
        )
        return task_id


# ── Helpers ────────────────────────────────────────────────────────────────────

def _extract_confidence(text: str) -> Optional[float]:
    """Attempt to extract a confidence score from agent response text.

    Looks for patterns like "confidence: 87%" or "confidence score: 0.87".
    Returns None if no confidence value is found.

    Args:
        text: The agent's full response text.

    Returns:
        Float in [0, 1] or None.
    """
    import re

    if isinstance(text, list):
        # Extract text blocks if it's a LangChain message block list
        text = "".join([
            block.get("text", "") if isinstance(block, dict) and block.get("type") == "text" 
            else str(block) if isinstance(block, str) else ""
            for block in text
        ])
    elif not isinstance(text, str):
        text = str(text)

    # Match "confidence: 87%" or "confidence of 87%"
    pct_match = re.search(r"confidence[:\s\w]*?(\d{1,3})\s*%", text, re.IGNORECASE)
    if pct_match:
        val = float(pct_match.group(1))
        return min(val / 100.0, 1.0)
        
    # Match "87% confident"
    pct_match_rev = re.search(r"(\d{1,3})\s*%\s*confident", text, re.IGNORECASE)
    if pct_match_rev:
        val = float(pct_match_rev.group(1))
        return min(val / 100.0, 1.0)

    # Match "confidence: 0.87" or "confidence score: 0.87"
    dec_match = re.search(r"confidence[:\s\w]*?(0\.\d+|1\.0)", text, re.IGNORECASE)
    if dec_match:
        return float(dec_match.group(1))

    return None


# ── Module-level singleton helpers ─────────────────────────────────────────────

_db_singleton: Optional[AccuracyDB] = None
_recorder_singleton: Optional[FlightRecorder] = None


async def get_recorder(db_path: Optional[Path] = None) -> FlightRecorder:
    """Return the module-level FlightRecorder singleton, initialising on first call.

    Args:
        db_path: Override DB path (used in tests only).

    Returns:
        Initialised FlightRecorder ready to record tasks.
    """
    global _db_singleton, _recorder_singleton

    if _recorder_singleton is None:
        _db_singleton = AccuracyDB(db_path=db_path)
        await _db_singleton.initialise()
        _recorder_singleton = FlightRecorder(_db_singleton)
        logger.info("[FlightRecorder] Singleton initialised.")

    return _recorder_singleton


def get_db() -> Optional[AccuracyDB]:
    """Return the DB singleton if already initialised (None otherwise)."""
    return _db_singleton
