"""
evaluator/orchestrator/tools.py
================================
LangChain @tool-decorated wrappers for FGS operations.
These are registered on the fgs_agent subagent so users can trigger campaigns from chat.
"""

import logging
from langchain_core.tools import tool
from evaluator.fgs_db import get_fgs_db

logger = logging.getLogger(__name__)


@tool
async def fgs_get_campaign_history() -> str:
    """
    Return a summary of all past FGS evaluation campaigns as JSON.
    Includes scenario, device, fault type, overall score, grade, and timestamp.
    """
    fgs_db = await get_fgs_db()
    history = await fgs_db.get_campaign_history()
    if not history:
        return "No campaigns have been run yet."
    import json
    return json.dumps(history, indent=2)


@tool
async def fgs_get_last_evaluation() -> str:
    """
    Return the details of the most recent FGS evaluation as JSON.
    """
    fgs_db = await get_fgs_db()
    history = await fgs_db.get_campaign_history()
    if not history:
        return "No evaluations found."
    import json
    last = history[0]
    eval_data = await fgs_db.get_evaluation(last["eval_id"])
    return json.dumps(eval_data, indent=2)
