"""Opt-in integration against an isolated, real Vault dev server using TLS.

WORKERXY_TEST_LIVE_VAULT=1 python -m pytest tests/test_packaged_vault_integration.py
Requires the Vault executable; never connects to an operator's configured Vault.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

import hvac
import pytest
from utils.container_secrets import load
from utils.credentials_helper import CredentialsHelper


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    if os.getenv('WORKERXY_TEST_LIVE_VAULT') != '1':
        pytest.skip('Explicit live Vault qualification was not requested')
    if not shutil.which('vault'):
        pytest.fail('Vault executable is required for requested qualification')
    root = tmp_path_factory.mktemp('isolated-vault')
    certificates = root / 'tls'; certificates.mkdir()
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0)); port = listener.getsockname()[1]
    address = f'https://127.0.0.1:{port}'
    token = 'synthetic-isolated-vault-root'
    environment = {k: v for k, v in os.environ.items() if not k.startswith('VAULT_')}
    environment['VAULT_DEV_ROOT_TOKEN_ID'] = token
    with (root / 'server.log').open('w') as log:
        process = subprocess.Popen(['vault', 'server', '-dev', '-dev-tls', '-dev-tls-cert-dir='+str(certificates),
                                    '-dev-listen-address=127.0.0.1:'+str(port)], env=environment, stdout=log, stderr=log)
        client = None
        try:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                if process.poll() is not None: pytest.fail('Isolated Vault server exited')
                if (certificates / 'vault-ca.pem').is_file():
                    client = hvac.Client(url=address, token=token, verify=str(certificates / 'vault-ca.pem'), timeout=1)
                    try:
                        if client.sys.is_initialized(): break
                    except Exception: pass
                    client.adapter.close(); client = None
                time.sleep(.1)
            if client is None: pytest.fail('Isolated Vault server did not become ready')
            client.sys.enable_secrets_engine('kv', path='workerxy-test', options={'version': '2'})
            client.secrets.kv.v2.create_or_update_secret(path='runtime', mount_point='workerxy-test',
                secret={'GROQ_KEY': 'synthetic-live-groq', 'WORKERXY_CONTEXT_ARCHIVE_KEY': 'synthetic-live-archive'})
            client.sys.create_or_update_policy('workerxy-test-reader',
                'path "workerxy-test/data/runtime" { capabilities = ["read"] }')
            yield address, certificates / 'vault-ca.pem', client
        finally:
            if client is not None: client.adapter.close()
            process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)


def test_real_tls_vault_scoped_policy_reads_and_revocation_fail_closed(server, tmp_path, monkeypatch, caplog):
    address, ca, admin = server
    token = admin.auth.token.create(policies=['workerxy-test-reader'], no_default_policy=True)['auth']['client_token']
    directory = tmp_path / 'scope'; directory.mkdir(mode=0o700)
    token_file = directory / 'VAULT_TOKEN'; token_file.write_text(token); token_file.chmod(0o600)
    (directory / 'creds.json').write_text('{"GROQ_KEY":"synthetic-never-fallback"}')
    for key, value in {'WORKERXY_CREDENTIALS_BACKEND': 'hashicorp', 'WORKERXY_CREDENTIALS_DIR': str(directory),
                       'VAULT_ADDR': address, 'VAULT_CACERT': str(ca), 'VAULT_TOKEN_FILE': str(token_file),
                       'VAULT_MOUNT': 'workerxy-test', 'VAULT_PATH': 'runtime'}.items(): monkeypatch.setenv(key, value)
    monkeypatch.delenv('WORKERXY_CREDS_FILE', raising=False)
    helper = CredentialsHelper(use_vault=False)
    assert helper.get_credential('GROQ_API_KEY') == 'synthetic-live-groq'
    assert helper.get_credential('WORKERXY_CONTEXT_ARCHIVE_KEY') == 'synthetic-live-archive'
    # Existing modules and singleton must obtain the same explicit remote source.
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    code = "import creds; from utils.credentials_helper import get_helper; assert creds.GROQ_KEY == get_helper().get_credential('GROQ_API_KEY') == 'synthetic-live-groq'; print('loaded')"
    result = subprocess.run([os.sys.executable, '-c', code], env=environment, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, 'Real module/singleton remote loading failed'
    monkeypatch.setenv('VAULT_PATH', 'not-authorized')
    with pytest.raises(ValueError): load()
    monkeypatch.setenv('VAULT_PATH', 'runtime')
    monkeypatch.delenv('VAULT_CACERT')
    with pytest.raises(ValueError): load()  # untrusted certificate is not bypassed
    monkeypatch.setenv('VAULT_CACERT', str(ca))
    admin.auth.token.revoke(token)
    with pytest.raises(ValueError) as caught: load()
    assert token not in str(caught.value) + caplog.text + result.stdout + result.stderr
    assert 'synthetic-live-' not in caplog.text + result.stdout + result.stderr
