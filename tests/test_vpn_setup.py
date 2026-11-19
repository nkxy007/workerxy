"""VPN setup contracts; no tunnel or Docker daemon is started by these tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from utils.vpn_setup import DEFAULTS, VpnSetup, VpnSetupError, validate_config, proposal_choices, IKE_PROPOSALS, ESP_PROPOSALS
from utils.vpn_setup import split_ike_identity, format_ike_identity

ADMIN = SimpleNamespace(is_admin=True, roles=['admin'])
VALUES = {**DEFAULTS, 'VPN_REMOTE_ADDRESS': '203.0.113.10',
          'VPN_LOCAL_ID': 'workerxy.example.com', 'VPN_REMOTE_ID': 'peer.example.com',
          'VPN_REMOTE_SUBNET': '10.20.0.0/16'}
SECRETS = {'psk': 'test-only-psk-123456789', 'admin_password': 'test-only-admin-123456',
           'rabbitmq_password': "test-$-pass'with\\slash-12345"}


def configured(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path / 'private config')
    setup.save(VALUES, **SECRETS)
    return setup


def test_private_configuration_restart_and_preserve_secrets(tmp_path):
    setup = configured(tmp_path)
    assert setup.directory.stat().st_mode & 0o777 == 0o700
    for path in setup.directory.iterdir():
        assert path.stat().st_mode & 0o777 == 0o600
    public = (setup.directory / 'settings.json').read_text()
    assert not any(secret in public for secret in SECRETS.values())
    setup = VpnSetup(ADMIN, state_dir=setup.directory)
    assert setup.load()['VPN_REMOTE_ADDRESS'] == VALUES['VPN_REMOTE_ADDRESS']
    setup.save({**VALUES, 'VPN_LOCAL_SUBNET': '172.31.80.0/24'})
    assert all(setup.secret_status().values())
    assert json.loads((setup.directory / 'settings.json').read_text())['VPN_GATEWAY_ADDRESS'] == '172.31.80.2'
    assert (setup.directory / 'vpn.psk').read_text() == SECRETS['psk']


def test_idle_gateway_can_be_inspected_then_configured_without_overwriting_setup(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path)
    assert setup.initialize_idle()
    assert setup.load()['VPN_REMOTE_ADDRESS'] == ''
    assert setup.secret_status() == {'psk': False, 'admin_password': True, 'rabbitmq_password': False}
    assert 'VPN_BOOTSTRAP_ENABLED="false"' in (tmp_path / '.env.vpn').read_text()
    with patch('utils.vpn_setup.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='[]')):
        assert setup.run('status') == '[]'
        with pytest.raises(VpnSetupError, match='Save complete VPN settings'):
            setup.run('connect')
    setup.save(VALUES, **SECRETS)
    configured = (tmp_path / '.env.vpn').read_bytes()
    assert b'VPN_BOOTSTRAP_ENABLED="true"' in configured
    assert '--force-recreate' in setup.command('start')
    assert not setup.initialize_idle()
    assert (tmp_path / '.env.vpn').read_bytes() == configured


@pytest.mark.parametrize('key,value', [('VPN_LOCAL_ID', 'id\nsecrets {'),
    ('VPN_REMOTE_SUBNET', '172.30.0.0/16'), ('VPN_LOCAL_SUBNET', '172.30.0.0/31'),
    ('VPN_REMOTE_ADDRESS', 'peer; touch /tmp/bad'), ('VPN_START_ACTION', 'shell'),
    ('STRONGMAN_PORT', '80'), ('STRONGMAN_BIND_ADDRESS', 'host:22'),
    ('VPN_IKE_PROPOSALS', 'aes256 }'), ('STRONGMAN_ADMIN_USERNAME', 'admin\nroot')])
def test_reject_unsafe_or_incompatible_settings(key, value):
    with pytest.raises(VpnSetupError):
        validate_config({**VALUES, key: value})


def test_initial_missing_secret_and_invalid_save_leave_prior_configuration(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path)
    with pytest.raises(VpnSetupError):
        setup.save(VALUES)
    assert not (tmp_path / 'settings.json').exists()
    setup.save(VALUES, **SECRETS)
    before = (tmp_path / '.env.vpn').read_bytes()
    with pytest.raises(VpnSetupError):
        setup.save(VALUES, psk='short')
    assert (tmp_path / '.env.vpn').read_bytes() == before


def test_admin_gate_applies_to_read_save_and_run(tmp_path):
    for authz in (None, SimpleNamespace(is_admin=False, roles=['viewer'])):
        with pytest.raises(PermissionError):
            VpnSetup(authz, state_dir=tmp_path)
    setup = configured(tmp_path)
    setup.authz = SimpleNamespace(is_admin=False, roles=[])
    for operation in (setup.load, setup.secret_status, lambda: setup.save(VALUES), lambda: setup.run('status')):
        with pytest.raises(PermissionError):
            operation()


def test_fixed_commands_environment_isolation_redaction_and_failure(tmp_path, monkeypatch):
    setup = configured(tmp_path)
    monkeypatch.setenv('VPN_REMOTE_ADDRESS', 'wrong-host')
    with patch('utils.vpn_setup.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=SECRETS['psk'])) as run:
        assert setup.run('status') == '[redacted]'
        args, kwargs = run.call_args
        assert args[0][-4:] == ['ps', '--format', 'json', 'vpn-gateway']
        assert 'VPN_REMOTE_ADDRESS' not in kwargs['env']
        assert not kwargs.get('shell')
        assert setup.run('connections') == '[redacted]'
        assert run.call_args.args[0][-2:] == ['swanctl', '--list-conns']
    assert setup.command('start')[-1] == 'vpn-gateway'
    assert 'workerxy' not in setup.command('stop')
    with pytest.raises(VpnSetupError):
        setup.command('exec; malicious')
    with patch('utils.vpn_setup.subprocess.run', side_effect=subprocess.TimeoutExpired('docker', 40)):
        with pytest.raises(VpnSetupError, match='timed out'):
            setup.run('status')
    with patch('utils.vpn_setup.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout=SECRETS['psk'])):
        with pytest.raises(VpnSetupError) as error:
            setup.run('status')
        assert SECRETS['psk'] not in str(error.value)


@pytest.mark.parametrize('diagnostic,expected', [
    ('[CFG] constraint check failed: identity required\n[ENC] IKE_AUTH [ N(NO_PROP) ]', 'peer identity mismatch'),
    ('[IKE] received NO_PROPOSAL_CHOSEN notify error', 'NO_PROPOSAL_CHOSEN'),
    ('[ENC] IKE_AUTH response [ N(NO_PROP) ]', 'NO_PROPOSAL_CHOSEN'),
    ('[IKE] received AUTHENTICATION_FAILED notify', 'authentication failed'),
    ('[IKE] received TS_UNACCEPTABLE notify', 'traffic selectors'),
    ('[IKE] giving up after 5 retransmits', 'did not respond'),
    ('service vpn-gateway is not running', 'gateway is not running'),
])
def test_connect_failure_reports_safe_negotiation_reason(tmp_path, diagnostic, expected):
    setup = configured(tmp_path)
    result = SimpleNamespace(returncode=1, stdout=diagnostic + '\n' + SECRETS['psk'],
                             stderr=SECRETS['admin_password'])
    with patch('utils.vpn_setup.subprocess.run', return_value=result):
        with pytest.raises(VpnSetupError) as failure:
            setup.run('connect')
    assert expected in str(failure.value)
    assert not any(secret in str(failure.value) for secret in SECRETS.values())


def test_typed_cisco_key_id_is_preserved(tmp_path):
    setup = configured(tmp_path)
    setup.save({**VALUES, 'VPN_REMOTE_ID': 'keyid:workerxy.example.com'})
    assert setup.load()['VPN_REMOTE_ID'] == 'keyid:workerxy.example.com'


@pytest.mark.skipif(not shutil.which('docker'), reason='Compose CLI unavailable')
@pytest.mark.parametrize('password', [SECRETS['rabbitmq_password'],
    'test-only-password-ending\\', 'test-only-${HOME}-$$-"-secret', "test-only-password-\\'quote"])
def test_real_compose_render_preserves_saved_secrets_and_network(tmp_path, password):
    setup = configured(tmp_path)
    setup.save({**VALUES, 'VPN_LOCAL_SUBNET': '172.31.80.0/24'}, rabbitmq_password=password)
    command = setup.command('validate')[:-1] + ['--format', 'json']
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('VPN_', 'STRONGMAN_', 'RABBITMQ_', 'COMPOSE_'))}
    result = subprocess.run(command, capture_output=True, text=True, env=env, timeout=20)
    assert result.returncode == 0, 'Compose configuration failed to render'
    config = json.loads(result.stdout)
    # Rendered Compose models escape dollars for round-trip serialization;
    # --environment exposes the actual interpolation value before serialization.
    environment = subprocess.run(setup.command('validate')[:-1] + ['--environment'],
        capture_output=True, text=True, env=env, timeout=20)
    assert environment.returncode == 0
    assert 'RABBITMQ_PASSWORD=' + password in environment.stdout.splitlines()
    assert config['networks']['vpn-edge']['ipam']['config'][0]['subnet'] == '172.31.80.0/24'
    gateway = config['services']['vpn-gateway']
    assert gateway['environment']['VPN_LOCAL_SUBNET'] == '172.31.80.0/24'
    assert gateway['networks']['vpn-edge']['ipv4_address'] == '172.31.80.2'
    assert next(port for port in gateway['ports'] if port['target'] == 1515)['host_ip'] == '127.0.0.1'
    assert config['secrets']['vpn_psk']['file'] == str(setup.directory / 'vpn.psk')


def test_streamlit_setup_save_clear_secrets_and_explicit_operations(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR', str(tmp_path))
    assert VpnSetup(ADMIN, state_dir=tmp_path).initialize_idle()
    calls = []
    monkeypatch.setattr(VpnSetup, 'run', lambda self, action: calls.append(action) or 'No active tunnel')
    app = AppTest.from_string('from types import SimpleNamespace\nfrom ui.vpn_setup import render_vpn_setup\nrender_vpn_setup(SimpleNamespace(is_admin=True, roles=["admin"]))').run()
    assert not app.exception
    assert not calls
    assert not app.button(key='vpn_action_status').disabled
    assert app.button(key='vpn_action_start').disabled
    ike = list(IKE_PROPOSALS)
    esp = list(ESP_PROPOSALS)
    app.multiselect(key='vpn_field_VPN_IKE_PROPOSALS').set_value(ike)
    app.multiselect(key='vpn_field_VPN_ESP_PROPOSALS').set_value(esp)
    for key in ('VPN_REMOTE_ADDRESS', 'VPN_REMOTE_SUBNET'):
        app.text_input(key='vpn_field_' + key).input(VALUES[key])
    app.selectbox(key='vpn_identity_type_VPN_LOCAL_ID').select('fqdn')
    app.selectbox(key='vpn_identity_type_VPN_REMOTE_ID').select('keyid')
    for key in ('VPN_LOCAL_ID', 'VPN_REMOTE_ID'):
        app.text_input(key='vpn_identity_value_' + key).input(VALUES[key])
    for key, secret in SECRETS.items():
        app.text_input(key='vpn_' + key).input(secret)
    next(button for button in app.button if button.label == 'Save VPN settings').click().run()
    assert not app.exception
    saved = VpnSetup(ADMIN, state_dir=tmp_path).load()
    assert saved['VPN_LOCAL_ID'] == 'fqdn:' + VALUES['VPN_LOCAL_ID']
    assert saved['VPN_REMOTE_ID'] == 'keyid:' + VALUES['VPN_REMOTE_ID']
    assert app.selectbox(key='vpn_identity_type_VPN_LOCAL_ID').value == 'fqdn'
    assert app.selectbox(key='vpn_identity_type_VPN_REMOTE_ID').value == 'keyid'
    assert app.text_input(key='vpn_identity_value_VPN_REMOTE_ID').value == VALUES['VPN_REMOTE_ID']
    assert saved['VPN_IKE_PROPOSALS'] == ','.join(ike)
    assert saved['VPN_ESP_PROPOSALS'] == ','.join(esp)
    assert all(app.text_input(key='vpn_' + key).value == '' for key in SECRETS)
    assert app.button(key='vpn_action_start').disabled
    app.button(key='vpn_action_tunnels').click().run()
    assert calls == ['tunnels']
    app.checkbox(key='vpn_allow_changes').check().run()
    app.button(key='vpn_action_start').click().run()
    assert calls == ['tunnels', 'start']


def test_streamlit_non_admin_cannot_open_setup(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR', str(tmp_path / 'not-created'))
    app = AppTest.from_string('from ui.vpn_setup import render_vpn_setup\nrender_vpn_setup(None)').run()
    assert not app.exception
    assert len(app.error) == 1
    assert not app.text_input
    assert not (tmp_path / 'not-created').exists()


@pytest.mark.parametrize('status', ['connected', 'failed', 'timeout'])
def test_streamlit_shows_finite_negotiation_and_retains_only_last_result(tmp_path, monkeypatch, status):
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR', str(tmp_path))
    VpnSetup(ADMIN, state_dir=tmp_path).save(VALUES, **SECRETS)
    calls = []
    def stream(self):
        calls.append('connect')
        yield {'type':'log', 'phase':'IKE algorithms negotiated', 'line':'[CFG] selected proposal: IKE:test', 'elapsed':.1}
        yield {'type':'result', 'phase':'Protected tunnel established' if status=='connected' else 'IKE algorithms negotiated',
               'status':status,'lines':['bounded synthetic negotiation'], 'elapsed':.2,
               'message':'Protected VPN tunnel established. Logging stopped.' if status=='connected' else 'Synthetic observation ended.'}
    monkeypatch.setattr(VpnSetup, 'connect_events', stream)
    app = AppTest.from_string('from types import SimpleNamespace\nfrom ui.vpn_setup import render_vpn_setup\nrender_vpn_setup(SimpleNamespace(is_admin=True, roles=["admin"]))').run()
    app.checkbox(key='vpn_allow_changes').check().run()
    app.button(key='vpn_action_connect').click().run()
    assert not app.exception
    assert calls == ['connect']
    assert app.session_state['vpn_attempt']['status'] == status
    assert any('bounded synthetic negotiation' in code.value for code in app.code)
    if status == 'connected':
        assert any('Protected VPN tunnel established' in success.value for success in app.success)
    app.run()
    assert calls == ['connect']  # Rerendering a result cannot reconnect or tail logs.
    app.button(key='vpn_clear_attempt').click().run()
    assert not app.exception
    assert calls == ['connect']
    assert not any('bounded synthetic negotiation' in code.value for code in app.code)


def test_saved_custom_proposals_remain_selectable_in_original_order():
    saved = 'aes256gcm16-prfsha512-modp8192,aes256gcm16-prfsha384-ecp384'
    options, selected = proposal_choices('ike', saved)
    assert ','.join(selected) == saved
    assert options[selected[0]].startswith('Saved custom proposal:')


@pytest.mark.parametrize('saved,kind,text', [
    ('fqdn:peer.example.com', 'fqdn', 'peer.example.com'),
    ('keyid:peer.example.com', 'keyid', 'peer.example.com'),
    ('peer.example.com', 'auto', 'peer.example.com'),
    ('192.0.2.1', 'auto', '192.0.2.1'),
    ('email:user@example.com', 'auto', 'email:user@example.com'),
])
def test_identity_types_round_trip_without_changing_existing_syntax(saved, kind, text):
    assert split_ike_identity(saved) == (kind, text)
    assert format_ike_identity(kind, text) == saved


@pytest.mark.parametrize('identity', ['keyid:', 'fqdn:'])
def test_identity_type_requires_a_value(identity):
    with pytest.raises(VpnSetupError, match='identity value'):
        validate_config({**VALUES, 'VPN_REMOTE_ID': identity})


@pytest.mark.parametrize('key', ['VPN_IKE_PROPOSALS', 'VPN_ESP_PROPOSALS'])
def test_proposal_list_rejects_excessive_size_with_accurate_error(key):
    with pytest.raises(VpnSetupError, match='4096 characters'):
        validate_config({**VALUES, key: 'a' * 4097})


def test_streamlit_rejects_empty_algorithm_selection(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR', str(tmp_path))
    app = AppTest.from_string('from types import SimpleNamespace\nfrom ui.vpn_setup import render_vpn_setup\nrender_vpn_setup(SimpleNamespace(is_admin=True, roles=["admin"]))').run()
    app.multiselect(key='vpn_field_VPN_IKE_PROPOSALS').set_value([])
    next(button for button in app.button if button.label == 'Save VPN settings').click().run()
    assert not app.exception
    assert any('Select at least one IKE suite' in error.value for error in app.error)
    assert not (tmp_path / 'settings.json').exists()
