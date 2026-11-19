"""Exercise the actual Admin Panel, not only the VPN component in isolation."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from utils.vpn_setup import VpnSetup, DEFAULTS

ADMIN = SimpleNamespace(is_admin=True, roles=['admin'], username='test-admin')


def test_actual_admin_panel_has_visible_logs_before_connect_and_read_only_results(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR', str(tmp_path))
    VpnSetup(ADMIN, state_dir=tmp_path).initialize_idle()
    repo = SimpleNamespace(list_users=lambda:[], list_roles=lambda:[])
    lines = ['[IKE] IKE_SA workerxy-site-to-site[1] established between local and peer',
             '[IKE] received NO_PROPOSAL_CHOSEN for CHILD_SA protected-subnets']
    with patch('rbac.backend.get_repository', return_value=repo), \
         patch('rbac.discovery.discover_capabilities', return_value=[]), \
         patch('rbac.load_sso_config', return_value={}), \
         patch('utils.session_persistence.SessionPersistence', return_value=SimpleNamespace(list_sessions=lambda **kw:[])), \
         patch.object(VpnSetup, 'recent_negotiation_logs', return_value={'lines':lines,'reason':'IPsec proposal rejected'}) as read, \
         patch.object(VpnSetup, 'connect_events', side_effect=AssertionError('Reading logs must not initiate a connection')) as connect:
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1]/'ui/pages/admin_panel.py'))
        app.session_state['authz'] = ADMIN
        app.run(timeout=20)
        assert not app.exception
        assert app.tabs[-1].label == '📜 VPN Logs'
        logs = app.tabs[-1]
        assert any(heading.value == 'VPN negotiation logs' for heading in logs.subheader)
        assert any('No connection attempt captured' in info.value for info in logs.info)
        assert logs.button(key='vpn_read_recent_logs').disabled is False
        read.assert_not_called()
        logs.button(key='vpn_read_recent_logs').click().run()
        assert not app.exception
        logs = app.tabs[-1]
        assert any('IKE_SA workerxy-site-to-site' in code.value for code in logs.code)
        assert any('IPsec proposal rejected' in error.value for error in logs.error)
        values = {metric.label:metric.value for metric in logs.metric}
        assert values['IKE'] == 'Established (recorded)'
        assert values['IPsec / CHILD_SA'] == 'Not established'
        read.assert_called_once()
        app.run()
        read.assert_called_once()  # No background polling after rerender.
        app.tabs[-1].button(key='vpn_clear_attempt').click().run()
        assert any('No connection attempt captured' in info.value for info in app.tabs[-1].info)
        VpnSetup(ADMIN, state_dir=tmp_path).save({**DEFAULTS,
            'VPN_REMOTE_ADDRESS':'192.0.2.10','VPN_LOCAL_ID':'local.test',
            'VPN_REMOTE_ID':'peer.test','VPN_REMOTE_SUBNET':'10.20.0.0/16'},
            psk='synthetic-psk-123456789',admin_password='synthetic-admin-12345',
            rabbitmq_password='synthetic-rabbit-12345')
        def live():
            yield {'type':'log','phase':'IKE session established',
                   'line':'[IKE] IKE_SA workerxy-site-to-site[2] established between local and peer','elapsed':.1}
            yield {'type':'result','status':'connected','phase':'Protected tunnel established',
                   'lines':['[IKE] CHILD_SA protected-subnets{2} established with SPIs test'],
                   'elapsed':.2,'message':'Protected VPN tunnel established; logging stopped.'}
        connect.side_effect = live
        app.checkbox(key='vpn_allow_changes').check().run()
        app.button(key='vpn_action_connect').click().run()
        assert not app.exception
        assert any('CHILD_SA protected-subnets' in code.value for code in app.tabs[-1].code)
        metrics = {metric.label:metric.value for metric in app.tabs[-1].metric}
        assert metrics == {'IKE':'Established','IPsec / CHILD_SA':'Established'}
        assert any('logging stopped' in success.value for success in app.tabs[-1].success)
        connect.assert_called_once()
        app.run()
        connect.assert_called_once()


def test_recent_snapshot_is_redacted_and_excludes_older_attempts(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path)
    setup.initialize_idle()
    secret = (tmp_path/'strongman-admin-password').read_text()
    output = '\n'.join([
        '01[IKE] initiating IKE_SA workerxy-site-to-site[1]',
        '01[IKE] CHILD_SA protected-subnets{1} established with SPIs old',
        '02[IKE] initiating IKE_SA workerxy-site-to-site[2]',
        '02[CFG] constraint check failed: identity required ' + secret,
        '127.0.0.1 GET /login/ ' + secret,
    ])
    with patch('utils.vpn_setup.subprocess.run', return_value=SimpleNamespace(returncode=0,stdout=output,stderr='')) as run:
        snapshot = setup.recent_negotiation_logs()
    assert secret not in str(snapshot)
    assert 'old' not in '\n'.join(snapshot['lines'])
    assert '/login/' not in str(snapshot)
    assert '[redacted]' in str(snapshot)
    assert 'identity mismatch' in snapshot['reason']
    command = run.call_args.args[0]
    assert '--follow' not in command and '--initiate' not in command
    assert command[-3:] == ['--tail','400','vpn-gateway']


def test_snapshot_is_bounded_and_requires_admin(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path)
    setup.initialize_idle()
    output = '\n'.join(f'01[CFG] diagnostic {index}' for index in range(1000))
    with patch('utils.vpn_setup.subprocess.run', return_value=SimpleNamespace(returncode=0,stdout=output,stderr='')):
        assert len(setup.recent_negotiation_logs()['lines']) == 200
    setup.authz = SimpleNamespace(is_admin=False,roles=[])
    with pytest.raises(PermissionError):
        setup.recent_negotiation_logs()
