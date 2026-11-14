import pytest
import os
from utils.credentials_helper import get_credential, get_helper
from utils.llm_provider import LLMFactory
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_anthropic import ChatAnthropic
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings

# Initialize credentials
get_helper()

def test_determine_provider():
    assert LLMFactory._determine_provider("gpt-4o") == "openai"
    assert LLMFactory._determine_provider("claude-3-sonnet") == "anthropic"
    assert LLMFactory._determine_provider("gemini-1.5-pro") == "google_genai"
    assert LLMFactory._determine_provider("google-search-model") == "google_genai"
    assert LLMFactory._determine_provider("grok-beta") == "xai"
    assert LLMFactory._determine_provider("unknown-model") == "openai"

def test_get_llm_routing():
    # We can test that it returns the right class (without necessarily calling the API)
    # However, init_chat_model returns a proxy or the actual class depending on version
    
    gpt_model = LLMFactory.get_llm("gpt-4o")
    assert isinstance(gpt_model, ChatOpenAI)
    
    claude_model = LLMFactory.get_llm("claude-3-opus-20240229")
    assert isinstance(claude_model, ChatAnthropic)

    gemini_model = LLMFactory.get_llm("gemini-1.5-flash")
    assert isinstance(gemini_model, ChatGoogleGenerativeAI)

def test_kwargs_stripping():
    # Check that OpenAI specific args don't crash Anthropic
    try:
        claude_model = LLMFactory.get_llm("claude-3-sonnet", use_responses_api=True, reasoning={"effort": "high"})
        assert isinstance(claude_model, ChatAnthropic)
    except Exception as e:
        pytest.fail(f"LLMFactory failed to strip OpenAI args for Anthropic: {e}")

def test_openai_with_responses():
    model = LLMFactory.get_llm("gpt-4o", use_responses_api=True)
    assert isinstance(model, ChatOpenAI)
    # We can't easily check internal state without deep inspection, but it shouldn't error

def test_get_embeddings_routing():
    # OpenAI
    openai_emb = LLMFactory.get_embeddings("text-embedding-3-small")
    assert isinstance(openai_emb, OpenAIEmbeddings)
    
    # Google
    google_emb = LLMFactory.get_embeddings("models/embedding-001")
    assert isinstance(google_emb, GoogleGenerativeAIEmbeddings)

    # Default fallback to OpenAI
    default_emb = LLMFactory.get_embeddings("unknown-prefix-model")
    assert isinstance(default_emb, OpenAIEmbeddings)


def test_get_embeddings_key_resolution(monkeypatch):
    from utils.credentials_helper import get_helper
    helper = get_helper()
    helper._credentials["OPENAI_KEY"] = "sk-test-openai-embeddings-key"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_KEY", raising=False)

    openai_emb = LLMFactory.get_embeddings("text-embedding-3-small")
    assert isinstance(openai_emb, OpenAIEmbeddings)
    assert openai_emb.openai_api_key.get_secret_value() == "sk-test-openai-embeddings-key"


def test_google_gemini_thinking_level_mapping():
    # Freeform format
    m1 = LLMFactory.get_llm("google__gemini-3.5-flash__medium")
    assert isinstance(m1, ChatGoogleGenerativeAI)
    assert m1.thinking_level == "medium"
    assert "reasoning_effort" not in getattr(m1, "additional_kwargs", {})
    assert "reasoning_effort" not in getattr(m1, "model_kwargs", {})

    # Keyword argument reasoning_effort
    m2 = LLMFactory.get_llm("gemini-3-flash", reasoning_effort="low")
    assert isinstance(m2, ChatGoogleGenerativeAI)
    assert m2.thinking_level == "low"

    # Numeric budget mapping
    m3 = LLMFactory.get_llm("google__gemini-3.5-flash-lite__2048")
    assert isinstance(m3, ChatGoogleGenerativeAI)
    assert m3.thinking_budget == 2048


def test_anthropic_claude_effort_mapping():
    # Freeform format
    m1 = LLMFactory.get_llm("anthropic__claude-3-7-sonnet__high")
    assert isinstance(m1, ChatAnthropic)
    assert m1.effort == "high"
    assert "reasoning_effort" not in getattr(m1, "additional_kwargs", {})
    assert "reasoning_effort" not in getattr(m1, "model_kwargs", {})

    # Kwarg mapping
    m2 = LLMFactory.get_llm("claude-3-7-sonnet", reasoning_effort="medium")
    assert isinstance(m2, ChatAnthropic)
    assert m2.effort == "medium"


def test_xai_grok_reasoning_effort_mapping():
    from langchain_xai import ChatXAI
    # Freeform format
    m1 = LLMFactory.get_llm("xai__grok-3__high")
    assert isinstance(m1, ChatXAI)
    assert m1.reasoning_effort == "high"

    # Kwargs reasoning dict conversion
    m2 = LLMFactory.get_llm("grok-4.5", reasoning={"effort": "medium"})
    assert isinstance(m2, ChatXAI)
    assert m2.reasoning_effort == "medium"


def test_openai_reasoning_effort_mapping():
    # Freeform format
    m1 = LLMFactory.get_llm("openai__o3-mini__high")
    assert isinstance(m1, ChatOpenAI)
    assert m1.reasoning_effort == "high"


def test_redefined_named_models_mapping():
    # OpenAI Luna
    luna_m = LLMFactory.get_llm("gpt-5.6-luna-medium")
    assert isinstance(luna_m, ChatOpenAI)
    assert luna_m.model_name == "gpt-5.6-luna"
    assert luna_m.reasoning_effort == "medium"

    luna_low = LLMFactory.get_llm("gpt-5.6-luna-low")
    assert isinstance(luna_low, ChatOpenAI)
    assert luna_low.model_name == "gpt-5.6-luna"
    assert luna_low.reasoning_effort == "low"

    # OpenAI Sol & Terra
    sol_m = LLMFactory.get_llm("gpt-5.6-sol-medium")
    assert isinstance(sol_m, ChatOpenAI)
    assert sol_m.model_name == "gpt-5.6-sol"
    assert sol_m.reasoning_effort == "medium"

    terra_m = LLMFactory.get_llm("gpt-5.6-terra-medium")
    assert isinstance(terra_m, ChatOpenAI)
    assert terra_m.model_name == "gpt-5.6-terra"
    assert terra_m.reasoning_effort == "medium"

    # Claude Fable
    fable_m = LLMFactory.get_llm("claude-5-fable-medium")
    assert isinstance(fable_m, ChatAnthropic)
    assert fable_m.model == "claude-fable-5"
    assert fable_m.effort == "medium"

    # xAI Grok
    from langchain_xai import ChatXAI
    grok_m = LLMFactory.get_llm("grok-4.5-low")
    assert isinstance(grok_m, ChatXAI)
    assert grok_m.model == "grok-4.5"
    assert grok_m.reasoning_effort == "low"

    # Google Gemini
    gemini_m = LLMFactory.get_llm("gemini-3.5-flash-medium")
    assert isinstance(gemini_m, ChatGoogleGenerativeAI)
    assert gemini_m.model == "gemini-3.5-flash"
    assert gemini_m.thinking_level == "medium"


def test_double_underscore_dynamic_models():
    # OpenAI with __
    o_dyn = LLMFactory.get_llm("openai__gpt-5.6-luna__medium")
    assert isinstance(o_dyn, ChatOpenAI)
    assert o_dyn.model_name == "gpt-5.6-luna"
    assert o_dyn.reasoning_effort == "medium"

    # Google with __
    g_dyn = LLMFactory.get_llm("google__gemini-3.5-flash__medium")
    assert isinstance(g_dyn, ChatGoogleGenerativeAI)
    assert g_dyn.model == "gemini-3.5-flash"
    assert g_dyn.thinking_level == "medium"

    # Anthropic with __
    a_dyn = LLMFactory.get_llm("anthropic__claude-3-7-sonnet__high")
    assert isinstance(a_dyn, ChatAnthropic)
    assert a_dyn.model == "claude-3-7-sonnet"
    assert a_dyn.effort == "high"

    # xAI with __
    from langchain_xai import ChatXAI
    x_dyn = LLMFactory.get_llm("xai__grok-3__high")
    assert isinstance(x_dyn, ChatXAI)
    assert x_dyn.model == "grok-3"
    assert x_dyn.reasoning_effort == "high"


def test_openai_responses_api_payload_no_duplicate_effort():
    # Instantiating with named model and use_responses_api
    m1 = LLMFactory.get_llm("gpt-5.6-luna-medium", use_responses_api=True)
    assert isinstance(m1, ChatOpenAI)
    payload1 = m1._get_request_payload("hello")
    assert "reasoning_effort" not in payload1
    assert payload1["reasoning"] == {"effort": "medium"}

    # Instantiating with __ dynamic syntax and use_responses_api
    m2 = LLMFactory.get_llm("openai__gpt-5.6-luna__medium", use_responses_api=True)
    assert isinstance(m2, ChatOpenAI)
    payload2 = m2._get_request_payload("hello")
    assert "reasoning_effort" not in payload2
    assert payload2["reasoning"] == {"effort": "medium"}

    # Instantiating with raw kwargs reasoning dict and use_responses_api
    m3 = LLMFactory.get_llm("gpt-5.6-luna", use_responses_api=True, reasoning={"effort": "medium"})
    assert isinstance(m3, ChatOpenAI)
    payload3 = m3._get_request_payload("hello")
    assert "reasoning_effort" not in payload3
    assert payload3["reasoning"] == {"effort": "medium"}

