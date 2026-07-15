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

from contextvars import ContextVar, Token
from typing import Optional as _Opt

logger = setup_logger("workerxy.router")

# ---------------------------------------------------------------------------
# Per-request tracker for dynamically selected models.
# agent_service (or any caller) sets this before a run via:
#   token = start_router_model_tracking()
# and reads + clears it after via:
#   models = stop_router_model_tracking(token)
# RouterAwareLLM._generate / _agenerate append to this list on every call.
# ---------------------------------------------------------------------------
_routing_model_tracker: ContextVar[_Opt[list]] = ContextVar(
    "routing_model_tracker", default=None
)


def start_router_model_tracking() -> Token:
    """Start tracking dynamically selected models for the current async context."""
    return _routing_model_tracker.set([])


def stop_router_model_tracking(token: Token) -> list:
    """Return the list of models selected and reset the tracker."""
    models = _routing_model_tracker.get() or []
    _routing_model_tracker.reset(token)
    return models


def _track_model(model_name: str) -> None:
    tracker = _routing_model_tracker.get()
    if tracker is not None and model_name not in tracker:
        tracker.append(model_name)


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
        
        # IMPORTANT: bind_tools() returns a RunnableBinding, not a raw ChatModel.
        # Calling ._generate() on a RunnableBinding does NOT properly serialize tools
        # into the API request. We must use .invoke() which routes through the binding
        # correctly and ensures tool specs are included in the API call.
        from langchain_core.outputs import ChatGeneration
        response = selected_llm.invoke(messages, stop=stop, **kwargs)
        
        # Track the selected model for telemetry (ContextVar-based, no state mutation)
        _track_model(decision.model_name)
        
        result = ChatResult(generations=[ChatGeneration(message=response)])
        
        if self.router.evaluator and result.generations:
            msg = result.generations[0].message
            # Only evaluate final text responses — skip intermediate tool-call steps
            has_tool_calls = bool(getattr(msg, 'tool_calls', None))
            # Flatten list content (e.g. Gemini multi-part) to a string
            raw_content = msg.content
            if isinstance(raw_content, list):
                content = " ".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in raw_content)
            elif isinstance(raw_content, str):
                content = raw_content
            else:
                content = ""

            if has_tool_calls:
                logger.debug(f"[EVALUATOR] Skipping evaluation — response is a tool-call step (not a final answer)")
            elif not content.strip():
                logger.debug(f"[EVALUATOR] Skipping evaluation — response has no text content")
            else:
                eval_result = self.router.evaluator.evaluate(request_text, content, decision.tier)
                if eval_result.escalation_required:
                    escalated_result = self.router.escalate_and_retry(
                        messages=messages,
                        current_decision=decision,
                        eval_result=eval_result,
                        router_aware_llm=self,
                        stop=stop,
                        kwargs=kwargs
                    )
                    if escalated_result:
                        result = escalated_result
                        self.router.telemetry.log(decision=decision, result=result, escalated=True)
                        return result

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
        
        from langchain_core.outputs import ChatGeneration
        response = await selected_llm.ainvoke(messages, stop=stop, **kwargs)
        
        # Track the selected model for telemetry (ContextVar-based, no state mutation)
        _track_model(decision.model_name)
        
        result = ChatResult(generations=[ChatGeneration(message=response)])
        
        if self.router.evaluator and result.generations:
            msg = result.generations[0].message
            has_tool_calls = bool(getattr(msg, 'tool_calls', None))
            raw_content = msg.content
            if isinstance(raw_content, list):
                content = " ".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in raw_content)
            elif isinstance(raw_content, str):
                content = raw_content
            else:
                content = ""

            if has_tool_calls:
                logger.debug(f"[EVALUATOR] Skipping evaluation — response is a tool-call step (not a final answer)")
            elif not content.strip():
                logger.debug(f"[EVALUATOR] Skipping evaluation — response has no text content")
            else:
                eval_result = self.router.evaluator.evaluate(request_text, content, decision.tier)
                if eval_result.escalation_required:
                    escalated_result = await self.router.aescalate_and_retry(
                        messages=messages,
                        current_decision=decision,
                        eval_result=eval_result,
                        router_aware_llm=self,
                        stop=stop,
                        kwargs=kwargs
                    )
                    if escalated_result:
                        result = escalated_result
                        self.router.telemetry.log(decision=decision, result=result, escalated=True)
                        return result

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
        intelligent_evaluator: bool = False,
        evaluator_model: Optional[str] = None,
        history_feedback: bool = False,
    ):
        self.registry = registry
        if analyzer:
            self.analyzer = analyzer
        elif intelligent_analyzer:
            from utils.request_analyzer import LLMAnalyzer
            self.analyzer = LLMAnalyzer(registry=registry, analyzer_model=analyzer_model)
        else:
            self.analyzer = HeuristicAnalyzer()
            
        self.policy = policy or RoutingPolicyEngine(history_enabled=history_feedback)
        
        if evaluator:
            self.evaluator = evaluator
        elif intelligent_evaluator:
            from utils.confidence_evaluator import LLMEvaluator
            self.evaluator = LLMEvaluator(registry=registry, evaluator_model=evaluator_model)
        else:
            from utils.confidence_evaluator import HeuristicEvaluator
            self.evaluator = HeuristicEvaluator()
            
        self.telemetry = telemetry or RoutingTelemetry(history_enabled=history_feedback)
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

    def _prepare_escalation(
        self, 
        current_decision: RoutingDecision, 
        eval_result, 
        router_aware_llm
    ):
        current_tier = current_decision.tier
        tier_progression = {"fast": "medium", "medium": "heavy", "heavy": "heavy"}
        
        next_tier = tier_progression.get(current_tier, "heavy")
        if current_tier == "heavy":
            logger.info(f"[ROUTER] Evaluator flagged low confidence ({eval_result.quality_score:.2f}) but already at max tier. Returning best attempt.")
            return None, None

        logger.warning(f"[ROUTER] 🚨 Escalation triggered! Quality score {eval_result.quality_score:.2f} < 0.60. Upgrading {current_tier} -> {next_tier}. Reason: {eval_result.reason}")
        print(f"\n[ROUTER] 🚨 Escalation triggered! Upgrading {current_tier} -> {next_tier}. Reason: {eval_result.reason}")

        from utils.request_analyzer import CapabilityRequirement
        new_decision = self.policy.select(
            requirements=CapabilityRequirement(
                reasoning_score=10, 
                coding_score=10, 
                domain_knowledge=10, 
                estimated_context_tokens=1000,
                multi_step=True,
                tool_use_required=True,
                output_format_strict=False,
                ambiguity=5,
                accuracy_criticality=5,
                detected_domain="general",
                analysis_confidence=1.0,
                reasoning_notes="Force heavy tier"
            ),
            registry=self.registry,
            agent_context=router_aware_llm.agent_context,
            budget_override=next_tier
        )
        
        new_decision.tier = next_tier
        new_decision.reason = f"Escalated from {current_tier} due to low confidence ({eval_result.quality_score:.2f})"
        
        selected_llm = router_aware_llm._get_concrete_llm(new_decision)
        return new_decision, selected_llm

    def escalate_and_retry(
        self,
        messages,
        current_decision: RoutingDecision,
        eval_result,
        router_aware_llm,
        stop: Optional[List[str]] = None,
        kwargs: dict = None,
    ):
        if kwargs is None: kwargs = {}
        new_decision, selected_llm = self._prepare_escalation(current_decision, eval_result, router_aware_llm)
        if not selected_llm:
            return None
            
        print(f"[ROUTER] ✅ Escalated model: {new_decision.model_name} (tier: {new_decision.tier})\n")
        logger.info(f"[ROUTER] Escalated model: {new_decision.model_name} (tier: {new_decision.tier})")
        
        from langchain_core.outputs import ChatGeneration
        response = selected_llm.invoke(messages, stop=stop, **kwargs)
        result = ChatResult(generations=[ChatGeneration(message=response)])
        current_decision.model_name = new_decision.model_name
        current_decision.tier = new_decision.tier
        current_decision.reason = new_decision.reason
        return result

    async def aescalate_and_retry(
        self,
        messages,
        current_decision: RoutingDecision,
        eval_result,
        router_aware_llm,
        stop: Optional[List[str]] = None,
        kwargs: dict = None,
    ):
        if kwargs is None: kwargs = {}
        new_decision, selected_llm = self._prepare_escalation(current_decision, eval_result, router_aware_llm)
        if not selected_llm:
            return None
            
        print(f"[ROUTER] ✅ Escalated model: {new_decision.model_name} (tier: {new_decision.tier})\n")
        logger.info(f"[ROUTER] Escalated model: {new_decision.model_name} (tier: {new_decision.tier})")
        
        from langchain_core.outputs import ChatGeneration
        response = await selected_llm.ainvoke(messages, stop=stop, **kwargs)
        result = ChatResult(generations=[ChatGeneration(message=response)])
        current_decision.model_name = new_decision.model_name
        current_decision.tier = new_decision.tier
        current_decision.reason = new_decision.reason
        return result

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
