import json
import logging
import os
from pathlib import Path
import subprocess
import sys

import pytest
from utils import container_secrets as secrets


@pytest.fixture
def sources(tmp_path, monkeypatch):
    monkeypatch.delenv('WORKERXY_CREDS_FILE', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('WORKERXY_CREDENTIALS_LEGACY_FALLBACK', 'true')
    directory = tmp_path / 'provider'; directory.mkdir()
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR', str(directory))
    home = tmp_path / '.net-deepagent'; home.mkdir()
    return directory, home / 'creds.json'


def write(path, value):
    path.write_text(json.dumps(value)); path.chmod(0o600)


def test_directory_json_and_home_fallback_preserve_existing_format(sources, caplog):
    directory, home = sources
    write(home, {'GROQ_KEY': 'home-fixture'})
    with caplog.at_level(logging.INFO):
        assert secrets.load() == {'GROQ_KEY': 'home-fixture'}
        write(directory / 'creds.json', {'GROQ_KEY': 'service-fixture'})
        assert secrets.load() == {'GROQ_KEY': 'service-fixture'}
    assert [r.credential_source for r in caplog.records if r.event == 'credential_source_loaded'] == ['home-json', 'directory-json']
    assert 'home-fixture' not in caplog.text and 'service-fixture' not in caplog.text


@pytest.mark.parametrize('names', secrets.ALIASES)
def test_individual_alias_file_overrides_json_without_conflicts(sources, names):
    legacy, canonical = names[0], names[-1]
    directory, home = sources
    write(directory / 'creds.json', {legacy: 'json-fixture'})
    (directory / canonical).write_text('file-fixture')
    assert secrets.load() == {canonical: 'file-fixture'}


def test_scoped_inputs_do_not_inherit_shared_home_secrets(sources, monkeypatch):
    directory, home = sources
    write(home, {'GROQ_KEY': 'shared-fixture'})
    (directory / 'OPENAI_KEY').write_text('specific-fixture')
    assert secrets.load() == {'OPENAI_KEY': 'specific-fixture'}
    (directory / 'OPENAI_KEY').unlink()
    write(directory / 'creds.json', {})
    assert secrets.load() == {}
    (directory / 'creds.json').unlink()
    monkeypatch.setenv('WORKERXY_CREDENTIALS_LEGACY_FALLBACK', 'false')
    assert secrets.load() == {}


def test_compatible_json_ignores_unused_fields_but_loads_current_integrations(sources, caplog):
    directory, home = sources
    write(directory / 'creds.json', {'GROQ_KEY': 'provider-fixture', 'GEMINI_KEYI': 'private-unused-fixture',
        'QWEN_CLOUD_API_KEY': 'qwen-fixture', 'JIRA_API_TOKEN_SCOPED': 'jira-fixture', 'SERVICENOW_SERVER_NAME': 'snow-fixture'})
    assert set(secrets.load()) == {'GROQ_KEY', 'QWEN_CLOUD_API_KEY', 'JIRA_API_TOKEN_SCOPED', 'SERVICENOW_SERVER_NAME'}
    assert 'private-unused-fixture' not in caplog.text


@pytest.mark.parametrize('fault', ['mode', 'symlink', 'malformed', 'wrong-type', 'alias-conflict'])
def test_invalid_service_json_never_silently_falls_back(sources, fault):
    directory, home = sources
    write(home, {'GROQ_KEY': 'private-home-fixture'})
    target = directory / 'creds.json'
    write(target, {'GROQ_KEY': 'private-service-fixture'})
    if fault == 'mode': target.chmod(0o664)
    elif fault == 'symlink': target.unlink(); target.symlink_to(home)
    elif fault == 'malformed': target.write_text('{private-service-fixture')
    elif fault == 'wrong-type': write(target, {'GROQ_KEY': 42})
    else: write(target, {'GROQ_KEY': 'private-one', 'GROQ_API_KEY': 'private-two'})
    with pytest.raises(ValueError) as caught: secrets.load()
    assert 'private-' not in str(caught.value)


def test_real_creds_module_and_helper_load_combined_json_without_provider_calls(sources):
    directory, home = sources
    write(directory / 'creds.json', {'GROQ_KEY': 'synthetic-groq-fixture', 'GEMINI_KEY': 'synthetic-gemini-fixture'})
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'WORKERXY_CREDENTIALS_DIR', 'WORKERXY_CREDENTIALS_LEGACY_FALLBACK')}
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    code = "import creds,os; from utils.credentials_helper import CredentialsHelper; from groq import Groq; h=CredentialsHelper(use_vault=False); assert creds.GROQ_KEY == h.get_credential('GROQ_API_KEY') == os.environ['GROQ_API_KEY']; assert creds.GEMINI_KEY == h.get_credential('GEMINI_API_KEY'); c=Groq(); c.close(); print('loaded')"
    result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, 'Credential module/helper/client initialization failed'
    assert result.stdout.strip() == 'loaded'
    assert 'synthetic-' not in result.stdout + result.stderr
