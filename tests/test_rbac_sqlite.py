"""
Phase 3 RBAC Tests — SQLiteRBACRepository, migration, backend factory, and password auth.
"""

import pytest
import tempfile
import json
from pathlib import Path


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def tmp_rbac_dir():
    """Isolated temp directory acting as ~/.net-deepagent/rbac/"""
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def sqlite_repo(tmp_rbac_dir):
    from rbac.repository import SQLiteRBACRepository
    return SQLiteRBACRepository(config_dir=tmp_rbac_dir)


@pytest.fixture
def seeded_sqlite_repo(tmp_rbac_dir):
    """SQLite repo with full default seed data."""
    from rbac.backend import get_repository, _seed_sqlite
    from rbac.repository import SQLiteRBACRepository
    repo = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    _seed_sqlite(repo)
    return repo


# ── SQLiteRBACRepository CRUD ─────────────────────────────────────────────────

def test_sqlite_role_crud(sqlite_repo):
    from rbac.schemas import RoleConfigModel
    role = RoleConfigModel(
        name="test_role",
        display_name="Test Role",
        description="A test role",
        capabilities=["cap_tools_lan", "cap_mcp_network_tools_server"],
        device_scopes=["dc-a-*"],
    )
    sqlite_repo.save_role(role)
    fetched = sqlite_repo.get_role("test_role")
    assert fetched is not None
    assert fetched.name == "test_role"
    assert "cap_tools_lan" in fetched.capabilities
    assert "dc-a-*" in fetched.device_scopes

    # Update
    role.description = "Updated"
    role.capabilities = ["cap_tools_cloud"]
    sqlite_repo.save_role(role)
    updated = sqlite_repo.get_role("test_role")
    assert updated.description == "Updated"
    assert "cap_tools_cloud" in updated.capabilities
    assert "cap_tools_lan" not in updated.capabilities

    # Delete
    sqlite_repo.delete_role("test_role")
    assert sqlite_repo.get_role("test_role") is None


def test_sqlite_user_crud(sqlite_repo):
    from rbac.schemas import RoleConfigModel, UserConfigModel
    # Roles must exist before assigning to users (FK)
    sqlite_repo.save_role(RoleConfigModel(name="viewer", display_name="Viewer"))

    user = UserConfigModel(
        username="alice",
        display_name="Alice",
        roles=["viewer"],
        active=True,
        password_hash=None,
    )
    sqlite_repo.save_user(user)
    fetched = sqlite_repo.get_user("alice")
    assert fetched is not None
    assert fetched.username == "alice"
    assert "viewer" in fetched.roles
    assert fetched.password_hash is None

    # Update — assign password hash
    from rbac.resolver import hash_password
    phash = hash_password("mysecret")
    user.password_hash = phash
    user.display_name = "Alice Updated"
    sqlite_repo.save_user(user)
    updated = sqlite_repo.get_user("alice")
    assert updated.display_name == "Alice Updated"
    assert updated.password_hash == phash

    # Deactivate
    user.active = False
    sqlite_repo.save_user(user)
    # list_users only returns active=1
    active_users = sqlite_repo.list_users()
    assert not any(u.username == "alice" for u in active_users)

    # Delete
    sqlite_repo.delete_user("alice")
    assert sqlite_repo.get_user("alice") is None


def test_sqlite_list_operations(seeded_sqlite_repo):
    roles = seeded_sqlite_repo.list_roles()
    assert len(roles) >= 5  # admin, noc_engineer, lab_admin, cloud_engineer, viewer

    users = seeded_sqlite_repo.list_users()
    assert len(users) >= 1  # at least xtf from seed


def test_sqlite_default_role(seeded_sqlite_repo):
    assert seeded_sqlite_repo.get_default_role() == "viewer"


def test_sqlite_meta(sqlite_repo):
    assert sqlite_repo.get_meta("nonexistent") is None
    sqlite_repo.set_meta("test_key", "test_value")
    assert sqlite_repo.get_meta("test_key") == "test_value"
    # Overwrite
    sqlite_repo.set_meta("test_key", "updated")
    assert sqlite_repo.get_meta("test_key") == "updated"


# ── Migration ─────────────────────────────────────────────────────────────────

def test_migrate_json_to_sqlite(tmp_rbac_dir):
    """Existing JSON files are migrated, backed up as .bk, and SQLite takes over."""
    from rbac.repository import JSONRBACRepository, SQLiteRBACRepository
    from rbac.migrate import migrate_json_to_sqlite

    # Create JSON files using the JSON repo (which seeds them)
    json_repo = JSONRBACRepository(config_dir=tmp_rbac_dir)
    users_json = tmp_rbac_dir / "users.json"
    roles_json = tmp_rbac_dir / "roles.json"
    assert users_json.exists()
    assert roles_json.exists()

    ran = migrate_json_to_sqlite(config_dir=tmp_rbac_dir)
    assert ran is True

    # JSON originals replaced with .bk
    assert not users_json.exists()
    assert not roles_json.exists()
    assert (tmp_rbac_dir / "users.bk").exists()
    assert (tmp_rbac_dir / "roles.bk").exists()

    # SQLite DB exists and has data
    db_path = tmp_rbac_dir / "rbac.db"
    assert db_path.exists()

    sqlite_repo = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    assert sqlite_repo.get_meta("schema_version") == "1"
    roles = sqlite_repo.list_roles()
    assert any(r.name == "admin" for r in roles)


def test_migrate_idempotent(tmp_rbac_dir):
    """Running migrate twice is a no-op on the second call."""
    from rbac.repository import JSONRBACRepository
    from rbac.migrate import migrate_json_to_sqlite

    JSONRBACRepository(config_dir=tmp_rbac_dir)  # create JSON files

    first = migrate_json_to_sqlite(config_dir=tmp_rbac_dir)
    second = migrate_json_to_sqlite(config_dir=tmp_rbac_dir)
    assert first is True
    assert second is False


# ── Backend Factory ───────────────────────────────────────────────────────────

def test_get_repository_fresh_install(tmp_rbac_dir):
    """Fresh dir → SQLite created and seeded."""
    from rbac.backend import get_repository
    from rbac.repository import SQLiteRBACRepository

    repo = get_repository(config_dir=tmp_rbac_dir)
    assert isinstance(repo, SQLiteRBACRepository)
    roles = repo.list_roles()
    assert any(r.name == "admin" for r in roles)


def test_get_repository_json_triggers_migration(tmp_rbac_dir):
    """JSON-only dir → migration auto-runs, SQLite returned."""
    from rbac.repository import JSONRBACRepository, SQLiteRBACRepository
    from rbac.backend import get_repository

    JSONRBACRepository(config_dir=tmp_rbac_dir)  # create JSON files

    repo = get_repository(config_dir=tmp_rbac_dir)
    assert isinstance(repo, SQLiteRBACRepository)
    # JSON files should now be .bk
    assert not (tmp_rbac_dir / "users.json").exists()
    assert (tmp_rbac_dir / "users.bk").exists()


def test_get_repository_sqlite_existing(tmp_rbac_dir):
    """Existing SQLite DB → returned directly without migration."""
    from rbac.repository import SQLiteRBACRepository
    from rbac.backend import get_repository, _seed_sqlite

    repo_init = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    _seed_sqlite(repo_init)

    repo = get_repository(config_dir=tmp_rbac_dir)
    assert isinstance(repo, SQLiteRBACRepository)


def test_legacy_compiled_subagent_capabilities_are_resolved_and_migrated(tmp_rbac_dir):
    from rbac.repository import SQLiteRBACRepository
    from rbac.resolver import resolve_permissions
    from rbac.schemas import RoleConfigModel, UserConfigModel

    repo = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    repo.save_role(RoleConfigModel(
        name="legacy_noc", display_name="Legacy NOC", description="",
        capabilities=[
            "cap_subagent_design_interpretor",
            "cap_subagent_datacentre_subagent",
        ],
        device_scopes=[],
    ))
    repo.save_user(UserConfigModel(
        username="legacy-user", display_name="Legacy User",
        roles=["legacy_noc"], active=True,
    ))

    authz = resolve_permissions("legacy-user", repo=repo)
    assert authz.allowed_compiled_subagents == {"design_interpretor", "datacentre"}
    assert "design_interpretor" not in authz.allowed_subagents

    migrated = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    capabilities = set(migrated.get_role("legacy_noc").capabilities)
    assert capabilities == {"cap_compiled_design_interpretor", "cap_compiled_datacentre"}


# ── Password Auth ─────────────────────────────────────────────────────────────

def test_verify_password_no_hash(seeded_sqlite_repo):
    """User with no password_hash → bootstrap access allowed."""
    from rbac.resolver import verify_password
    # seeded users have password_hash=None
    result = verify_password("xtf", "anything", repo=seeded_sqlite_repo)
    assert result is True


def test_verify_password_correct(seeded_sqlite_repo):
    from rbac.resolver import verify_password, hash_password
    from rbac.schemas import UserConfigModel

    user = seeded_sqlite_repo.get_user("xtf")
    user.password_hash = hash_password("correct_password")
    seeded_sqlite_repo.save_user(user)

    assert verify_password("xtf", "correct_password", repo=seeded_sqlite_repo) is True


def test_verify_password_wrong(seeded_sqlite_repo):
    from rbac.resolver import verify_password, hash_password

    user = seeded_sqlite_repo.get_user("xtf")
    user.password_hash = hash_password("correct_password")
    seeded_sqlite_repo.save_user(user)

    assert verify_password("xtf", "wrong_password", repo=seeded_sqlite_repo) is False


def test_verify_password_unknown_user(seeded_sqlite_repo):
    from rbac.resolver import verify_password
    assert verify_password("ghost_user", "anything", repo=seeded_sqlite_repo) is False


def test_verify_password_inactive_user(seeded_sqlite_repo):
    from rbac.resolver import verify_password

    user = seeded_sqlite_repo.get_user("xtf")
    user.active = False
    seeded_sqlite_repo.save_user(user)

    assert verify_password("xtf", "anything", repo=seeded_sqlite_repo) is False


# ── End-to-end: resolve_permissions via SQLite backend ───────────────────────

def test_resolve_permissions_sqlite(seeded_sqlite_repo):
    """resolve_permissions works correctly when passed a SQLiteRBACRepository."""
    from rbac.resolver import resolve_permissions

    authz = resolve_permissions("xtf", repo=seeded_sqlite_repo)
    assert authz.username == "xtf"
    assert "noc_engineer" in authz.roles
    assert "lan" in authz.allowed_tool_categories
    assert not authz.is_admin


def test_resolve_permissions_sqlite_admin(seeded_sqlite_repo):
    from rbac.resolver import resolve_permissions
    from rbac.schemas import UserConfigModel

    seeded_sqlite_repo.save_user(UserConfigModel(
        username="boss",
        display_name="Boss",
        roles=["admin"],
        active=True,
    ))
    authz = resolve_permissions("boss", repo=seeded_sqlite_repo)
    assert authz.is_admin is True


def test_resolve_permissions_sqlite_fail_closed(seeded_sqlite_repo):
    from rbac.resolver import resolve_permissions

    authz = resolve_permissions("unknown_ghost", repo=seeded_sqlite_repo)
    assert authz.is_admin is False
    assert len(authz.allowed_tool_categories) == 0
