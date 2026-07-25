from subagents.prompts import LAN_SUBAGENT_PROMPT

lan_subagent = {
    "name": "LAN_subagent",
    "description": (
        "Agent specialized in the LAN network activities such as routing, switching, Wireless related tasks "
        "for an entreprise network. It has access to necessary tools and credentials needed for access."
    ),
    "system_prompt": LAN_SUBAGENT_PROMPT,
    "tools": [],   # Tools are injected in net_deepagent.py
    "skills": [],  # Skills are injected in net_deepagent.py
}
