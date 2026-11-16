from types import SimpleNamespace

import pytest

from utils.runtime_context import authorization_fingerprint, validate_runtime_context


def authz(**overrides):
    values = {
        "username": "alice",
        "roles": ["noc_engineer"],
        "capability_ids": {"cap_voice", "cap_subagent_design_interpretor"},
        "device_scopes": ["edge-*"],
        "is_admin": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def orchestration(identity=None, **overrides):
    identity = identity or authz()
    value = {
        "contract_version": 1,
        "source": "workerxy_noc_runtime",
        "kind": "interactive",
        "owner": identity.username,
        "session_id": "mission-a",
        "run_id": "run-a",
        "authorization_fingerprint": authorization_fingerprint(identity),
        "enabled_subagents": ["design_interpretor"],
        "knowledge_source_ids": ["runbook-a"],
        "attachment_ids": ["a" * 64],
        "policy_pins": [{
            "resource_type": "middleware", "resource_id": "context_management", "revision": 3,
        }],
    }
    value.update(overrides)
    return value


def test_normal_orchestration_requires_current_identity_and_session():
    identity = authz()
    normalized, continuation = validate_runtime_context(
        orchestration(identity), session_id="mission-a", authz=identity,
    )
    assert continuation is False
    assert normalized["enabled_subagents"] == ["design_interpretor"]

    with pytest.raises(ValueError, match="session"):
        validate_runtime_context(orchestration(identity), session_id="mission-b", authz=identity)

    changed = authz(capability_ids={"cap_voice"})
    with pytest.raises(ValueError, match="stale"):
        validate_runtime_context(orchestration(identity), session_id="mission-a", authz=changed)


def test_continuation_revalidates_nested_orchestration_and_keeps_legacy_readable():
    identity = authz()
    envelope = {
        "contract_version": 1,
        "source": "workerxy_noc_runtime",
        "wait_id": "wait-a",
        "orchestration": orchestration(identity, kind="continuation"),
    }
    normalized, continuation = validate_runtime_context(
        envelope, session_id="mission-a", authz=identity,
    )
    assert continuation is True
    assert normalized["orchestration"]["kind"] == "continuation"

    legacy, continuation = validate_runtime_context(
        {"contract_version": 1, "source": "workerxy_noc_runtime", "wait_id": "wait-a"},
        session_id="mission-a", authz=identity,
    )
    assert continuation is True
    assert legacy["wait_id"] == "wait-a"
