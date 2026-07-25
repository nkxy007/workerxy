"""
WorkerXY RBAC Module Package Initialization.
"""

from rbac.models import AuthorizedResourceSet, current_authz
from rbac.resolver import resolve_permissions, get_admin_resource_set
from rbac.repository import RBACRepository, JSONRBACRepository
from rbac.discovery import discover_capabilities
from rbac.audit import log_audit_resolution

__all__ = [
    "AuthorizedResourceSet",
    "current_authz",
    "resolve_permissions",
    "get_admin_resource_set",
    "RBACRepository",
    "JSONRBACRepository",
    "discover_capabilities",
    "log_audit_resolution"
]
