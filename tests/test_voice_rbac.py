"""
Unit tests for Voice Interface RBAC Gating and Token Authentication.
"""

import tempfile
import time
from pathlib import Path
import pytest
from unittest.mock import AsyncMock, MagicMock

from rbac.tokens import (
    generate_voice_token,
    verify_voice_token,
    get_server_secret_key,
)
from ui.voice_server import GeminiLiveRelay, _authenticate_request, _extract_ui_request, _ready_intent, _voice_session_key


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
    monkeypatch.setattr("rbac.tokens._DEFAULT_CONFIG_DIR", tmp_config_dir)
    token = generate_voice_token(
        username="viewer_user",
        session_id="sess-000",
        roles=["viewer"],
        config_dir=tmp_config_dir,
    )
    mock_request = MagicMock()
    mock_request.query = {"token": token}
    mock_request.headers = {}

    is_authed, payload, err = _authenticate_request(mock_request)
    assert is_authed is False
    assert "access denied" in err.lower()
    assert "viewer" in err.lower()


def test_voice_server_authenticate_request_engineer_accepted(tmp_config_dir, monkeypatch):
    monkeypatch.setattr("rbac.tokens._DEFAULT_CONFIG_DIR", tmp_config_dir)
    token = generate_voice_token(
        username="engineer_user",
        session_id="sess-111",
        roles=["noc_engineer"],
        config_dir=tmp_config_dir,
    )
    mock_request = MagicMock()
    mock_request.query = {"token": token}
    mock_request.headers = {}

    is_authed, payload, err = _authenticate_request(mock_request)
    assert is_authed is True
    assert payload["username"] == "engineer_user"


def test_voice_token_is_bound_to_user_and_session_relay_key():
    payload = {"username": "alice", "session_id": "session-a"}
    assert _voice_session_key(payload, "session-a") == ("alice", "session-a")
    assert _voice_session_key(payload, "session-b") is None
    assert _voice_session_key({"session_id": "session-a"}, "session-a") is None


def test_ui_request_sentinel_is_bounded_and_distinct_from_agent_tasks():
    assert _extract_ui_request("[UI_COMMAND_READY] hide run activity") == "hide run activity"
    assert _extract_ui_request("[TASK_READY] inspect router") is None
    assert len(_extract_ui_request("[UI_COMMAND_READY] " + "x" * 5000)) == 2000
    assert _ready_intent("[UI_COMMAND_READY] move the distracting panel", "ui_control") == ("ui_request", "move the distracting panel")
    assert _ready_intent("[TASK_READY] inspect edge router", "ui_control") == (None, None)
    assert _ready_intent("[TASK_READY] inspect edge router", "network") == ("network_task", "inspect edge router")
    assert _ready_intent("[UI_COMMAND_READY] hide activity", "network") == (None, None)


@pytest.mark.asyncio
async def test_voice_dispatch_forwards_authorization():
    service = MagicMock()
    service.session_manager.get_messages.return_value = []
    service.process_message_for_voice = AsyncMock(return_value={"text": "complete", "artifacts": []})
    authz = MagicMock(username="alice")
    relay = GeminiLiveRelay("session-a", service, authz=authz)
    await relay._dispatch_agent("check edge router")
    await relay._agent_task
    service.process_message_for_voice.assert_awaited_once_with("check edge router", "session-a", authz=authz)
