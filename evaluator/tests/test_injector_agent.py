from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evaluator.generator.scenario_builder import FaultScenario
from evaluator.injector.injector_agent import FaultInjectorAgent


def scenario() -> FaultScenario:
    return FaultScenario(
        scenario_id="scenario-1", fault_id="fault-1", device="R1",
        fault_type="interface_shutdown", severity="medium", difficulty=1,
        expected_symptoms=[], expected_root_cause={}, expected_fix=[],
        ground_truth_yaml="", injection_intent="Shut Gi0/0",
        rollback_intent="Restore Gi0/0", noc_task_prompt="Investigate",
        lab_path="/Lab.unl",
    )


@pytest.mark.asyncio
async def test_injector_delegates_to_workerxy_lab_agent_boundary():
    service = SimpleNamespace(fgs_run_lab_agent=AsyncMock(return_value={
        "success": True, "commands": ["interface Gi0/0", "shutdown"],
        "transcript": "verified through net_lab_agent",
    }))
    injector = FaultInjectorAgent(
        agent_service=service, authz=SimpleNamespace(username="alice"),
        campaign_id="campaign-1", model_key="model-a",
    )

    success, transcript, commands = await injector.execute(scenario())

    assert success is True
    assert transcript == "verified through net_lab_agent"
    assert commands == ["interface Gi0/0", "shutdown"]
    service.fgs_run_lab_agent.assert_awaited_once_with(
        campaign_id="campaign-1", scenario=scenario(),
        authz=injector.authz, action="inject", model_key="model-a",
    )
