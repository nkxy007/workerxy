"""
Dynamic Capability Discovery for WorkerXY.
"""

import json
import logging
from pathlib import Path
from typing import Dict, List, Set, Optional

logger = logging.getLogger("rbac.discovery")

KNOWN_TOOL_CATEGORIES = {
    "cloud", "lan", "design", "datacenter", "isp", "lab", "servicenow", "jira", "memory", "capture_analysis"
}

KNOWN_LOCAL_TOOLS = {
    "cap_tools_search": "search_internet",
    "cap_tools_clarification": "user_clarification_and_action_tool",
    "cap_tools_gui_navigator": "navigate_the_gui",
    "cap_voice": "live_voice_interface",
    "cap_subagent_creator": "create_custom_subagents",
    "cap_skill_creator": "create_custom_skills",
    "cap_skill_editor": "edit_custom_skills",
}


def discover_capabilities(project_root: Optional[Path] = None) -> Set[str]:
    """
    Scans the workspace and user configuration to discover all valid capability IDs.
    Returns a set of capability strings (e.g., 'cap_tools_lan', 'cap_mcp_eve-ng', 'cap_subagent_LAN_subagent').
    """
    capabilities: Set[str] = {"*"}
    
    # 1. Tool Categories
    for cat in KNOWN_TOOL_CATEGORIES:
        capabilities.add(f"cap_tools_{cat}")
        
    # 2. Local Tools
    for cap in KNOWN_LOCAL_TOOLS.keys():
        capabilities.add(cap)

    # 3. Built-in and Third-Party Subagents
    try:
        import subagents as sa_pkg
        for attr in getattr(sa_pkg, "__all__", []):
            obj = getattr(sa_pkg, attr, None)
            if isinstance(obj, dict) and "name" in obj:
                capabilities.add(f"cap_subagent_{obj['name']}")
            else:
                capabilities.add(f"cap_subagent_{attr}")
    except Exception as e:
        logger.warning(f"Could not load subagents package for discovery: {e}")
        
    # Known compiled subagents
    capabilities.add("cap_compiled_design_interpretor")
    capabilities.add("cap_compiled_datacentre")

    # 4. MCP Servers
    if project_root is None:
        project_root = Path(__file__).parent.parent
        
    mcp_config = project_root / "config" / "mcp_servers.json"
    if mcp_config.exists():
        try:
            with open(mcp_config, "r") as f:
                mcp_data = json.load(f)
            servers = mcp_data.get("servers", mcp_data.get("mcpServers", []))
            if isinstance(servers, list):
                for srv in servers:
                    if isinstance(srv, dict) and "name" in srv:
                        capabilities.add(f"cap_mcp_{srv['name']}")
            elif isinstance(servers, dict):
                for srv_name in servers.keys():
                    capabilities.add(f"cap_mcp_{srv_name}")
        except Exception as e:
            logger.warning(f"Could not load mcp_servers.json for discovery: {e}")

    # 5. Skills
    skills_path = project_root / "skills"
    if skills_path.exists() and skills_path.is_dir():
        for s_dir in skills_path.iterdir():
            if s_dir.is_dir() and (s_dir / "SKILL.md").exists():
                capabilities.add(f"cap_skill_{s_dir.name}")

    return capabilities
