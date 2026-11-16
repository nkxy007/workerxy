"""Validated, provider-neutral orchestration context for WorkerXY invocations."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any


_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:@-]{1,160}$")
_CONTEXT_KINDS = {"interactive", "voice", "screen_share", "automation", "continuation"}
_ORCHESTRATION_KEYS = {
    "contract_version", "source", "kind", "owner", "session_id", "run_id",
    "authorization_fingerprint", "enabled_subagents", "knowledge_source_ids",
    "attachment_ids", "policy_pins", "preferred_agent",
}


def authorization_fingerprint(authz: Any) -> str:
    """Hash current authorization without exposing its contents to providers."""
    material = {
        "username": str(getattr(authz, "username", "") or ""),
        "roles": sorted(str(item) for item in (getattr(authz, "roles", None) or [])),
        "capabilities": sorted(
            str(item) for item in (getattr(authz, "capability_ids", None) or [])
        ),
        "device_scopes": sorted(
            str(item) for item in (getattr(authz, "device_scopes", None) or [])
        ),
        "is_admin": bool(getattr(authz, "is_admin", False)),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _identifier(value: Any, label: str, *, required: bool = True) -> str:
    text = str(value or "")
    if not text and not required:
        return ""
    if not _IDENTIFIER.fullmatch(text):
        raise ValueError(f"Runtime orchestration {label} is invalid")
    return text


def _identifier_list(value: Any, label: str, maximum: int) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError(f"Runtime orchestration {label} is invalid")
    normalized = [_identifier(item, label) for item in value]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"Runtime orchestration {label} contains duplicates")
    return normalized


def validate_orchestration_context(
    value: Any, *, session_id: str, authz: Any,
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - _ORCHESTRATION_KEYS:
        raise ValueError("Runtime orchestration context contains unsupported fields")
    if value.get("contract_version") != 1 or value.get("source") != "workerxy_noc_runtime":
        raise ValueError("Unsupported runtime orchestration contract")
    kind = str(value.get("kind") or "")
    if kind not in _CONTEXT_KINDS:
        raise ValueError("Runtime orchestration kind is invalid")
    owner = _identifier(value.get("owner"), "owner")
    normalized_session = _identifier(value.get("session_id"), "session ID")
    if normalized_session != session_id:
        raise ValueError("Runtime orchestration session does not match the active session")
    current_owner = str(getattr(authz, "username", "") or "")
    if not current_owner or owner != current_owner:
        raise ValueError("Runtime orchestration owner does not match current authorization")
    expected_fingerprint = authorization_fingerprint(authz)
    if value.get("authorization_fingerprint") != expected_fingerprint:
        raise ValueError("Runtime orchestration authorization is stale")
    pins = value.get("policy_pins") or []
    if not isinstance(pins, list) or len(pins) > 64:
        raise ValueError("Runtime orchestration policy pins are invalid")
    normalized_pins = []
    for pin in pins:
        if not isinstance(pin, dict) or set(pin) != {"resource_type", "resource_id", "revision"}:
            raise ValueError("Runtime orchestration policy pin is invalid")
        revision = pin.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ValueError("Runtime orchestration policy revision is invalid")
        normalized_pins.append({
            "resource_type": _identifier(pin.get("resource_type"), "policy type"),
            "resource_id": _identifier(pin.get("resource_id"), "policy ID"),
            "revision": revision,
        })
    normalized = {
        "contract_version": 1,
        "source": "workerxy_noc_runtime",
        "kind": kind,
        "owner": owner,
        "session_id": normalized_session,
        "run_id": _identifier(value.get("run_id"), "run ID"),
        "authorization_fingerprint": expected_fingerprint,
        "enabled_subagents": _identifier_list(
            value.get("enabled_subagents") or [], "enabled subagents", 64,
        ),
        "knowledge_source_ids": _identifier_list(
            value.get("knowledge_source_ids") or [], "knowledge sources", 25,
        ),
        "attachment_ids": _identifier_list(
            value.get("attachment_ids") or [], "attachments", 16,
        ),
        "policy_pins": normalized_pins,
    }
    preferred = _identifier(value.get("preferred_agent"), "preferred agent", required=False)
    if preferred:
        normalized["preferred_agent"] = preferred
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 16_384:
        raise ValueError("Runtime orchestration context is too large")
    return normalized


def validate_runtime_context(
    value: Any, *, session_id: str, authz: Any,
) -> tuple[dict[str, Any], bool]:
    """Return validated context and whether it is a non-user continuation."""
    if not isinstance(value, dict):
        raise ValueError("Runtime context must be an object")
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 16_384:
        raise ValueError("Runtime context is too large")
    is_continuation = bool(value.get("wait_id"))
    if not is_continuation:
        return validate_orchestration_context(value, session_id=session_id, authz=authz), False
    if value.get("contract_version") != 1 or value.get("source") != "workerxy_noc_runtime":
        raise ValueError("Unsupported mission continuation runtime contract")
    normalized = deepcopy(value)
    orchestration = value.get("orchestration")
    if orchestration is not None:
        normalized["orchestration"] = validate_orchestration_context(
            orchestration, session_id=session_id, authz=authz,
        )
        if normalized["orchestration"]["kind"] != "continuation":
            raise ValueError("Mission continuation orchestration kind is invalid")
    # Older NOC continuation envelopes remain readable during rolling upgrades.
    return normalized, True
