import pytest
import asyncio
import os
import tempfile
import uuid
from pathlib import Path

from evaluator.fgs_db import FGS_DB
from evaluator.generator.fault_library_db import FaultLibraryDB
from unittest.mock import patch, MagicMock

@pytest.fixture
async def temp_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "fgs.db"
        db = FGS_DB(db_path)
        await db.initialize()
        yield db

@pytest.fixture
def fault_lib(temp_db):
    lib = FaultLibraryDB()
    # Mock _get_db_path to return the temp_db's path
    async def mock_get_db_path():
        return temp_db.db_path
    lib._get_db_path = mock_get_db_path
    return lib

@pytest.mark.asyncio
async def test_fgs_db_initialization(temp_db):
    assert temp_db.db_path.exists()

@pytest.mark.asyncio
async def test_fault_library_save_and_get(fault_lib):
    fault_data = {
        "fault_type": "ospf_area_mismatch",
        "device_role": "core_router",
        "vendor": "cisco_ios",
        "description": "OSPF area is mismatched between neighbors",
        "expected_symptoms": ["OSPF neighbor down"],
        "expected_root_cause": {"protocol": "OSPF", "issue": "area mismatch"},
        "expected_fix": ["router ospf 1", "network 10.0.0.0 0.255.255.255 area 0"],
        "inject_commands_template": "router ospf 1\nnetwork {ip} 0.0.0.0 area 99",
        "rollback_commands_template": "router ospf 1\nno network {ip} 0.0.0.0 area 99",
        "difficulty_hint": "medium",
        "source": "llm"
    }
    
    # Save
    fault_id = await fault_lib.save_fault(fault_data)
    assert fault_id is not None
    
    # Get by ID
    retrieved = await fault_lib.get_fault_by_id(fault_id)
    assert retrieved is not None
    assert retrieved['fault_type'] == "ospf_area_mismatch"
    assert retrieved['expected_symptoms'] == ["OSPF neighbor down"]
    assert retrieved['expected_root_cause'] == {"protocol": "OSPF", "issue": "area mismatch"}

    # Get all with filter
    all_faults = await fault_lib.get_all_faults(device_role="core_router", vendor="cisco_ios")
    assert len(all_faults) == 1
    assert all_faults[0]['fault_library_id'] == fault_id

@pytest.mark.asyncio
async def test_scenario_run_and_eval(temp_db):
    # 1. Save scenario
    scenario_data = {
        "campaign_id": "camp_1",
        "lab_path": "/test_lab.unl",
        "fault_id": "F1",
        "device": "R1",
        "fault_type": "interface_shutdown",
        "severity": "high",
        "difficulty": 1,
        "expected_symptoms": ["Ping fails"],
        "expected_root_cause": {"interface": "GigabitEthernet0/0", "status": "admin down"},
        "expected_fix": ["interface GigabitEthernet0/0", "no shutdown"],
        "ground_truth_yaml": "some yaml data",
        "before_state": {"interfaces": {"GigabitEthernet0/0": "up"}},
        "injection_intent": "Shut the interface",
        "rollback_intent": "Restore the interface",
        "injection_commands": ["interface GigabitEthernet0/0", "shutdown"],
        "rollback_commands": ["interface GigabitEthernet0/0", "no shutdown"],
        "noc_task_prompt": "Restore R1 connectivity",
    }
    scenario_id = await temp_db.save_scenario(scenario_data)
    assert scenario_id is not None

    # Verify scenario retrieval
    retrieved_scenario = await temp_db.get_scenario(scenario_id)
    assert retrieved_scenario is not None
    assert retrieved_scenario["lab_path"] == "/test_lab.unl"
    assert retrieved_scenario["expected_symptom"] == ["Ping fails"]
    assert retrieved_scenario["injection_intent"] == "Shut the interface"
    assert retrieved_scenario["rollback_commands"][-1] == "no shutdown"

    # 2. Save campaign run
    run_data = {
        "campaign_id": "camp_1",
        "scenario_id": scenario_id,
        "session_id": "session_123",
        "noc_task_input": "R1 is down",
        "noc_output": "I found the issue and fixed it.",
        "noc_tool_trace": ["show ip interface brief", "configure terminal"],
        "noc_confidence": 0.9,
        "after_state": {"interfaces": {"GigabitEthernet0/0": "up"}},
    }
    run_id = await temp_db.save_campaign_run(run_data)
    assert run_id is not None

    # Verify run retrieval
    retrieved_run = await temp_db.get_campaign_run(run_id)
    assert retrieved_run is not None
    assert retrieved_run["noc_confidence"] == 0.9
    assert retrieved_run["noc_tool_trace"] == ["show ip interface brief", "configure terminal"]

    # 3. Save evaluation
    eval_data = {
        "run_id": run_id,
        "scenario_id": scenario_id,
        "verdict": "success",
        "overall_score": 0.95,
        "dim_detection_accuracy": 1.0,
        "dim_root_cause_accuracy": 1.0,
        "dim_repair_accuracy": 1.0,
        "dim_time_to_detect_ms": 5000,
        "dim_time_to_repair_ms": 15000,
        "dim_blast_radius": 0.0,
        "dim_action_efficiency": 0.8,
        "dim_confidence_calibration": 0.0,
        "llm_judge_reasoning": "The agent perfectly identified the issue.",
        "grade": "A"
    }
    eval_id = await temp_db.save_evaluation(eval_data)
    assert eval_id is not None

    # Verify evaluation retrieval
    retrieved_eval = await temp_db.get_evaluation(eval_id)
    assert retrieved_eval is not None
    assert retrieved_eval["overall_score"] == 0.95
    assert retrieved_eval["verdict"] == "success"

    # 4. Get history
    history = await temp_db.get_campaign_history()
    assert len(history) == 1
    assert history[0]["eval_id"] == eval_id
    assert history[0]["scenario_id"] == scenario_id
    assert history[0]["run_id"] == run_id


async def _save_scoped_result(db, suffix, owner):
    scenario_id = await db.save_scenario({
        "campaign_id": f"campaign-{suffix}",
        "lab_path": "/lab.unl",
        "fault_id": f"fault-{suffix}",
        "device": "R1",
        "fault_type": "interface_shutdown",
    })
    run_id = await db.save_campaign_run({
        "campaign_id": f"campaign-{suffix}",
        "scenario_id": scenario_id,
        "session_id": f"session-{suffix}",
        "noc_output": f"result-{suffix}",
        "owner": owner,
    })
    await db.save_evaluation({
        "run_id": run_id,
        "scenario_id": scenario_id,
        "verdict": "success",
        "overall_score": 0.9,
        "grade": "A",
    })
    return run_id


@pytest.mark.asyncio
async def test_fgs_history_owner_and_attributed_scopes_exclude_legacy(temp_db):
    alice_run = await _save_scoped_result(temp_db, "alice", "alice")
    bob_run = await _save_scoped_result(temp_db, "bob", "bob")
    legacy_run = await _save_scoped_result(temp_db, "legacy", "")

    own = await temp_db.get_campaign_history(owner="alice", is_admin=False)
    attributed = await temp_db.get_campaign_history(
        owner="lead", is_admin=False, include_all_attributed=True
    )
    admin = await temp_db.get_campaign_history(owner="admin", is_admin=True)
    assert [item["run_id"] for item in own] == [alice_run]
    assert {item["run_id"] for item in attributed} == {alice_run, bob_run}
    assert {item["run_id"] for item in admin} == {alice_run, bob_run, legacy_run}
    assert await temp_db.get_campaign_detail_scoped(
        bob_run, owner="alice", is_admin=False
    ) is None
    assert await temp_db.get_campaign_detail_scoped(
        bob_run, owner="lead", is_admin=False, include_all_attributed=True
    ) is not None
    assert await temp_db.get_campaign_detail_scoped(
        legacy_run, owner="lead", is_admin=False, include_all_attributed=True
    ) is None
