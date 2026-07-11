import pytest
from utils.request_analyzer import HeuristicAnalyzer

def test_heuristic_detects_heavy_reasoning():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("analyze the root cause of this complex incident", {})
    assert req.reasoning_score >= 7

def test_heuristic_detects_tool_required():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("check the status of the router", {})
    assert req.tool_use_required is True

def test_heuristic_detects_coding():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("write a python script to parse config", {})
    assert req.coding_score >= 4
    assert req.detected_domain == "coding"

def test_heuristic_network_domain():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("why is the bgp session down on the lan switch?", {})
    assert req.detected_domain == "network"

from unittest.mock import MagicMock
from utils.request_analyzer import LLMAnalyzer, CapabilityRequirement
from utils.model_registry import ModelRegistry

class DummyLLM:
    def with_structured_output(self, schema):
        self.schema = schema
        return self
        
    def invoke(self, messages):
        return CapabilityRequirement(
            reasoning_score=9,
            coding_score=2,
            domain_knowledge=8,
            estimated_context_tokens=100,
            multi_step=True,
            tool_use_required=False,
            output_format_strict=False,
            ambiguity=2,
            accuracy_criticality=9,
            detected_domain="network",
            analysis_confidence=0.95,
            reasoning_notes="Mocked LLM analysis"
        )

def test_llm_analyzer_success(monkeypatch):
    # Mock registry
    mock_registry = MagicMock(spec=ModelRegistry)
    mock_entry = MagicMock()
    mock_entry.get_llm.return_value = DummyLLM()
    mock_entry.name = "mock-model"
    mock_registry.get_models_by_tier.return_value = [mock_entry]

    analyzer = LLMAnalyzer(registry=mock_registry)
    req = analyzer.analyze("design a complex BGP architecture", {"history_tokens": 50})
    
    assert req.reasoning_score == 9
    assert req.detected_domain == "network"
    assert req.analysis_confidence == 0.9

def test_llm_analyzer_fallback_on_error(monkeypatch):
    class ErrorLLM:
        def with_structured_output(self, schema):
            return self
        def invoke(self, messages):
            raise ValueError("API error")
            
    mock_registry = MagicMock(spec=ModelRegistry)
    mock_entry = MagicMock()
    mock_entry.get_llm.return_value = ErrorLLM()
    mock_entry.name = "mock-model-error"
    mock_registry.get_models_by_tier.return_value = [mock_entry]

    analyzer = LLMAnalyzer(registry=mock_registry)
    
    # Should fallback to heuristic
    req = analyzer.analyze("check the status of the router", {})
    assert req.tool_use_required is True
    assert req.analysis_confidence == 0.7  # specific to heuristic
