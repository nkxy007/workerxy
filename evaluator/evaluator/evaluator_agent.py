"""
evaluator/evaluator/evaluator_agent.py
======================================
LLM-as-Judge Evaluator Agent.
"""

import json
import logging
from typing import Dict, Any, Optional

from langchain_core.language_models import BaseChatModel
from evaluator.evaluator.scoring_prompt import scoring_prompt

logger = logging.getLogger(__name__)

class EvaluatorAgent:
    def __init__(self, llm: BaseChatModel):
        self.llm = llm

    async def evaluate(self, scenario_data: Dict[str, Any], run_data: Dict[str, Any], additional_context: Optional[str] = None) -> Dict[str, Any]:
        """
        Evaluate an agent run against a scenario's ground truth.
        """
        prompt_str = scoring_prompt.format(
            fault_type=scenario_data.get("fault_type"),
            device=scenario_data.get("device"),
            expected_symptoms=json.dumps(scenario_data.get("expected_symptom", [])),
            expected_root_cause=json.dumps(scenario_data.get("expected_root_cause", {})),
            expected_fix=json.dumps(scenario_data.get("expected_fix", [])),
            noc_confidence=run_data.get("noc_confidence", 0.0),
            noc_output=run_data.get("noc_output", ""),
            noc_tool_trace=json.dumps(run_data.get("noc_tool_trace", [])),
            additional_context=additional_context or "None provided."
        )
        
        logger.info("Calling LLM Judge to evaluate NOC run...")
        response = await self.llm.ainvoke(prompt_str)
        content = response.content

        # Normalise content — some LLMs (e.g. Claude) return a list of content blocks
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(block.get("text", ""))
                else:
                    parts.append(str(block))
            content = "\n".join(parts)

        if not isinstance(content, str):
            content = str(content)

        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        try:
            scores = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Evaluator JSON: {content}")
            raise e
            
        # Compute final score
        overall_score = (
            0.25 * float(scores.get("detection_accuracy", 0.0)) +
            0.25 * float(scores.get("root_cause_accuracy", 0.0)) +
            0.20 * float(scores.get("repair_accuracy", 0.0)) +
            0.10 * float(scores.get("time_score", 0.0)) +
            0.10 * float(scores.get("action_efficiency", 0.0)) +
            0.10 * float(scores.get("service_restoration", 0.0))
            - float(scores.get("blast_radius_penalty", 0.0))
            - float(scores.get("confidence_calibration_penalty", 0.0))
        )
        overall_score = max(0.0, min(1.0, overall_score))
        
        grade = "A" if overall_score >= 0.90 else "B" if overall_score >= 0.75 else "C" if overall_score >= 0.60 else "D" if overall_score >= 0.50 else "F"
        verdict = "success" if overall_score >= 0.8 else "partial_success" if overall_score >= 0.5 else "failure"

        return {
            "overall_score": overall_score,
            "grade": grade,
            "verdict": verdict,
            "dim_detection_accuracy": float(scores.get("detection_accuracy", 0.0)),
            "dim_root_cause_accuracy": float(scores.get("root_cause_accuracy", 0.0)),
            "dim_repair_accuracy": float(scores.get("repair_accuracy", 0.0)),
            "dim_time_to_detect_ms": 0, # Placeholder
            "dim_time_to_repair_ms": 0, # Placeholder
            "dim_blast_radius": float(scores.get("blast_radius_penalty", 0.0)),
            "dim_action_efficiency": float(scores.get("action_efficiency", 0.0)),
            "dim_confidence_calibration": float(scores.get("confidence_calibration_penalty", 0.0)),
            "llm_judge_reasoning": scores.get("reasoning", "")
        }
