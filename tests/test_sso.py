"""
Tests for Keycloak OIDC SSO Integration (rbac/sso.py).
"""

import pytest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch

from rbac.schemas import UserConfigModel
from rbac.repository import SQLiteRBACRepository
from rbac.sso import (
    load_sso_config,
    map_groups_to_roles,
    resolve_sso_user,
    build_auth_url,
    get_redirect_uri,
)


@pytest.fixture
def tmp_rbac_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def sqlite_repo(tmp_rbac_dir):
    from rbac.backend import _seed_sqlite
    repo = SQLiteRBACRepository(config_dir=tmp_rbac_dir)
    _seed_sqlite(repo)
    return repo


# ── Config loading ─────────────────────────────────────────────────────────────

def test_load_sso_config_default_seeds_file(tmp_rbac_dir):
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config is not None
    assert config["enabled"] is True
    assert (tmp_rbac_dir / "sso.json").exists()


def test_load_sso_config_default_local_urls(tmp_rbac_dir):
    """In local/dev mode (no env overrides) all URLs should be localhost."""
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert "localhost" in config["keycloak_internal_url"]
    assert "localhost" in config["streamlit_public_url"]


def test_load_sso_config_kc_listening_port(tmp_rbac_dir, monkeypatch):
    monkeypatch.setenv("KC_LISTENING_PORT", "9000")
    monkeypatch.delenv("KC_INTERNAL_URL", raising=False)
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config["keycloak_internal_url"] == "http://localhost:9000"


def test_load_sso_config_kc_internal_url_override(tmp_rbac_dir, monkeypatch):
    monkeypatch.setenv("KC_INTERNAL_URL", "http://kc-server:8090")
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config["keycloak_internal_url"] == "http://kc-server:8090"


def test_load_sso_config_kc_public_url_override(tmp_rbac_dir, monkeypatch):
    monkeypatch.setenv("KC_PUBLIC_URL", "https://auth.company.com")
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config["keycloak_public_url"] == "https://auth.company.com"


def test_load_sso_config_workerxy_public_url_override(tmp_rbac_dir, monkeypatch):
    monkeypatch.setenv("WORKERXY_PUBLIC_URL", "https://workerxy.company.com")
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config["streamlit_public_url"] == "https://workerxy.company.com"


def test_load_sso_config_disabled(tmp_rbac_dir):
    sso_file = tmp_rbac_dir / "sso.json"
    sso_file.write_text(json.dumps({"enabled": False}))
    assert load_sso_config(config_dir=tmp_rbac_dir) is None


def test_load_sso_config_public_url_falls_back_to_internal(tmp_rbac_dir, monkeypatch):
    """When KC_PUBLIC_URL not set, keycloak_public_url should equal internal URL."""
    monkeypatch.delenv("KC_PUBLIC_URL", raising=False)
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert config["keycloak_public_url"] == config["keycloak_internal_url"]


# ── redirect_uri helper ────────────────────────────────────────────────────────

def test_get_redirect_uri_uses_streamlit_public_url(tmp_rbac_dir, monkeypatch):
    monkeypatch.setenv("WORKERXY_PUBLIC_URL", "http://192.168.1.50:8501")
    config = load_sso_config(config_dir=tmp_rbac_dir)
    assert get_redirect_uri(config) == "http://192.168.1.50:8501"


def test_get_redirect_uri_default_local(tmp_rbac_dir):
    config = load_sso_config(config_dir=tmp_rbac_dir)
    uri = get_redirect_uri(config)
    assert uri.startswith("http://localhost")
    # No port 8502 — sidecar removed
    assert "8502" not in uri


# ── Authorization URL construction ────────────────────────────────────────────

def test_build_auth_url_uses_public_kc_url(tmp_rbac_dir, monkeypatch):
    """Authorization URL (browser-facing) must use keycloak_public_url."""
    monkeypatch.setenv("KC_PUBLIC_URL", "http://192.168.1.50:8090")
    monkeypatch.setenv("WORKERXY_PUBLIC_URL", "http://192.168.1.50:8501")
    config = load_sso_config(config_dir=tmp_rbac_dir)

    mock_oidc = {
        "authorization_endpoint": "http://localhost:8090/realms/workerxy/protocol/openid-connect/auth"
    }
    with patch("rbac.sso.get_oidc_config", return_value=mock_oidc):
        url = build_auth_url(config, state="test_state")

    # Internal localhost replaced with public IP in authorize endpoint
    assert "192.168.1.50:8090" in url
    # Redirect URI points to Streamlit public URL (no port 8502)
    assert "192.168.1.50%3A8501" in url or "192.168.1.50:8501" in url
    assert "8502" not in url
    assert "state=test_state" in url
    assert "response_type=code" in url


def test_build_auth_url_local_mode(tmp_rbac_dir):
    """In local mode both KC and redirect point to localhost on correct ports."""
    config = load_sso_config(config_dir=tmp_rbac_dir)
    mock_oidc = {
        "authorization_endpoint": "http://localhost:8090/realms/workerxy/protocol/openid-connect/auth"
    }
    with patch("rbac.sso.get_oidc_config", return_value=mock_oidc):
        url = build_auth_url(config, state="xyz")

    assert "localhost" in url
    assert "8502" not in url   # sidecar eliminated


# ── Group mapping ──────────────────────────────────────────────────────────────

def test_map_groups_to_roles():
    mapping = {
        "noc_engineers": "noc_engineer",
        "lab_admins": "lab_admin",
        "admins": "admin"
    }
    roles = map_groups_to_roles(["noc_engineers", "unknown_group", "admins"], mapping)
    assert roles == ["noc_engineer", "admin"]


def test_map_groups_unknown_only():
    roles = map_groups_to_roles(["foo", "bar"], {"noc_engineers": "noc_engineer"})
    assert roles == []


# ── User resolution ────────────────────────────────────────────────────────────

def test_resolve_sso_user_existing_by_sub(sqlite_repo):
    sqlite_repo.save_user(UserConfigModel(
        username="alice", display_name="Alice",
        roles=["viewer"], active=True, sso_sub="sub-alice-001"
    ))
    claims = {"sub": "sub-alice-001", "preferred_username": "alice", "groups": ["noc_engineers"]}
    config = {"auto_provision": True, "group_role_mapping": {"noc_engineers": "noc_engineer"}}

    user = resolve_sso_user(claims, config, sqlite_repo)
    assert user.username == "alice"
    assert "noc_engineer" in user.roles


def test_resolve_sso_user_links_existing_by_username(sqlite_repo):
    sqlite_repo.save_user(UserConfigModel(
        username="bob", display_name="Bob",
        roles=["viewer"], active=True, sso_sub=None
    ))
    claims = {"sub": "sub-bob-999", "preferred_username": "bob", "groups": ["lab_admins"]}
    config = {"auto_provision": True, "group_role_mapping": {"lab_admins": "lab_admin"}}

    user = resolve_sso_user(claims, config, sqlite_repo)
    assert user.username == "bob"
    assert user.sso_sub == "sub-bob-999"
    assert "lab_admin" in user.roles


def test_resolve_sso_user_auto_provisions(sqlite_repo):
    claims = {"sub": "sub-carol-777", "preferred_username": "carol", "name": "Carol", "groups": ["admins"]}
    config = {"auto_provision": True, "group_role_mapping": {"admins": "admin"}}

    user = resolve_sso_user(claims, config, sqlite_repo)
    assert user.username == "carol"
    assert user.sso_sub == "sub-carol-777"
    assert "admin" in user.roles


def test_resolve_sso_user_raises_when_no_provision(sqlite_repo):
    claims = {"sub": "sub-ghost", "preferred_username": "ghost", "groups": []}
    config = {"auto_provision": False, "group_role_mapping": {}}

    with pytest.raises(PermissionError):
        resolve_sso_user(claims, config, sqlite_repo)


def test_resolve_sso_user_defaults_to_viewer_when_no_group_match(sqlite_repo):
    claims = {"sub": "sub-dave", "preferred_username": "dave", "groups": ["unknown_group"]}
    config = {
        "auto_provision": True,
        "group_role_mapping": {"admins": "admin"},
        "default_role_on_provision": "viewer"
    }
    user = resolve_sso_user(claims, config, sqlite_repo)
    assert "viewer" in user.roles


def test_verify_password_sso_account_without_password(sqlite_repo):
    """Ensure SSO-provisioned users without a local password hash cannot log in via local form."""
    from rbac.resolver import verify_password
    user = UserConfigModel(
        username="sso_user",
        display_name="SSO User",
        roles=["viewer"],
        active=True,
        password_hash=None,
        sso_sub="sub-sso-123"
    )
    sqlite_repo.save_user(user)

    assert verify_password("sso_user", "fakepassword", repo=sqlite_repo) is False
    assert verify_password("sso_user", "", repo=sqlite_repo) is False
