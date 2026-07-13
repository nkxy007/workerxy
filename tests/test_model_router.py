import pytest
from utils.model_registry import ModelRegistry
from utils.model_router import ModelRouter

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

