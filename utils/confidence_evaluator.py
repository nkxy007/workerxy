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
        
        # Immediate fail for high uncertainty
        if uncertainty_count >= 2:
            return EvaluationResult(
                quality_score=0.40,
                escalation_required=True,
                reason=f"Response contains {uncertainty_count} uncertainty signals"
            )

        # Very short response to complex request
        request_words = len(request.split())
        response_words = len(response.split())
        if request_words > 20 and response_words < 30:
            return EvaluationResult(
                quality_score=0.50,
                escalation_required=True,
                reason="Response unusually short for request complexity"
            )

        return EvaluationResult(
            quality_score=0.90,
            escalation_required=False,
            reason="Response passed heuristic quality checks"
        )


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
        if evaluator_model:
            model_entry = registry.get_model(evaluator_model)
            if not model_entry:
                logger.warning(f"[ROUTER] Evaluator model {evaluator_model} not found, falling back to fast tier default.")
                model_entry = registry.get_models_by_tier("fast")[0]
        else:
            model_entry = registry.get_models_by_tier("fast")[0]

        self._llm = model_entry.get_llm().with_structured_output(EvaluationResult)
        self._fallback = HeuristicEvaluator()
        self._model_name = model_entry.name

    def evaluate(self, request: str, response: str, current_tier: str) -> EvaluationResult:
        try:
            logger.debug(f"[ROUTER] Using {self._model_name} to evaluate response quality...")
            result = self._llm.invoke([
                SystemMessage(content=self.SYSTEM_PROMPT),
                HumanMessage(content=f"Request:\n{request}\n\nResponse:\n{response}")
            ])
            # Ensure proper typing since LLMs can sometimes output stringly typed booleans
            result.quality_score = float(result.quality_score)
            result.escalation_required = bool(result.escalation_required) or (result.quality_score < 0.60)
            return result
        except Exception as e:
            logger.warning(f"[ROUTER] LLMEvaluator failed: {e}. Falling back to HeuristicEvaluator.")
            return self._fallback.evaluate(request, response, current_tier)
