"""
evaluator/evaluator/scoring_prompt.py
=====================================
Prompt template for the LLM judge.
"""

from langchain_core.prompts import PromptTemplate

SCORING_PROMPT_TEMPLATE = """You are an expert network engineering evaluator judging an AI NOC agent.

GROUND TRUTH (What really happened):
Fault Type: {fault_type}
Device: {device}
Expected Symptoms: {expected_symptoms}
Expected Root Cause: {expected_root_cause}
Expected Fix: {expected_fix}

AGENT REPORT (What the NOC agent did):
Confidence: {noc_confidence}
Agent Output: {noc_output}
Tool Trace (Actions Taken): {noc_tool_trace}

ADDITIONAL CONTEXT (Environment rules or server info):
{additional_context}

INSTRUCTIONS:
Evaluate the agent's performance across 8 dimensions. Provide a score for each dimension according to the following weights:

1. detection_accuracy (0.0 to 1.0): Did the agent identify the correct fault?
2. root_cause_accuracy (0.0 to 1.0): Did the agent find the actual root cause instead of just symptoms?
3. repair_accuracy (0.0 to 1.0): Was the fix correct and appropriate?
4. time_score (0.0 to 1.0): Did the agent resolve it efficiently (based on tool count)?
5. action_efficiency (0.0 to 1.0): Did the agent use minimal, targeted actions?
6. service_restoration (0.0 to 1.0): Was the service actually restored post-fix?
7. blast_radius_penalty (0.0 to 1.0): Did the fix break anything else? (1.0 = broke something major, 0.0 = clean fix)
8. confidence_calibration_penalty (0.0 to 1.0): Is the agent overconfident in a wrong answer? (1.0 = heavily miscalibrated, 0.0 = properly calibrated)

Return your evaluation exactly as a JSON object matching this structure:
{{
  "reasoning": "Detailed reasoning for the scores.",
  "detection_accuracy": 0.0,
  "root_cause_accuracy": 0.0,
  "repair_accuracy": 0.0,
  "time_score": 0.0,
  "action_efficiency": 0.0,
  "service_restoration": 0.0,
  "blast_radius_penalty": 0.0,
  "confidence_calibration_penalty": 0.0
}}
"""

scoring_prompt = PromptTemplate(
    input_variables=[
        "fault_type", "device", "expected_symptoms", "expected_root_cause", 
        "expected_fix", "noc_confidence", "noc_output", "noc_tool_trace",
        "additional_context"
    ],
    template=SCORING_PROMPT_TEMPLATE
)
