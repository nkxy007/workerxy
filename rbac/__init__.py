"""
WorkerXY RBAC Module Package Initialization.
"""

from rbac.models import AuthorizedResourceSet, current_authz
from rbac.resolver import resolve_permissions, get_admin_resource_set, verify_password, hash_password
from rbac.repository import RBACRepository, JSONRBACRepository, SQLiteRBACRepository
from rbac.backend import get_repository
from rbac.discovery import discover_capabilities
from rbac.audit import log_audit_resolution
from rbac.sso import (
    load_sso_config,
    save_sso_config,
    is_keycloak_reachable,
    build_auth_url,
    exchange_code,
    validate_id_token,
    resolve_sso_user,
    get_redirect_uri,
)

from rbac.tokens import (
    generate_voice_token,
    verify_voice_token,
    get_server_secret_key,
)

from rbac.ownership import (
    can_create_resources,
    can_create_skill,
    can_edit_skill,
    can_edit_subagent,
    get_skill_owner,
    get_subagent_owner,
)

__all__ = [
    "AuthorizedResourceSet",
    "current_authz",
    "resolve_permissions",
    "get_admin_resource_set",
    "verify_password",
    "hash_password",
    "RBACRepository",
    "JSONRBACRepository",
    "SQLiteRBACRepository",
    "get_repository",
    "discover_capabilities",
    "log_audit_resolution",
    "load_sso_config",
    "save_sso_config",
    "is_keycloak_reachable",
    "build_auth_url",
    "exchange_code",
    "validate_id_token",
    "resolve_sso_user",
    "get_redirect_uri",
    "generate_voice_token",
    "verify_voice_token",
    "get_server_secret_key",
    "can_create_resources",
    "can_create_skill",
    "can_edit_skill",
    "can_edit_subagent",
    "get_skill_owner",
    "get_subagent_owner",
]
