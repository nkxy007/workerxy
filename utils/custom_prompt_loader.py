"""
Utility module to manage custom system prompt for the main agent.
Target path: ~/.net-deepagent/net-agent/prompts/main_agent.md
"""

from pathlib import Path
from typing import Optional
import logging

logger = logging.getLogger(__name__)

CUSTOM_PROMPT_PATH = Path.home() / ".net-deepagent" / "net-agent" / "prompts" / "main_agent.md"


def load_custom_prompt() -> Optional[str]:
    """
    Loads custom system prompt from ~/.net-deepagent/net-agent/prompts/main_agent.md.
    
    Returns:
        Content string if file exists and has non-whitespace content, otherwise None.
    """
    if not CUSTOM_PROMPT_PATH.exists():
        logger.debug(f"Custom prompt file does not exist: {CUSTOM_PROMPT_PATH}")
        return None

    try:
        content = CUSTOM_PROMPT_PATH.read_text(encoding="utf-8")
        if content and content.strip():
            logger.info(f"Loaded custom system prompt from {CUSTOM_PROMPT_PATH} ({len(content)} chars)")
            return content
        else:
            logger.debug(f"Custom prompt file is empty: {CUSTOM_PROMPT_PATH}")
            return None
    except Exception as e:
        logger.error(f"Failed to read custom prompt file {CUSTOM_PROMPT_PATH}: {e}")
        return None


def save_custom_prompt(content: str) -> None:
    """
    Saves content string to ~/.net-deepagent/net-agent/prompts/main_agent.md.
    Creates parent directories if they don't exist.
    """
    try:
        CUSTOM_PROMPT_PATH.parent.mkdir(parents=True, exist_ok=True)
        CUSTOM_PROMPT_PATH.write_text(content, encoding="utf-8")
        logger.info(f"Saved custom system prompt to {CUSTOM_PROMPT_PATH} ({len(content)} chars)")
    except Exception as e:
        logger.error(f"Failed to save custom prompt to {CUSTOM_PROMPT_PATH}: {e}")
        raise


def prompt_exists() -> bool:
    """
    Checks if custom system prompt file exists and is non-empty.
    """
    if not CUSTOM_PROMPT_PATH.exists():
        return False
    try:
        content = CUSTOM_PROMPT_PATH.read_text(encoding="utf-8")
        return bool(content and content.strip())
    except Exception:
        return False
