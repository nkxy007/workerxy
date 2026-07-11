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
