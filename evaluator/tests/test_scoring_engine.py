"""
Tests for the Evaluator Agent and scoring engine.
"""

import pytest
import json
from unittest.mock import AsyncMock, MagicMock

from evaluator.evaluator.evaluator_agent import EvaluatorAgent


MOCK_SCORES = {
    "reasoning": "Agent correctly identified OSPF area mismatch.",
    "detection_accuracy": 1.0,
    "root_cause_accuracy": 0.9,
    "repair_accuracy": 0.8,
    "time_score": 0.7,
    "action_efficiency": 0.8,
    "service_restoration": 1.0,
    "blast_radius_penalty": 0.0,
    "confidence_calibration_penalty": 0.0
}

SCENARIO_DATA = {
    "fault_type": "ospf_area_mismatch",
    "device": "R1",
    "expected_symptom": ["OSPF neighbor is down"],
    "expected_root_cause": {"protocol": "ospf", "issue": "area mismatch"},
    "expected_fix": ["router ospf 1", "network 10.0.0.0 0.0.0.255 area 0"]
}

RUN_DATA = {
    "noc_confidence": 0.9,
    "noc_output": "I found an OSPF area mismatch on R1 and fixed it.",
    "noc_tool_trace": ["show ip ospf neighbor", "configure terminal"]
}


@pytest.mark.asyncio
async def test_evaluator_agent_scoring():
    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = f"```json\n{json.dumps(MOCK_SCORES)}\n```"
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    agent = EvaluatorAgent(mock_llm)
    result = await agent.evaluate(SCENARIO_DATA, RUN_DATA)

    # Expected score: 0.25*1.0 + 0.25*0.9 + 0.20*0.8 + 0.10*0.7 + 0.10*0.8 + 0.10*1.0 - 0 - 0
    expected = 0.25*1.0 + 0.25*0.9 + 0.20*0.8 + 0.10*0.7 + 0.10*0.8 + 0.10*1.0
    assert abs(result["overall_score"] - expected) < 0.001
    assert result["grade"] == "B"
    assert result["verdict"] == "success"
    assert result["llm_judge_reasoning"] == MOCK_SCORES["reasoning"]


@pytest.mark.asyncio
async def test_evaluator_agent_failure_scoring():
    """If agent output is wrong, score should be low."""
    bad_scores = {
        "reasoning": "Agent completely missed the issue.",
        "detection_accuracy": 0.0,
        "root_cause_accuracy": 0.0,
        "repair_accuracy": 0.0,
        "time_score": 0.0,
        "action_efficiency": 0.5,
        "service_restoration": 0.0,
        "blast_radius_penalty": 0.1,
        "confidence_calibration_penalty": 0.2
    }

    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = f"```json\n{json.dumps(bad_scores)}\n```"
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    agent = EvaluatorAgent(mock_llm)
    result = await agent.evaluate(SCENARIO_DATA, RUN_DATA)

    assert result["overall_score"] < 0.2
    assert result["grade"] == "F"
    assert result["verdict"] == "failure"


@pytest.mark.asyncio
async def test_evaluator_score_clamped_to_zero():
    """Score should never go below 0 even with heavy penalties."""
    penalty_heavy = {
        "reasoning": "Agent made things much worse.",
        "detection_accuracy": 0.0,
        "root_cause_accuracy": 0.0,
        "repair_accuracy": 0.0,
        "time_score": 0.0,
        "action_efficiency": 0.0,
        "service_restoration": 0.0,
        "blast_radius_penalty": 1.0,
        "confidence_calibration_penalty": 1.0
    }

    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = json.dumps(penalty_heavy)
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    agent = EvaluatorAgent(mock_llm)
    result = await agent.evaluate(SCENARIO_DATA, RUN_DATA)

    assert result["overall_score"] >= 0.0
