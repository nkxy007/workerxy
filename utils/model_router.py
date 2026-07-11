import logging
from typing import List, Optional, Any
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import Field

from utils.model_registry import ModelRegistry
from utils.request_analyzer import HeuristicAnalyzer
from utils.routing_policy import RoutingPolicyEngine, RoutingDecision
from utils.routing_telemetry import RoutingTelemetry

logger = logging.getLogger("workerxy.router")

class RouterAwareLLM(BaseChatModel):
    """
    LangChain-compatible BaseChatModel wrapper that routes each _generate call
    through the ModelRouter. Zero changes required to agent or subagent code.
    """
    router: Any  # ModelRouter — using Any to avoid circular import in pydantic
    agent_name: str
    agent_context: dict = Field(default_factory=dict)

    class Config:
        arbitrary_types_allowed = True

    @property
    def _llm_type(self) -> str:
        return "router-aware-llm"

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request_text = self._extract_request(messages)

        logger.info(f"[ROUTER] Analyzing request for agent '{self.agent_name}'")
        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )

        logger.info(f"[ROUTER] Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}")

        selected_llm = decision.get_llm()
        result = selected_llm._generate(messages, stop=stop, **kwargs)

        # No escalation evaluator in Phase 1
        
        self.router.telemetry.log(decision=decision, result=result)
        return result

    async def _agenerate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request_text = self._extract_request(messages)
        logger.info(f"[ROUTER] Analyzing request for agent '{self.agent_name}'")
        
        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )
        
        logger.info(f"[ROUTER] Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}")

        selected_llm = decision.get_llm()
        result = await selected_llm._agenerate(messages, stop=stop, **kwargs)
        self.router.telemetry.log(decision=decision, result=result)
        return result

    def _extract_request(self, messages: List[BaseMessage]) -> str:
        for msg in reversed(messages):
            if hasattr(msg, "content") and msg.content:
                return str(msg.content)[:500]
        return ""


class ModelRouter:
    """
    Primary entry point. Coordinates all routing sub-components.
    """

    def __init__(
        self,
        registry: ModelRegistry,
        analyzer=None,
        policy=None,
        evaluator=None,
        telemetry=None,
        budget_tier: Optional[str] = None,
    ):
        self.registry = registry
        self.analyzer = analyzer or HeuristicAnalyzer()
        self.policy = policy or RoutingPolicyEngine()
        self.evaluator = evaluator
        self.telemetry = telemetry or RoutingTelemetry()
        self.budget_tier = budget_tier

    def route(
        self,
        request: str,
        agent_name: str,
        agent_context: dict,
        message_history: list,
    ) -> RoutingDecision:
        context = {
            "agent_name": agent_name,
            "history_tokens": len(str(message_history)) // 4,
            **agent_context,
        }
        requirements = self.analyzer.analyze(request, context)
        decision = self.policy.select(
            requirements=requirements,
            registry=self.registry,
            agent_context=agent_context,
            budget_override=self.budget_tier,
        )
        return decision

    def escalate_and_retry(
        self,
        messages,
        current_decision: RoutingDecision,
        eval_result,
        kwargs: dict,
        max_escalations: int = 2,
    ):
        # Implementation in Phase 3
        return None

    def get_router_aware_llm(self, agent_name: str, agent_context: dict = None) -> RouterAwareLLM:
        if agent_context is None:
            agent_context = {}
        return RouterAwareLLM(
            router=self,
            agent_name=agent_name,
            agent_context=agent_context,
        )
