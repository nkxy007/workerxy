import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from utils.model_registry import ModelRegistry
from utils.model_router import (
    ModelRouter,
    _routing_model_tracker,
    _track_routing_decision,
    start_router_model_tracking,
    stop_router_model_tracking,
)
from utils.routing_policy import RoutingDecision
from utils.request_analyzer import CapabilityRequirement

@pytest.fixture
def registry():
    return ModelRegistry.get_instance("config/model_registry.yaml")

def test_router_returns_routing_decision(registry):
    router = ModelRouter(registry=registry)
    decision = router.route(
        request="Just say hello",
        agent_name="test_agent",
        agent_context={},
        message_history=[]
    )
    assert decision is not None
    assert decision.model_name != ""


def test_router_strategy_defaults_preserve_existing_behavior(registry):
    assert ModelRouter(registry=registry).analyzer_strategy == "existing_heuristic"
    assert ModelRouter(registry=registry, intelligent_analyzer=True).analyzer_strategy == "existing_llm"


def test_router_constructs_openai_decisions_with_existing_fallback(registry):
    router = ModelRouter(
        registry=registry,
        analyzer_strategy="openai_decisions",
        decisions_options={
            "transport": lambda *_: {},
            "fallback_strategy": "existing_heuristic",
        },
    )
    assert router.analyzer_strategy == "openai_decisions"
    assert router.analyzer.__class__.__name__ == "OpenAIDecisionsAnalyzer"


def test_router_tracker_retains_only_bounded_decisions_audit_metadata():
    token = start_router_model_tracking()
    decision = RoutingDecision(
        model_name="gemini-3-flash",
        tier="fast",
        reason="Cost-optimized capable model",
        confidence=0.9,
        routing_metadata={
            "analyzer": {
                "strategy": "openai_decisions",
                "contract_version": "workerxy-routing-v1",
                "model": "gpt-6-luna",
                "outcome": "accepted",
                "fallback": None,
                "latency_ms": 123,
                "answers": [{"name": "requires_vision", "probability": 0.02}],
                "usage": {"input_tokens": 42},
                "raw_provider_response": "must never be persisted",
            },
            "operator_request": "must never be persisted",
        },
    )

    _track_routing_decision(decision)
    selections = stop_router_model_tracking(token)

    assert isinstance(selections, list)
    assert selections.routing_decisions[0]["selected_model"] == "gemini-3-flash"
    analyzer = selections.routing_decisions[0]["analyzer"]
    assert analyzer["outcome"] == "accepted"
    assert "raw_provider_response" not in analyzer
    assert "operator_request" not in selections.routing_decisions[0]


class CountingAnalyzer:
    def __init__(self, outcome="accepted"):
        self.calls = []
        self.outcome = outcome
        self.last_metadata = {}

    def analyze(self, message, context):
        self.calls.append(message)
        self.last_metadata = {
            "strategy": "openai_decisions",
            "contract_version": "workerxy-routing-v1",
            "model": "gpt-6-luna",
            "outcome": self.outcome,
            "fallback": "timeout" if self.outcome == "fallback" else None,
            "latency_ms": 20,
            "answers": [],
            "usage": {},
        }
        return CapabilityRequirement(1, 0, 3, 10, False, True, False, 1, 2, "network", 0.9, "test")


@pytest.mark.parametrize("outcome", ["accepted", "fallback"])
def test_openai_decisions_runs_once_per_operator_turn_and_reuses_requirements(registry, outcome):
    analyzer = CountingAnalyzer(outcome)
    router = ModelRouter(registry=registry, analyzer=analyzer, analyzer_strategy="openai_decisions")
    token = start_router_model_tracking("check availability of 8.8.8.8")
    try:
        first = router.route(
            request="tool output must not leave WorkerXY",
            agent_name="main_agent",
            agent_context={"routing_bias": "cost"},
            message_history=[HumanMessage(content="check availability of 8.8.8.8")],
        )
        second = router.route(
            request="SECRET TOOL RESULT",
            agent_name="main_agent",
            agent_context={"routing_bias": "cost"},
            message_history=[
                HumanMessage(content="check availability of 8.8.8.8"),
                ToolMessage(content="SECRET TOOL RESULT", tool_call_id="tool-1"),
            ],
        )
        _track_routing_decision(first)
        _track_routing_decision(second)
        tracked = _routing_model_tracker.get()
        assert tracked.decisions_calls == 1
        assert len(tracked.routing_decisions) == 1
    finally:
        stop_router_model_tracking(token)

    assert analyzer.calls == ["check availability of 8.8.8.8"]
    assert first.routing_metadata["analyzer"]["outcome"] == outcome
    assert second.routing_metadata["analyzer_reused"]["source"] == "operator_turn_cache"


def test_request_extraction_never_uses_tool_output_without_turn_binding(registry):
    router = ModelRouter(registry=registry)
    llm = router.get_router_aware_llm("main_agent")
    messages = [
        HumanMessage(content="original operator request"),
        ToolMessage(content="sensitive tool output", tool_call_id="tool-1"),
    ]
    assert llm._extract_request(messages) == "original operator request"
    token = start_router_model_tracking("")
    try:
        assert llm._extract_request(messages) == "original operator request"
    finally:
        stop_router_model_tracking(token)


def test_existing_analyzers_are_not_cached_by_decisions_turn_budget(registry):
    analyzer = CountingAnalyzer()
    router = ModelRouter(registry=registry, analyzer=analyzer, analyzer_strategy="existing_heuristic")
    token = start_router_model_tracking("operator request")
    try:
        for request in ("first local analysis", "second local analysis"):
            router.route(request=request, agent_name="main_agent", agent_context={}, message_history=[])
    finally:
        stop_router_model_tracking(token)
    assert analyzer.calls == ["first local analysis", "second local analysis"]

def test_router_aware_llm_is_langchain_compatible(registry):
    router = ModelRouter(registry=registry)
    llm = router.get_router_aware_llm("test_agent")
    assert hasattr(llm, "_generate")
    assert hasattr(llm, "_agenerate")

def test_escalation_triggers_retry(registry):
    from utils.confidence_evaluator import HeuristicEvaluator, EvaluationResult
    from langchain_core.messages import HumanMessage
    
    class MockLLM:
        def _generate(self, messages, stop=None, **kwargs):
            from langchain_core.outputs import ChatResult, ChatGeneration
            from langchain_core.messages import AIMessage
            # Return an uncertain response to trigger escalation
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="I'm not sure. I don't know."))])
            
    router = ModelRouter(registry=registry, evaluator=HeuristicEvaluator())
    # Monkey-patch get_concrete_llm to return MockLLM
    llm = router.get_router_aware_llm("test_agent")
    
    # We will test `_prepare_escalation` manually to ensure it upgrades tier
    from utils.routing_policy import RoutingDecision
    decision = RoutingDecision(model_name="mock", tier="fast", reason="mock", confidence=1.0)
    eval_res = EvaluationResult(quality_score=0.4, escalation_required=True, reason="uncertain")
    
    new_dec, next_llm = router._prepare_escalation(decision, eval_res, llm)
    assert new_dec is not None
    assert new_dec.tier == "medium"
    assert new_dec.reason.startswith("Escalated from fast due to low confidence")
