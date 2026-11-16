"""Strict workerxy-routing-v1 adapter for OpenAI's Decisions API."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import threading
import time
import unicodedata
from typing import Any, Callable

import httpx

from utils.request_analyzer import CapabilityRequirement, HeuristicAnalyzer


CONTRACT_VERSION = "workerxy-routing-v1"
DECISIONS_MODEL = "gpt-6-luna"
MAX_RESPONSE_BYTES = 262_144
REDACTED = "[REDACTED]"

QUESTIONS: tuple[dict[str, Any], ...] = (
    {"type": "choice", "name": "domain", "instructions": "Select the primary capability domain required to complete the operator request. Classify the work requested, not incidental words or metadata.", "choices": [
        {"value": "network", "description": "Network operations, protocols, topology, devices, packet analysis, or network troubleshooting."},
        {"value": "cloud", "description": "Cloud platforms, cloud infrastructure, hosted services, or cloud operations."},
        {"value": "coding", "description": "Software development, scripting, automation implementation, debugging code, or code review."},
        {"value": "general", "description": "Work that does not primarily require the network, cloud, or coding domains."},
    ]},
    {"type": "score", "name": "reasoning_level", "instructions": "Rate the reasoning capability required for a correct response. Judge the requested work, not message length or writing style.", "levels": [
        {"label": "none", "description": "Direct retrieval, formatting, or an explicit one-step action with no material inference."},
        {"label": "basic", "description": "One simple inference or a routine procedure with an obvious path."},
        {"label": "moderate", "description": "Several related facts, a short diagnostic chain, or limited trade-off analysis."},
        {"label": "advanced", "description": "Multi-step diagnosis, planning, comparison, or interacting constraints."},
        {"label": "expert", "description": "Complex uncertainty, cross-domain reasoning, competing hypotheses, or substantial planning."},
        {"label": "exceptional", "description": "Novel or unusually difficult reasoning where subtle errors or missed interactions are likely."},
    ]},
    {"type": "score", "name": "coding_level", "instructions": "Rate the software, scripting, or automation implementation capability required to complete the request.", "levels": [
        {"label": "none", "description": "No code understanding or generation is required."},
        {"label": "basic", "description": "Read or produce a small routine command, expression, or configuration fragment."},
        {"label": "moderate", "description": "Implement or debug a contained script, function, query, or configuration."},
        {"label": "advanced", "description": "Modify multiple components, reason about interfaces, tests, state, or failure handling."},
        {"label": "expert", "description": "Architect or debug a complex system with significant correctness or compatibility constraints."},
        {"label": "exceptional", "description": "Novel, security-critical, or highly complex engineering requiring deep implementation expertise."},
    ]},
    {"type": "score", "name": "domain_knowledge_level", "instructions": "Rate the depth of specialist subject knowledge required for a correct response.", "levels": [
        {"label": "none", "description": "No specialist knowledge is needed."},
        {"label": "basic", "description": "Common terminology and introductory concepts are sufficient."},
        {"label": "working", "description": "Practical operational knowledge of the selected domain is required."},
        {"label": "specialist", "description": "Detailed protocol, platform, or implementation knowledge is required."},
        {"label": "advanced_specialist", "description": "Deep expertise across interacting domain components is required."},
        {"label": "expert", "description": "Rare, highly specialized, or standards-level expertise is required."},
    ]},
    {"type": "score", "name": "ambiguity", "instructions": "Rate how much material uncertainty remains about the operator's intended outcome, target, constraints, or success criteria.", "levels": [
        {"label": "clear", "description": "The intended outcome, target, and constraints are sufficiently clear."},
        {"label": "minor", "description": "A small assumption is needed but is unlikely to change the approach."},
        {"label": "moderate", "description": "Missing detail could change part of the approach or result."},
        {"label": "high", "description": "Important targets, constraints, or success criteria are unclear."},
        {"label": "severe", "description": "Several materially different interpretations are plausible."},
        {"label": "indeterminate", "description": "The intended task cannot be reliably determined from the supplied evidence."},
    ]},
    {"type": "score", "name": "accuracy_criticality", "instructions": "Rate the consequence of an incorrect answer or action recommendation. Consider operational, security, data, financial, and safety impact.", "levels": [
        {"label": "negligible", "description": "An error would be cosmetic or immediately harmless."},
        {"label": "low", "description": "An error would cause minor inconvenience and be easy to reverse."},
        {"label": "moderate", "description": "An error could waste work or cause a limited service impact."},
        {"label": "high", "description": "An error could cause significant outage, security exposure, or difficult recovery."},
        {"label": "severe", "description": "An error could cause broad or prolonged operational, security, or data impact."},
        {"label": "critical", "description": "An error could cause catastrophic, irreversible, or safety-critical impact."},
    ]},
    {"type": "predicate", "name": "multi_step", "instructions": "Does successful completion require multiple dependent reasoning or execution steps rather than one independent response or action?"},
    {"type": "predicate", "name": "tool_use_required", "instructions": "Does successful completion require reading from or acting through an external tool, service, device, file parser, or execution environment?"},
)

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"(?i)\b(?:api[_ -]?key|token|password|secret)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
)


class DecisionsValidationError(ValueError):
    pass


class DecisionsCircuitBreaker:
    """Process-wide availability breaker for the optional Decisions leg."""

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._clock = clock
        self._failures = 0
        self._open_until = 0.0
        self._lock = threading.Lock()

    def before_call(self) -> None:
        with self._lock:
            if self._open_until > self._clock():
                raise DecisionsValidationError("circuit_open")
            if self._open_until:
                self._open_until = 0.0
                self._failures = 0

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._open_until = self._clock() + self.cooldown_seconds


_DECISIONS_CIRCUIT_BREAKER = DecisionsCircuitBreaker()


def decisions_available() -> bool:
    try:
        from utils.credentials_helper import get_credential
        return bool(get_credential("OPENAI_API_KEY") or get_credential("OPENAI_KEY"))
    except Exception:
        return bool(os.getenv("OPENAI_API_KEY"))


class OpenAIDecisionsAnalyzer:
    """Capability analyzer with exactly one existing-analyzer fallback."""

    def __init__(
        self,
        fallback: Any | None = None,
        *,
        model: str = DECISIONS_MODEL,
        confidence_threshold: float = 0.70,
        timeout_ms: int = 2_000,
        input_character_limit: int = 8_000,
        transport: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
        circuit_breaker: DecisionsCircuitBreaker | None = None,
    ) -> None:
        if model != DECISIONS_MODEL:
            raise ValueError("workerxy-routing-v1 supports only gpt-6-luna")
        self.fallback = fallback or HeuristicAnalyzer()
        self.model = model
        self.confidence_threshold = max(0.5, min(float(confidence_threshold), 0.99))
        self.timeout_ms = max(250, min(int(timeout_ms), 10_000))
        self.input_character_limit = max(256, min(int(input_character_limit), 16_000))
        self.transport = transport or self._request
        self.circuit_breaker = circuit_breaker or _DECISIONS_CIRCUIT_BREAKER
        self.last_metadata: dict[str, Any] = {}

    def analyze(self, message: str, context: dict) -> CapabilityRequirement:
        started = time.monotonic()
        attempted = False
        try:
            payload, canonical_input = self._payload(message, context)
            if len(canonical_input) > self.input_character_limit:
                raise DecisionsValidationError("input_limit")
            self.circuit_breaker.before_call()
            attempted = True
            response = self.transport(payload, self.timeout_ms)
            # A syntactically unexpected or low-confidence response is not an
            # availability outage and must not poison the shared breaker.
            self.circuit_breaker.record_success()
            requirement, answers, usage = self._validate(response, context, message)
            self.last_metadata = {
                "strategy": "openai_decisions", "contract_version": CONTRACT_VERSION,
                "model": self.model, "outcome": "accepted", "fallback": None,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "answers": answers, "usage": usage,
            }
            return requirement
        except Exception as exc:
            category = self._failure_category(exc)
            if attempted and self._is_availability_failure(exc):
                self.circuit_breaker.record_failure()
            self.last_metadata = {
                "strategy": "openai_decisions", "contract_version": CONTRACT_VERSION,
                "model": self.model, "outcome": "fallback", "fallback": str(category)[:80],
                "latency_ms": int((time.monotonic() - started) * 1000),
                "answers": [], "usage": {},
            }
            return self.fallback.analyze(message, context)

    @staticmethod
    def _failure_category(exc: Exception) -> str:
        if isinstance(exc, DecisionsValidationError) and exc.args:
            return str(exc.args[0])
        if isinstance(exc, httpx.TimeoutException) or isinstance(exc, TimeoutError):
            return "timeout"
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status == 429:
                return "rate_limit"
            if status >= 500:
                return "provider_unavailable"
            return f"http_{status}"
        if isinstance(exc, (httpx.TransportError, OSError)):
            return "transport_unavailable"
        if isinstance(exc, RuntimeError) and exc.args and exc.args[0] == "credential_unavailable":
            return "credential_unavailable"
        return type(exc).__name__

    @staticmethod
    def _is_availability_failure(exc: Exception) -> bool:
        if isinstance(exc, (httpx.TimeoutException, TimeoutError, httpx.TransportError, OSError)):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code == 429 or exc.response.status_code >= 500
        return isinstance(exc, RuntimeError) and bool(exc.args) and exc.args[0] == "credential_unavailable"

    def _payload(self, message: str, context: dict) -> tuple[dict[str, Any], str]:
        normalized = unicodedata.normalize("NFC", str(message or ""))
        if not normalized.strip() or any(ord(char) < 32 and char not in "\t\n\r" for char in normalized):
            raise DecisionsValidationError("invalid_input")
        for pattern in _SECRET_PATTERNS:
            normalized = pattern.sub(REDACTED, normalized)
        metadata = {
            "interaction_mode": self._enum(context.get("interaction_mode"), {"chat", "voice", "screen_share", "automation", "unknown"}, "unknown"),
            "attachment_kinds": self._subset(context.get("attachment_kinds"), {"diagram", "image", "packet_capture", "document", "audio", "video", "other"}),
            "required_modalities": self._subset(context.get("required_modalities"), {"text", "vision", "audio", "realtime"}),
            "output_format_hint": self._enum(context.get("output_format_hint"), {"free_text", "structured", "code", "unknown"}, "unknown"),
        }
        body = {"contract_version": CONTRACT_VERSION, "operator_request": normalized, "metadata": metadata}
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        payload: dict[str, Any] = {"model": self.model, "input": canonical, "questions": list(QUESTIONS)}
        safety_identifier = context.get("safety_identifier")
        if isinstance(safety_identifier, str) and 1 <= len(safety_identifier) <= 128:
            payload["safety_identifier"] = safety_identifier
        return payload, canonical

    @staticmethod
    def _enum(value: Any, allowed: set[str], default: str) -> str:
        return str(value) if str(value) in allowed else default

    @staticmethod
    def _subset(value: Any, allowed: set[str]) -> list[str]:
        if not isinstance(value, (list, tuple, set)):
            return []
        return sorted({str(item) for item in value if str(item) in allowed})

    def _request(self, payload: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        from utils.credentials_helper import get_credential
        api_key = get_credential("OPENAI_API_KEY") or get_credential("OPENAI_KEY")
        if not api_key:
            raise RuntimeError("credential_unavailable")
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        with httpx.Client(timeout=timeout_ms / 1000.0, follow_redirects=False) as client:
            with client.stream(
                "POST", f"{base_url}/decisions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise DecisionsValidationError("response_limit")
        decoded = json.loads(raw)
        if not isinstance(decoded, dict):
            raise DecisionsValidationError("invalid_json")
        return decoded

    def _validate(self, response: dict[str, Any], context: dict, message: str) -> tuple[CapabilityRequirement, list[dict[str, Any]], dict[str, Any]]:
        if response.get("model") != self.model or not isinstance(response.get("answers"), list) or len(response["answers"]) != len(QUESTIONS):
            raise DecisionsValidationError("response_shape")
        usage = response.get("usage")
        if not isinstance(usage, dict) or not self._non_negative_integer_tree(usage):
            raise DecisionsValidationError("usage")
        values: dict[str, Any] = {}
        safe_answers: list[dict[str, Any]] = []
        confidences: list[float] = []
        for expected, answer in zip(QUESTIONS, response["answers"]):
            if not isinstance(answer, dict) or answer.get("name") != expected["name"] or answer.get("type") != expected["type"]:
                raise DecisionsValidationError("answer_identity")
            if answer.get("type") == "predicate":
                probability = self._probability(answer.get("probability"))
                confidence = max(probability, 1.0 - probability)
                values[expected["name"]] = probability >= 0.5
                safe_answers.append({"name": expected["name"], "type": "predicate", "probability": probability, "confidence": confidence})
            else:
                confidence = self._probability(answer.get("confidence"))
                probabilities = answer.get("probabilities")
                if not isinstance(probabilities, list):
                    raise DecisionsValidationError("probabilities")
                if expected["type"] == "choice":
                    allowed = [item["value"] for item in expected["choices"]]
                    distribution = self._distribution(probabilities, allowed, "value")
                    choice = answer.get("choice")
                    if choice not in allowed or distribution[choice] < max(distribution.values()) - 1e-12:
                        raise DecisionsValidationError("choice")
                    values[expected["name"]] = choice
                else:
                    labels = [item["label"] for item in expected["levels"]]
                    distribution = self._score_distribution(probabilities, labels)
                    weighted = sum(index * distribution[label] for index, label in enumerate(labels))
                    score = self._finite(answer.get("score"))
                    if abs(score - weighted) > 0.01:
                        raise DecisionsValidationError("score")
                    values[expected["name"]] = score
                safe_answers.append({"name": expected["name"], "type": expected["type"], "confidence": confidence, "probabilities": distribution})
            if confidence < self.confidence_threshold:
                raise DecisionsValidationError("low_confidence")
            confidences.append(confidence)
        history = max(0, int(context.get("history_tokens", 0) or 0))
        estimated = int(len(message.split()) * 1.3 + history)
        mapped = lambda name: math.floor((2 * float(values[name])) + 0.5)
        requirement = CapabilityRequirement(
            reasoning_score=mapped("reasoning_level"), coding_score=mapped("coding_level"),
            domain_knowledge=mapped("domain_knowledge_level"), estimated_context_tokens=estimated,
            multi_step=bool(values["multi_step"]), tool_use_required=bool(values["tool_use_required"]),
            output_format_strict=context.get("output_format_hint") == "structured",
            ambiguity=mapped("ambiguity"), accuracy_criticality=mapped("accuracy_criticality"),
            detected_domain=str(values["domain"]), analysis_confidence=min(confidences),
            reasoning_notes=f"OpenAI Decisions {CONTRACT_VERSION}",
        )
        return requirement, safe_answers, usage

    @staticmethod
    def _finite(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise DecisionsValidationError("non_finite")
        return float(value)

    @classmethod
    def _probability(cls, value: Any) -> float:
        number = cls._finite(value)
        if not 0.0 <= number <= 1.0:
            raise DecisionsValidationError("probability_range")
        return number

    @classmethod
    def _distribution(cls, rows: list[Any], expected: list[Any], key: str) -> dict[Any, float]:
        if len(rows) != len(expected):
            raise DecisionsValidationError("distribution_size")
        result: dict[Any, float] = {}
        for row in rows:
            if not isinstance(row, dict) or row.get(key) not in expected or row.get(key) in result:
                raise DecisionsValidationError("distribution_identity")
            result[row[key]] = cls._probability(row.get("probability"))
        if set(result) != set(expected) or abs(sum(result.values()) - 1.0) > 0.01:
            raise DecisionsValidationError("distribution_sum")
        return result

    @classmethod
    def _score_distribution(cls, rows: list[Any], labels: list[str]) -> dict[str, float]:
        distribution = cls._distribution(rows, labels, "label")
        for row in rows:
            if isinstance(row.get("value"), bool) or row.get("value") != labels.index(row["label"]):
                raise DecisionsValidationError("score_index")
        return distribution

    @classmethod
    def _non_negative_integer_tree(cls, value: Any) -> bool:
        if isinstance(value, dict):
            return all(cls._non_negative_integer_tree(item) for item in value.values())
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def pseudonymous_safety_identifier(username: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha256).hexdigest()
