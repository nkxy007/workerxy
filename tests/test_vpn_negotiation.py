"""Real subprocess/pipe checks for finite, secret-safe negotiation observation."""
import base64
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from utils.vpn_negotiation import connection_events, MAX_LINES
from utils.vpn_setup import VpnSetup, VpnSetupError
from utils.vpn_setup import DEFAULTS


def observe(script, **kwargs):
    return list(connection_events([sys.executable, '-u', '-c', script],
                cwd=Path.cwd(), env=os.environ.copy(), **kwargs))


def test_child_success_stops_before_later_output_and_reaps_client():
    started = time.monotonic()
    events = observe('''
import time
print('[CFG] selected proposal: IKE:AES_GCM_16', flush=True)
print('[IKE] authentication of peer with pre-shared key successful', flush=True)
print('[IKE] IKE_SA example[1] established between local and peer', flush=True)
print('[IKE] CHILD_SA protected-subnets{1} established with SPIs 01_i 02_o', flush=True)
print('FUTURE_DAEMON_LOG', flush=True)
time.sleep(30)
''', timeout=5)
    assert time.monotonic() - started < 4
    assert events[-1]['status'] == 'connected'
    assert events[-1]['phase'] == 'Protected tunnel established'
    assert all('FUTURE_DAEMON_LOG' not in event.get('line', '') for event in events)
    assert [event['phase'] for event in events if event['type'] == 'log'] == [
        'Contacting VPN peer', 'IKE algorithms negotiated', 'Peer authenticated',
        'IKE session established', 'Protected tunnel established']


def test_ike_only_does_not_hide_failed_child_negotiation():
    events = observe("print('[IKE] IKE_SA example[1] established between local and peer'); raise SystemExit(1)")
    assert events[-1]['status'] == 'failed'
    assert events[-1]['phase'] == 'IKE session established'


def test_successful_child_command_without_verbose_logs_has_complete_result():
    events = observe("print('initiate completed successfully')")
    assert events[-1]['status'] == 'connected'
    assert events[-1]['phase'] == 'Protected tunnel established'


def test_fragmented_secrets_are_redacted_before_control_cleanup():
    secret = 'synthetic-psk-123456789'
    encoded = base64.b64encode(secret.encode()).decode()
    script = f'''import sys,time
sys.stdout.write({secret[:8]!r}); sys.stdout.flush(); time.sleep(.05)
print({secret[8:]!r}, flush=True)
print({encoded!r}, flush=True)
print({secret.encode().hex()!r}, flush=True)
print('\\x1b[31m[CFG] constraint check failed: identity required\\x1b[0m', flush=True)
raise SystemExit(1)
'''
    events = observe(script, secrets=[secret])
    rendered = str(events)
    assert secret not in rendered and encoded not in rendered and secret.encode().hex() not in rendered
    assert '[redacted]' in rendered
    assert '\x1b' not in rendered
    assert events[-1]['status'] == 'failed'


def test_partial_line_cannot_block_timeout():
    started = time.monotonic()
    events = observe("import sys,time; sys.stdout.write('partial'); sys.stdout.flush(); time.sleep(30)", timeout=.15)
    assert time.monotonic() - started < 3
    assert events[-1]['status'] == 'timeout'


def test_output_is_bounded_and_oversized_lines_are_not_partially_exposed():
    events = observe("print('secret-marker-' + 'x'*9000); [print('diagnostic '+str(i)) for i in range(1000)]", timeout=5)
    assert len(events[-1]['lines']) <= MAX_LINES
    assert 'secret-marker-' not in str(events)
    assert events[-1]['status'] == 'output_limit'


def test_closing_observation_reaps_its_process():
    real_popen = subprocess.Popen
    processes = []
    def capture(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        return process
    with patch('utils.vpn_negotiation.subprocess.Popen', side_effect=capture):
        updates = connection_events([sys.executable, '-u', '-c', 'import time; time.sleep(30)'],
                                     cwd=Path.cwd(), env=os.environ.copy())
        assert next(updates)['type'] == 'log'
        updates.close()
    assert processes[0].poll() is not None


def test_unavailable_command_has_a_terminal_result():
    events = list(connection_events(['/nonexistent/workerxy-vpn-test'], cwd=Path.cwd(), env={}))
    assert events[-1]['status'] == 'unavailable'


def test_stream_service_requires_complete_setup_before_running(tmp_path):
    setup = VpnSetup(SimpleNamespace(is_admin=True, roles=['admin']), state_dir=tmp_path)
    setup.initialize_idle()
    with patch('utils.vpn_negotiation.subprocess.Popen') as run:
        with pytest.raises(VpnSetupError, match='Save complete'):
            list(setup.connect_events())
        run.assert_not_called()
    setup.authz = SimpleNamespace(is_admin=False, roles=[])
    with pytest.raises(PermissionError):
        list(setup.connect_events())


@pytest.mark.parametrize('status,expected', [('connected', 'Logging' ),
    ('failed', 'NO_PROPOSAL_CHOSEN'), ('timeout', 'observation timeout'),
    ('output_limit', 'output limit'), ('unavailable', 'Could not observe')])
def test_service_stream_uses_fixed_child_command_and_safe_terminal_message(tmp_path, monkeypatch, status, expected):
    setup = VpnSetup(SimpleNamespace(is_admin=True, roles=['admin']), state_dir=tmp_path)
    setup.save({**DEFAULTS, 'VPN_REMOTE_ADDRESS':'192.0.2.10', 'VPN_LOCAL_ID':'local.test',
                'VPN_REMOTE_ID':'peer.test', 'VPN_REMOTE_SUBNET':'10.20.0.0/16'},
               psk='synthetic-psk-123456789', admin_password='synthetic-admin-12345',
               rabbitmq_password='synthetic-rabbit-12345')
    monkeypatch.setenv('VPN_REMOTE_ADDRESS', 'ambient-value-must-not-override')
    def updates(*args, **kwargs):
        assert args[0][-9:] == ['stdbuf', '-oL', '-eL', 'swanctl', '--initiate', '--child', 'protected-subnets', '--timeout', '20']
        assert 'VPN_REMOTE_ADDRESS' not in kwargs['env']
        assert all(secret not in args[0] for secret in kwargs['secrets'])
        yield {'type':'result', 'status':status, 'lines':['received NO_PROPOSAL_CHOSEN'],
               'phase':'Contacting VPN peer', 'elapsed':.1}
    with patch('utils.vpn_negotiation.connection_events', side_effect=updates):
        result = list(setup.connect_events())[-1]
    assert expected.lower() in result['message'].lower()
