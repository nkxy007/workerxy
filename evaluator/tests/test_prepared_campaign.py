from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from evaluator.orchestrator.campaign_runner import CampaignRunner


def scenario_data():
    return {
        "scenario_id": "scenario-1", "campaign_id": "campaign-1",
        "lab_path": "/Lab.unl", "fault_id": "fault-1", "device": "R1",
        "fault_type": "interface_shutdown", "severity": "medium", "difficulty": 2,
        "expected_symptom": ["Loss of reachability"],
        "expected_root_cause": {"device": "R1"}, "expected_fix": ["no shutdown"],
        "ground_truth": "fault: interface_shutdown",
        "injection_intent": "Shut Gi0/0", "rollback_intent": "Restore Gi0/0",
        "noc_task_prompt": "Restore reachability without prior fault knowledge.",
    }


def runner_and_db():
    runner = object.__new__(CampaignRunner)
    runner.injector_llm = MagicMock()
    runner.status_callback = MagicMock()
    runner.evaluator = MagicMock()
    runner.evaluator.evaluate = AsyncMock(return_value={
        "overall_score": 0.9, "grade": "A", "verdict": "success"
    })
    database = MagicMock()
    database.get_scenario = AsyncMock(side_effect=[scenario_data(), scenario_data()])
    database.update_scenario_execution = AsyncMock()
    database.save_campaign_run = AsyncMock(return_value="run-1")
    database.get_campaign_run = AsyncMock(return_value={"run_id": "run-1"})
    database.save_evaluation = AsyncMock(return_value="eval-1")
    database.get_evaluation = AsyncMock(return_value={"eval_id": "eval-1"})
    return runner, database


@pytest.mark.asyncio
async def test_prepared_campaign_executes_and_rolls_back_after_evaluation():
    runner, database = runner_and_db()
    injector = MagicMock()
    injector.execute = AsyncMock(return_value=(True, "injected", ["shutdown"]))
    injector.rollback = AsyncMock(return_value=(True, "restored"))
    agent_service = MagicMock()
    agent_service.process_message = AsyncMock(return_value="Root cause fixed")
    authz = SimpleNamespace(username="alice")
    with (
        patch("evaluator.orchestrator.campaign_runner.get_fgs_db", AsyncMock(return_value=database)),
        patch("evaluator.orchestrator.campaign_runner.FaultInjectorAgent", return_value=injector),
    ):
        result = await runner.execute_prepared_campaign(
            "campaign-1", "scenario-1", agent_service=agent_service,
            session_id="session-a", authz=authz, campaign_owner="alice", auto_rollback=True,
        )
    assert result.rollback_succeeded is True
    injector.rollback.assert_awaited_once()
    database.save_campaign_run.assert_awaited_once()
    assert database.save_campaign_run.await_args.args[0]["owner"] == "alice"


@pytest.mark.asyncio
async def test_prepared_campaign_still_rolls_back_when_noc_agent_fails():
    runner, database = runner_and_db()
    injector = MagicMock()
    injector.execute = AsyncMock(return_value=(True, "injected", ["shutdown"]))
    injector.rollback = AsyncMock(return_value=(True, "restored"))
    agent_service = MagicMock()
    agent_service.process_message = AsyncMock(side_effect=RuntimeError("NOC failed"))
    with (
        patch("evaluator.orchestrator.campaign_runner.get_fgs_db", AsyncMock(return_value=database)),
        patch("evaluator.orchestrator.campaign_runner.FaultInjectorAgent", return_value=injector),
        pytest.raises(RuntimeError, match="NOC failed"),
    ):
        await runner.execute_prepared_campaign(
            "campaign-1", "scenario-1", agent_service=agent_service,
            session_id="session-a", authz=SimpleNamespace(username="alice"), campaign_owner="alice",
            auto_rollback=True,
        )
    injector.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_prepared_campaign_rolls_back_after_unconfirmed_injection_attempt():
    runner, database = runner_and_db()
    injector = MagicMock()
    injector.execute = AsyncMock(return_value=(False, "model output was malformed", []))
    injector.rollback = AsyncMock(return_value=(True, "restored from rollback intent"))
    with (
        patch("evaluator.orchestrator.campaign_runner.get_fgs_db", AsyncMock(return_value=database)),
        patch("evaluator.orchestrator.campaign_runner.FaultInjectorAgent", return_value=injector),
        pytest.raises(RuntimeError, match="Fault injection failed"),
    ):
        await runner.execute_prepared_campaign(
            "campaign-1", "scenario-1", agent_service=MagicMock(),
            session_id="session-a", authz=SimpleNamespace(username="alice"), campaign_owner="alice",
            auto_rollback=True,
        )
    injector.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_explicit_recovery_rolls_back_only_the_persisted_campaign():
    runner, database = runner_and_db()
    injector = MagicMock()
    injector.rollback = AsyncMock(return_value=(True, "restored"))
    with (
        patch("evaluator.orchestrator.campaign_runner.get_fgs_db", AsyncMock(return_value=database)),
        patch("evaluator.orchestrator.campaign_runner.FaultInjectorAgent", return_value=injector),
    ):
        result = await runner.rollback_prepared_campaign(
            "campaign-1", "scenario-1", agent_service=MagicMock(),
            authz=SimpleNamespace(username="alice"),
        )
    assert result["rollback_succeeded"] is True
    injector.rollback.assert_awaited_once()
