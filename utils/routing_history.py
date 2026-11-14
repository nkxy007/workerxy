"""
utils/routing_history.py

Thread-safe SQLite store for routing telemetry.
Persists every routing decision so RoutingPolicyEngine can self-tune
based on historical escalation rates per (model, domain) pair.

DB location: ~/.net-deepagent/router_history.db
"""
import sqlite3
import threading
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router.history")

_DB_PATH = Path.home() / ".net-deepagent" / "router_history.db"

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS routing_decisions (
    id               TEXT PRIMARY KEY,
    ts               TEXT NOT NULL,
    agent_name       TEXT,
    detected_domain  TEXT,
    selected_model   TEXT NOT NULL,
    selected_tier    TEXT NOT NULL,
    escalated        INTEGER NOT NULL DEFAULT 0,
    escalation_from  TEXT,
    quality_score    REAL,
    routing_bias     TEXT,
    cost_usd         REAL NOT NULL DEFAULT 0.0
)
"""


class RoutingHistory:
    """
    Singleton SQLite-backed store for routing telemetry.

    Usage:
        history = RoutingHistory.get_instance()
        history.record(request_id, agent_name, domain, model, tier,
                       escalated, escalation_from, quality_score,
                       routing_bias, cost_usd)
        rate = history.get_escalation_rate("gpt-5.6-terra-medium", "network", days=30)
    """
    _instance: Optional["RoutingHistory"] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Path = _DB_PATH):
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._init_db()

    @classmethod
    def get_instance(cls) -> "RoutingHistory":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def _init_db(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(_CREATE_TABLE)
            conn.commit()

    def record(
        self,
        request_id: str,
        agent_name: str,
        detected_domain: str,
        selected_model: str,
        selected_tier: str,
        escalated: bool,
        escalation_from: Optional[str] = None,
        quality_score: Optional[float] = None,
        routing_bias: Optional[str] = None,
        cost_usd: float = 0.0,
    ) -> None:
        """Persist a single routing decision. Thread-safe."""
        ts = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            try:
                with sqlite3.connect(self._db_path) as conn:
                    conn.execute(
                        """INSERT OR REPLACE INTO routing_decisions
                           (id, ts, agent_name, detected_domain, selected_model,
                            selected_tier, escalated, escalation_from, quality_score,
                            routing_bias, cost_usd)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (request_id, ts, agent_name, detected_domain, selected_model,
                         selected_tier, int(escalated), escalation_from, quality_score,
                         routing_bias, cost_usd)
                    )
                    conn.commit()
            except Exception as e:
                logger.warning(f"[HISTORY] Failed to record routing decision: {e}")

    def get_escalation_rate(
        self,
        model_name: str,
        domain: str,
        days: int = 30,
        min_samples: int = 5,
    ) -> Optional[float]:
        """
        Return the escalation rate for a (model, domain) pair over the last N days.
        Returns None if there are fewer than min_samples records (not enough data).
        """
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        try:
            with sqlite3.connect(self._db_path) as conn:
                row = conn.execute(
                    """SELECT COUNT(*), SUM(escalated)
                       FROM routing_decisions
                       WHERE selected_model = ? AND detected_domain = ? AND ts >= ?""",
                    (model_name, domain, since)
                ).fetchone()
            total, escalated_count = row
            if total is None or total < min_samples:
                return None
            return float(escalated_count or 0) / float(total)
        except Exception as e:
            logger.warning(f"[HISTORY] Failed to query escalation rate: {e}")
            return None

    def get_session_stats(self, session_start: str) -> dict:
        """Return aggregated stats since session_start (ISO timestamp)."""
        try:
            with sqlite3.connect(self._db_path) as conn:
                row = conn.execute(
                    """SELECT COUNT(*), SUM(escalated), SUM(cost_usd), MAX(selected_model)
                       FROM routing_decisions WHERE ts >= ?""",
                    (session_start,)
                ).fetchone()
            total, escalations, cost, last_model = row
            return {
                "total_decisions": total or 0,
                "escalations": escalations or 0,
                "cost_usd": cost or 0.0,
                "last_model": last_model or "—",
            }
        except Exception as e:
            logger.warning(f"[HISTORY] Failed to query session stats: {e}")
            return {"total_decisions": 0, "escalations": 0, "cost_usd": 0.0, "last_model": "—"}
