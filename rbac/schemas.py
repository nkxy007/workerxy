"""
Pydantic Schemas for RBAC Config Validation.
"""

from typing import List, Optional
try:
    from pydantic import BaseModel, Field
except ImportError:
    from pydantic.v1 import BaseModel, Field


class RoleConfigModel(BaseModel):
    name: str
    display_name: str
    description: str = ""
    device_scopes: List[str] = Field(default_factory=list)
    capabilities: List[str] = Field(default_factory=list)


class UserConfigModel(BaseModel):
    username: str
    display_name: str
    roles: List[str] = Field(default_factory=list)
    active: bool = True
    password_hash: Optional[str] = None  # bcrypt hash; None = no-password (bootstrap)
    sso_sub: Optional[str] = None       # Keycloak / OIDC Subject Identifier (UUID)


class RolesFileModel(BaseModel):
    roles: List[RoleConfigModel] = Field(default_factory=list)


class UsersFileModel(BaseModel):
    users: List[UserConfigModel] = Field(default_factory=list)
    default_role: str = "viewer"
