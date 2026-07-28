"""
Unit tests for Voice Interface RBAC Gating and Token Authentication.
"""

import tempfile
import time
from pathlib import Path
import pytest
from unittest.mock import MagicMock

from rbac.tokens import (
    generate_voice_token,
    verify_voice_token,
    get_server_secret_key,
)
from ui.voice_server import _authenticate_request


@pytest.fixture
def tmp_config_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


def test_get_server_secret_key(tmp_config_dir):
    key1 = get_server_secret_key(config_dir=tmp_config_dir)
    assert len(key1) >= 32
    key2 = get_server_secret_key(config_dir=tmp_config_dir)
    assert key1 == key2


def test_generate_and_verify_voice_token(tmp_config_dir):
    token = generate_voice_token(
        username="alice",
        session_id="sess-123",
        roles=["noc_engineer"],
        ttl_seconds=3600,
        config_dir=tmp_config_dir,
    )
    assert isinstance(token, str)
    assert "." in token

    payload = verify_voice_token(token, config_dir=tmp_config_dir)
    assert payload is not None
    assert payload["username"] == "alice"
    assert payload["session_id"] == "sess-123"
    assert payload["roles"] == ["noc_engineer"]


def test_expired_voice_token(tmp_config_dir):
    token = generate_voice_token(
        username="bob",
        session_id="sess-456",
        roles=["admin"],
        ttl_seconds=-10,  # Already expired
        config_dir=tmp_config_dir,
    )
    payload = verify_voice_token(token, config_dir=tmp_config_dir)
    assert payload is None


def test_tampered_voice_token(tmp_config_dir):
    token = generate_voice_token(
        username="carol",
        session_id="sess-789",
        roles=["lab_admin"],
        config_dir=tmp_config_dir,
    )
    parts = token.split(".")
    tampered_token = f"{parts[0]}.bad_signature"
    payload = verify_voice_token(tampered_token, config_dir=tmp_config_dir)
    assert payload is None


def test_voice_server_authenticate_request_missing_token():
    mock_request = MagicMock()
    mock_request.query = {}
    mock_request.headers = {}

    is_authed, payload, err = _authenticate_request(mock_request)
    assert is_authed is False
    assert "missing token" in err.lower()


def test_voice_server_authenticate_request_viewer_rejected(tmp_config_dir, monkeypatch):
    token = generate_voice_token(
        username="viewer_user",
        session_id="sess-000",
        roles=["viewer"],
        config_dir=tmp_config_dir,
    )
    mock_request = MagicMock()
    mock_request.query = {"token": token}
    mock_request.headers = {}

    with pytest.MonkeyPatch.context() as m:
        m.setattr("rbac.tokens._DEFAULT_CONFIG_DIR", tmp_config_dir)
        is_authed, payload, err = _authenticate_request(mock_request)
        assert is_authed is False
        assert "access denied" in err.lower()
        assert "viewer" in err.lower()


def test_voice_server_authenticate_request_engineer_accepted(tmp_config_dir, monkeypatch):
    token = generate_voice_token(
        username="engineer_user",
        session_id="sess-111",
        roles=["noc_engineer"],
        config_dir=tmp_config_dir,
    )
    mock_request = MagicMock()
    mock_request.query = {"token": token}
    mock_request.headers = {}

    with pytest.MonkeyPatch.context() as m:
        m.setattr("rbac.tokens._DEFAULT_CONFIG_DIR", tmp_config_dir)
        is_authed, payload, err = _authenticate_request(mock_request)
        assert is_authed is True
        assert payload["username"] == "engineer_user"
