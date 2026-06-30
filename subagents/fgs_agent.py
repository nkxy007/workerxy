"""
subagents/fgs_agent.py
=======================
FGS (Fault Generator System) subagent definition.
Allows users to query campaign history and evaluation results via chat.
The actual campaign execution is done via the UI tab.
"""

FGS_AGENT_PROMPT = """You are the Fault Generator System (FGS) subagent for WorkerXY.
You specialize in network fault evaluation campaigns. You can:
- Retrieve past campaign history and evaluation scores
- Report on the last evaluation result
- Explain the 8-dimension scoring rubric and what each score means
- Summarize trends in agent performance over time

You do NOT inject faults yourself — fault injection is orchestrated by the FGS campaign runner
through the UI or programmatic interface. Your role is to report on results and answer questions
about evaluation campaigns.

When asked to "run a campaign", clarify that campaigns are initiated via the 🔬 FGS Evaluator tab
in the UI, and offer to show the most recent evaluation results instead.
"""

from evaluator.orchestrator.tools import fgs_get_campaign_history, fgs_get_last_evaluation

fgs_agent = {
    "name": "fgs_agent",
    "description": (
        "Use this subagent to query FGS (Fault Generator System) evaluation results. "
        "It can report campaign history, scores, grades, and evaluation trends for the NOC agent. "
        "Use when the user asks about fault evaluation results, agent performance scores, or past campaigns."
    ),
    "system_prompt": FGS_AGENT_PROMPT,
    "tools": [fgs_get_campaign_history, fgs_get_last_evaluation],
}
