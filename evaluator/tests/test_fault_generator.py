import pytest
import json
from unittest.mock import AsyncMock, MagicMock
from evaluator.topology.analyzer import CanonicalGraph, NodeInfo, LinkInfo
from evaluator.generator.generator_agent import FaultGeneratorAgent
from evaluator.generator.fault_library_db import FaultLibraryDB

@pytest.mark.asyncio
async def test_fault_generator_generate():
    graph = CanonicalGraph(
        nodes=[NodeInfo("1", "R1", "10.0.0.1", "cisco_ios", "vios", "router")],
        links=[]
    )
    
    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = """```json
    {
      "fault_type": "interface_shutdown",
      "device": "R1",
      "severity": "medium",
      "difficulty": 1,
      "expected_symptoms": ["Cannot ping R1"],
      "expected_root_cause": {"category": "interface", "detail": "admin down"},
      "expected_fix": ["interface g0/0", "no shutdown"],
      "injection_commands": ["interface g0/0", "shutdown"],
      "rollback_commands": ["interface g0/0", "no shutdown"],
      "noc_task_prompt": "R1 is unreachable."
    }
    ```"""
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    mock_db = AsyncMock(spec=FaultLibraryDB)
    mock_db.save_fault.return_value = "lib_id_1"

    agent = FaultGeneratorAgent(mock_llm, mock_db)
    scenario = await agent.generate(graph, "camp_1")

    assert scenario.fault_type == "interface_shutdown"
    assert scenario.device == "R1"
    assert scenario.difficulty == 1
    assert "Cannot ping R1" in scenario.expected_symptoms
    assert scenario.fault_library_id == "lib_id_1"
    assert "interface g0/0" in scenario.injection_commands[0]

    mock_db.save_fault.assert_called_once()
