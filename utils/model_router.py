import logging
from typing import List, Optional, Any, Sequence, Callable
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import Field, ConfigDict

from utils.model_registry import ModelRegistry
from utils.request_analyzer import HeuristicAnalyzer
from utils.routing_policy import RoutingPolicyEngine, RoutingDecision
from utils.routing_telemetry import RoutingTelemetry
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router")


class RouterAwareLLM(BaseChatModel):
    """
    LangChain-compatible BaseChatModel wrapper that routes each _generate call
    through the ModelRouter. Zero changes required to agent or subagent code.

    Critical: implements bind_tools() as a transparent proxy so deepagents can
    bind tools at startup. The tools are stored and re-applied to whichever
    concrete LLM the router selects at call time.
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    router: Any  # ModelRouter — using Any to avoid circular import in pydantic
    agent_name: str
    agent_context: dict = Field(default_factory=dict)
    # Stored bound tools + kwargs from bind_tools() calls
    _bound_tools: List[Any] = []
    _bind_kwargs: dict = {}

    @property
    def _llm_type(self) -> str:
        return "router-aware-llm"

    def bind_tools(
        self,
        tools: Sequence,
        *,
        tool_choice: Optional[str] = None,
        **kwargs: Any,
    ) -> "RouterAwareLLM":
        """
        Intercept bind_tools from deepagents. We store the tools and kwargs
        so we can apply them to the actually-selected model at call time.
        Returns self so the framework can chain calls normally.
        """
        logger.info(f"[ROUTER] bind_tools called for '{self.agent_name}' with {len(tools)} tools")
        cloned = self.model_copy()
        object.__setattr__(cloned, '_bound_tools', list(tools))
        object.__setattr__(cloned, '_bind_kwargs', {**kwargs, **({"tool_choice": tool_choice} if tool_choice else {})})
        return cloned

    def _get_concrete_llm(self, decision: RoutingDecision) -> Any:
        """Get the selected LLM and apply stored tool bindings if any."""
        llm = decision.get_llm()
        if self._bound_tools:
            try:
                llm = llm.bind_tools(self._bound_tools, **self._bind_kwargs)
                logger.info(f"[ROUTER] Applied {len(self._bound_tools)} tools to {decision.model_name}")
            except Exception as e:
                logger.warning(f"[ROUTER] bind_tools failed on {decision.model_name}: {e} — using model without tool binding")
        return llm

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request_text = self._extract_request(messages)

        print(f"\n[ROUTER] ⚙ Analyzing request for agent '{self.agent_name}'")
        logger.info(f"[ROUTER] Analyzing request for agent '{self.agent_name}'")
        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )

        print(f"[ROUTER] ✅ Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}\n")
        logger.info(f"[ROUTER] Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}")

        selected_llm = self._get_concrete_llm(decision)
        result = selected_llm._generate(messages, stop=stop, **kwargs)
        self.router.telemetry.log(decision=decision, result=result)
        return result

    async def _agenerate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request_text = self._extract_request(messages)
        print(f"\n[ROUTER] ⚙ Analyzing request for agent '{self.agent_name}'")
        logger.info(f"[ROUTER] Analyzing request for agent '{self.agent_name}'")

        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )

        print(f"[ROUTER] ✅ Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}\n")
        logger.info(f"[ROUTER] Selected model: {decision.model_name} (tier: {decision.tier}) - Reason: {decision.reason}")

        selected_llm = self._get_concrete_llm(decision)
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
        intelligent_analyzer: bool = False,
        analyzer_model: Optional[str] = None,
    ):
        self.registry = registry
        if analyzer:
            self.analyzer = analyzer
        elif intelligent_analyzer:
            from utils.request_analyzer import LLMAnalyzer
            self.analyzer = LLMAnalyzer(registry=registry, analyzer_model=analyzer_model)
        else:
            self.analyzer = HeuristicAnalyzer()
            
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
        llm = RouterAwareLLM(
            router=self,
            agent_name=agent_name,
            agent_context=agent_context,
        )
        object.__setattr__(llm, '_bound_tools', [])
        object.__setattr__(llm, '_bind_kwargs', {})
        return llm
