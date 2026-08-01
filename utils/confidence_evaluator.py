from dataclasses import dataclass
from typing import Optional
from langchain_core.messages import SystemMessage, HumanMessage
from utils.model_registry import ModelRegistry
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router.evaluator")

@dataclass
class EvaluationResult:
    quality_score: float        # 0.0-1.0
    escalation_required: bool
    reason: str
    suggested_next_tier: Optional[str] = None


class HeuristicEvaluator:
    """
    Phase 1: Heuristic evaluation (zero LLM calls).
    """

    UNCERTAINTY_SIGNALS = [
        "i'm not sure", "i don't know", "cannot confirm",
        "you may want to verify", "please check", "i think",
        "might be", "could be", "possibly", "unclear to me",
        "i am an ai", "as an ai", "i cannot"
    ]
    QUALITY_THRESHOLD = 0.60

    def evaluate(
        self,
        request: str,
        response: str,
        current_tier: str,
    ) -> EvaluationResult:

        response_lower = response.lower()
        uncertainty_count = sum(
            1 for signal in self.UNCERTAINTY_SIGNALS
            if signal in response_lower
        )
        
        logger.debug(f"[EVALUATOR] HeuristicEvaluator running. tier={current_tier}, uncertainty_signals={uncertainty_count}, response_words={len(response.split())}, request_words={len(request.split())}")

        # Immediate fail for high uncertainty
        if uncertainty_count >= 2:
            result = EvaluationResult(
                quality_score=0.40,
                escalation_required=True,
                reason=f"Response contains {uncertainty_count} uncertainty signals"
            )
            logger.info(f"[EVALUATOR] 🚨 Low confidence detected (score=0.40): {result.reason}")
            return result

        # Very short response to complex request
        request_words = len(request.split())
        response_words = len(response.split())
        if request_words > 20 and response_words < 30:
            result = EvaluationResult(
                quality_score=0.50,
                escalation_required=True,
                reason="Response unusually short for request complexity"
            )
            logger.info(f"[EVALUATOR] 🚨 Low confidence detected (score=0.50): {result.reason}")
            return result

        result = EvaluationResult(
            quality_score=0.90,
            escalation_required=False,
            reason="Response passed heuristic quality checks"
        )
        logger.debug(f"[EVALUATOR] ✅ Response passed heuristic checks (score=0.90)")
        return result


class LLMEvaluator:
    """
    Phase 3: LLM self-evaluation using cheapest fast model.
    """
    SYSTEM_PROMPT = """You are an AI response quality evaluator.
Read the user's request and the AI's response. Evaluate the confidence, certainty, and completeness of the response.
Return a JSON with exactly these fields:
quality_score (float 0.0 to 1.0, where 1.0 is a highly confident and complete answer, and <0.6 means the AI is unsure or failed to answer).
escalation_required (bool, true if quality_score < 0.60).
reason (string explaining why).
Respond only with valid JSON, no markdown."""

    def __init__(self, registry: ModelRegistry, evaluator_model: Optional[str] = None):
        from utils.llm_provider import LLMFactory
        llm_instance = None
        model_name = None

        if evaluator_model:
            model_entry = registry.get_model(evaluator_model)
            if model_entry:
                llm_instance = model_entry.get_llm()
                model_name = model_entry.name
            elif "__" in evaluator_model or evaluator_model.startswith(("airgap", "ollama", "proxied-", "cerebras_")):
                try:
                    llm_instance = LLMFactory.get_llm(evaluator_model)
                    model_name = evaluator_model
                except Exception as e:
                    logger.warning(f"[ROUTER] Dynamic resolution for evaluator model '{evaluator_model}' failed: {e}")

        if not llm_instance:
            if evaluator_model:
                logger.warning(f"[ROUTER] Evaluator model {evaluator_model} not found in registry, falling back to fast tier default.")
            model_entry = registry.get_models_by_tier("fast")[0]
            llm_instance = model_entry.get_llm()
            model_name = model_entry.name

        self._llm = llm_instance.with_structured_output(EvaluationResult)
        self._fallback = HeuristicEvaluator()
        self._model_name = model_name

    def evaluate(self, request: str, response: str, current_tier: str) -> EvaluationResult:
        try:
            logger.info(f"[ROUTER] Using {self._model_name} to evaluate response quality...")
            result = self._llm.invoke([
                SystemMessage(content=self.SYSTEM_PROMPT),
                HumanMessage(content=f"Request:\n{request}\n\nResponse:\n{response}")
            ])
            if isinstance(result, dict):
                result = EvaluationResult(
                    quality_score=float(result.get("quality_score", 1.0)),
                    escalation_required=bool(result.get("escalation_required", False)) or float(result.get("quality_score", 1.0)) < 0.60,
                    reason=result.get("reason", "LLM Evaluation completed"),
                    suggested_next_tier=result.get("suggested_next_tier", None)
                )
            else:
                # Ensure proper typing since LLMs can sometimes output stringly typed booleans
                result.quality_score = float(result.quality_score)
                result.escalation_required = bool(result.escalation_required) or (result.quality_score < 0.60)
            logger.info(f"[EVALUATOR] Evaluated response quality: {result.quality_score}")
            logger.info(f"[EVALUATOR] Escalation required: {result.escalation_required}")
            logger.info(f"[EVALUATOR] Reason: {result.reason}")
            return result
        except Exception as e:
            logger.warning(f"[EVALUATOR] LLMEvaluator failed: {e}. Falling back to HeuristicEvaluator.")
            return self._fallback.evaluate(request, response, current_tier)
