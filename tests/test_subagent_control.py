import pytest
from unittest.mock import patch

from utils.subagent_control import get_subagent_state, set_subagent_state
import subagents as subagents_mod


def test_subagents_export_all():
    """Verify all subagents in subagents.__all__ can be imported and have valid structure."""
    exported = subagents_mod.__all__
    assert "knowledge_acquisition_subagent" in exported
    assert "lan_subagent" in exported
    assert "cloud_computing_subagent" in exported

    for name in exported:
        sa = getattr(subagents_mod, name)
        assert isinstance(sa, dict)
        assert "name" in sa
        assert "description" in sa
        assert "system_prompt" in sa
        assert "tools" in sa


def test_subagent_control_state_persistence(tmp_path):
    """Test reading default states and persisting user override states."""
    fake_user_control = tmp_path / "user_subagents_control.json"

    with patch("utils.subagent_control.USER_SUBAGENTS_CONTROL_PATH", fake_user_control):
        # Default state should be True
        assert get_subagent_state("LAN_subagent") is True

        # Set state to False
        set_subagent_state("LAN_subagent", False)
        assert get_subagent_state("LAN_subagent") is False

        # Set state back to True
        set_subagent_state("LAN_subagent", True)
        assert get_subagent_state("LAN_subagent") is True
