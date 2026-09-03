"""
RBAC Resource Ownership and Access Control Module.
Enforces editing, creation, and deletion permissions for Skills and Subagents.
"""

import logging
from pathlib import Path
from typing import Any, Dict, Optional
from rbac.models import AuthorizedResourceSet

logger = logging.getLogger("rbac.ownership")

DEFAULT_ADMIN_OWNER = "admin"


def can_create_resources(authz: Optional[AuthorizedResourceSet]) -> bool:
    """
    Check if a user can create new custom skills or subagents.
    Returns False for Viewer role; True for Admins and other operational roles.
    """
    if authz is None or authz.is_admin:
        return True

    # Viewer role cannot create custom skills or subagents
    if "viewer" in authz.roles and len(authz.roles) == 1:
        return False

    return True


def can_create_subagent(authz: Optional[AuthorizedResourceSet]) -> bool:
    """
    Check if a user can create new custom subagents.
    Requires admin privileges, wildcard '*' capability, or explicit 'cap_subagent_creator' capability.
    """
    if authz is None or authz.is_admin:
        return True

    return "*" in authz.capability_ids or "cap_subagent_creator" in authz.capability_ids


def can_create_skill(authz: Optional[AuthorizedResourceSet]) -> bool:
    """Return whether an identity may create or import a custom skill.

    ``cap_skill_*`` remains accepted for compatibility with existing roles
    that historically used the skill-access wildcard for creation as well.
    """
    if authz is None or authz.is_admin:
        return True
    return bool(
        "*" in authz.capability_ids
        or "cap_skill_creator" in authz.capability_ids
        or "cap_skill_*" in authz.capability_ids
    )


def get_skill_owner(skill_metadata: dict) -> str:
    """
    Extract owner from skill metadata.
    If missing, defaults to 'admin'.
    """
    owner = skill_metadata.get("owner") or skill_metadata.get("author")
    if not owner or not str(owner).strip():
        return DEFAULT_ADMIN_OWNER
    return str(owner).strip()


def can_edit_skill(
    skill_dir: Path,
    skill_metadata: dict,
    authz: Optional[AuthorizedResourceSet],
    system_skills_dir: Optional[Path] = None,
) -> bool:
    """
    Check if a user can edit a skill.
    - Admin: can edit any skill.
    - Non-admin: cannot edit system skills (in system_skills_dir).
    - cap_skill_editor or legacy cap_skill_*: edit any custom skill.
    - cap_skill_creator: edit only custom skills owned by the caller.
      If owner is missing, defaults to 'admin' (blocking non-admins).
    """
    if authz is None or authz.is_admin:
        return True

    # System-defined skills in system_skills_dir are read-only for non-admins
    if system_skills_dir is not None:
        try:
            if Path(system_skills_dir).resolve() in Path(skill_dir).resolve().parents:
                return False
        except Exception:
            pass

    if "cap_skill_editor" in authz.capability_ids or "cap_skill_*" in authz.capability_ids:
        return True

    owner = get_skill_owner(skill_metadata)
    return bool(
        "cap_skill_creator" in authz.capability_ids
        and owner.lower() == authz.username.lower()
    )


def get_subagent_owner(subagent_data: dict) -> str:
    """
    Extract owner from subagent dictionary.
    If missing, defaults to 'admin'.
    """
    owner = (
        subagent_data.get("owner")
        or subagent_data.get("created_by")
        or subagent_data.get("author")
    )
    if not owner or not str(owner).strip():
        return DEFAULT_ADMIN_OWNER
    return str(owner).strip()


def can_edit_subagent(
    subagent_data: dict,
    is_builtin: bool,
    authz: Optional[AuthorizedResourceSet],
) -> bool:
    """
    Check if a user can edit a subagent definition.
    - Viewer role: cannot edit any subagent.
    - Admin: can edit any subagent.
    - Non-admin: cannot edit built-in system subagents.
    - Non-admin: can only edit custom subagents where owner == username.
      If owner is missing, defaults to 'admin' (blocking non-admins).
    """
    if authz is None or authz.is_admin:
        return True

    if "viewer" in authz.roles and len(authz.roles) == 1:
        return False

    if is_builtin:
        return False

    owner = get_subagent_owner(subagent_data)
    return owner.lower() == authz.username.lower()
