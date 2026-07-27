"""
RBAC Backend Factory — auto-selects SQLite or JSON repository.

Priority:
  1. If rbac.db exists and contains schema_version → SQLiteRBACRepository
  2. If users.json / roles.json exist → JSONRBACRepository (legacy)
  3. Neither → create SQLiteRBACRepository with seed data (fresh install)
"""

import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("rbac.backend")

_DEFAULT_DIR = Path.home() / ".net-deepagent" / "rbac"


def get_repository(config_dir: Optional[Path] = None):
    """
    Return the appropriate RBACRepository implementation based on what's
    present in config_dir.
    """
    from rbac.repository import SQLiteRBACRepository, JSONRBACRepository

    if config_dir is None:
        config_dir = _DEFAULT_DIR
    config_dir = Path(config_dir)

    db_path = config_dir / "rbac.db"

    if db_path.exists():
        # SQLite DB already present — use it (may need schema init but not migration)
        logger.debug("RBAC backend: SQLite (%s)", db_path)
        repo = SQLiteRBACRepository(config_dir=config_dir)
        # If schema_version not yet set, this is a new empty DB — seed it
        if repo.get_meta("schema_version") is None:
            _seed_sqlite(repo)
        return repo

    # JSON files present — run migration then return SQLite
    json_users = config_dir / "users.json"
    json_roles = config_dir / "roles.json"
    if json_users.exists() or json_roles.exists():
        logger.info("RBAC backend: JSON files found — migrating to SQLite")
        from rbac.migrate import migrate_json_to_sqlite
        migrate_json_to_sqlite(config_dir=config_dir)
        return SQLiteRBACRepository(config_dir=config_dir)

    # Fresh install: nothing exists yet
    logger.info("RBAC backend: fresh install — creating SQLite DB with seed data")
    repo = SQLiteRBACRepository(config_dir=config_dir)
    _seed_sqlite(repo)
    return repo


def _seed_sqlite(repo) -> None:
    """Populate a blank SQLite DB with default roles and users."""
    from rbac.repository import DEFAULT_ROLES_DATA, DEFAULT_USERS_DATA, RoleConfigModel, UserConfigModel
    from rbac.schemas import RolesFileModel, UsersFileModel

    roles_model = RolesFileModel(**DEFAULT_ROLES_DATA)
    for role in roles_model.roles:
        repo.save_role(role)

    users_model = UsersFileModel(**DEFAULT_USERS_DATA)
    for user in users_model.users:
        repo.save_user(user)

    repo.set_meta("default_role", users_model.default_role)
    repo.set_meta("schema_version", "1")
    import logging
    logging.getLogger("rbac.backend").info("SQLite DB seeded with default roles and users.")
