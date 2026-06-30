import pytest
from unittest.mock import AsyncMock, patch

from evaluator.injector.cli_command_builder import CLICommandBuilder
from evaluator.injector.mcp_injector import MCPInjector
from evaluator.injector.injector_engine import InjectorEngine
from evaluator.generator.scenario_builder import FaultScenario

def test_cli_command_builder():
    commands = CLICommandBuilder.build_commands(
        fault_type="interface_shutdown",
        vendor="cisco_ios",
        params={"interface": "g0/0"}
    )
    assert commands["inject"] == ["interface g0/0", "shutdown"]
    assert commands["rollback"] == ["interface g0/0", "no shutdown"]

    empty = CLICommandBuilder.build_commands("unknown_fault", "cisco_ios", {})
    assert empty == {}

@pytest.mark.asyncio
async def test_mcp_injector():
    injector = MCPInjector()
    with patch("evaluator.injector.mcp_injector.eveng_send_commands", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = "configured"
        
        transcript = await injector.inject(
            lab_path="/test.unl",
            device="R1",
            commands=["interface g0/0", "shutdown"],
            device_type="cisco_ios"
        )
        
        assert transcript == "configured"
        mock_send.assert_called_once()
        kwargs = mock_send.call_args.kwargs
        assert kwargs["node_name"] == "R1"
        assert kwargs["commands"] == ["enable", "configure terminal", "interface g0/0", "shutdown", "end"]

@pytest.mark.asyncio
async def test_injector_engine():
    scenario = FaultScenario(
        scenario_id="s1",
        fault_id="f1",
        device="R1",
        fault_type="interface_shutdown",
        severity="high",
        difficulty=1,
        expected_symptoms=[],
        expected_root_cause={},
        expected_fix=[],
        ground_truth_yaml="",
        injection_commands=["interface g0/0", "shutdown"],
        rollback_commands=["interface g0/0", "no shutdown"],
        noc_task_prompt="",
        lab_path="/test.unl"
    )
    
    engine = InjectorEngine()
    
    with patch("evaluator.injector.injector_engine.eveng_send_commands", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = "before state"
        
        with patch.object(engine.mcp_injector, "inject", new_callable=AsyncMock) as mock_inject:
            mock_inject.return_value = "success"
            
            result = await engine.inject(scenario)
            
            assert result.success is True
            assert result.before_state == {"show_ip_interface_brief": "before state"}
            mock_inject.assert_called_once()
