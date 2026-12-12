"""Opt-in wizard checks against an isolated real TLS Vault (no operator secrets)."""
import shutil
import pytest

from tests.test_packaged_vault_integration import server
from tests.test_credential_setup import installation, activate
from net_deepagent_cli import credential_setup as setup
from utils.container_secrets import load


@pytest.mark.parametrize('upload', [False, True])
def test_wizard_real_tls_read_and_merge_upload(server, installation, monkeypatch, upload):
    address, ca, admin = server
    root = installation
    setup.write_private(root / 'providers/ca.pem', ca.read_bytes())
    setup.save_credentials(root / 'providers/creds.json', {'OPENAI_KEY': 'synthetic-wizard-upload'})
    admin.secrets.kv.v2.create_or_update_secret(path='wizard', mount_point='workerxy-test',
        secret={'GROQ_KEY': 'synthetic-wizard-existing', 'UNRELATED': 'preserve'})
    admin.sys.create_or_update_policy('wizard-setup',
        'path "workerxy-test/data/wizard" { capabilities = ["read", "create", "update"] }')
    token = admin.auth.token.create(policies=['wizard-setup'], no_default_policy=True)['auth']['client_token']
    answers = iter(['3', address, 'workerxy-test', 'wizard', '', '/run/provider-credentials/ca.pem',
                    'y' if upload else 'n', 'n'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    monkeypatch.setattr(setup.getpass, 'getpass', lambda message: token if 'Vault token' in message else '')
    setup.configure_installation(root)
    settings = activate(root, monkeypatch)
    monkeypatch.setenv('VAULT_CACERT', str(root / 'providers/ca.pem'))
    values = load()
    assert values['GROQ_KEY'] == 'synthetic-wizard-existing'
    if upload:
        assert values['OPENAI_KEY'] == 'synthetic-wizard-upload'
    else:
        assert 'OPENAI_KEY' not in values
    remote = admin.secrets.kv.v2.read_secret_version(path='wizard', mount_point='workerxy-test', raise_on_deleted_version=True)['data']['data']
    assert remote['UNRELATED'] == 'preserve'
    assert setup._mounted_path(root, settings['VAULT_TOKEN_FILE']).stat().st_mode & 0o777 == 0o600
    admin.auth.token.revoke(token)
