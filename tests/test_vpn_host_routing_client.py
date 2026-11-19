"""Host route UI/service contracts; privileged operations are always mocked."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from utils import vpn_host_routing as client
from utils.vpn_setup import DEFAULTS, VpnSetup, VpnSetupError, validate_config

ADMIN = SimpleNamespace(is_admin=True, roles=['admin'])
VALUES = {**DEFAULTS, 'VPN_REMOTE_ADDRESS':'192.0.2.10', 'VPN_LOCAL_ID':'local.test',
          'VPN_REMOTE_ID':'peer.test', 'VPN_REMOTE_SUBNET':'10.20.0.0/16', 'VPN_HOST_ROUTING':'true'}
PLAN = {'ok':True, 'version':1, 'ready':True, 'routes':[{'dst':'10.20.0.0/16',
        'gateway':'172.30.0.2', 'dev':'br-test', 'prefsrc':'172.30.0.1'}]}


def configured(tmp_path):
    setup = VpnSetup(ADMIN, state_dir=tmp_path)
    setup.save(VALUES, psk='synthetic-psk-123456789', admin_password='synthetic-admin-12345',
               rabbitmq_password='synthetic-rabbit-12345')
    return setup


def test_flag_persists_and_invalid_values_are_rejected(tmp_path):
    assert configured(tmp_path).load()['VPN_HOST_ROUTING']=='true'
    with pytest.raises(VpnSetupError):
        validate_config({**VALUES,'VPN_HOST_ROUTING':'yes'})


def test_missing_helper_and_inspect_never_create_owner(tmp_path):
    setup=configured(tmp_path)
    with patch.object(client,'installed',return_value=False), patch.object(client,'operate',return_value=PLAN) as operate:
        with pytest.raises(VpnSetupError,match='one-time OS'):
            setup.host_routes('apply')
        assert not (tmp_path/'host-route-owner').exists()
        setup.host_routes('inspect')
        operate.assert_called_once_with('inspect','0'*32,setup.root)
        assert not (tmp_path/'host-route-owner').exists()
        setup.host_routes('remove')
        assert operate.call_count==1


def test_owner_is_private_stable_and_admin_gated(tmp_path):
    setup=configured(tmp_path)
    with patch.object(client,'installed',return_value=True), patch.object(client,'operate',return_value=PLAN) as operate:
        setup.host_routes('apply')
        owner=(tmp_path/'host-route-owner').read_text()
        assert len(owner)==32 and (tmp_path/'host-route-owner').stat().st_mode & 0o777==0o600
        setup.host_routes('apply')
        assert all(call.args[1]==owner for call in operate.call_args_list)
        setup.authz=SimpleNamespace(is_admin=False,roles=[])
        with pytest.raises(PermissionError):
            setup.host_routes('remove')


@pytest.mark.parametrize('route',[{**PLAN['routes'][0],'dst':'10.99.0.0/16'},
                                  {**PLAN['routes'][0],'prefsrc':'192.0.2.1'}])
def test_loaded_selectors_must_match_saved_configuration(tmp_path,route):
    setup=configured(tmp_path)
    with patch.object(client,'installed',return_value=True), patch.object(client,'operate',return_value={**PLAN,'routes':[route]}) as operate:
        with pytest.raises(VpnSetupError,match='selectors'):
            setup.host_routes('apply')
        assert [call.args[0] for call in operate.call_args_list]==['inspect']


@pytest.mark.parametrize('payload',['not json','[]',json.dumps({'ok':True,'version':2}),
                                  json.dumps({'ok':True,'version':1,'routes':[{}]})])
def test_client_rejects_bad_responses_without_exposing_stderr(payload):
    with patch.object(client,'installed',return_value=True), patch.object(client.os,'geteuid',return_value=1000), \
         patch.object(client.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=payload,stderr='PRIVATE-DIAGNOSTIC')) as run:
        with pytest.raises(client.HostRoutingError) as error:
            client.operate('inspect','a'*32,'/unused')
        assert 'PRIVATE-DIAGNOSTIC' not in str(error.value)
        assert run.call_args.args[0][:3]==['/usr/bin/sudo','-n',str(client.HELPER)]


def test_ui_connect_shows_route_failure_separately_from_installed_ipsec(tmp_path,monkeypatch):
    configured(tmp_path)
    monkeypatch.setenv('WORKERXY_VPN_CONFIG_DIR',str(tmp_path))
    def events(self):
        yield {'type':'result','status':'connected','phase':'Protected tunnel established',
               'lines':['[IKE] CHILD_SA protected-subnets{1} established with SPIs test'],
               'elapsed':.2,'message':'Protected VPN tunnel established; logging stopped.'}
    with patch.object(VpnSetup,'connect_events',events), \
         patch.object(VpnSetup,'host_routes',side_effect=VpnSetupError('Install the OS helper')) as routes:
        app=AppTest.from_string('from ui.vpn_setup import render_vpn_setup\nfrom types import SimpleNamespace\nrender_vpn_setup(SimpleNamespace(is_admin=True,roles=["admin"]))')
        app.run(timeout=20)
        assert not app.exception
        assert app.checkbox(key='vpn_host_routing_enabled').value
        assert app.button(key='vpn_host_route_apply').disabled
        app.checkbox(key='vpn_allow_changes').check().run()
        app.button(key='vpn_action_connect').click().run()
        assert not app.exception
        routes.assert_called_once_with('apply')
        metrics={metric.label:metric.value for metric in app.metric}
        assert metrics['IPsec / CHILD_SA']=='Established'
        assert metrics['Last host routing check']=='Not ready'
        assert any('Install the OS helper' in warning.value for warning in app.warning)
