"""
Audit logging for RBAC events.
"""

import logging
from typing import Dict, Any, Optional
from rbac.models import AuthorizedResourceSet

logger = logging.getLogger("rbac.audit")


def log_audit_resolution(authz: AuthorizedResourceSet, event_type: str = "SESSION_LOGIN"):
    """
    Logs an authorization resolution decision for monitorability and audit trails.
    """
    audit_data = {
        "event_type": event_type,
        "username": authz.username,
        "roles": authz.roles,
        "is_admin": authz.is_admin,
        "device_scopes": authz.device_scopes,
        "resolved_at": authz.resolved_at,
        "capabilities_count": len(authz.capability_ids)
    }
    logger.info(f"RBAC AUDIT [{event_type}]: user={authz.username} roles={authz.roles} is_admin={authz.is_admin}")
    return audit_data
