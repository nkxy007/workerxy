import pytest
from utils.confidence_evaluator import HeuristicEvaluator, LLMEvaluator, EvaluationResult

def test_heuristic_evaluator_confident():
    evaluator = HeuristicEvaluator()
    result = evaluator.evaluate(
        request="What is the capital of France?",
        response="The capital of France is Paris. It is a large city with a rich history.",
        current_tier="fast"
    )
    assert result.quality_score == 0.90
    assert result.escalation_required is False

def test_heuristic_evaluator_uncertain():
    evaluator = HeuristicEvaluator()
    result = evaluator.evaluate(
        request="Can you debug this complex multithreaded issue?",
        response="I'm not sure. I don't know the exact cause of this race condition. You may want to verify it.",
        current_tier="fast"
    )
    assert result.quality_score == 0.40
    assert result.escalation_required is True

def test_heuristic_evaluator_too_short():
    evaluator = HeuristicEvaluator()
    request = "Please explain in detail the causes of the French Revolution, the key figures involved, and the long-term impacts on European politics."
    result = evaluator.evaluate(
        request=request,
        response="It was caused by inequality.",
        current_tier="medium"
    )
    assert result.quality_score == 0.50
    assert result.escalation_required is True
