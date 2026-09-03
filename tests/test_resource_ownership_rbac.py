"""
Unit tests for Resource Ownership and RBAC Gating for Skills and Subagents.
"""

from pathlib import Path
import pytest
from rbac.models import AuthorizedResourceSet
from rbac.ownership import (
    can_create_resources,
    can_create_skill,
    can_create_subagent,
    can_edit_skill,
    can_edit_subagent,
    get_skill_owner,
    get_subagent_owner,
    DEFAULT_ADMIN_OWNER,
)


@pytest.fixture
def viewer_authz():
    return AuthorizedResourceSet(
        username="viewer_user",
        roles=["viewer"],
        capability_ids=set(),
        is_admin=False,
    )


@pytest.fixture
def alice_authz():
    return AuthorizedResourceSet(
        username="alice",
        roles=["noc_engineer"],
        capability_ids={"cap_tools_lan", "cap_skill_creator"},
        is_admin=False,
    )


@pytest.fixture
def bob_authz():
    return AuthorizedResourceSet(
        username="bob",
        roles=["noc_engineer"],
        capability_ids={"cap_tools_lan"},
        is_admin=False,
    )


@pytest.fixture
def admin_authz():
    return AuthorizedResourceSet(
        username="admin_user",
        roles=["admin"],
        capability_ids={"*"},
        is_admin=True,
    )


# ── Owner extraction & defaults ───────────────────────────────────────────────

def test_get_skill_owner_default():
    assert get_skill_owner({}) == DEFAULT_ADMIN_OWNER
    assert get_skill_owner({"author": ""}) == DEFAULT_ADMIN_OWNER
    assert get_skill_owner({"owner": "alice"}) == "alice"
    assert get_skill_owner({"author": "bob"}) == "bob"


def test_get_subagent_owner_default():
    assert get_subagent_owner({}) == DEFAULT_ADMIN_OWNER
    assert get_subagent_owner({"owner": "alice"}) == "alice"
    assert get_subagent_owner({"created_by": "carol"}) == "carol"


# ── Resource Creation Permissions ─────────────────────────────────────────────

def test_can_create_resources(viewer_authz, alice_authz, admin_authz):
    assert can_create_resources(viewer_authz) is False
    assert can_create_resources(alice_authz) is True
    assert can_create_resources(admin_authz) is True


def test_can_create_subagent(viewer_authz, admin_authz):
    assert can_create_subagent(viewer_authz) is False

    alice_with_cap = AuthorizedResourceSet(
        username="alice",
        roles=["noc_engineer"],
        capability_ids={"cap_subagent_creator"},
        is_admin=False,
    )
    alice_without_cap = AuthorizedResourceSet(
        username="alice",
        roles=["noc_engineer"],
        capability_ids={"cap_tools_lan"},
        is_admin=False,
    )
    assert can_create_subagent(alice_with_cap) is True
    assert can_create_subagent(alice_without_cap) is False
    assert can_create_subagent(admin_authz) is True


def test_can_create_skill_uses_explicit_capability_and_legacy_wildcard(viewer_authz, admin_authz):
    explicit = AuthorizedResourceSet(
        username="skill_author", roles=["viewer"],
        capability_ids={"cap_skill_creator"}, is_admin=False,
    )
    legacy = AuthorizedResourceSet(
        username="legacy_author", roles=["noc_engineer"],
        capability_ids={"cap_skill_*"}, is_admin=False,
    )
    assert can_create_skill(viewer_authz) is False
    assert can_create_skill(explicit) is True
    assert can_create_skill(legacy) is True
    assert can_create_skill(admin_authz) is True


# ── Skill Editing Permissions ──────────────────────────────────────────────────

def test_viewer_cannot_edit_any_skill(viewer_authz, tmp_path):
    skill_dir = tmp_path / "custom-skill"
    skill_dir.mkdir()
    metadata = {"owner": "viewer_user"}
    assert can_edit_skill(skill_dir, metadata, viewer_authz) is False


def test_non_admin_cannot_edit_system_skill(alice_authz, tmp_path):
    system_dir = tmp_path / "system_skills"
    system_skill_dir = system_dir / "cisco-ios-xe"
    system_skill_dir.mkdir(parents=True)
    metadata = {"owner": "admin"}
    assert can_edit_skill(system_skill_dir, metadata, alice_authz, system_skills_dir=system_dir) is False


def test_user_can_edit_own_skill(alice_authz, tmp_path):
    custom_dir = tmp_path / "user_skills" / "alice-skill"
    custom_dir.mkdir(parents=True)
    metadata = {"owner": "alice"}
    assert can_edit_skill(custom_dir, metadata, alice_authz) is True


def test_user_cannot_edit_other_user_skill(bob_authz, tmp_path):
    custom_dir = tmp_path / "user_skills" / "alice-skill"
    custom_dir.mkdir(parents=True)
    metadata = {"owner": "alice"}
    assert can_edit_skill(custom_dir, metadata, bob_authz) is False


def test_skill_editor_can_edit_other_custom_but_not_system_skill(tmp_path):
    editor = AuthorizedResourceSet(
        username="editor", roles=["skill_editor"],
        capability_ids={"cap_skill_editor"}, is_admin=False,
    )
    custom_dir = tmp_path / "user_skills" / "alice-skill"
    custom_dir.mkdir(parents=True)
    system_dir = tmp_path / "system_skills"
    system_skill = system_dir / "system-skill"
    system_skill.mkdir(parents=True)
    assert can_edit_skill(custom_dir, {"owner": "alice"}, editor) is True
    assert can_edit_skill(system_skill, {"owner": "admin"}, editor, system_skills_dir=system_dir) is False


def test_missing_owner_defaults_to_admin_blocking_non_admin(alice_authz, tmp_path):
    custom_dir = tmp_path / "user_skills" / "legacy-skill"
    custom_dir.mkdir(parents=True)
    metadata = {}  # Missing owner
    assert can_edit_skill(custom_dir, metadata, alice_authz) is False


def test_admin_can_edit_all_skills(admin_authz, tmp_path):
    system_dir = tmp_path / "system_skills"
    system_skill = system_dir / "cisco-ios-xe"
    system_skill.mkdir(parents=True)
    alice_skill = tmp_path / "user_skills" / "alice-skill"
    alice_skill.mkdir(parents=True)

    assert can_edit_skill(system_skill, {}, admin_authz, system_skills_dir=system_dir) is True
    assert can_edit_skill(alice_skill, {"owner": "alice"}, admin_authz) is True


# ── Subagent Editing Permissions ───────────────────────────────────────────────

def test_viewer_cannot_edit_any_subagent(viewer_authz):
    sa_data = {"name": "custom_agent", "owner": "viewer_user"}
    assert can_edit_subagent(sa_data, is_builtin=False, authz=viewer_authz) is False


def test_non_admin_cannot_edit_builtin_subagent(alice_authz):
    sa_data = {"name": "LAN_subagent"}
    assert can_edit_subagent(sa_data, is_builtin=True, authz=alice_authz) is False


def test_user_can_edit_own_subagent(alice_authz):
    sa_data = {"name": "alice_agent", "owner": "alice"}
    assert can_edit_subagent(sa_data, is_builtin=False, authz=alice_authz) is True


def test_user_cannot_edit_other_user_subagent(bob_authz):
    sa_data = {"name": "alice_agent", "owner": "alice"}
    assert can_edit_subagent(sa_data, is_builtin=False, authz=bob_authz) is False


def test_missing_subagent_owner_defaults_to_admin_blocking_non_admin(alice_authz):
    sa_data = {"name": "legacy_agent"}  # Missing owner
    assert can_edit_subagent(sa_data, is_builtin=False, authz=alice_authz) is False


def test_admin_can_edit_all_subagents(admin_authz):
    builtin_sa = {"name": "LAN_subagent"}
    alice_sa = {"name": "alice_agent", "owner": "alice"}

    assert can_edit_subagent(builtin_sa, is_builtin=True, authz=admin_authz) is True
    assert can_edit_subagent(alice_sa, is_builtin=False, authz=admin_authz) is True
