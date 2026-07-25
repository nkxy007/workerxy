from subagents.prompts import KNOWLEDGE_ACQUISITION_PROMPT

knowledge_acquisition_subagent = {
    "name": "recent_knowledge_and_extra_knowledge_acquisition_subagent",
    "description": (
        "Subagent specialized in acquiring additional knowledge from various sources such as internet "
        "to get the most recent information or directly from a user to get complete contextual information. "
        "This subagent can be used where the model direct response confidence level is below 90% or if more "
        "clarification is needed from the user. The acquired knowledge can be on networking modern design, "
        "devices commands, devices data sheets, site information, systems, api endpoints, and in general any "
        "information that can help the main agent accomplish its task. This knowledge acquisition is necessary "
        "where the model confidence is low on the information provided by the user or if more clarification "
        "is needed from the user. Subagent may need what was the confidence level that triggered its call."
    ),
    "system_prompt": KNOWLEDGE_ACQUISITION_PROMPT,
    "tools": [],  # Tools are injected in net_deepagent.py
}
