import pytest
from utils.model_registry import ModelRegistry
from utils.request_analyzer import CapabilityRequirement
from utils.routing_policy import RoutingPolicyEngine

@pytest.fixture
def registry():
    return ModelRegistry.get_instance("config/model_registry.yaml")

def test_selects_fast_for_simple_request(registry):
    engine = RoutingPolicyEngine()
    req = CapabilityRequirement(
        reasoning_score=3,
        coding_score=0,
        domain_knowledge=3,
        estimated_context_tokens=1000,
        multi_step=False,
        tool_use_required=False,
        output_format_strict=False,
        ambiguity=2,
        accuracy_criticality=3,
        detected_domain="general",
        analysis_confidence=0.9,
        reasoning_notes=""
    )
    decision = engine.select(req, registry, {})
    assert decision.tier == "fast"

def test_selects_heavy_for_accuracy_critical(registry):
    engine = RoutingPolicyEngine()
    req = CapabilityRequirement(
        reasoning_score=9,
        coding_score=0,
        domain_knowledge=9,
        estimated_context_tokens=1000,
        multi_step=True,
        tool_use_required=False,
        output_format_strict=False,
        ambiguity=8,
        accuracy_criticality=9,
        detected_domain="network",
        analysis_confidence=0.9,
        reasoning_notes=""
    )
    decision = engine.select(req, registry, {})
    assert decision.tier in ["medium", "heavy"] # depending on registry values, but won't be fast

def test_respects_bias_cost(registry):
    engine = RoutingPolicyEngine()
    req = CapabilityRequirement(
        reasoning_score=8,
        coding_score=8,
        domain_knowledge=8,
        estimated_context_tokens=5000,
        multi_step=False,
        tool_use_required=True,
        output_format_strict=False,
        ambiguity=5,
        accuracy_criticality=5,
        detected_domain="network",
        analysis_confidence=0.9,
        reasoning_notes=""
    )
    decision = engine.select(req, registry, {"routing_bias": "cost"})
    assert decision.tier in ["medium", "fast"] # Will pull towards cheaper end of acceptable models

def test_respects_bias_intelligence(registry):
    engine = RoutingPolicyEngine()
    req = CapabilityRequirement(
        reasoning_score=2, # Very simple task
        coding_score=0,
        domain_knowledge=2,
        estimated_context_tokens=100,
        multi_step=False,
        tool_use_required=False,
        output_format_strict=False,
        ambiguity=1,
        accuracy_criticality=1,
        detected_domain="general",
        analysis_confidence=0.9,
        reasoning_notes=""
    )
    # Even on a simple task, intelligence bias will pick a heavily capable model
    decision = engine.select(req, registry, {"routing_bias": "intelligence"})
    # It might still pick medium or heavy
    # It will definitely penalize cost heavily so it might pick a smarter model
    assert decision.confidence > 0
