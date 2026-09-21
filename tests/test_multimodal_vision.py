"""
Tests for Multimodal & Vision Model Integration
"""

import os
from unittest.mock import MagicMock, patch
import pytest

from utils.ai_helper import AIHelper
from utils.model_registry import ModelRegistry
from services.agent_service import AgentService
from tools_helpers.diagram_reader.image_tool import DiagramInterpretorTool, DiagramSupervisorTool


@pytest.fixture(autouse=True)
def reset_registry():
    ModelRegistry.reset_instance()
    yield
    ModelRegistry.reset_instance()


def test_model_registry_vision_models():
    reg = ModelRegistry.get_instance("config/model_registry.yaml")
    vision_models = reg.get_vision_models()
    model_names = [m.name for m in vision_models]

    assert "gemini-3.5-flash" in model_names
    assert "deepseek-v4-flash-vision" in model_names
    assert "cerebras-gemini" in model_names
    assert "gemini-3.1-pro" in model_names
    assert "claude-4.6-sonnet" in model_names
    assert "gpt-5.4" in model_names

    ds_entry = reg.get_model("deepseek-v4-flash-vision")
    assert ds_entry is not None
    assert ds_entry.capabilities.vision == 9
    assert ds_entry.provider == "deepseek"

    cg_entry = reg.get_model("cerebras-gemini")
    assert cg_entry is not None
    assert cg_entry.capabilities.vision == 9
    assert cg_entry.provider == "cerebras"


def test_ai_helper_resolution_gemini():
    helper = AIHelper(key="test-gemini-key", model="gemini-3.5-flash")
    assert helper.provider == "google_genai"
    assert "gemini" in helper.exact_model
    assert helper.key == "test-gemini-key"


def test_ai_helper_uses_selected_provider_credential_when_key_is_not_forced():
    def credential(name, default=None):
        return {"GEMINI_KEY": "gemini-provider-key", "OPENAI_KEY": "openai-provider-key"}.get(name, default)

    with patch("utils.credentials_helper.get_credential", side_effect=credential):
        helper = AIHelper(model="gemini-3.5-flash")

    assert helper.provider == "google_genai"
    assert helper.key == "gemini-provider-key"


def test_ai_helper_resolution_deepseek():
    helper = AIHelper(key="test-deepseek-key", model="deepseek-v4-flash-vision")
    assert helper.provider == "deepseek"
    assert helper.exact_model == "deepseek-v4-flash-vision-exp"
    assert helper.key == "test-deepseek-key"
    assert "deepseek.com" in str(helper.client.base_url)


def test_ai_helper_resolution_cerebras():
    helper = AIHelper(key="test-cerebras-key", model="cerebras-gemini")
    assert helper.provider == "cerebras"
    assert helper.exact_model == "cerebras-gemini"
    assert helper.key == "test-cerebras-key"
    assert "cerebras.ai" in str(helper.client.base_url)


def test_ai_helper_resolution_claude():
    helper = AIHelper(key="test-claude-key", model="claude-4.6-sonnet")
    assert helper.provider == "anthropic"
    assert helper.exact_model == "claude-sonnet-4.6"
    assert helper.key == "test-claude-key"


def test_ai_helper_resolution_openai():
    helper = AIHelper(key="test-openai-key", model="gpt-5.4")
    assert helper.provider == "openai"
    assert helper.exact_model == "gpt-5.4"
    assert helper.key == "test-openai-key"


def test_ai_helper_get_image_analysis_openai():
    helper = AIHelper(key="test-openai-key", model="gpt-5.4")
    mock_choice = MagicMock()
    mock_choice.message.content = "Detected Cisco Router and OSPF Area 0"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with patch.object(helper.client.chat.completions, "create", return_value=mock_response):
        result = helper.get_image_analysis("base64data", "Analyze this topology")
        assert result == "Detected Cisco Router and OSPF Area 0"


def test_ai_helper_get_image_analysis_anthropic():
    helper = AIHelper(key="test-claude-key", model="claude-4.6-sonnet")
    mock_content = MagicMock()
    mock_content.text = "Detected Juniper vMX Router"
    mock_msg = MagicMock()
    mock_msg.content = [mock_content]

    with patch.object(helper.client.messages, "create", return_value=mock_msg):
        result = helper.get_image_analysis("base64data", "Analyze this topology")
        assert result == "Detected Juniper vMX Router"


def test_diagram_interpretor_tool_model_name():
    tool = DiagramInterpretorTool()
    assert tool.model_name == os.getenv("VISION_MODEL", "gemini-3.5-flash")

    custom_tool = DiagramInterpretorTool(model_name="deepseek-v4-flash-vision")
    assert custom_tool.model_name == "deepseek-v4-flash-vision"


def test_diagram_supervisor_tool_model_name():
    tool = DiagramSupervisorTool()
    assert tool.model_name == os.getenv("VISION_MODEL", "gemini-3.5-flash")


def test_agent_service_vision_defaults():
    service = AgentService()
    defaults = service.get_default_models()
    assert "vision_model" in defaults
    assert defaults["vision_model"] == os.getenv("VISION_MODEL", "gemini-3.5-flash")

    vision_list = service.get_vision_models()
    assert len(vision_list) > 0
    assert "gemini-3.5-flash" in vision_list
