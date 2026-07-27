"""
SQLite Migration: JSON RBAC files → rbac.db

Reads existing users.json / roles.json via JSONRBACRepository, writes all data
into a SQLiteRBACRepository, then renames the originals to *.bk backups.
Idempotent: exits early if rbac_meta already contains schema_version.
"""

import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("rbac.migrate")


def migrate_json_to_sqlite(
    config_dir: Optional[Path] = None,
) -> bool:
    """
    Migrate JSON RBAC files to SQLite.

    Returns True if migration ran, False if it was already done (idempotent).
    """
    if config_dir is None:
        config_dir = Path.home() / ".net-deepagent" / "rbac"

    config_dir = Path(config_dir)
    db_path = config_dir / "rbac.db"
    users_json = config_dir / "users.json"
    roles_json = config_dir / "roles.json"

    # Import here to avoid circular imports during early boot
    from rbac.repository import SQLiteRBACRepository, JSONRBACRepository

    # Check idempotency
    if db_path.exists():
        sqlite_repo = SQLiteRBACRepository(config_dir=config_dir)
        meta = sqlite_repo.get_meta("schema_version")
        if meta is not None:
            logger.info(f"Migration already completed (schema_version={meta}). Skipping.")
            return False

    logger.info("Starting RBAC JSON → SQLite migration...")

    # Load from JSON (fall back to seed defaults if files missing)
    json_repo = JSONRBACRepository(config_dir=config_dir)
    users = json_repo.list_users()
    roles = json_repo.list_roles()
    default_role = json_repo.get_default_role()

    logger.info(f"Loaded {len(users)} users and {len(roles)} roles from JSON")

    # Write to SQLite
    sqlite_repo = SQLiteRBACRepository(config_dir=config_dir)
    sqlite_repo.set_meta("default_role", default_role)

    for role in roles:
        sqlite_repo.save_role(role)
    for user in users:
        sqlite_repo.save_user(user)

    sqlite_repo.set_meta("schema_version", "1")
    logger.info("SQLite migration complete.")

    # Backup JSON files with .bk extension
    for json_file in [users_json, roles_json]:
        if json_file.exists():
            bk_path = json_file.with_suffix(".bk")
            json_file.rename(bk_path)
            logger.info(f"Backed up {json_file.name} → {bk_path.name}")

    return True
