from subagents.prompts import CLOUD_COMPUTING_PROMPT

cloud_computing_subagent = {
    "name": "cloud_computing_subagent",
    "description": "Agent specialized in cloud computing related tasks such as AWS, Azure, GCP,  etc.",
    "system_prompt": CLOUD_COMPUTING_PROMPT,
    "tools": [],  # Tools are injected in net_deepagent.py
}
