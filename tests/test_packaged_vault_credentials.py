"""Explicit packaged sources, existing encryption format and legacy isolation."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from utils import container_secrets as sources
from utils.credentials_helper import CredentialsHelper


@pytest.fixture
def scope(tmp_path, monkeypatch):
    for name in sources.ALLOWED_KEYS:
        monkeypatch.setenv(name, '')
        monkeypatch.delenv(name)
    for name in list(os.environ):
        if name.startswith(('WORKERXY_CREDENTIAL', 'WORKERXY_CREDS', 'WORKERXY_VAULT', 'VAULT_')):
            monkeypatch.delenv(name)
    monkeypatch.setenv('HOME', str(tmp_path))
    directory = tmp_path / 'providers'; directory.mkdir(mode=0o700)
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR', str(directory))
    return directory


def private(path, data):
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(0o600)
    return path


def encrypted(values, password=' synthetic password '):
    # Existing helper derives the key, so this verifies on-disk compatibility.
    salt = bytes(range(16))
    key = object.__new__(CredentialsHelper)._derive_key(password, salt)
    return salt + Fernet(key).encrypt(json.dumps(values).encode())


def setup_local(scope, monkeypatch, values=None):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'local-vault')
    private(scope / '.creds.vault', encrypted(values or {'GROQ_KEY': 'synthetic-vault-fixture'}))
    private(scope / 'VAULT_PASSWORD', ' synthetic password \n')


def test_existing_encrypted_vault_loads_without_prompt_or_json(scope, monkeypatch, caplog):
    setup_local(scope, monkeypatch)
    private(scope / 'creds.json', json.dumps({'GROQ_KEY': 'synthetic-json-fixture'}))
    monkeypatch.setattr('getpass.getpass', lambda *a: pytest.fail('Unexpected prompt'))
    helper = CredentialsHelper(use_vault=False)
    assert helper.get_credential('GROQ_API_KEY') == 'synthetic-vault-fixture'
    assert 'synthetic-' not in caplog.text


@pytest.mark.parametrize('fault', ['missing-password', 'bad-password', 'corrupt', 'missing-vault', 'mode', 'symlink', 'aliases', 'non-string'])
def test_local_vault_failures_never_fall_back_or_disclose(scope, monkeypatch, fault, caplog):
    setup_local(scope, monkeypatch)
    private(scope / 'creds.json', json.dumps({'GROQ_KEY': 'synthetic-fallback-fixture'}))
    if fault == 'missing-password': (scope / 'VAULT_PASSWORD').unlink()
    elif fault == 'bad-password': private(scope / 'VAULT_PASSWORD', 'synthetic-wrong-password')
    elif fault == 'corrupt': private(scope / '.creds.vault', b'synthetic-invalid-vault')
    elif fault == 'missing-vault': (scope / '.creds.vault').unlink()
    elif fault == 'mode': (scope / '.creds.vault').chmod(0o666)
    elif fault == 'symlink':
        (scope / 'VAULT_PASSWORD').rename(scope / 'original')
        (scope / 'VAULT_PASSWORD').symlink_to(scope / 'original')
    elif fault == 'aliases': private(scope / '.creds.vault', encrypted({'GROQ_KEY': 'one', 'GROQ_API_KEY': 'two'}))
    else: private(scope / '.creds.vault', encrypted({'GROQ_KEY': 4}))
    with pytest.raises(ValueError) as caught: sources.load()
    assert 'synthetic-' not in str(caught.value) + caplog.text
    assert any(getattr(r, 'credential_source', '') == 'local-vault' for r in caplog.records)


def test_explicit_local_paths_work_without_directory(scope, tmp_path, monkeypatch):
    setup_local(scope, monkeypatch)
    monkeypatch.setenv('WORKERXY_VAULT_FILE', str(scope / '.creds.vault'))
    monkeypatch.setenv('WORKERXY_VAULT_PASSWORD_FILE', str(scope / 'VAULT_PASSWORD'))
    monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR')
    assert sources.load()['GROQ_KEY'] == 'synthetic-vault-fixture'


def mock_hashicorp(monkeypatch, result=None, error=None):
    calls = {}
    def read(**kwargs):
        calls['read'] = kwargs
        if error: raise error
        return {'data': {'data': result if result is not None else {'GEMINI_KEY': 'synthetic-gemini-fixture'}}}
    def client(**kwargs):
        calls['client'] = kwargs
        return SimpleNamespace(secrets=SimpleNamespace(kv=SimpleNamespace(v2=SimpleNamespace(read_secret_version=read))),
                               adapter=SimpleNamespace(close=lambda: calls.update(closed=True)))
    monkeypatch.setitem(sys.modules, 'hvac', SimpleNamespace(Client=client))
    return calls


def test_hashicorp_uses_scoped_token_kv2_namespace_timeout_and_tls(scope, monkeypatch):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'hashicorp')
    monkeypatch.setenv('VAULT_ADDR', 'https://vault.example.test:8200')
    monkeypatch.setenv('VAULT_MOUNT', 'team-secrets')
    monkeypatch.setenv('VAULT_PATH', 'applications/workerxy')
    monkeypatch.setenv('VAULT_NAMESPACE', 'team')
    monkeypatch.setenv('VAULT_TIMEOUT', '7')
    monkeypatch.setenv('VAULT_TOKEN', 'ambient-wrong-token')
    monkeypatch.setenv('VAULT_TOKEN_FILE', str(private(scope / 'VAULT_TOKEN', 'synthetic-token-fixture')))
    calls = mock_hashicorp(monkeypatch)
    helper = CredentialsHelper(use_hashicorp=False)
    assert helper.get_credential('GOOGLE_API_KEY') == 'synthetic-gemini-fixture'
    assert calls['client'] == dict(url='https://vault.example.test:8200', token='synthetic-token-fixture',
                                   verify=True, timeout=7, namespace='team', allow_redirects=False)
    assert calls['read'] == dict(path='applications/workerxy', mount_point='team-secrets', raise_on_deleted_version=True)
    assert calls['closed']


@pytest.mark.parametrize('fault', ['denied', 'timeout', 'missing-token', 'bad-data', 'invalid-address', 'bad-timeout', 'missing-ca', 'missing-dependency'])
def test_hashicorp_fails_closed_with_sanitized_errors(scope, monkeypatch, fault, caplog):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'hashicorp')
    monkeypatch.setenv('VAULT_ADDR', 'https://vault.example.test')
    private(scope / 'VAULT_TOKEN', 'synthetic-token-fixture')
    private(scope / 'creds.json', '{"GROQ_KEY":"synthetic-fallback-fixture"}')
    calls = mock_hashicorp(monkeypatch)
    if fault in {'denied', 'timeout'}: calls = mock_hashicorp(monkeypatch, error=RuntimeError('synthetic-private-error'))
    elif fault == 'missing-token': (scope / 'VAULT_TOKEN').unlink()
    elif fault == 'bad-data': mock_hashicorp(monkeypatch, result=[])
    elif fault == 'invalid-address': monkeypatch.setenv('VAULT_ADDR', 'https://synthetic-private-user:password@vault.example.test')
    elif fault == 'bad-timeout': monkeypatch.setenv('VAULT_TIMEOUT', '0')
    elif fault == 'missing-ca': monkeypatch.setenv('VAULT_CACERT', str(scope / 'missing-ca.pem'))
    elif fault == 'missing-dependency': monkeypatch.setitem(sys.modules, 'hvac', None)
    with pytest.raises(ValueError) as caught: sources.load()
    assert 'synthetic-' not in str(caught.value) + caplog.text
    if fault in {'denied', 'timeout'}: assert calls['closed']


def test_hashicorp_accepts_custom_ca_and_existing_environment_token(scope, monkeypatch):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'hashicorp')
    monkeypatch.setenv('VAULT_ADDR', 'https://vault.example.test')
    monkeypatch.setenv('VAULT_TOKEN', 'synthetic-token-fixture')
    ca = private(scope / 'ca.pem', 'synthetic-ca-fixture')
    monkeypatch.setenv('VAULT_CACERT', str(ca))
    calls = mock_hashicorp(monkeypatch)
    sources.load()
    assert calls['client']['verify'] == str(ca)


@pytest.mark.parametrize('mode', ['local-vault', 'hashicorp', 'environment'])
def test_explicit_json_is_not_silently_ignored_by_other_sources(scope, monkeypatch, mode):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', mode)
    monkeypatch.setenv('WORKERXY_CREDS_FILE', str(scope / 'creds.json'))
    with pytest.raises(ValueError, match='combined'): sources.load()


def test_unknown_source_is_rejected_without_logging_untrusted_selection(scope, monkeypatch, caplog):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'synthetic-private-invalid-mode')
    with pytest.raises(ValueError) as caught: sources.load()
    assert 'synthetic-' not in str(caught.value) + caplog.text


def test_environment_mode_ignores_json_and_normalizes_aliases(scope, monkeypatch):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'environment')
    monkeypatch.setenv('OPENAI_KEY', 'synthetic-env-fixture')
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    private(scope / 'creds.json', 'malformed-json-not-selected')
    helper = CredentialsHelper(use_vault=False)
    assert helper.get_credential('OPENAI_API_KEY') == 'synthetic-env-fixture'


def test_vault_source_cannot_replace_installer_owned_secrets(scope, monkeypatch):
    setup_local(scope, monkeypatch, {'WORKERXY_SECRET_KEY': 'synthetic-overwrite-fixture'})
    monkeypatch.setenv('WORKERXY_SECRET_KEY', 'synthetic-installer-fixture')
    monkeypatch.setenv('WORKERXY_SECRET_KEY_FILE', '/run/secrets/installer')
    with pytest.raises(ValueError, match='deployment secret'): sources.load()


def test_real_creds_module_and_singleton_use_selected_vault(scope, monkeypatch):
    setup_local(scope, monkeypatch)
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'WORKERXY_CREDENTIALS_DIR', 'WORKERXY_CREDENTIALS_BACKEND')}
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    code = '''import creds,os
from utils.credentials_helper import get_helper
h=get_helper(use_hashicorp=True)
assert creds.GROQ_KEY==h.get_credential('GROQ_API_KEY')==os.environ['GROQ_API_KEY']=='synthetic-vault-fixture'
print('vault-loaded')'''
    result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, 'Real credential imports failed'
    assert result.stdout.strip() == 'vault-loaded'
    assert 'synthetic-' not in result.stdout + result.stderr


def test_unconfigured_legacy_vault_flags_are_preserved(scope, monkeypatch):
    monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR')
    calls = []
    monkeypatch.setattr(CredentialsHelper, 'CREDS_FILE', scope / 'absent.py')
    monkeypatch.setattr(CredentialsHelper, 'VAULT_FILE', private(scope / 'legacy.vault', b'fixture'))
    monkeypatch.setattr(CredentialsHelper, '_load_from_vault', lambda self, password: calls.append(('local', password)))
    monkeypatch.setattr(CredentialsHelper, '_load_from_hashicorp', lambda self: calls.append(('hashicorp',)))
    CredentialsHelper(vault_password='synthetic-password-fixture', use_hashicorp=True)
    assert calls == [('local', 'synthetic-password-fixture'), ('hashicorp',)]
