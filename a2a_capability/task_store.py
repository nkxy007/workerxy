"""
A2A Task Store — SQLite-backed persistence for A2A tasks.

Database location: ~/.net-deepagent/db/a2a_tasks.db
"""

import json
import uuid
import logging
import aiosqlite
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any

logger = logging.getLogger("a2a_task_store")

# Default DB path
DEFAULT_DB_DIR = Path.home() / ".net-deepagent" / "db"
DEFAULT_DB_PATH = DEFAULT_DB_DIR / "a2a_tasks.db"

# A2A Task States (per spec v1.0)
TASK_STATE_SUBMITTED = "TASK_STATE_SUBMITTED"
TASK_STATE_WORKING = "TASK_STATE_WORKING"
TASK_STATE_COMPLETED = "TASK_STATE_COMPLETED"
TASK_STATE_FAILED = "TASK_STATE_FAILED"
TASK_STATE_CANCELED = "TASK_STATE_CANCELED"
TASK_STATE_INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
TASK_STATE_AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"
TASK_STATE_REJECTED = "TASK_STATE_REJECTED"

TERMINAL_STATES = {
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED, 
    TASK_STATE_CANCELED,
    TASK_STATE_REJECTED,
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    context_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'TASK_STATE_SUBMITTED',
    status_message_json TEXT,
    status_timestamp TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_context ON tasks(context_id);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at DESC);

CREATE TABLE IF NOT EXISTS task_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    role TEXT NOT NULL,
    parts_json TEXT NOT NULL,
    message_id TEXT,
    extensions_json TEXT,
    metadata_json TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id)
);

CREATE INDEX IF NOT EXISTS idx_messages_task ON task_messages(task_id);

CREATE TABLE IF NOT EXISTS task_artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    name TEXT,
    parts_json TEXT NOT NULL,
    extensions_json TEXT,
    metadata_json TEXT,
    artifact_index INTEGER NOT NULL DEFAULT 0,
    last_chunk_flag INTEGER NOT NULL DEFAULT 1,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id)
);

CREATE INDEX IF NOT EXISTS idx_artifacts_task ON task_artifacts(task_id);

CREATE TABLE IF NOT EXISTS push_notification_configs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    url TEXT NOT NULL,
    token TEXT,
    auth_schemes_json TEXT,
    auth_credentials TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id)
);

CREATE INDEX IF NOT EXISTS idx_push_configs_task ON push_notification_configs(task_id);
"""


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class TaskStore:
    """Async SQLite-backed store for A2A tasks."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        self._db: Optional[aiosqlite.Connection] = None

    async def initialize(self):
        """Create DB directory and tables."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self.db_path))
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA_SQL)
        await self._db.commit()
        logger.info(f"A2A TaskStore initialized at {self.db_path}")

    async def close(self):
        """Close database connection."""
        if self._db:
            await self._db.close()
            self._db = None

    # ── Task CRUD ───────────────────────────────────────────────────

    async def create_task(
        self,
        context_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new task in SUBMITTED state."""
        tid = task_id or str(uuid.uuid4())
        cid = context_id or str(uuid.uuid4())
        now = _now_iso()

        await self._db.execute(
            "INSERT INTO tasks (id, context_id, state, status_timestamp, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (tid, cid, TASK_STATE_SUBMITTED, now, now, now),
        )
        await self._db.commit()

        return {
            "id": tid,
            "contextId": cid,
            "status": {"state": TASK_STATE_SUBMITTED, "timestamp": now},
        }

    async def get_task(
        self, task_id: str, history_length: Optional[int] = None, include_artifacts: bool = True
    ) -> Optional[Dict[str, Any]]:
        """Retrieve a task by ID. Returns None if not found."""
        async with self._db.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None

        task = self._row_to_task(row)

        # History
        if history_length is None or history_length > 0:
            task["history"] = await self._get_messages(task_id, history_length)
        
        # Artifacts
        if include_artifacts:
            task["artifacts"] = await self._get_artifacts(task_id)

        return task

    async def list_tasks(
        self,
        context_id: Optional[str] = None,
        state: Optional[str] = None,
        page_size: int = 50,
        page_token: Optional[str] = None,
        history_length: Optional[int] = 0,
        include_artifacts: bool = False,
    ) -> Dict[str, Any]:
        """List tasks with filtering and cursor-based pagination."""
        conditions = []
        params: list = []

        if context_id:
            conditions.append("context_id = ?")
            params.append(context_id)
        if state:
            conditions.append("state = ?")
            params.append(state)
        if page_token:
            # Cursor is the updated_at timestamp of the last seen item
            conditions.append("updated_at < ?")
            params.append(page_token)

        where_clause = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        
        # Fetch one extra to detect next page
        query = f"SELECT * FROM tasks{where_clause} ORDER BY updated_at DESC LIMIT ?"
        params.append(page_size + 1)

        async with self._db.execute(query, params) as cursor:
            rows = await cursor.fetchall()

        has_more = len(rows) > page_size
        rows = rows[:page_size]

        tasks = []
        for row in rows:
            task = self._row_to_task(row)
            if history_length and history_length > 0:
                task["history"] = await self._get_messages(task["id"], history_length)
            if include_artifacts:
                task["artifacts"] = await self._get_artifacts(task["id"])
            tasks.append(task)

        next_token = rows[-1]["updated_at"] if has_more and rows else ""

        # Count total
        count_query = f"SELECT COUNT(*) FROM tasks{where_clause}"
        count_params = params[:-1]  # Remove limit param
        if page_token:
            count_params = count_params[:-1]  # Remove cursor param for total count
            count_where = " WHERE " + " AND ".join(c for c in conditions if "updated_at" not in c) if any(c for c in conditions if "updated_at" not in c) else ""
            count_query = f"SELECT COUNT(*) FROM tasks{count_where}"

        async with self._db.execute(count_query, count_params) as cursor:
            total_row = await cursor.fetchone()
            total_size = total_row[0] if total_row else 0

        return {
            "tasks": tasks,
            "totalSize": total_size,
            "pageSize": page_size,
            "nextPageToken": next_token,
        }

    async def update_task_state(
        self,
        task_id: str,
        state: str,
        status_message: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update task state and return updated task."""
        now = _now_iso()
        status_msg_json = json.dumps(status_message) if status_message else None

        await self._db.execute(
            "UPDATE tasks SET state = ?, status_message_json = ?, status_timestamp = ?, updated_at = ? WHERE id = ?",
            (state, status_msg_json, now, now, task_id),
        )
        await self._db.commit()
        return await self.get_task(task_id)

    # ── Messages ────────────────────────────────────────────────────

    async def add_message(
        self,
        task_id: str,
        role: str,
        parts: List[Dict[str, Any]],
        message_id: Optional[str] = None,
        extensions: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Add a message to task history."""
        now = _now_iso()
        mid = message_id or str(uuid.uuid4())

        await self._db.execute(
            "INSERT INTO task_messages (task_id, role, parts_json, message_id, extensions_json, metadata_json, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                role,
                json.dumps(parts),
                mid,
                json.dumps(extensions) if extensions else None,
                json.dumps(metadata) if metadata else None,
                now,
            ),
        )
        await self._db.commit()

        msg = {"role": role, "parts": parts, "messageId": mid, "timestamp": now}
        if extensions:
            msg["extensions"] = extensions
        if metadata:
            msg["metadata"] = metadata
        return msg

    async def _get_messages(
        self, task_id: str, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Get messages for a task, most recent last."""
        query = "SELECT * FROM task_messages WHERE task_id = ? ORDER BY id ASC"
        params: list = [task_id]
        if limit and limit > 0:
            # Get the last N messages
            query = (
                "SELECT * FROM (SELECT * FROM task_messages WHERE task_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC"
            )
            params.append(limit)

        messages = []
        async with self._db.execute(query, params) as cursor:
            async for row in cursor:
                msg: Dict[str, Any] = {
                    "role": row["role"],
                    "parts": json.loads(row["parts_json"]),
                    "messageId": row["message_id"],
                }
                if row["extensions_json"]:
                    msg["extensions"] = json.loads(row["extensions_json"])
                if row["metadata_json"]:
                    msg["metadata"] = json.loads(row["metadata_json"])
                messages.append(msg)
        return messages

    # ── Artifacts ───────────────────────────────────────────────────

    async def add_artifact(
        self,
        task_id: str,
        parts: List[Dict[str, Any]],
        name: Optional[str] = None,
        artifact_id: Optional[str] = None,
        index: int = 0,
        last_chunk: bool = True,
    ) -> Dict[str, Any]:
        """Add an artifact to a task."""
        now = _now_iso()
        aid = artifact_id or str(uuid.uuid4())

        await self._db.execute(
            "INSERT INTO task_artifacts (task_id, artifact_id, name, parts_json, artifact_index, last_chunk_flag, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, aid, name, json.dumps(parts), index, 1 if last_chunk else 0, now),
        )
        await self._db.commit()

        artifact: Dict[str, Any] = {
            "artifactId": aid,
            "parts": parts,
            "index": index,
            "lastChunk": last_chunk,
        }
        if name:
            artifact["name"] = name
        return artifact

    async def _get_artifacts(self, task_id: str) -> List[Dict[str, Any]]:
        """Get artifacts for a task."""
        artifacts = []
        async with self._db.execute(
            "SELECT * FROM task_artifacts WHERE task_id = ? ORDER BY artifact_index ASC, id ASC",
            (task_id,),
        ) as cursor:
            async for row in cursor:
                artifact: Dict[str, Any] = {
                    "artifactId": row["artifact_id"],
                    "parts": json.loads(row["parts_json"]),
                    "index": row["artifact_index"],
                    "lastChunk": bool(row["last_chunk_flag"]),
                }
                if row["name"]:
                    artifact["name"] = row["name"]
                artifacts.append(artifact)
        return artifacts

    # ── Push Notification Configs ───────────────────────────────────

    async def create_push_config(
        self,
        task_id: str,
        url: str,
        token: Optional[str] = None,
        auth_schemes: Optional[List[str]] = None,
        auth_credentials: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a push notification config for a task."""
        config_id = str(uuid.uuid4())
        now = _now_iso()

        await self._db.execute(
            "INSERT INTO push_notification_configs (id, task_id, url, token, auth_schemes_json, auth_credentials, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                config_id,
                task_id,
                url,
                token,
                json.dumps(auth_schemes) if auth_schemes else None,
                auth_credentials,
                now,
            ),
        )
        await self._db.commit()

        config: Dict[str, Any] = {"id": config_id, "url": url}
        if token:
            config["token"] = token
        if auth_schemes:
            config["authentication"] = {"schemes": auth_schemes}
            if auth_credentials:
                config["authentication"]["credentials"] = auth_credentials
        return config

    async def get_push_config(
        self, task_id: str, config_id: str
    ) -> Optional[Dict[str, Any]]:
        """Get a specific push notification config."""
        async with self._db.execute(
            "SELECT * FROM push_notification_configs WHERE id = ? AND task_id = ?",
            (config_id, task_id),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return self._row_to_push_config(row)

    async def list_push_configs(self, task_id: str) -> List[Dict[str, Any]]:
        """List all push notification configs for a task."""
        configs = []
        async with self._db.execute(
            "SELECT * FROM push_notification_configs WHERE task_id = ? ORDER BY created_at ASC",
            (task_id,),
        ) as cursor:
            async for row in cursor:
                configs.append(self._row_to_push_config(row))
        return configs

    async def delete_push_config(self, task_id: str, config_id: str) -> bool:
        """Delete a push notification config. Returns True if deleted."""
        cursor = await self._db.execute(
            "DELETE FROM push_notification_configs WHERE id = ? AND task_id = ?",
            (config_id, task_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    # ── Helpers ──────────────────────────────────────────────────────

    def _row_to_task(self, row) -> Dict[str, Any]:
        """Convert a DB row to a Task dict."""
        status: Dict[str, Any] = {
            "state": row["state"],
            "timestamp": row["status_timestamp"],
        }
        if row["status_message_json"]:
            status["message"] = json.loads(row["status_message_json"])

        return {
            "id": row["id"],
            "contextId": row["context_id"],
            "status": status,
        }

    def _row_to_push_config(self, row) -> Dict[str, Any]:
        """Convert a DB row to a PushNotificationConfig dict."""
        config: Dict[str, Any] = {
            "id": row["id"],
            "url": row["url"],
        }
        if row["token"]:
            config["token"] = row["token"]
        if row["auth_schemes_json"]:
            schemes = json.loads(row["auth_schemes_json"])
            config["authentication"] = {"schemes": schemes}
            if row["auth_credentials"]:
                config["authentication"]["credentials"] = row["auth_credentials"]
        return config

    async def task_exists(self, task_id: str) -> bool:
        """Check if a task exists."""
        async with self._db.execute(
            "SELECT 1 FROM tasks WHERE id = ?", (task_id,)
        ) as cursor:
            return await cursor.fetchone() is not None

    async def get_task_state(self, task_id: str) -> Optional[str]:
        """Get just the state of a task."""
        async with self._db.execute(
            "SELECT state FROM tasks WHERE id = ?", (task_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row["state"] if row else None
