import json
from pathlib import Path

# Paths
DEFAULT_SUBAGENTS_CONTROL_PATH = Path(__file__).parent.parent / 'subagents' / 'subagents_control.json'
USER_SUBAGENTS_CONTROL_PATH = Path.home() / '.net-deepagent' / 'net-agent' / 'subagents' / 'user_subagents_control.json'

def _load_json(file_path: Path) -> dict:
    if file_path.exists():
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"Error reading {file_path}: {e}")
    return {}

def _save_json(file_path: Path, data: dict):
    file_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"Error writing to {file_path}: {e}")

def get_subagent_state(subagent_name: str) -> bool:
    """
    Returns True if the subagent is enabled, False otherwise.
    First checks user overrides, then default settings.
    If not specified in either, defaults to True.
    """
    user_settings = _load_json(USER_SUBAGENTS_CONTROL_PATH)
    if subagent_name in user_settings:
        return bool(user_settings[subagent_name])
        
    default_settings = _load_json(DEFAULT_SUBAGENTS_CONTROL_PATH)
    if subagent_name in default_settings:
        return bool(default_settings[subagent_name])
        
    return True

def set_subagent_state(subagent_name: str, enabled: bool):
    """
    Saves the enable/disable state of a subagent to the user overrides file.
    """
    user_settings = _load_json(USER_SUBAGENTS_CONTROL_PATH)
    user_settings[subagent_name] = bool(enabled)
    _save_json(USER_SUBAGENTS_CONTROL_PATH, user_settings)
