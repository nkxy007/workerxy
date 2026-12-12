import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from net_deepagent_cli import credential_setup as setup
from utils import container_secrets as sources
from utils.vault_credentials import decrypt_local_vault, encrypt_local_vault


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root = tmp_path / 'installation'; root.mkdir(mode=0o700)
    for name in ('home', 'providers', 'control', 'broker'):
        (root / name).mkdir(mode=0o700)
    marker = root / 'home/.net-deepagent/interface-installation.json'
    setup.write_private(marker, json.dumps({'uid': os.getuid(), 'gid': os.getgid(), 'id': 'isolated-fixture'}))
    setup.write_private(root / 'compose.env', 'INTERFACE_IMAGE=sha256:' + 'a'*64 + '\nCOMPOSE_PROJECT_NAME=isolated\n')
    setup.write_private(root / 'control/voice.key', 'synthetic-runtime-key')
    for name in list(os.environ):
        if name.startswith(('WORKERXY_CREDS', 'WORKERXY_CREDENTIALS', 'WORKERXY_VAULT', 'VAULT_')):
            monkeypatch.delenv(name)
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR', str(root / 'providers'))
    monkeypatch.setenv('WORKERXY_CREDENTIALS_LEGACY_FALLBACK', 'false')
    return root


def prompts(monkeypatch, answers, password='synthetic-password'):
    sequence = iter(answers)
    monkeypatch.setattr('builtins.input', lambda message: next(sequence))
    def hidden(message):
        if 'Vault password' in message or 'Confirm Vault password' in message:
            return password
        if 'Vault token' in message:
            return 'synthetic-token-do-not-print'
        if 'OPENAI_KEY' in message:
            return 'synthetic-openai-do-not-print'
        return ''
    monkeypatch.setattr(setup.getpass, 'getpass', hidden)


def activate(root, monkeypatch):
    _, settings = setup._settings(root / 'compose.env')
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', settings['CREDENTIALS_SOURCE'])
    for setting, variable in (('LOCAL_VAULT_FILE', 'WORKERXY_VAULT_FILE'),
                              ('LOCAL_VAULT_PASSWORD_FILE', 'WORKERXY_VAULT_PASSWORD_FILE'),
                              ('VAULT_TOKEN_FILE', 'VAULT_TOKEN_FILE')):
        if settings.get(setting):
            monkeypatch.setenv(variable, str(setup._mounted_path(root, settings[setting])))
    for key in ('VAULT_ADDR', 'VAULT_MOUNT', 'VAULT_PATH', 'VAULT_NAMESPACE', 'VAULT_TIMEOUT'):
        if key in settings:
            monkeypatch.setenv(key, settings[key])
    return settings


def test_template_is_idempotent_private_and_preserves_runtime_state(installation, monkeypatch):
    root = installation
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    monkeypatch.setattr('builtins.input', lambda _: pytest.fail('Template must not prompt'))
    monkeypatch.setattr(setup.getpass, 'getpass', lambda _: pytest.fail('Template must not prompt'))
    setup.configure_installation(root, template=True)
    path = root / 'providers/creds.json'
    assert set(setup.PACKAGED_KEYS) <= json.loads(path.read_text()).keys()
    assert 'RABBITMQ_PASSWORD' not in json.loads(path.read_text())
    assert path.stat().st_mode & 0o777 == 0o600
    first = path.read_bytes(); setup.configure_installation(root, template=True)
    assert path.read_bytes() == first
    assert all(p.read_bytes() == value for p, value in before.items())


def test_files_setup_uses_hidden_prompts_and_runtime_aliases(installation, monkeypatch, capsys):
    prompts(monkeypatch, ['1'])
    setup.configure_installation(installation)
    activate(installation, monkeypatch)
    from utils.credentials_helper import CredentialsHelper
    helper = CredentialsHelper(use_vault=False)
    assert helper.get_credential('OPENAI_API_KEY') == 'synthetic-openai-do-not-print'
    assert 'synthetic-openai' not in capsys.readouterr().out


def test_existing_json_aliases_and_individual_overrides_are_preserved(installation):
    providers = installation / 'providers'
    setup.save_credentials(providers / 'creds.json', {'OPENAI_API_KEY': 'synthetic-old', 'CUSTOM_SETTING': 'keep'})
    setup.write_private(providers / 'OPENAI_KEY', 'synthetic-current')
    setup.configure_installation(installation, template=True)
    values = setup.read_credentials(providers / 'creds.json')
    assert values['OPENAI_KEY'] == 'synthetic-current' and 'OPENAI_API_KEY' not in values
    assert values['CUSTOM_SETTING'] == 'keep'
    assert (providers / 'OPENAI_KEY').read_text() == 'synthetic-current'


def test_conflicting_individual_aliases_fail_without_rewriting_json(installation):
    p = installation / 'providers'
    setup.save_credentials(p / 'creds.json', {'GROQ_KEY': 'synthetic-keep'})
    before = (p / 'creds.json').read_bytes()
    setup.write_private(p / 'OPENAI_KEY', 'synthetic-one')
    setup.write_private(p / 'OPENAI_API_KEY', 'synthetic-two')
    with pytest.raises(ValueError, match='conflict'):
        setup.configure_installation(installation, template=True)
    assert (p / 'creds.json').read_bytes() == before


def test_local_vault_roundtrip_runtime_reload_and_optional_json_removal(installation, monkeypatch, capsys):
    root = installation
    setup.save_credentials(root / 'providers/creds.json', {'OPENAI_KEY': 'synthetic-existing', 'DEVICES_SSH_PASSWORD': 'synthetic-device'})
    prompts(monkeypatch, ['2', 'y'])
    setup.configure_installation(root)
    settings = activate(root, monkeypatch)
    assert settings['CREDENTIALS_SOURCE'] == 'local-vault'
    assert sources.load()['DEVICES_SSH_PASSWORD'] == 'synthetic-device'
    assert not (root / 'providers/creds.json').exists()
    for key in ('LOCAL_VAULT_FILE', 'LOCAL_VAULT_PASSWORD_FILE'):
        assert setup._mounted_path(root, settings[key]).stat().st_mode & 0o777 == 0o600
    assert 'synthetic-' not in capsys.readouterr().out


def test_failed_source_commit_keeps_active_vault_password_and_config(installation, monkeypatch):
    root = installation; p = root / 'providers'
    setup.write_private(root / 'compose.env', 'CREDENTIALS_SOURCE=local-vault\n')
    setup.write_private(p / '.creds.vault', encrypt_local_vault({'OPENAI_KEY': 'synthetic-original'}, 'old-password'))
    setup.write_private(p / 'VAULT_PASSWORD', 'old-password')
    before = {path: path.read_bytes() for path in (root / 'compose.env', p / '.creds.vault', p / 'VAULT_PASSWORD')}
    prompts(monkeypatch, ['2'])
    monkeypatch.setattr(setup, '_select_source', lambda *args: (_ for _ in ()).throw(OSError('simulated full disk')))
    with pytest.raises(OSError):
        setup.configure_installation(root)
    assert all(path.read_bytes() == value for path, value in before.items())
    assert decrypt_local_vault((p / '.creds.vault').read_bytes(), 'old-password')['OPENAI_KEY'] == 'synthetic-original'


@pytest.mark.parametrize('target', ['providers', 'providers/creds.json', 'compose.env'])
def test_symlinks_are_refused_without_touching_foreign_files(installation, tmp_path, target):
    path = installation / target
    foreign = tmp_path / 'foreign'
    if target == 'providers':
        path.rmdir(); foreign.mkdir(mode=0o700)
    else:
        foreign.write_text('{"OPENAI_KEY":"synthetic-foreign"}')
        if path.exists(): path.unlink()
    path.symlink_to(foreign, target_is_directory=target == 'providers')
    with pytest.raises((ValueError, OSError)):
        setup.configure_installation(installation, template=True)
    if foreign.is_file(): assert 'synthetic-foreign' in foreign.read_text()
    else: assert list(foreign.iterdir()) == []


def test_malformed_existing_json_is_not_discarded(installation):
    p = installation / 'providers/creds.json'; setup.write_private(p, '{invalid')
    with pytest.raises(ValueError): setup.configure_installation(installation, template=True)
    assert p.read_text() == '{invalid'


def mock_vault(monkeypatch, *, fail=False):
    import hvac
    state = {'values': {'OPENAI_API_KEY': 'synthetic-remote', 'OTHER_SERVICE': 'keep'}, 'version': 4, 'writes': []}
    def read(**kwargs):
        if fail: raise RuntimeError('synthetic-private-token-and-error')
        return {'data': {'data': dict(state['values']), 'metadata': {'version': state['version']}}}
    def write(**kwargs):
        assert kwargs['cas'] == state['version']
        state['writes'].append(kwargs); state['values'] = kwargs['secret']; state['version'] += 1
    def client(**kwargs):
        state['client'] = kwargs
        return SimpleNamespace(secrets=SimpleNamespace(kv=SimpleNamespace(v2=SimpleNamespace(
            read_secret_version=read, create_or_update_secret=write))),
            adapter=SimpleNamespace(close=lambda: state.update(closed=True)))
    monkeypatch.setattr(hvac, 'Client', client)
    return state


@pytest.mark.parametrize('upload', [False, True])
def test_hashicorp_read_or_upload_uses_verified_client_and_runtime_source(installation, monkeypatch, capsys, upload):
    setup.save_credentials(installation / 'providers/creds.json', {'OPENAI_KEY': 'synthetic-local'})
    state = mock_vault(monkeypatch)
    prompts(monkeypatch, ['3', 'https://vault.example.test', '', '', '', '', 'y' if upload else 'n', 'n'])
    setup.configure_installation(installation)
    activate(installation, monkeypatch)
    values = sources.load()
    assert values['OPENAI_KEY' if upload else 'OPENAI_API_KEY'] == ('synthetic-local' if upload else 'synthetic-remote')
    assert state['client']['verify'] is True and state['client']['allow_redirects'] is False
    assert state['client']['timeout'] == 10 and state['closed']
    assert state['values']['OTHER_SERVICE'] == 'keep'
    assert len(state['writes']) == int(upload)
    if upload:
        assert 'OPENAI_API_KEY' not in state['values']
        assert state['writes'][0]['cas'] == 4
    assert 'synthetic-' not in capsys.readouterr().out


def test_hashicorp_failure_preserves_source_and_token_and_hides_details(installation, monkeypatch, capsys):
    root = installation
    setup.write_private(root / 'providers/VAULT_TOKEN', 'synthetic-original-token')
    before = (root / 'compose.env').read_bytes()
    state = mock_vault(monkeypatch, fail=True)
    prompts(monkeypatch, ['3', 'https://vault.example.test', '', '', '', '', 'n'])
    with pytest.raises(ValueError) as caught:
        setup.configure_installation(root)
    assert state['closed']
    assert (root / 'compose.env').read_bytes() == before
    assert (root / 'providers/VAULT_TOKEN').read_text() == 'synthetic-original-token'
    assert 'synthetic-' not in str(caught.value) + capsys.readouterr().out


def test_noninteractive_entry_requires_template(installation, monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    with pytest.raises(ValueError, match='terminal'):
        setup.main(installation, [])
    setup.main(installation, ['--template'])


@pytest.mark.parametrize('fallback', [True, False])
def test_template_honors_existing_home_json_fallback(installation, fallback):
    setup.write_private(installation/'compose.env', 'CREDENTIALS_LEGACY_FALLBACK='+str(fallback).lower()+'\n')
    setup.save_credentials(installation/'home/.net-deepagent/creds.json', {'GROQ_KEY':'synthetic-legacy'})
    setup.configure_installation(installation, template=True)
    values=setup.read_credentials(installation/'providers/creds.json')
    assert values['GROQ_KEY']==('synthetic-legacy' if fallback else '')
    assert setup.read_credentials(installation/'home/.net-deepagent/creds.json')['GROQ_KEY']=='synthetic-legacy'


def test_setup_token_is_not_added_to_credential_template(installation):
    setup.write_private(installation/'providers/VAULT_TOKEN', 'synthetic-setup-token')
    setup.configure_installation(installation, template=True)
    values=setup.read_credentials(installation/'providers/creds.json')
    assert 'VAULT_TOKEN' not in values
    assert (installation/'providers/VAULT_TOKEN').read_text()=='synthetic-setup-token'


def test_oversized_json_does_not_replace_existing_credentials(installation):
    path=installation/'providers/creds.json'
    setup.save_credentials(path, {'OPENAI_KEY':'synthetic-original'})
    before=path.read_bytes()
    with pytest.raises(ValueError, match='oversized'):
        setup.save_credentials(path, {'OPENAI_KEY':'x'*65536})
    assert path.read_bytes()==before
