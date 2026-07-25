import os
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock

from utils.custom_prompt_loader import (
    load_custom_prompt,
    save_custom_prompt,
    prompt_exists,
    CUSTOM_PROMPT_PATH
)
from services.agent_service import AgentService


def test_custom_prompt_loader_operations(tmp_path):
    fake_prompt_path = tmp_path / ".net-deepagent" / "net-agent" / "prompts" / "main_agent.md"
    
    with patch("utils.custom_prompt_loader.CUSTOM_PROMPT_PATH", fake_prompt_path):
        # Initial state: does not exist
        assert not prompt_exists()
        assert load_custom_prompt() is None
        
        # Save prompt
        test_prompt = "You are a custom network assistant system prompt."
        save_custom_prompt(test_prompt)
        
        # Verify saved state
        assert prompt_exists()
        assert load_custom_prompt() == test_prompt
        
        # Empty/whitespace file state
        save_custom_prompt("   \n  ")
        assert not prompt_exists()
        assert load_custom_prompt() is None


@pytest.mark.asyncio
async def test_agent_service_custom_prompt_passing():
    service = AgentService()
    
    with patch("services.agent_service.create_network_agent", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = MagicMock()
        
        custom_prompt = "Test Custom Prompt System"
        await service.initialize(custom_system_prompt=custom_prompt)
        
        assert service.custom_system_prompt == custom_prompt
        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        assert kwargs.get("custom_system_prompt") == custom_prompt
