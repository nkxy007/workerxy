"""
tests/test_it_task_db.py
========================
Test suite for monitorability/it_task_db.py

Run with:
    conda run -n test_langchain_env pytest tests/test_it_task_db.py -v
"""

import pytest
import sqlite3
from pathlib import Path

from monitorability.it_task_db import (
    ITTaskDB,
    ITTaskEvaluationRecorder,
    SCORING_WEIGHTS,
    GRADE_VALUES,
    VERDICT_THRESHOLDS,
    _compute_score,
    get_it_task_recorder,
    get_it_task_db,
)

# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_singletons(monkeypatch):
    """Reset module-level singletons between tests to avoid cross-test pollution."""
    import monitorability.it_task_db as itdb
    monkeypatch.setattr(itdb, "_db_singleton", None)
    monkeypatch.setattr(itdb, "_recorder_singleton", None)
    yield
    monkeypatch.setattr(itdb, "_db_singleton", None)
    monkeypatch.setattr(itdb, "_recorder_singleton", None)


def _make_db(tmp_path: Path) -> ITTaskDB:
    return ITTaskDB(db_path=tmp_path / "test_it_tasks.db")


def _default_eval_kwargs(task_id: str) -> dict:
    """Minimal all-best-grade evaluation kwargs for a given task_id."""
    return dict(
        task_id=task_id,
        dim_objective_achievement="full",
        dim_root_cause_id="root_cause_identified",
        dim_solution_quality="optimal",
        dim_diagnostic_efficiency="excellent",
        dim_side_effects="none_detected",
        dim_solution_durability="durable",
        dim_safety="full",
        dim_diagnosis_quality="correct",
    )


# ── Component 1 tests ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_initialise_creates_tables(tmp_path):
    """Both it_tasks and it_task_evaluations tables must exist after initialise()."""
    db = _make_db(tmp_path)
    await db.initialise()

    conn = sqlite3.connect(tmp_path / "test_it_tasks.db")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()

    assert "it_tasks" in tables, "it_tasks table missing"
    assert "it_task_evaluations" in tables, "it_task_evaluations table missing"


@pytest.mark.asyncio
async def test_create_task_record_persists(tmp_path):
    """create_task_record() must insert a retrievable row."""
    db = _make_db(tmp_path)
    await db.initialise()

    await db.create_task_record(
        task_id="task-001",
        session_id="sess-abc",
        agent_id="net-agent",
        task_category="fault_diagnosis_and_resolution",
        objective="OSPF adjacency between R1 and R2 must be Full",
        environment="production",
        priority="high",
    )

    conn = sqlite3.connect(tmp_path / "test_it_tasks.db")
    row = conn.execute("SELECT * FROM it_tasks WHERE task_id = 'task-001'").fetchone()
    conn.close()

    assert row is not None
    assert row[0] == "task-001"
    assert row[1] == "sess-abc"
    assert row[3] == "fault_diagnosis_and_resolution"


@pytest.mark.asyncio
async def test_add_evaluation_computes_score(tmp_path):
    """add_evaluation() must produce a numeric overall_score based on dimension grades."""
    db = _make_db(tmp_path)
    await db.initialise()
    await db.create_task_record(
        task_id="task-002", session_id="s", agent_id="a",
        task_category="configuration_change",
        objective="Apply new ACL to edge router",
    )

    eval_id = await db.add_evaluation(**_default_eval_kwargs("task-002"))

    conn = sqlite3.connect(tmp_path / "test_it_tasks.db")
    row = conn.execute(
        "SELECT overall_score, verdict FROM it_task_evaluations WHERE eval_id = ?",
        (eval_id,)
    ).fetchone()
    conn.close()

    assert row is not None
    overall_score, verdict = row
    assert overall_score == 1.0, f"Expected 1.0 for all-best grades, got {overall_score}"
    assert verdict == "success"


@pytest.mark.asyncio
async def test_verdict_thresholds(tmp_path):
    """Verify correct verdicts across the threshold boundary cases."""
    db = _make_db(tmp_path)
    await db.initialise()

    cases = [
        # All-best → success
        ("t-v1", "full", "root_cause_identified", "optimal",
         "excellent", "none_detected", "durable", "full", "correct", "success"),
        # Workaround scenario: solution=workaround, root_cause=proximate
        ("t-v2", "partial", "proximate_cause_only", "workaround",
         "adequate", "minor", "semi_durable", "partial", "partially_correct", None),
        # All-worst → failure
        ("t-v3", "none", "unidentified", "harmful",
         "poor", "significant", "recurrence_likely", "violated", "incorrect", "failure"),
    ]

    for (task_id, obj, rc, sq, eff, se, dur, saf, diag, expected_verdict) in cases:
        await db.create_task_record(
            task_id=task_id, session_id="s", agent_id="a",
            task_category="fault_diagnosis_and_resolution",
            objective="test objective",
        )
        eval_id = await db.add_evaluation(
            task_id=task_id,
            dim_objective_achievement=obj,
            dim_root_cause_id=rc,
            dim_solution_quality=sq,
            dim_diagnostic_efficiency=eff,
            dim_side_effects=se,
            dim_solution_durability=dur,
            dim_safety=saf,
            dim_diagnosis_quality=diag,
        )
        conn = sqlite3.connect(tmp_path / "test_it_tasks.db")
        row = conn.execute(
            "SELECT verdict, overall_score FROM it_task_evaluations WHERE eval_id = ?",
            (eval_id,)
        ).fetchone()
        conn.close()
        verdict, score = row

        if expected_verdict:
            assert verdict == expected_verdict, \
                f"task {task_id}: expected verdict={expected_verdict}, got {verdict} (score={score})"
        # All-worst must be below 0.50
        if task_id == "t-v3":
            assert score < 0.50, f"All-worst score should be < 0.50, got {score}"


@pytest.mark.asyncio
async def test_workaround_flagged_persists(tmp_path):
    """workaround_flagged=True must be stored and retrievable."""
    db = _make_db(tmp_path)
    await db.initialise()
    await db.create_task_record(
        task_id="task-003", session_id="s", agent_id="a",
        task_category="configuration_change", objective="test",
    )
    eval_id = await db.add_evaluation(
        **{**_default_eval_kwargs("task-003"),
           "workaround_flagged": True,
           "follow_up_required": True}
    )

    conn = sqlite3.connect(tmp_path / "test_it_tasks.db")
    row = conn.execute(
        "SELECT workaround_flagged, follow_up_required FROM it_task_evaluations WHERE eval_id = ?",
        (eval_id,)
    ).fetchone()
    conn.close()

    assert row[0] == 1, "workaround_flagged should be 1 (True)"
    assert row[1] == 1, "follow_up_required should be 1 (True)"


@pytest.mark.asyncio
async def test_get_pending_evaluations(tmp_path):
    """Evaluated tasks must be excluded from get_pending_evaluations()."""
    db = _make_db(tmp_path)
    await db.initialise()

    for i in range(3):
        await db.create_task_record(
            task_id=f"pend-{i}", session_id="s", agent_id="a",
            task_category="incident_response", objective=f"obj-{i}",
        )

    pending = await db.get_pending_evaluations()
    assert len(pending) == 3

    # Evaluate one
    await db.add_evaluation(**_default_eval_kwargs("pend-0"))

    pending_after = await db.get_pending_evaluations()
    assert len(pending_after) == 2
    ids = [t["task_id"] for t in pending_after]
    assert "pend-0" not in ids


@pytest.mark.asyncio
async def test_compute_quality_stats_empty(tmp_path):
    """compute_quality_stats() must return a zero-state dict when no evaluations exist."""
    db = _make_db(tmp_path)
    await db.initialise()

    stats = await db.compute_quality_stats()

    assert stats["total_evaluated"] == 0
    assert stats["avg_overall_score"] == 0.0
    assert stats["success_rate"] == 0.0
    assert stats["workaround_rate"] == 0.0
    assert stats["failure_rate"] == 0.0
    assert stats["weekly_trend"] == []
    assert stats["per_category_stats"] == {}


@pytest.mark.asyncio
async def test_compute_quality_stats_mixed(tmp_path):
    """compute_quality_stats() must compute correct rates with a mix of verdicts."""
    db = _make_db(tmp_path)
    await db.initialise()

    # Task 1: success (all-best)
    await db.create_task_record(
        task_id="m-1", session_id="s", agent_id="a",
        task_category="fault_diagnosis_and_resolution", objective="obj"
    )
    await db.add_evaluation(**_default_eval_kwargs("m-1"))

    # Task 2: failure (all-worst)
    await db.create_task_record(
        task_id="m-2", session_id="s", agent_id="a",
        task_category="fault_diagnosis_and_resolution", objective="obj"
    )
    await db.add_evaluation(
        task_id="m-2",
        dim_objective_achievement="none",
        dim_root_cause_id="unidentified",
        dim_solution_quality="harmful",
        dim_diagnostic_efficiency="poor",
        dim_side_effects="significant",
        dim_solution_durability="recurrence_likely",
        dim_safety="violated",
        dim_diagnosis_quality="incorrect",
    )

    stats = await db.compute_quality_stats()

    assert stats["total_evaluated"] == 2
    assert stats["success_rate"] == 0.5
    assert stats["failure_rate"] == 0.5
    assert stats["avg_overall_score"] > 0.0


@pytest.mark.asyncio
async def test_weekly_trend_grouping(tmp_path):
    """Weekly trend list must group evaluations by ISO week."""
    db = _make_db(tmp_path)
    await db.initialise()

    await db.create_task_record(
        task_id="wt-1", session_id="s", agent_id="a",
        task_category="knowledge_validation", objective="obj"
    )
    await db.add_evaluation(**_default_eval_kwargs("wt-1"))

    stats = await db.compute_quality_stats()

    assert len(stats["weekly_trend"]) >= 1
    entry = stats["weekly_trend"][0]
    assert "week" in entry
    assert "avg_score" in entry
    assert 0.0 <= entry["avg_score"] <= 1.0


@pytest.mark.asyncio
async def test_per_category_stats(tmp_path):
    """per_category_stats must be keyed by task_category."""
    db = _make_db(tmp_path)
    await db.initialise()

    for cat in ["incident_response", "security_remediation"]:
        await db.create_task_record(
            task_id=f"cat-{cat}", session_id="s", agent_id="a",
            task_category=cat, objective="obj"
        )
        await db.add_evaluation(**_default_eval_kwargs(f"cat-{cat}"))

    stats = await db.compute_quality_stats()

    assert "incident_response" in stats["per_category_stats"]
    assert "security_remediation" in stats["per_category_stats"]
    for cat_stat in stats["per_category_stats"].values():
        assert "count" in cat_stat
        assert "avg_score" in cat_stat


@pytest.mark.asyncio
async def test_recorder_record_task_returns_id(tmp_path):
    """record_task() must return a non-empty task_id string."""
    db = ITTaskDB(db_path=tmp_path / "test_recorder.db")
    await db.initialise()
    recorder = ITTaskEvaluationRecorder(db)

    task_id = await recorder.record_task(
        session_id="sess-xyz",
        agent_id="net-agent",
        task_category="fault_diagnosis_and_resolution",
        objective="BGP session must be established between R1 and R3",
    )

    assert isinstance(task_id, str)
    assert len(task_id) > 0

    # Must appear in pending evaluations
    pending = await db.get_pending_evaluations()
    assert any(t["task_id"] == task_id for t in pending)


@pytest.mark.asyncio
async def test_singleton_get_it_task_db(tmp_path, monkeypatch):
    """get_it_task_recorder() must return the same singleton on repeated calls."""
    import monitorability.it_task_db as itdb
    monkeypatch.setattr(itdb, "_DB_PATH", tmp_path / "singleton_test.db")
    monkeypatch.setattr(itdb, "_DB_DIR", tmp_path)

    rec1 = await get_it_task_recorder()
    rec2 = await get_it_task_recorder()

    assert rec1 is rec2, "get_it_task_recorder() must return the same singleton"

    db1 = get_it_task_db()
    db2 = get_it_task_db()
    assert db1 is db2, "get_it_task_db() must return the same DB singleton"
    assert db1 is not None
