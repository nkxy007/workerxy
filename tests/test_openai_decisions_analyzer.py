import json
from pathlib import Path

from utils.openai_decisions_analyzer import (
    CONTRACT_VERSION,
    DECISIONS_MODEL,
    QUESTIONS,
    DecisionsCircuitBreaker,
    OpenAIDecisionsAnalyzer,
)
from utils.request_analyzer import CapabilityRequirement


class Fallback:
    def __init__(self):
        self.calls = 0

    def analyze(self, message, context):
        self.calls += 1
        return CapabilityRequirement(1, 0, 3, 10, False, False, False, 3, 5, "general", 0.7, "fallback")


def response_for(score=2.0):
    answers = []
    for question in QUESTIONS:
        if question["type"] == "choice":
            answers.append({
                "type": "choice", "name": question["name"], "choice": "network", "confidence": 0.9,
                "probabilities": [
                    {"value": item["value"], "probability": 1.0 if item["value"] == "network" else 0.0}
                    for item in question["choices"]
                ],
            })
        elif question["type"] == "score":
            answers.append({
                "type": "score", "name": question["name"], "score": score, "confidence": 0.9,
                "probabilities": [
                    {"value": index, "label": item["label"], "probability": 1.0 if index == int(score) else 0.0}
                    for index, item in enumerate(question["levels"])
                ],
            })
        else:
            answers.append({"type": "predicate", "name": question["name"], "probability": 0.8})
    return {"model": DECISIONS_MODEL, "answers": answers, "usage": {"input_tokens": 42, "total_tokens": 42}}


def test_frozen_questions_match_noc_contract():
    contract = json.loads(
        (Path(__file__).parents[2] / "workerxy_noc_ui/docs/contracts/openai-decisions-routing-v1.json").read_text()
    )
    assert contract["contract_version"] == CONTRACT_VERSION
    assert contract["model"] == DECISIONS_MODEL
    assert list(QUESTIONS) == contract["questions"]


def test_valid_response_maps_to_capability_requirement_and_redacts_input():
    observed = {}

    def transport(payload, timeout_ms):
        observed.update(payload=payload, timeout_ms=timeout_ms)
        return response_for()

    fallback = Fallback()
    analyzer = OpenAIDecisionsAnalyzer(fallback, transport=transport)
    result = analyzer.analyze(
        "check BGP with api_key=super-secret-value",
        {"interaction_mode": "chat", "required_modalities": ["text"], "output_format_hint": "structured"},
    )

    sent = json.loads(observed["payload"]["input"])
    assert "super-secret-value" not in sent["operator_request"]
    assert sent["operator_request"].endswith("[REDACTED]")
    assert result.detected_domain == "network"
    assert result.reasoning_score == 4 and result.coding_score == 4
    assert result.multi_step is True and result.tool_use_required is True
    assert result.output_format_strict is True
    assert result.analysis_confidence == 0.8
    assert fallback.calls == 0
    assert analyzer.last_metadata["outcome"] == "accepted"


def test_invalid_or_low_confidence_response_falls_back_exactly_once():
    fallback = Fallback()
    response = response_for()
    response["answers"][0]["confidence"] = 0.2
    analyzer = OpenAIDecisionsAnalyzer(fallback, transport=lambda *_: response)

    result = analyzer.analyze("diagnose this outage", {})

    assert result.reasoning_notes == "fallback"
    assert fallback.calls == 1
    assert analyzer.last_metadata["outcome"] == "fallback"
    assert analyzer.last_metadata["fallback"] == "low_confidence"


def test_oversize_input_falls_back_without_transport_call():
    fallback = Fallback()
    calls = []
    analyzer = OpenAIDecisionsAnalyzer(
        fallback, input_character_limit=256,
        transport=lambda *args: calls.append(args) or response_for(),
    )

    analyzer.analyze("x" * 500, {})

    assert calls == []
    assert fallback.calls == 1
    assert analyzer.last_metadata["fallback"] == "input_limit"


def test_availability_circuit_opens_and_recovers_after_cooldown():
    now = [100.0]
    breaker = DecisionsCircuitBreaker(
        failure_threshold=2,
        cooldown_seconds=10,
        clock=lambda: now[0],
    )
    calls = []

    def transport(*_):
        calls.append(now[0])
        if len(calls) <= 2:
            raise TimeoutError("provider timed out")
        return response_for()

    fallback = Fallback()
    analyzer = OpenAIDecisionsAnalyzer(
        fallback,
        transport=transport,
        circuit_breaker=breaker,
    )

    analyzer.analyze("check edge availability", {})
    analyzer.analyze("check edge availability", {})
    analyzer.analyze("check edge availability", {})
    assert len(calls) == 2
    assert analyzer.last_metadata["fallback"] == "circuit_open"

    now[0] += 11
    analyzer.analyze("check edge availability", {})
    assert len(calls) == 3
    assert analyzer.last_metadata["outcome"] == "accepted"


def test_low_confidence_does_not_open_availability_circuit():
    breaker = DecisionsCircuitBreaker(failure_threshold=1, cooldown_seconds=30)
    calls = []
    response = response_for()
    response["answers"][0]["confidence"] = 0.2
    analyzer = OpenAIDecisionsAnalyzer(
        Fallback(),
        transport=lambda *_: calls.append(1) or response,
        circuit_breaker=breaker,
    )

    analyzer.analyze("check edge availability", {})
    analyzer.analyze("check edge availability", {})

    assert len(calls) == 2
    assert analyzer.last_metadata["fallback"] == "low_confidence"
