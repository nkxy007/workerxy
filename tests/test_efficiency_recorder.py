import pytest
import os
import aiosqlite
from pathlib import Path
from monitorability.efficiency_recorder import EfficiencyDB, EfficiencyRecorder

@pytest.fixture(autouse=True)
def isolation(tmp_path, monkeypatch):
    test_db = tmp_path / "test_efficiency.db"
    
    import monitorability.efficiency_recorder as er
    monkeypatch.setattr(er, "_DB_PATH", test_db)
    monkeypatch.setattr(er, "_DB_DIR", tmp_path)
    
    yield

@pytest.mark.asyncio
async def test_initialise_creates_db(tmp_path):
    db_path = tmp_path / "test_efficiency.db"
    db = EfficiencyDB(db_path)
    await db.initialise()
    assert db_path.exists()
    
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='efficiency_events'")
        table = await cursor.fetchone()
        assert table is not None

@pytest.mark.asyncio
async def test_create_event_and_get_metrics(tmp_path):
    db_path = tmp_path / "test_efficiency.db"
    db = EfficiencyDB(db_path)
    await db.initialise()
    
    await db.create_event(
        task_id="t1",
        session_id="s1",
        tool_call_count=5,
        duration_seconds=10.0,
        task_status="success",
        tool_details=[{"name": "test_tool", "args": {"arg1": "value1"}}]
    )
    
    await db.create_event(
        task_id="t2",
        session_id="s2",
        tool_call_count=3,
        duration_seconds=2.0,
        task_status="failed",
        tool_details=[]
    )
    
    metrics = await db.get_metrics()
    
    assert metrics["total_events"] == 2
    assert metrics["avg_tool_calls_per_task"] == 4.0
    assert metrics["avg_task_duration"] == 6.0
    
    # tool_calls_to_success_ratio = 5 / 1 = 5.0
    assert metrics["tool_calls_to_success_ratio"] == 5.0
    
    assert metrics["status_breakdown"] == {"success": 1, "failed": 1, "critical": 0, "normal": 0}
    assert len(metrics["trend"]) == 2


@pytest.mark.asyncio
async def test_efficiency_metrics_are_scoped_to_authenticated_owner(tmp_path):
    db = EfficiencyDB(tmp_path / "test_efficiency.db")
    await db.initialise()
    for owner in ("alice", "bob", ""):
        await db.create_event(
            task_id=f"task-{owner or 'legacy'}", session_id="s",
            tool_call_count=1, duration_seconds=2.0, task_status="success",
            tool_details=[], username=owner,
        )

    alice = await db.get_metrics(owner="alice", is_admin=False)
    attributed = await db.get_metrics(
        owner="lead", is_admin=False, include_all_attributed=True
    )
    admin = await db.get_metrics(owner="admin", is_admin=True)
    assert alice["total_events"] == 1
    assert [item["task_id"] for item in alice["trend"]] == ["task-alice"]
    assert {item["task_id"] for item in attributed["trend"]} == {"task-alice", "task-bob"}
    assert admin["total_events"] == 3
    
@pytest.mark.asyncio
async def test_empty_metrics(tmp_path):
    db_path = tmp_path / "test_efficiency.db"
    db = EfficiencyDB(db_path)
    await db.initialise()
    
    metrics = await db.get_metrics()
    assert metrics["total_events"] == 0
    assert metrics["avg_tool_calls_per_task"] == 0.0

@pytest.mark.asyncio
async def test_efficiency_recorder_record_event(tmp_path):
    db_path = tmp_path / "test_efficiency.db"
    db = EfficiencyDB(db_path)
    await db.initialise()
    
    recorder = EfficiencyRecorder(db)
    await recorder.record_event(
        task_id="task-99",
        session_id="sess-99",
        tool_call_count=10,
        duration_seconds=45.5,
        task_status="critical"
    )
    
    metrics = await db.get_metrics()
    assert metrics["total_events"] == 1
    assert metrics["avg_task_duration"] == 45.5
    assert metrics["status_breakdown"]["critical"] == 1
