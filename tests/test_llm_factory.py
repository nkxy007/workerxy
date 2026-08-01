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

