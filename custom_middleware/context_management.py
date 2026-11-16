"""Provider-neutral contracts and model-aware budgeting for WorkerXY context.

This module deliberately has no dependency on the NOC application.  Native
CLI, TUI, Streamlit, and embedded runtimes use the same policy and budget
resolution.  Provider-opaque state is represented as data but is never decoded
or moved between provider/model lineages.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from langchain_core.messages import BaseMessage
from langchain_core.messages.utils import count_tokens_approximately


CONTEXT_CONTRACT_VERSION = 1
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,255}$")


class ContextContractError(ValueError):
    """A context policy or durable state object failed closed validation."""


class ContextBudgetExceeded(ContextContractError):
    """A selected-model request cannot be admitted, even by fail-open middleware."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bounded_id(value: Any, label: str, *, required: bool = True) -> str:
    result = str(value or "")
    if not result and not required:
        return ""
    if not _SAFE_ID.fullmatch(result) or ".." in result.split("/"):
        raise ContextContractError(f"{label} is invalid")
    return result


def canonical_checksum(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ContextPolicy:
    """Validated configuration for one selected-model context decision."""

    strategy: str = "hybrid"
    spill_trigger_ratio: float = 0.60
    compact_trigger_ratio: float = 0.75
    critical_ratio: float = 0.88
    target_ratio: float = 0.50
    output_reserve_tokens: int = 8_192
    reasoning_reserve_tokens: int = 8_192
    tool_prompt_reserve_tokens: int = 4_096
    minimum_safety_margin_tokens: int = 4_096
    recent_message_count: int = 20
    keep_skills: int = 1
    keep_tool_uses: int = 3
    archive_enabled: bool = True
    archive_retention_hours: int = 168
    archive_max_session_bytes: int = 33_554_432
    openai_state_mode: str = "stateless_compaction"
    minimum_reclaim_ratio: float = 0.10
    minimum_reclaim_tokens: int = 2_048

    def __post_init__(self) -> None:
        if self.strategy not in {"local", "hybrid", "provider_native_preferred"}:
            raise ContextContractError("Unsupported context strategy")
        ratios = (
            self.spill_trigger_ratio,
            self.compact_trigger_ratio,
            self.critical_ratio,
        )
        if not all(isinstance(item, (int, float)) and math.isfinite(item) for item in ratios):
            raise ContextContractError("Context trigger ratios must be finite numbers")
        if not (0.20 <= ratios[0] < ratios[1] < ratios[2] <= 0.97):
            raise ContextContractError("Context trigger ratios must be ordered spill < compact < critical")
        if not 0.20 <= self.target_ratio < self.compact_trigger_ratio:
            raise ContextContractError("Context target ratio must be below the compact trigger")
        if self.openai_state_mode not in {"stateless_compaction", "previous_response_id"}:
            raise ContextContractError("Unsupported OpenAI context state mode")
        integer_bounds = {
            "output_reserve_tokens": (256, 262_144),
            "reasoning_reserve_tokens": (0, 262_144),
            "tool_prompt_reserve_tokens": (0, 262_144),
            "minimum_safety_margin_tokens": (1_024, 262_144),
            "recent_message_count": (4, 200),
            "keep_skills": (0, 20),
            "keep_tool_uses": (0, 100),
            "archive_retention_hours": (1, 8_760),
            "archive_max_session_bytes": (1_048_576, 268_435_456),
            "minimum_reclaim_tokens": (256, 262_144),
        }
        for name, (minimum, maximum) in integer_bounds.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise ContextContractError(f"{name} is outside its safe bounds")
        if not 0.01 <= self.minimum_reclaim_ratio <= 0.50:
            raise ContextContractError("minimum_reclaim_ratio is outside its safe bounds")

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None) -> "ContextPolicy":
        raw = dict(values or {})
        accepted = set(cls.__dataclass_fields__)
        unknown = set(raw) - accepted
        if unknown:
            raise ContextContractError("Context policy contains unsupported fields")
        return cls(**raw)


@dataclass(frozen=True)
class ContextBudget:
    """One deterministic budget decision for the exact selected model call."""

    contract_version: int
    model_registry_key: str
    provider: str
    api_model_name: str
    use_responses_api: bool
    model_window_tokens: int
    message_tokens: int
    estimated_input_tokens: int
    protected_prompt_tokens: int
    tool_schema_tokens: int
    tool_prompt_reserve_tokens: int
    output_reserve_tokens: int
    reasoning_reserve_tokens: int
    safety_margin_tokens: int
    usable_input_tokens: int
    pressure_ratio: float
    zone: str
    spill_threshold_tokens: int
    compact_threshold_tokens: int
    critical_threshold_tokens: int
    target_tokens: int
    fits: bool
    base_estimated_input_tokens: int = 0
    calibration_tokens: int = 0
    calibration_sample_count: int = 0
    calibration_status: str = 'baseline'

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ContextEvidenceHandle:
    segment_id: str
    checksum: str
    content_type: str
    source_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _bounded_id(self.segment_id, "segment_id")
        if not re.fullmatch(r"[a-f0-9]{64}", self.checksum):
            raise ContextContractError("Evidence checksum is invalid")
        if self.content_type not in {"messages", "tool_result", "skill", "mixed"}:
            raise ContextContractError("Evidence content type is invalid")
        if len(self.source_ids) > 128:
            raise ContextContractError("Evidence handle has too many source IDs")


@dataclass(frozen=True)
class ContextCheckpoint:
    """Portable, auditable state. It never contains provider hidden reasoning."""

    owner_id: str
    session_id: str
    branch_id: str
    generation: int
    objective: str
    constraints: tuple[str, ...] = ()
    verified_findings: tuple[dict[str, Any], ...] = ()
    completed_action_ids: tuple[str, ...] = ()
    failed_attempts: tuple[str, ...] = ()
    pending_actions: tuple[str, ...] = ()
    evidence_handles: tuple[ContextEvidenceHandle, ...] = ()
    created_at: str = field(default_factory=_utc_now)
    contract_version: int = CONTEXT_CONTRACT_VERSION
    checksum: str = ""

    def __post_init__(self) -> None:
        for value, label in ((self.owner_id, "owner_id"), (self.session_id, "session_id"), (self.branch_id, "branch_id")):
            _bounded_id(value, label)
        if self.contract_version != CONTEXT_CONTRACT_VERSION:
            raise ContextContractError("Unsupported checkpoint contract version")
        if not isinstance(self.generation, int) or self.generation < 1:
            raise ContextContractError("Checkpoint generation is invalid")
        if len(self.objective.encode("utf-8")) > 16_384:
            raise ContextContractError("Checkpoint objective is too large")
        if len(self.constraints) > 100 or len(self.verified_findings) > 200:
            raise ContextContractError("Checkpoint collections exceed their bounds")
        if len(self.evidence_handles) > 256:
            raise ContextContractError("Checkpoint has too many evidence handles")
        unsigned = self.as_dict(include_checksum=False)
        expected = canonical_checksum(unsigned)
        if self.checksum and self.checksum != expected:
            raise ContextContractError("Checkpoint checksum is invalid")
        object.__setattr__(self, "checksum", expected)

    def as_dict(self, *, include_checksum: bool = True) -> dict[str, Any]:
        result = {
            "contract_version": self.contract_version,
            "owner_id": self.owner_id,
            "session_id": self.session_id,
            "branch_id": self.branch_id,
            "generation": self.generation,
            "objective": self.objective,
            "constraints": list(self.constraints),
            "verified_findings": list(self.verified_findings),
            "completed_action_ids": list(self.completed_action_ids),
            "failed_attempts": list(self.failed_attempts),
            "pending_actions": list(self.pending_actions),
            "evidence_handles": [asdict(item) for item in self.evidence_handles],
            "created_at": self.created_at,
        }
        if include_checksum:
            result["checksum"] = self.checksum
        return result


@dataclass(frozen=True)
class ContextArchiveSegment:
    segment_id: str
    owner_id: str
    session_id: str
    branch_id: str
    generation: int
    content_type: str
    checksum: str
    byte_count: int
    token_count: int
    created_at: str
    expires_at: str
    source_ids: tuple[str, ...] = ()
    tombstoned: bool = False
    contract_version: int = CONTEXT_CONTRACT_VERSION

    def __post_init__(self) -> None:
        for value, label in ((self.segment_id, "segment_id"), (self.owner_id, "owner_id"), (self.session_id, "session_id"), (self.branch_id, "branch_id")):
            _bounded_id(value, label)
        if self.contract_version != CONTEXT_CONTRACT_VERSION or self.generation < 1:
            raise ContextContractError("Archive segment version/generation is invalid")
        if not re.fullmatch(r"[a-f0-9]{64}", self.checksum):
            raise ContextContractError("Archive segment checksum is invalid")
        if self.byte_count < 0 or self.token_count < 0:
            raise ContextContractError("Archive segment size is invalid")


@dataclass(frozen=True)
class ProviderContextState:
    owner_id: str
    session_id: str
    branch_id: str
    provider: str
    api_model_name: str
    api_mode: str
    policy_revision: str
    generation: int
    opaque_items: tuple[dict[str, Any], ...] = ()
    previous_response_id: str = ""
    active: bool = True
    created_at: str = field(default_factory=_utc_now)
    contract_version: int = CONTEXT_CONTRACT_VERSION

    def __post_init__(self) -> None:
        for value, label in ((self.owner_id, "owner_id"), (self.session_id, "session_id"), (self.branch_id, "branch_id"), (self.provider, "provider"), (self.api_model_name, "api_model_name")):
            _bounded_id(value, label)
        if self.contract_version != CONTEXT_CONTRACT_VERSION or self.generation < 1:
            raise ContextContractError("Provider state version/generation is invalid")
        if self.api_mode not in {"responses_stateless", "responses_threaded"}:
            raise ContextContractError("Provider state API mode is invalid")
        if len(json.dumps(self.opaque_items, default=str).encode("utf-8")) > 8_388_608:
            raise ContextContractError("Provider state exceeds 8 MiB")


def resolve_model_context(model: Any, legacy_max_tokens: int) -> tuple[str, str, str, bool, int]:
    """Resolve registry key/provider/window for the actual selected model.

    Router-selected model instances are inspected at call time. The legacy
    max_tokens value remains the conservative fallback for custom providers.
    """
    raw_name = str(
        getattr(model, "model_name", None)
        or getattr(model, "model", None)
        or getattr(model, "model_id", None)
        or "unknown-model"
    )
    use_responses = bool(getattr(model, "use_responses_api", False))
    try:
        from utils.model_registry import ModelRegistry

        entries = ModelRegistry.get_instance().get_all_models()
        entry = next((item for item in entries if item.name == raw_name or item.api_model_name == raw_name), None)
        if entry is None and "__" in raw_name:
            candidate = raw_name.split("__", 2)[1]
            entry = next((item for item in entries if item.name == candidate or item.api_model_name == candidate), None)
        if entry is not None:
            return entry.name, entry.provider, entry.api_model_name, bool(entry.use_responses_api or use_responses), int(entry.context_window_tokens)
    except Exception:
        pass
    try:
        from utils.llm_provider import LLMFactory

        provider = LLMFactory._determine_provider(raw_name)
    except Exception:
        provider = "unknown"
    return raw_name, provider, raw_name, use_responses, int(legacy_max_tokens)


def estimate_tool_tokens(tools: Sequence[Any] | None) -> int:
    if not tools:
        return 0
    serializable = []
    for tool in tools:
        if isinstance(tool, Mapping):
            serializable.append(dict(tool))
        else:
            serializable.append({
                "name": getattr(tool, "name", type(tool).__name__),
                "description": getattr(tool, "description", ""),
                "args_schema": str(getattr(tool, "args_schema", "")),
            })
    return max(0, math.ceil(len(json.dumps(serializable, default=str, ensure_ascii=False)) / 4))


def calculate_context_budget(
    *,
    model: Any,
    messages: Iterable[BaseMessage],
    system_message: BaseMessage | None,
    tools: Sequence[Any] | None,
    policy: ContextPolicy,
    legacy_max_tokens: int,
) -> ContextBudget:
    registry_key, provider, api_name, responses, window = resolve_model_context(model, legacy_max_tokens)
    message_list = list(messages)
    # Keep the accounting domains explicit.  ``messages`` is the portable
    # conversation history, while the protected prompt and tool schemas are
    # fixed request input.  Previously tools were included in ``estimated`` and
    # then subtracted again below, which materially understated the usable
    # context on tool-heavy agents.
    message_tokens = count_tokens_approximately(message_list)
    protected = count_tokens_approximately([system_message]) if system_message is not None else 0
    tool_tokens = estimate_tool_tokens(tools)
    # tool_prompt_reserve_tokens is a floor for providers whose tool schema
    # cannot be measured, not an additional charge on top of a measured schema.
    tool_allocation = max(tool_tokens, policy.tool_prompt_reserve_tokens)
    output_reserve = min(policy.output_reserve_tokens, max(256, window // 4))
    reasoning_reserve = min(policy.reasoning_reserve_tokens, max(0, window // 4))
    safety_margin = min(policy.minimum_safety_margin_tokens, max(1024, window // 8))
    estimated = message_tokens + protected + tool_tokens
    request_reserve = (
        output_reserve
        + reasoning_reserve
        + safety_margin
        + max(0, tool_allocation - tool_tokens)
    )
    # This is the safe *total request input* ceiling.  The protected prompt and
    # measured tools consume it, but are not misleadingly hidden as reserves.
    usable = max(1, window - request_reserve)
    ratio = estimated / usable
    if estimated > usable or ratio >= policy.critical_ratio:
        zone = "critical"
    elif ratio >= policy.compact_trigger_ratio:
        zone = "compact"
    elif ratio >= policy.spill_trigger_ratio:
        zone = "spill"
    else:
        zone = "normal"
    return ContextBudget(
        contract_version=CONTEXT_CONTRACT_VERSION,
        model_registry_key=registry_key,
        provider=provider,
        api_model_name=api_name,
        use_responses_api=responses,
        model_window_tokens=window,
        message_tokens=message_tokens,
        estimated_input_tokens=estimated,
        protected_prompt_tokens=protected,
        tool_schema_tokens=tool_tokens,
        tool_prompt_reserve_tokens=policy.tool_prompt_reserve_tokens,
        output_reserve_tokens=output_reserve,
        reasoning_reserve_tokens=reasoning_reserve,
        safety_margin_tokens=safety_margin,
        usable_input_tokens=usable,
        pressure_ratio=round(ratio, 6),
        zone=zone,
        spill_threshold_tokens=int(usable * policy.spill_trigger_ratio),
        compact_threshold_tokens=int(usable * policy.compact_trigger_ratio),
        critical_threshold_tokens=int(usable * policy.critical_ratio),
        target_tokens=int(usable * policy.target_ratio),
        fits=estimated <= usable,
        base_estimated_input_tokens=estimated,
    )


def apply_context_correction(budget: ContextBudget, policy: ContextPolicy, tokens: int,
                             samples: int = 0, status: str = 'baseline') -> ContextBudget:
    """Adjust input once; keep output/reasoning/tool reserves and policy unchanged."""
    if type(tokens) is not int or tokens < 0:
        raise ContextContractError('Context correction must be a non-negative integer')
    base = budget.base_estimated_input_tokens or budget.estimated_input_tokens
    estimated = base + tokens
    ratio = estimated / budget.usable_input_tokens
    zone = ('critical' if estimated > budget.usable_input_tokens or ratio >= policy.critical_ratio else
        'compact' if ratio >= policy.compact_trigger_ratio else
        'spill' if ratio >= policy.spill_trigger_ratio else 'normal')
    return replace(budget,base_estimated_input_tokens=base,estimated_input_tokens=estimated,
        calibration_tokens=tokens,calibration_sample_count=samples,calibration_status=status,
        pressure_ratio=round(ratio,6),zone=zone,fits=estimated <= budget.usable_input_tokens)
