"""
RBAC Storage Repositories (JSON file storage & embedded SQLite backend).
"""

import json
import os
import sqlite3
import threading
import logging
from pathlib import Path
from typing import Protocol, Optional, List, Dict
from rbac.schemas import UserConfigModel, RoleConfigModel, UsersFileModel, RolesFileModel

logger = logging.getLogger("rbac.repository")


class RBACRepository(Protocol):
    """Abstract storage contract for RBAC user and role management."""
    def get_user(self, username: str) -> Optional[UserConfigModel]: ...
    def get_user_by_sso_sub(self, sso_sub: str) -> Optional[UserConfigModel]: ...
    def get_role(self, role_name: str) -> Optional[RoleConfigModel]: ...
    def save_role(self, role: RoleConfigModel) -> None: ...
    def save_user(self, user: UserConfigModel) -> None: ...
    def delete_user(self, username: str) -> None: ...
    def delete_role(self, role_name: str) -> None: ...
    def list_roles(self) -> List[RoleConfigModel]: ...
    def list_users(self) -> List[UserConfigModel]: ...
    def get_default_role(self) -> str: ...


DEFAULT_ROLES_DATA = {
  "roles": [
    {
      "name": "admin",
      "display_name": "Administrator",
      "description": "Full access to all capabilities including destructive operations",
      "device_scopes": ["*"],
      "capabilities": ["*"]
    },
    {
      "name": "noc_engineer",
      "display_name": "NOC Engineer",
      "description": "Read-heavy, gated writes, no lab or admin access",
      "device_scopes": ["dc-a-*", "site-101-*", "10.100.*"],
      "capabilities": [
        "cap_tools_lan",
        "cap_tools_datacenter",
        "cap_tools_servicenow",
        "cap_tools_jira",
        "cap_tools_memory",
        "cap_tools_search",
        "cap_tools_clarification",
        "cap_mcp_network_tools_server",
        "cap_subagent_LAN_subagent",
        "cap_compiled_datacentre",
        "cap_subagent_service_desk_agent",
        "cap_subagent_ticket_scout_agent",
        "cap_subagent_episodic_memory_agent",
        "cap_subagent_knowledge_acquisition_subagent",
        "cap_skill_*",
        "cap_voice",
        "cap_subagent_creator"
      ]
    },
    {
      "name": "lab_admin",
      "display_name": "Lab Administrator",
      "description": "EVE-NG lab topology access",
      "device_scopes": ["lab-*", "eve-ng-*"],
      "capabilities": [
        "cap_tools_lab",
        "cap_mcp_eve-ng",
        "cap_subagent_net_lab_agent",
        "cap_voice",
        "cap_subagent_creator"
      ]
    },
    {
      "name": "cloud_engineer",
      "display_name": "Cloud Engineer",
      "description": "Cloud infrastructure operator",
      "device_scopes": ["cloud-*"],
      "capabilities": [
        "cap_tools_cloud",
        "cap_subagent_cloud_computing_subagent",
        "cap_voice",
        "cap_subagent_creator"
      ]
    },
    {
      "name": "viewer",
      "display_name": "Viewer",
      "description": "Read-only, search and clarification only, no tool execution",
      "device_scopes": [],
      "capabilities": [
        "cap_tools_search",
        "cap_tools_clarification"
      ]
    }
  ]
}

DEFAULT_USERS_DATA = {
  "users": [
    {
      "username": "xtf",
      "display_name": "XTF",
      "roles": ["noc_engineer", "lab_admin"],
      "active": True
    },
    {
      "username": "intern_01",
      "display_name": "Intern",
      "roles": ["viewer"],
      "active": True
    }
  ],
  "default_role": "viewer"
}


class JSONRBACRepository:
    """JSON File storage implementation of RBACRepository."""
    
    def __init__(self, config_dir: Optional[Path] = None):
        if config_dir is None:
            config_dir = Path.home() / ".net-deepagent" / "rbac"
        self.config_dir = Path(config_dir)
        self.users_file = self.config_dir / "users.json"
        self.roles_file = self.config_dir / "roles.json"
        self._ensure_seed_files()
        
        self.users: Dict[str, UserConfigModel] = {}
        self.roles: Dict[str, RoleConfigModel] = {}
        self.default_role: str = "viewer"
        self.load()

    def _ensure_seed_files(self):
        """Creates config directory and seed JSON files if they don't exist."""
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            # Enforce POSIX 0700 permissions
            os.chmod(self.config_dir, 0o700)
            
            if not self.roles_file.exists():
                with open(self.roles_file, "w") as f:
                    json.dump(DEFAULT_ROLES_DATA, f, indent=2)
                os.chmod(self.roles_file, 0o600)
                
            if not self.users_file.exists():
                with open(self.users_file, "w") as f:
                    json.dump(DEFAULT_USERS_DATA, f, indent=2)
                os.chmod(self.users_file, 0o600)
        except Exception as e:
            logger.error(f"Failed to initialize seed RBAC config files: {e}")

    def load(self):
        """Loads and validates JSON config files with Pydantic schemas."""
        # Load roles
        if self.roles_file.exists():
            try:
                with open(self.roles_file, "r") as f:
                    data = json.load(f)
                roles_model = RolesFileModel(**data)
                self.roles = {r.name: r for r in roles_model.roles}
            except Exception as e:
                logger.error(f"Error reading roles file {self.roles_file}: {e}. Failing closed to default seed roles.")
                roles_model = RolesFileModel(**DEFAULT_ROLES_DATA)
                self.roles = {r.name: r for r in roles_model.roles}
        else:
            roles_model = RolesFileModel(**DEFAULT_ROLES_DATA)
            self.roles = {r.name: r for r in roles_model.roles}

        # Load users
        if self.users_file.exists():
            try:
                with open(self.users_file, "r") as f:
                    data = json.load(f)
                users_model = UsersFileModel(**data)
                self.users = {u.username: u for u in users_model.users if u.active}
                self.default_role = users_model.default_role
            except Exception as e:
                logger.error(f"Error reading users file {self.users_file}: {e}. Failing closed to default seed users.")
                users_model = UsersFileModel(**DEFAULT_USERS_DATA)
                self.users = {u.username: u for u in users_model.users if u.active}
                self.default_role = users_model.default_role
        else:
            users_model = UsersFileModel(**DEFAULT_USERS_DATA)
            self.users = {u.username: u for u in users_model.users if u.active}
            self.default_role = users_model.default_role

    def get_user(self, username: str) -> Optional[UserConfigModel]:
        return self.users.get(username)

    def get_user_by_sso_sub(self, sso_sub: str) -> Optional[UserConfigModel]:
        for u in self.users.values():
            if u.sso_sub == sso_sub:
                return u
        return None

    def get_role(self, role_name: str) -> Optional[RoleConfigModel]:
        return self.roles.get(role_name)

    def _dump(self, obj):
        return obj.dict() if hasattr(obj, 'dict') else obj.model_dump()

    def save_role(self, role: RoleConfigModel) -> None:
        self.roles[role.name] = role
        roles_list = [self._dump(r) for r in self.roles.values()]
        with open(self.roles_file, "w") as f:
            json.dump({"roles": roles_list}, f, indent=2)

    def save_user(self, user: UserConfigModel) -> None:
        self.users[user.username] = user
        users_list = [self._dump(u) for u in self.users.values()]
        with open(self.users_file, "r") as f:
            data = json.load(f)
        data["users"] = users_list
        with open(self.users_file, "w") as f:
            json.dump(data, f, indent=2)

    def delete_user(self, username: str) -> None:
        self.users.pop(username, None)
        users_list = [self._dump(u) for u in self.users.values()]
        with open(self.users_file, "r") as f:
            data = json.load(f)
        data["users"] = users_list
        with open(self.users_file, "w") as f:
            json.dump(data, f, indent=2)

    def delete_role(self, role_name: str) -> None:
        self.roles.pop(role_name, None)
        roles_list = [self._dump(r) for r in self.roles.values()]
        with open(self.roles_file, "w") as f:
            json.dump({"roles": roles_list}, f, indent=2)

    def list_roles(self) -> List[RoleConfigModel]:
        return list(self.roles.values())

    def list_users(self) -> List[UserConfigModel]:
        return list(self.users.values())

    def get_default_role(self) -> str:
        return self.default_role


# ---------------------------------------------------------------------------
# SQLite Backend
# ---------------------------------------------------------------------------

_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS rbac_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS roles (
    name         TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    description  TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS role_capabilities (
    role_name  TEXT NOT NULL REFERENCES roles(name) ON DELETE CASCADE,
    capability TEXT NOT NULL,
    PRIMARY KEY (role_name, capability)
);

CREATE TABLE IF NOT EXISTS role_device_scopes (
    role_name TEXT NOT NULL REFERENCES roles(name) ON DELETE CASCADE,
    scope     TEXT NOT NULL,
    PRIMARY KEY (role_name, scope)
);

CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    password_hash TEXT,
    sso_sub       TEXT
);

CREATE TABLE IF NOT EXISTS user_roles (
    username  TEXT NOT NULL REFERENCES users(username)  ON DELETE CASCADE,
    role_name TEXT NOT NULL REFERENCES roles(name)      ON DELETE CASCADE,
    PRIMARY KEY (username, role_name)
);
"""


class SQLiteRBACRepository:
    """SQLite-backed implementation of RBACRepository."""

    def __init__(self, config_dir: Optional[Path] = None):
        if config_dir is None:
            config_dir = Path.home() / ".net-deepagent" / "rbac"
        self.config_dir = Path(config_dir)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.config_dir, 0o700)
        self.db_path = self.config_dir / "rbac.db"
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(_SCHEMA_DDL)
                # Auto-migrate sso_sub column if DB was created in Phase 3
                cursor = conn.execute("PRAGMA table_info(users)")
                columns = [row[1] for row in cursor.fetchall()]
                if "sso_sub" not in columns:
                    conn.execute("ALTER TABLE users ADD COLUMN sso_sub TEXT")
                # Seed default_role meta if missing
                conn.execute(
                    "INSERT OR IGNORE INTO rbac_meta(key, value) VALUES ('default_role', 'viewer')"
                )
                # Phase 9 briefly exposed compiled graph specialists through
                # cap_subagent_* aliases. Canonicalize existing assignments so
                # the UI and runtime resolver use the same authorization type.
                for legacy, canonical in (
                    ("cap_subagent_design_interpretor", "cap_compiled_design_interpretor"),
                    ("cap_subagent_datacentre_subagent", "cap_compiled_datacentre"),
                ):
                    conn.execute(
                        "INSERT OR IGNORE INTO role_capabilities(role_name, capability) "
                        "SELECT role_name, ? FROM role_capabilities WHERE capability = ?",
                        (canonical, legacy),
                    )
                    conn.execute(
                        "DELETE FROM role_capabilities WHERE capability = ?",
                        (legacy,),
                    )
                conn.commit()

    # ── Meta helpers ────────────────────────────────────────────────────────

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT value FROM rbac_meta WHERE key=?", (key,)
                ).fetchone()
                return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO rbac_meta(key, value) VALUES (?, ?)",
                    (key, value),
                )
                conn.commit()

    # ── Role CRUD ────────────────────────────────────────────────────────────

    def get_role(self, role_name: str) -> Optional[RoleConfigModel]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM roles WHERE name=?", (role_name,)
                ).fetchone()
                if not row:
                    return None
                caps = [r[0] for r in conn.execute(
                    "SELECT capability FROM role_capabilities WHERE role_name=?",
                    (role_name,),
                ).fetchall()]
                scopes = [r[0] for r in conn.execute(
                    "SELECT scope FROM role_device_scopes WHERE role_name=?",
                    (role_name,),
                ).fetchall()]
                return RoleConfigModel(
                    name=row["name"],
                    display_name=row["display_name"],
                    description=row["description"] or "",
                    capabilities=caps,
                    device_scopes=scopes,
                )

    def save_role(self, role: RoleConfigModel) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO roles(name, display_name, description) VALUES (?,?,?)",
                    (role.name, role.display_name, role.description),
                )
                conn.execute(
                    "DELETE FROM role_capabilities WHERE role_name=?", (role.name,)
                )
                conn.executemany(
                    "INSERT INTO role_capabilities(role_name, capability) VALUES (?,?)",
                    [(role.name, cap) for cap in role.capabilities],
                )
                conn.execute(
                    "DELETE FROM role_device_scopes WHERE role_name=?", (role.name,)
                )
                conn.executemany(
                    "INSERT INTO role_device_scopes(role_name, scope) VALUES (?,?)",
                    [(role.name, scope) for scope in role.device_scopes],
                )
                conn.commit()

    def delete_role(self, role_name: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM roles WHERE name=?", (role_name,))
                conn.commit()

    def list_roles(self) -> List[RoleConfigModel]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT name FROM roles").fetchall()
        return [self.get_role(row["name"]) for row in rows]  # type: ignore[return-value]

    # ── User CRUD ────────────────────────────────────────────────────────────

    def get_user(self, username: str) -> Optional[UserConfigModel]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM users WHERE username=?", (username,)
                ).fetchone()
                if not row:
                    return None
                roles = [r[0] for r in conn.execute(
                    "SELECT role_name FROM user_roles WHERE username=?",
                    (username,),
                ).fetchall()]
                keys = row.keys()
                return UserConfigModel(
                    username=row["username"],
                    display_name=row["display_name"],
                    active=bool(row["active"]),
                    password_hash=row["password_hash"],
                    sso_sub=row["sso_sub"] if "sso_sub" in keys else None,
                    roles=roles,
                )

    def get_user_by_sso_sub(self, sso_sub: str) -> Optional[UserConfigModel]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT username FROM users WHERE sso_sub=?", (sso_sub,)
                ).fetchone()
                if not row:
                    return None
        return self.get_user(row["username"])

    def save_user(self, user: UserConfigModel) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO users(username, display_name, active, password_hash, sso_sub)"
                    " VALUES (?,?,?,?,?)",
                    (
                        user.username,
                        user.display_name,
                        1 if user.active else 0,
                        user.password_hash,
                        user.sso_sub,
                    ),
                )
                conn.execute(
                    "DELETE FROM user_roles WHERE username=?", (user.username,)
                )
                conn.executemany(
                    "INSERT INTO user_roles(username, role_name) VALUES (?,?)",
                    [(user.username, r) for r in user.roles],
                )
                conn.commit()

    def delete_user(self, username: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM users WHERE username=?", (username,))
                conn.commit()

    def list_users(self) -> List[UserConfigModel]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT username FROM users WHERE active=1"
                ).fetchall()
        return [self.get_user(row["username"]) for row in rows]  # type: ignore[return-value]

    def get_default_role(self) -> str:
        return self.get_meta("default_role") or "viewer"
