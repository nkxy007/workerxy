"""
RBAC Data Models and Runtime Context.
"""

import datetime
from dataclasses import dataclass, field
from typing import List, Set, Optional
from contextvars import ContextVar


@dataclass
class AuthorizedResourceSet:
    """The resolved set of resources a user can access."""
    username: str
    roles: List[str]
    capability_ids: Set[str]
    device_scopes: List[str] = field(default_factory=list)
    
    # Resolved resources for agent construction
    allowed_tool_categories: Set[str] = field(default_factory=set)
    allowed_mcp_servers: Set[str] = field(default_factory=set)
    allowed_subagents: Set[str] = field(default_factory=set)
    allowed_compiled_subagents: Set[str] = field(default_factory=set)
    allowed_local_tools: Set[str] = field(default_factory=set)
    is_admin: bool = False
    
    resolved_at: str = field(default_factory=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat())


# Global contextvar for async execution context propagation
current_authz: ContextVar[Optional[AuthorizedResourceSet]] = ContextVar("current_authz", default=None)
