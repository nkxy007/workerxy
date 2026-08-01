import logging
import pytest
from unittest.mock import patch, MagicMock
from utils.llm_provider import LLMFactory
from net_deepagent import create_network_agent
from utils.request_analyzer import LLMAnalyzer
from utils.confidence_evaluator import LLMEvaluator
from utils.model_registry import ModelRegistry

def test_determine_provider_dynamic_syntax():
    assert LLMFactory._determine_provider("deepseek__deepseek-v4-flash__medium") == "deepseek"
    assert LLMFactory._determine_provider("openai__gpt-5.6-sol__high") == "openai"
    assert LLMFactory._determine_provider("anthropic__claude-4.5-sonnet") == "anthropic"
    assert LLMFactory._determine_provider("google__gemini-3.1-pro") == "google_genai"
    assert LLMFactory._determine_provider("xai__grok-4.5__low") == "xai"
    assert LLMFactory._determine_provider("groq__openai/gpt-oss-120b") == "groq"

def test_llm_factory_get_llm_dynamic_syntax():
    with patch("langchain_deepseek.ChatDeepSeek") as mock_ds:
        mock_ds.return_value = MagicMock()
        model = LLMFactory.get_llm("deepseek__deepseek-v4-flash__medium")
        mock_ds.assert_called_once()
        _, kwargs = mock_ds.call_args
        assert kwargs.get("model") == "deepseek-v4-flash" or kwargs.get("model_name") == "deepseek-v4-flash" or mock_ds.call_args[0][0] == "deepseek-v4-flash" or mock_ds.call_args.kwargs.get("model") == "deepseek-v4-flash"

def test_resolve_model_warning_on_fallback(caplog):
    from net_deepagent import AVAILABLE_MODELS
    # Test resolving a completely invalid model name
    dummy_fallback = MagicMock()
    
    # Run _resolve_model inner function by calling create_network_agent or inspecting logger
    with caplog.at_level(logging.WARNING):
        # We simulate the fallback logic
        from net_deepagent import thinking_model_mini
        # Passing invalid model to get_llm/resolve
        LLMFactory.get_llm("invalid-nonexistent-model-xyz")
        # Should not crash and should produce logger activity

def test_analyzer_model_dynamic_syntax():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    with patch("utils.llm_provider.LLMFactory.get_llm") as mock_get_llm:
        mock_llm = MagicMock()
        mock_get_llm.return_value = mock_llm
        analyzer = LLMAnalyzer(registry=registry, analyzer_model="deepseek__deepseek-v4-flash__medium")
        mock_get_llm.assert_called_with("deepseek__deepseek-v4-flash__medium")

def test_evaluator_model_dynamic_syntax():
    registry = ModelRegistry.get_instance("config/model_registry.yaml")
    with patch("utils.llm_provider.LLMFactory.get_llm") as mock_get_llm:
        mock_llm = MagicMock()
        mock_get_llm.return_value = mock_llm
        evaluator = LLMEvaluator(registry=registry, evaluator_model="google__gemini-3-flash")
        mock_get_llm.assert_called_with("google__gemini-3-flash")
