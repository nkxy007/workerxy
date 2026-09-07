"""
monitorability/efficiency_recorder.py
=====================================
Records task duration and tool usage volume into an Efficiency Database.

- EfficiencyDB: wraps aiosqlite at ~/.net-deepagent/db/monitorability/efficiency.db
- EfficiencyRecorder: records events.
"""

import logging
import uuid
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

logger = logging.getLogger(__name__)

_DB_DIR = Path.home() / ".net-deepagent" / "db" / "monitorability"
_DB_PATH = _DB_DIR / "efficiency.db"

class EfficiencyDB:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path: Path = Path(db_path) if db_path else _DB_PATH

    async def initialise(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
                CREATE TABLE IF NOT EXISTS efficiency_events (
                    event_id         TEXT PRIMARY KEY,
                    task_id          TEXT NOT NULL,
                    session_id       TEXT NOT NULL,
                    tool_call_count  INTEGER NOT NULL,
                    duration_seconds REAL NOT NULL,
                    task_status      TEXT NOT NULL,
                    tool_details     TEXT,
                    timestamp        TEXT NOT NULL,
                    task_input       TEXT,
                    llm_model        TEXT
                );
            """)
            try:
                await conn.execute("ALTER TABLE efficiency_events ADD COLUMN tool_details TEXT")
            except aiosqlite.OperationalError:
                pass # Column already exists
                
            try:
                await conn.execute("ALTER TABLE efficiency_events ADD COLUMN task_input TEXT")
            except aiosqlite.OperationalError:
                pass
                
            try:
                await conn.execute("ALTER TABLE efficiency_events ADD COLUMN llm_model TEXT")
            except aiosqlite.OperationalError:
                pass

            try:
                await conn.execute("ALTER TABLE efficiency_events ADD COLUMN username TEXT")
            except aiosqlite.OperationalError:
                pass

            try:
                await conn.execute("ALTER TABLE efficiency_events ADD COLUMN role TEXT")
            except aiosqlite.OperationalError:
                pass
                
            await conn.commit()

    async def create_event(
        self,
        task_id: str,
        session_id: str,
        tool_call_count: int,
        duration_seconds: float,
        task_status: str,
        tool_details: List[Dict[str, Any]],
        task_input: str = "",
        llm_model: str = "",
        username: str = "",
        role: str = "",
    ) -> None:
        ts = datetime.now(timezone.utc).isoformat()
        event_id = str(uuid.uuid4())
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO efficiency_events
                    (event_id, task_id, session_id, tool_call_count, duration_seconds, task_status, tool_details, timestamp, task_input, llm_model, username, role)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, task_id, session_id, tool_call_count, duration_seconds, task_status, json.dumps(tool_details), ts, task_input, llm_model, username, role),
            )
            await conn.commit()

    async def get_metrics(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> Dict[str, Any]:
        """Compute high-level efficiency metrics."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin:
                cursor = await conn.execute(
                    "SELECT * FROM efficiency_events ORDER BY timestamp ASC"
                )
            elif include_all_attributed:
                cursor = await conn.execute(
                    "SELECT * FROM efficiency_events WHERE COALESCE(username, '') <> '' ORDER BY timestamp ASC"
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM efficiency_events WHERE username = ? ORDER BY timestamp ASC",
                    (owner or "",),
                )
            rows = await cursor.fetchall()

        if not rows:
            return {
                "avg_tool_calls_per_task": 0.0,
                "avg_task_duration": 0.0,
                "tool_calls_to_success_ratio": 0.0,
                "total_events": 0,
                "trend": [],
                "status_breakdown": {"success": 0, "failed": 0, "critical": 0, "normal": 0}
            }

        total_tools = 0
        total_duration = 0.0
        success_tools = 0
        success_count = 0
        trend = []
        status_breakdown = {"success": 0, "failed": 0, "critical": 0, "normal": 0}

        for r in rows:
            total_tools += r["tool_call_count"]
            total_duration += r["duration_seconds"]
            
            st = r["task_status"].lower()
            if st not in status_breakdown:
                status_breakdown[st] = 0
            status_breakdown[st] += 1
            
            # Map normal/success
            if st in ("success", "normal"):
                success_tools += r["tool_call_count"]
                success_count += 1
                
            trend.append({
                "timestamp": r["timestamp"],
                "task_id": r["task_id"],
                "duration_seconds": r["duration_seconds"],
                "tool_call_count": r["tool_call_count"],
                "task_status": r["task_status"],
                "tool_details": json.loads(r["tool_details"]) if r["tool_details"] else [],
                "task_input": r["task_input"],
                "llm_model": r["llm_model"],
            })

        n = len(rows)
        return {
            "avg_tool_calls_per_task": round(total_tools / n, 2),
            "avg_task_duration": round(total_duration / n, 2),
            "tool_calls_to_success_ratio": round(success_tools / success_count, 2) if success_count > 0 else 0.0,
            "total_events": n,
            "trend": trend,
            "status_breakdown": status_breakdown
        }

class EfficiencyRecorder:
    def __init__(self, db: EfficiencyDB) -> None:
        self.db = db

    async def record_event(
        self,
        task_id: str,
        session_id: str,
        tool_call_count: int,
        duration_seconds: float,
        task_status: str,
        tool_details: List[Dict[str, Any]] = None,
        task_input: str = "",
        llm_model: str = "",
    ) -> None:
        if tool_details is None:
            tool_details = []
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
        await self.db.create_event(
            task_id=task_id,
            session_id=session_id,
            tool_call_count=tool_call_count,
            duration_seconds=duration_seconds,
            task_status=task_status,
            tool_details=tool_details,
            task_input=task_input,
            llm_model=llm_model,
            username=username,
            role=role,
        )

_db_singleton: Optional[EfficiencyDB] = None
_recorder_singleton: Optional[EfficiencyRecorder] = None

async def get_efficiency_recorder(db_path: Optional[Path] = None) -> EfficiencyRecorder:
    global _db_singleton, _recorder_singleton
    if _recorder_singleton is None:
        _db_singleton = EfficiencyDB(db_path=db_path)
        await _db_singleton.initialise()
        _recorder_singleton = EfficiencyRecorder(_db_singleton)
    return _recorder_singleton

def get_efficiency_db() -> Optional[EfficiencyDB]:
    return _db_singleton
