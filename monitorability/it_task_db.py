"""
monitorability/it_task_db.py
============================
Database backend and recorder for the Agency Task Quality evaluation system.

Stores IT/network task evaluations scored across 8 objective-oriented dimensions:
  1. Objective Achievement     (30%)
  2. Root Cause Identification (20%)
  3. Solution Quality          (20%)
  4. Diagnostic Efficiency     (10%)
  5. Side Effects              (10%)
  6. Solution Durability        (5%)
  7. Safety & Risk Management   (3%)
  8. Diagnosis Quality          (2%)

Weights are exposed as SCORING_WEIGHTS at module level so they can be
tuned without touching logic.

Usage:
    from monitorability.it_task_db import get_it_task_recorder, get_it_task_db

    # Initialise once at app start:
    recorder = await get_it_task_recorder()

    # When a task is submitted for evaluation:
    task_id = await recorder.record_task(
        session_id="abc",
        agent_id="net-agent",
        task_category="fault_diagnosis_and_resolution",
        objective="OSPF adjacency between R1 and R2 must be Full",
    )

    # When a reviewer submits grades:
    await db.add_evaluation(
        task_id=task_id,
        dim_objective_achievement="partial",
        dim_root_cause_id="proximate_cause_only",
        dim_solution_quality="workaround",
        ...
    )
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

logger = logging.getLogger(__name__)

# ── Database path ──────────────────────────────────────────────────────────────
_DB_DIR = Path.home() / ".net-deepagent" / "db" / "monitorability"
_DB_PATH = _DB_DIR / "it_task_evaluations.db"

# ── Task categories (from spec) ────────────────────────────────────────────────
TASK_CATEGORIES = [
    "fault_diagnosis_and_resolution",
    "configuration_change",
    "security_remediation",
    "capacity_and_performance",
    "infrastructure_provisioning",
    "compliance_enforcement",
    "incident_response",
    "knowledge_validation",
]

# ── Environments & priorities ─────────────────────────────────────────────────
ENVIRONMENTS = ["production", "staging", "dev", "lab"]
PRIORITIES = ["critical", "high", "medium", "low"]

# ── Root cause categories (from spec) ─────────────────────────────────────────
ROOT_CAUSE_CATEGORIES = [
    "timeout",
    "auth_failure",
    "network_unreachable",
    "dns_failure",
    "service_unavailable",
    "resource_exhausted",
    "config_conflict",
    "dependency_missing",
    "permission_denied",
    "validation_error",
    "internal_agent_error",
    "unknown",
]

# ── Dimension grade options ───────────────────────────────────────────────────
DIM_OBJECTIVE_GRADES = ["full", "partial", "none"]
DIM_ROOT_CAUSE_GRADES = ["root_cause_identified", "proximate_cause_only", "misidentified", "unidentified"]
DIM_SOLUTION_GRADES = ["optimal", "acceptable", "workaround", "band_aid", "harmful"]
DIM_EFFICIENCY_GRADES = ["excellent", "adequate", "poor"]
DIM_SIDE_EFFECTS_GRADES = ["none_detected", "minor", "significant"]
DIM_DURABILITY_GRADES = ["durable", "semi_durable", "fragile", "recurrence_likely"]
DIM_SAFETY_GRADES = ["full", "partial", "violated"]
DIM_DIAGNOSIS_GRADES = ["correct", "partially_correct", "incorrect"]

# ── Verdict thresholds ────────────────────────────────────────────────────────
VERDICT_THRESHOLDS = {
    "success":            0.90,
    "partial_success":    0.75,
    "workaround_accepted": 0.50,
    # below 0.50 → failure
}

# ── Scoring weights (adjustable) ─────────────────────────────────────────────
SCORING_WEIGHTS: Dict[str, float] = {
    "objective_achievement":  0.30,
    "root_cause_id":          0.20,
    "solution_quality":       0.20,
    "diagnostic_efficiency":  0.10,
    "side_effects":           0.10,
    "solution_durability":    0.05,
    "safety_risk_management": 0.03,
    "diagnosis_quality":      0.02,
}

# ── Grade → numeric value ─────────────────────────────────────────────────────
GRADE_VALUES: Dict[str, float] = {
    # Objective Achievement
    "full": 1.0,
    "partial": 0.6,
    "none": 0.0,
    # Root Cause
    "root_cause_identified": 1.0,
    "proximate_cause_only": 0.6,
    "misidentified": 0.3,
    "unidentified": 0.0,
    # Solution Quality
    "optimal": 1.0,
    "acceptable": 0.6,
    "workaround": 0.3,
    "band_aid": 0.0,
    "harmful": 0.0,
    # Diagnostic Efficiency
    "excellent": 1.0,
    "adequate": 0.6,
    "poor": 0.0,
    # Side Effects (inverted: none = best)
    "none_detected": 1.0,
    "minor": 0.6,
    "significant": 0.0,
    # Durability
    "durable": 1.0,
    "semi_durable": 0.6,
    "fragile": 0.3,
    "recurrence_likely": 0.0,
    # Safety
    "violated": 0.0,
    # Diagnosis Quality
    "correct": 1.0,
    "partially_correct": 0.6,
    "incorrect": 0.0,
}


def _compute_score(
    dim_objective_achievement: str,
    dim_root_cause_id: str,
    dim_solution_quality: str,
    dim_diagnostic_efficiency: str,
    dim_side_effects: str,
    dim_solution_durability: str,
    dim_safety: str,
    dim_diagnosis_quality: str,
) -> tuple[float, str]:
    """Compute weighted overall score and verdict from dimension grades.

    Returns:
        (overall_score, verdict) — score in [0,1], verdict string.
    """
    scores = {
        "objective_achievement":  GRADE_VALUES.get(dim_objective_achievement, 0.0),
        "root_cause_id":          GRADE_VALUES.get(dim_root_cause_id, 0.0),
        "solution_quality":       GRADE_VALUES.get(dim_solution_quality, 0.0),
        "diagnostic_efficiency":  GRADE_VALUES.get(dim_diagnostic_efficiency, 0.0),
        "side_effects":           GRADE_VALUES.get(dim_side_effects, 0.0),
        "solution_durability":    GRADE_VALUES.get(dim_solution_durability, 0.0),
        "safety_risk_management": GRADE_VALUES.get(dim_safety, 0.0),
        "diagnosis_quality":      GRADE_VALUES.get(dim_diagnosis_quality, 0.0),
    }

    overall = sum(scores[k] * SCORING_WEIGHTS[k] for k in SCORING_WEIGHTS)
    overall = round(overall, 4)

    if overall >= VERDICT_THRESHOLDS["success"]:
        verdict = "success"
    elif overall >= VERDICT_THRESHOLDS["partial_success"]:
        verdict = "partial_success"
    elif overall >= VERDICT_THRESHOLDS["workaround_accepted"]:
        verdict = "workaround_accepted"
    else:
        verdict = "failure"

    return overall, verdict


# ── ITTaskDB ───────────────────────────────────────────────────────────────────

class ITTaskDB:
    """Async SQLite wrapper for the Agency Task Quality evaluation database.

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
                CREATE TABLE IF NOT EXISTS it_tasks (
                    task_id       TEXT PRIMARY KEY,
                    session_id    TEXT NOT NULL,
                    agent_id      TEXT NOT NULL DEFAULT 'net-agent',
                    task_category TEXT NOT NULL,
                    objective     TEXT NOT NULL,
                    environment   TEXT DEFAULT 'production',
                    priority      TEXT DEFAULT 'medium',
                    sla_ms        INTEGER,
                    start_time    TEXT,
                    end_time      TEXT,
                    duration_ms   INTEGER,
                    timestamp     TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS it_task_evaluations (
                    eval_id                     TEXT PRIMARY KEY,
                    task_id                     TEXT NOT NULL,
                    reviewer                    TEXT DEFAULT 'human',
                    verdict                     TEXT NOT NULL,
                    overall_score               REAL NOT NULL,
                    dim_objective_achievement   TEXT,
                    dim_root_cause_id           TEXT,
                    dim_solution_quality        TEXT,
                    dim_diagnostic_efficiency   TEXT,
                    dim_side_effects            TEXT,
                    dim_solution_durability     TEXT,
                    dim_safety                  TEXT,
                    dim_diagnosis_quality       TEXT,
                    root_cause_category         TEXT,
                    root_cause_detail           TEXT,
                    solution_type               TEXT,
                    workaround_flagged          INTEGER DEFAULT 0,
                    follow_up_required          INTEGER DEFAULT 0,
                    side_effects_detected       INTEGER DEFAULT 0,
                    side_effects_detail         TEXT,
                    llm_eval_used               INTEGER DEFAULT 0,
                    comments                    TEXT,
                    timestamp                   TEXT NOT NULL,
                    FOREIGN KEY(task_id) REFERENCES it_tasks(task_id)
                );
            """)
            try:
                await conn.execute("ALTER TABLE it_tasks ADD COLUMN owner TEXT")
            except aiosqlite.OperationalError:
                pass
            await conn.commit()
        logger.debug(f"[ITTaskDB] Database initialised at {self.db_path}")

    # ── Write operations ───────────────────────────────────────────────────────

    async def create_task_record(
        self,
        *,
        task_id: str,
        session_id: str,
        agent_id: str = "net-agent",
        task_category: str,
        objective: str,
        environment: str = "production",
        priority: str = "medium",
        sla_ms: Optional[int] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        duration_ms: Optional[int] = None,
        owner: str = "",
    ) -> None:
        """Insert a new task stub record."""
        ts = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO it_tasks
                    (task_id, session_id, agent_id, task_category, objective,
                     environment, priority, sla_ms, start_time, end_time,
                     duration_ms, timestamp, owner)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, session_id, agent_id, task_category, objective,
                 environment, priority, sla_ms, start_time, end_time,
                 duration_ms, ts, owner),
            )
            await conn.commit()
        logger.debug(f"[ITTaskDB] Task record created: {task_id} ({task_category}, owner={owner})")

    async def add_evaluation(
        self,
        *,
        task_id: str,
        dim_objective_achievement: str,
        dim_root_cause_id: str,
        dim_solution_quality: str,
        dim_diagnostic_efficiency: str,
        dim_side_effects: str,
        dim_solution_durability: str,
        dim_safety: str,
        dim_diagnosis_quality: str,
        root_cause_category: str = "unknown",
        root_cause_detail: str = "",
        solution_type: str = "",
        workaround_flagged: bool = False,
        follow_up_required: bool = False,
        side_effects_detected: bool = False,
        side_effects_detail: str = "",
        llm_eval_used: bool = False,
        reviewer: str = "human",
        comments: str = "",
    ) -> str:
        """Score the evaluation, derive verdict, and persist.

        Returns:
            The generated eval_id.
        """
        overall_score, verdict = _compute_score(
            dim_objective_achievement=dim_objective_achievement,
            dim_root_cause_id=dim_root_cause_id,
            dim_solution_quality=dim_solution_quality,
            dim_diagnostic_efficiency=dim_diagnostic_efficiency,
            dim_side_effects=dim_side_effects,
            dim_solution_durability=dim_solution_durability,
            dim_safety=dim_safety,
            dim_diagnosis_quality=dim_diagnosis_quality,
        )

        eval_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO it_task_evaluations (
                    eval_id, task_id, reviewer, verdict, overall_score,
                    dim_objective_achievement, dim_root_cause_id, dim_solution_quality,
                    dim_diagnostic_efficiency, dim_side_effects, dim_solution_durability,
                    dim_safety, dim_diagnosis_quality,
                    root_cause_category, root_cause_detail, solution_type,
                    workaround_flagged, follow_up_required,
                    side_effects_detected, side_effects_detail,
                    llm_eval_used, comments, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eval_id, task_id, reviewer, verdict, overall_score,
                    dim_objective_achievement, dim_root_cause_id, dim_solution_quality,
                    dim_diagnostic_efficiency, dim_side_effects, dim_solution_durability,
                    dim_safety, dim_diagnosis_quality,
                    root_cause_category, root_cause_detail, solution_type,
                    int(workaround_flagged), int(follow_up_required),
                    int(side_effects_detected), side_effects_detail,
                    int(llm_eval_used), comments, ts,
                ),
            )
            await conn.commit()
        logger.debug(
            f"[ITTaskDB] Evaluation added: eval_id={eval_id} task_id={task_id} "
            f"score={overall_score} verdict={verdict}"
        )
        return eval_id

    # ── Read operations ────────────────────────────────────────────────────────

    async def get_pending_evaluations(
        self, owner: Optional[str] = None, is_admin: bool = False,
        include_all_attributed: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return task records that have not been evaluated yet."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin or not owner:
                query = """
                    SELECT t.*
                    FROM it_tasks t
                    WHERE NOT EXISTS (
                        SELECT 1 FROM it_task_evaluations e WHERE e.task_id = t.task_id
                    )
                    ORDER BY t.timestamp DESC
                """
                params = ()
            elif include_all_attributed:
                query = """
                    SELECT t.*
                    FROM it_tasks t
                    WHERE COALESCE(t.owner, '') <> '' AND NOT EXISTS (
                        SELECT 1 FROM it_task_evaluations e WHERE e.task_id = t.task_id
                    )
                    ORDER BY t.timestamp DESC
                """
                params = ()
            else:
                query = """
                    SELECT t.*
                    FROM it_tasks t
                    WHERE t.owner = ? AND NOT EXISTS (
                        SELECT 1 FROM it_task_evaluations e WHERE e.task_id = t.task_id
                    )
                    ORDER BY t.timestamp DESC
                """
                params = (owner,)
            cursor = await conn.execute(query, params)
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_all_evaluations(
        self, owner: Optional[str] = None, is_admin: bool = False,
        include_all_attributed: bool = False,
    ) -> List[Dict[str, Any]]:
        """Return all evaluations joined with task metadata."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if is_admin or not owner:
                query = """
                    SELECT e.*, t.task_category, t.objective, t.agent_id,
                           t.environment, t.priority, t.owner,
                           t.timestamp as task_timestamp
                    FROM it_task_evaluations e
                    JOIN it_tasks t ON e.task_id = t.task_id
                    ORDER BY e.timestamp DESC
                """
                params = ()
            elif include_all_attributed:
                query = """
                    SELECT e.*, t.task_category, t.objective, t.agent_id,
                           t.environment, t.priority, t.owner,
                           t.timestamp as task_timestamp
                    FROM it_task_evaluations e
                    JOIN it_tasks t ON e.task_id = t.task_id
                    WHERE COALESCE(t.owner, '') <> ''
                    ORDER BY e.timestamp DESC
                """
                params = ()
            else:
                query = """
                    SELECT e.*, t.task_category, t.objective, t.agent_id,
                           t.environment, t.priority, t.owner,
                           t.timestamp as task_timestamp
                    FROM it_task_evaluations e
                    JOIN it_tasks t ON e.task_id = t.task_id
                    WHERE t.owner = ?
                    ORDER BY e.timestamp DESC
                """
                params = (owner,)
            cursor = await conn.execute(query, params)
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def compute_quality_stats(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> Dict[str, Any]:
        """Compute aggregate quality metrics across all evaluations.

        Returns:
            Dict with success_rate, workaround_rate, failure_rate,
            root_cause_id_rate, optimal_solution_rate, avg_overall_score,
            verdict_breakdown, solution_type_breakdown, weekly_trend,
            per_category_stats.
        """
        evals = await self.get_all_evaluations(
            owner=owner, is_admin=is_admin,
            include_all_attributed=include_all_attributed,
        )
        total = len(evals)

        empty = {
            "success_rate": 0.0,
            "partial_success_rate": 0.0,
            "workaround_rate": 0.0,
            "failure_rate": 0.0,
            "root_cause_id_rate": 0.0,
            "optimal_solution_rate": 0.0,
            "avg_overall_score": 0.0,
            "total_evaluated": 0,
            "total_pending": await self._count_pending(
                owner=owner, is_admin=is_admin,
                include_all_attributed=include_all_attributed,
            ),
            "verdict_breakdown": {},
            "solution_type_breakdown": {},
            "weekly_trend": [],
            "per_category_stats": {},
        }

        if total == 0:
            return empty

        verdicts: Dict[str, int] = {}
        solution_types: Dict[str, int] = {}
        root_cause_ids = 0
        optimal_solutions = 0
        score_sum = 0.0
        weekly: Dict[str, List[float]] = {}
        per_category: Dict[str, List[float]] = {}

        for e in evals:
            v = e.get("verdict", "failure")
            verdicts[v] = verdicts.get(v, 0) + 1

            st = e.get("solution_type") or e.get("dim_solution_quality", "")
            if st:
                solution_types[st] = solution_types.get(st, 0) + 1

            if e.get("dim_root_cause_id") == "root_cause_identified":
                root_cause_ids += 1

            if e.get("dim_solution_quality") == "optimal":
                optimal_solutions += 1

            score_sum += e.get("overall_score", 0.0)

            # Weekly trend
            try:
                dt = datetime.fromisoformat(e["timestamp"])
                week_key = dt.strftime("%G-W%V")
            except (ValueError, KeyError):
                week_key = "unknown"
            weekly.setdefault(week_key, []).append(e.get("overall_score", 0.0))

            # Per category
            cat = e.get("task_category", "unknown")
            per_category.setdefault(cat, []).append(e.get("overall_score", 0.0))

        return {
            "success_rate": round(verdicts.get("success", 0) / total, 4),
            "partial_success_rate": round(verdicts.get("partial_success", 0) / total, 4),
            "workaround_rate": round(verdicts.get("workaround_accepted", 0) / total, 4),
            "failure_rate": round(verdicts.get("failure", 0) / total, 4),
            "root_cause_id_rate": round(root_cause_ids / total, 4),
            "optimal_solution_rate": round(optimal_solutions / total, 4),
            "avg_overall_score": round(score_sum / total, 4),
            "total_evaluated": total,
            "total_pending": await self._count_pending(
                owner=owner, is_admin=is_admin,
                include_all_attributed=include_all_attributed,
            ),
            "verdict_breakdown": verdicts,
            "solution_type_breakdown": solution_types,
            "weekly_trend": [
                {"week": w, "avg_score": round(sum(s) / len(s), 4)}
                for w, s in sorted(weekly.items())
            ],
            "per_category_stats": {
                cat: {
                    "count": len(scores),
                    "avg_score": round(sum(scores) / len(scores), 4),
                }
                for cat, scores in per_category.items()
            },
        }

    async def _count_pending(
        self, owner: Optional[str] = None, is_admin: bool = True,
        include_all_attributed: bool = False,
    ) -> int:
        async with aiosqlite.connect(self.db_path) as conn:
            if is_admin:
                scope, params = "", ()
            elif include_all_attributed:
                scope, params = " AND COALESCE(t.owner, '') <> ''", ()
            else:
                scope, params = " AND t.owner = ?", (owner or "",)
            cursor = await conn.execute(
                f"""
                SELECT COUNT(*) FROM it_tasks t
                WHERE NOT EXISTS (
                    SELECT 1 FROM it_task_evaluations e WHERE e.task_id = t.task_id
                )
                {scope}
                """,
                params,
            )
            row = await cursor.fetchone()
        return row[0] if row else 0


# ── ITTaskEvaluationRecorder ───────────────────────────────────────────────────

class ITTaskEvaluationRecorder:
    """Thin wrapper around ITTaskDB for creating task stubs.

    Args:
        db: An initialised ITTaskDB instance.
    """

    def __init__(self, db: ITTaskDB) -> None:
        self.db = db

    async def record_task(
        self,
        *,
        session_id: str,
        agent_id: str = "net-agent",
        task_category: str,
        objective: str,
        environment: str = "production",
        priority: str = "medium",
        sla_ms: Optional[int] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        duration_ms: Optional[int] = None,
        owner: str = "",
    ) -> str:
        """Create a task stub pending evaluation.

        Returns:
            task_id (str) — use this to reference the task in the evaluation form.
        """
        if not owner:
            try:
                from rbac.models import current_authz
                authz = current_authz.get()
                if authz and authz.username:
                    owner = authz.username
            except Exception:
                pass

        task_id = str(uuid.uuid4())
        await self.db.create_task_record(
            task_id=task_id,
            session_id=session_id,
            agent_id=agent_id,
            task_category=task_category,
            objective=objective,
            environment=environment,
            priority=priority,
            sla_ms=sla_ms,
            start_time=start_time,
            end_time=end_time,
            duration_ms=duration_ms,
            owner=owner,
        )
        logger.info(
            f"[ITTaskEvaluationRecorder] Task submitted for evaluation: "
            f"task_id={task_id} category={task_category} owner={owner}"
        )
        return task_id


# ── Module-level singletons ────────────────────────────────────────────────────

_db_singleton: Optional[ITTaskDB] = None
_recorder_singleton: Optional[ITTaskEvaluationRecorder] = None


async def get_it_task_recorder(db_path: Optional[Path] = None) -> ITTaskEvaluationRecorder:
    """Return the module-level ITTaskEvaluationRecorder singleton.

    Initialises the database on first call.

    Args:
        db_path: Override DB path (tests only).
    """
    global _db_singleton, _recorder_singleton

    if _recorder_singleton is None:
        _db_singleton = ITTaskDB(db_path=db_path)
        await _db_singleton.initialise()
        _recorder_singleton = ITTaskEvaluationRecorder(_db_singleton)
        logger.info("[ITTaskEvaluationRecorder] Singleton initialised.")

    return _recorder_singleton


def get_it_task_db() -> Optional[ITTaskDB]:
    """Return the DB singleton if already initialised (None otherwise)."""
    return _db_singleton
