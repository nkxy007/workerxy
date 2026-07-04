"""
subagents/episodic_memory_agent.py
====================================
Episodic Memory subagent definition.

This subagent manages the NOC agent's episodic memory — the persistent, structured
record of every task the agent has worked on.

Responsibilities:
  - Pre-task recall: search past episodes for the same device, site, or symptom
    before a new investigation begins.
  - Episode lifecycle: open → add_step(s) → close → add_lessons once a task
    is complete (as instructed by the main planner).

Write contract roles:
  - Executor node: the main planner (workerXY) opens an episode at task start,
    passes the episode_id in task context, and this subagent records steps + closes.
  - Compressor node: this subagent writes lessons after the episode is closed.

Tools are injected from the episodic memory MCP tools in net_deepagent.py.
All 7 memory_episode_* tools are given to this subagent exclusively so that
episode management is a single, auditable responsibility.
"""

from subagents.prompts import EPISODIC_MEMORY_AGENT_PROMPT

episodic_memory_agent = {
    "name": "episodic_memory_agent",
    "description": (
        "Specialist subagent for the NOC agent's episodic memory system. "
        "Use this subagent for two purposes:\n"
        "1. PRE-TASK RECALL: Before starting an investigation, delegate here to search "
        "whether the agent has dealt with the same device, site, or symptom before. "
        "Provide the device name, site, or a natural-language description of the issue. "
        "The subagent will surface relevant past episodes, root causes, and lessons.\n"
        "2. EPISODE RECORDING: After a task is complete, delegate here to record the "
        "full episode (open → steps → close → lessons). Provide the task summary, "
        "all subagent actions and observations, the outcome, and any ticket reference. "
        "The subagent will persist the episode and embed lessons into semantic memory.\n"
        "Do NOT use this subagent for network operations — it only manages memory."
    ),
    "system_prompt": EPISODIC_MEMORY_AGENT_PROMPT,
    "tools": [],  # Injected in net_deepagent.py from the memory_episode_* MCP tools
    "enabled":True, #TODO control it in future using the cli or UI toggle
}
