"""
Permission Resolver for RBAC.
"""

import logging
import datetime
from typing import Optional, Set, List
from rbac.models import AuthorizedResourceSet
from rbac.repository import RBACRepository, JSONRBACRepository

logger = logging.getLogger("rbac.resolver")

LEGACY_COMPILED_CAPABILITY_ALIASES = {
    "cap_subagent_design_interpretor": "cap_compiled_design_interpretor",
    "cap_subagent_datacentre_subagent": "cap_compiled_datacentre",
}


def _default_repo() -> RBACRepository:
    """Return the appropriate backend (SQLite or JSON) via factory."""
    try:
        from rbac.backend import get_repository
        return get_repository()
    except Exception as e:
        logger.warning(f"Could not load SQLite backend, falling back to JSON: {e}")
        return JSONRBACRepository()


def resolve_permissions(username: str, repo: Optional[RBACRepository] = None) -> AuthorizedResourceSet:
    """
    Resolves the granted resources for a given username based on their assigned roles.
    Fails closed to default 'viewer' role if user is unrecognized or invalid.
    """
    if repo is None:
        repo = _default_repo()

    user = repo.get_user(username)
    if user is None:
        logger.warning(f"User '{username}' not found in RBAC config. Assigning default role '{repo.get_default_role()}'.")
        assigned_role_names = [repo.get_default_role()]
    else:
        assigned_role_names = user.roles if user.roles else [repo.get_default_role()]

    capability_ids: Set[str] = set()
    device_scopes: List[str] = []
    is_admin = False

    for role_name in assigned_role_names:
        role = repo.get_role(role_name)
        if role is None:
            logger.warning(f"Role '{role_name}' assigned to user '{username}' does not exist.")
            continue
        
        for raw_cap in role.capabilities:
            cap = LEGACY_COMPILED_CAPABILITY_ALIASES.get(raw_cap, raw_cap)
            capability_ids.add(cap)
            if cap == "*":
                is_admin = True
                
        for ds in role.device_scopes:
            if ds not in device_scopes:
                device_scopes.append(ds)

    allowed_tool_categories: Set[str] = set()
    allowed_mcp_servers: Set[str] = set()
    allowed_subagents: Set[str] = set()
    allowed_compiled_subagents: Set[str] = set()
    allowed_local_tools: Set[str] = set()

    for cap in capability_ids:
        if cap == "*":
            continue
        if cap.startswith("cap_tools_"):
            cat = cap[len("cap_tools_"):]
            if cat in {"search", "clarification", "gui_navigator"}:
                allowed_local_tools.add(cat)
            else:
                allowed_tool_categories.add(cat)
        elif cap.startswith("cap_mcp_"):
            mcp_srv = cap[len("cap_mcp_"):]
            allowed_mcp_servers.add(mcp_srv)
        elif cap.startswith("cap_subagent_"):
            sa_name = cap[len("cap_subagent_"):]
            allowed_subagents.add(sa_name)
        elif cap.startswith("cap_compiled_"):
            c_name = cap[len("cap_compiled_"):]
            allowed_compiled_subagents.add(c_name)

    authz = AuthorizedResourceSet(
        username=username,
        roles=assigned_role_names,
        capability_ids=capability_ids,
        device_scopes=device_scopes,
        allowed_tool_categories=allowed_tool_categories,
        allowed_mcp_servers=allowed_mcp_servers,
        allowed_subagents=allowed_subagents,
        allowed_compiled_subagents=allowed_compiled_subagents,
        allowed_local_tools=allowed_local_tools,
        is_admin=is_admin,
        resolved_at=datetime.datetime.now(datetime.timezone.utc).isoformat()
    )

    logger.info(
        f"Resolved permissions for user '{username}': roles={assigned_role_names}, "
        f"is_admin={is_admin}, categories={len(allowed_tool_categories)}, "
        f"mcps={len(allowed_mcp_servers)}, subagents={len(allowed_subagents)}"
    )
    return authz


def get_admin_resource_set(username: str = "admin") -> AuthorizedResourceSet:
    """
    Returns an unrestricted AuthorizedResourceSet for default single-user mode.
    """
    return AuthorizedResourceSet(
        username=username,
        roles=["admin"],
        capability_ids={"*"},
        device_scopes=["*"],
        allowed_tool_categories={"cloud", "lan", "design", "datacenter", "isp", "lab", "servicenow", "jira", "memory"},
        allowed_mcp_servers={"network_tools_server", "eve-ng"},
        allowed_subagents={
            "LAN_subagent", "automata_agent", "episodic_memory_agent", "service_desk_agent",
            "ticket_scout_agent", "knowledge_acquisition_subagent", "net_lab_agent",
            "cloud_computing_subagent"
        },
        allowed_compiled_subagents={"design_interpretor", "datacentre"},
        allowed_local_tools={"search", "clarification", "gui_navigator"},
        is_admin=True,
        resolved_at=datetime.datetime.now(datetime.timezone.utc).isoformat()
    )


def verify_password(
    username: str,
    password: str,
    repo: Optional[RBACRepository] = None,
) -> bool:
    """
    Verify a plaintext password against the bcrypt hash stored for the user.

    Returns True if:
      - The user exists and the password matches their stored hash.
      - The user exists but has no password_hash set (bootstrap / admin created
        without a password — this allows initial access so a password can be set).

    Returns False if the user does not exist or the password is wrong.
    """
    if repo is None:
        repo = _default_repo()

    user = repo.get_user(username)
    if user is None:
        logger.warning(f"verify_password: user '{username}' not found.")
        return False

    if not user.active:
        logger.warning(f"verify_password: user '{username}' is inactive.")
        return False

    stored_hash = getattr(user, "password_hash", None)
    sso_sub = getattr(user, "sso_sub", None)

    if stored_hash is None:
        if sso_sub:
            logger.warning(f"verify_password: user '{username}' is an SSO-managed account with no local password set.")
            return False
        # No password set & non-SSO user — allow access (bootstrap mode)
        logger.info(f"verify_password: user '{username}' has no password set; allowing bootstrap access.")
        return True

    try:
        import bcrypt
        return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))
    except Exception as e:
        logger.error(f"verify_password: bcrypt error for '{username}': {e}")
        return False


def hash_password(plaintext: str) -> str:
    """Hash a plaintext password with bcrypt (cost factor 12)."""
    import bcrypt
    return bcrypt.hashpw(plaintext.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
