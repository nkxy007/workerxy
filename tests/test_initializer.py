import json
import pytest
from unittest.mock import patch
import importlib

import initializer

def test_gather_features(monkeypatch):
    inputs = iter(['y', 'n', 'y'])
    monkeypatch.setattr('builtins.input', lambda _: next(inputs))
    
    features = initializer.gather_features()
    assert features["mcp"] is True
    assert features["headless"] is True
    assert features["discord"] is False
    assert features["webui"] is True

def test_gather_credentials_new_file(monkeypatch, tmp_path):
    creds_file = tmp_path / "creds.json"
    monkeypatch.setattr(initializer, 'CREDS_FILE', creds_file)
    
    monkeypatch.setattr('getpass.getpass', lambda prompt: 'synthetic-openai' if 'OPENAI_KEY' in prompt else '')
    answers = iter(['n', 'n'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    initializer.gather_credentials()
    data = json.loads(creds_file.read_text())
    assert data['OPENAI_KEY'] == 'synthetic-openai'
    assert data['ANTHROPIC_KEY'] == ''
    assert creds_file.stat().st_mode & 0o777 == 0o600


def test_set_preferences_new_file(monkeypatch, tmp_path):
    prefs_file = tmp_path / "preferences.json"
    monkeypatch.setattr(initializer, 'PREFS_FILE', prefs_file)
    monkeypatch.setattr(initializer, 'CREDS_FILE', tmp_path/'creds.json')
    
    inputs = iter(['2', '123456789'])
    monkeypatch.setattr('builtins.input', lambda _: next(inputs))
    
    initializer.set_preferences()
    
    with open(prefs_file, 'r') as f:
        data = json.load(f)
        assert data["default_model"] == "claude-sonnet-4-5-20250929"
        assert data["discord_channel"] == "123456789"


def test_credentials_only_does_not_start_services_or_change_preferences(monkeypatch):
    called=[]
    monkeypatch.setattr(initializer,'gather_credentials',lambda:called.append('credentials'))
    monkeypatch.setattr(initializer,'gather_features',lambda:pytest.fail('No service selection'))
    monkeypatch.setattr(initializer,'set_preferences',lambda:pytest.fail('No preference changes'))
    initializer.main(['--credentials-only'])
    assert called==['credentials']
