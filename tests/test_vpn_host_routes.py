"""Hermetic checks for the standalone privileged broker; no host routes change."""
import copy
import importlib.machinery
import importlib.util
import ipaddress
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / 'scripts/workerxy-vpn-route'
loader = importlib.machinery.SourceFileLoader('workerxy_vpn_route_test', str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
broker = importlib.util.module_from_spec(spec)
loader.exec_module(broker)
OWNER = '1000:' + 'a'*32
PLAN = {'dst':'172.16.250.0/24','gateway':'172.30.0.2','dev':'br-test',
        'prefsrc':'172.30.0.1','metric':broker.METRIC}


class Kernel:
    def __init__(self):
        self.routes = [{'dst':'default','gateway':'192.168.81.2','dev':'ens33','prefsrc':'192.168.81.136'},
                       {'dst':'172.30.0.0/24','dev':'br-test','prefsrc':'172.30.0.1'}]
        self.changes = []
        self.policy_override = False
        self.forwarding = '1'
        self.child = {'name':'protected-subnets','state':'INSTALLED',
                      'local-ts':['172.30.0.0/24'],'remote-ts':['172.16.250.0/24']}
        self.fail_add = None
        self.gateway = {'running':True,
            'labels':{'com.docker.compose.project':'workerxy-vpn','com.docker.compose.service':'vpn-gateway'},
            'networks':{'vpn-edge':{'IPAddress':'172.30.0.2','Gateway':'172.30.0.1','IPPrefixLen':24}}}

    def __call__(self,args):
        if args[0] == broker.DOCKER:
            if args[1] == 'inspect':
                return json.dumps(self.gateway)
            if 'cat' in args:
                return self.forwarding
            return json.dumps([{'workerxy-site-to-site':{'state':'ESTABLISHED','remote-host':'192.168.81.251',
                                'child-sas':{'protected-subnets-1':self.child}}}])
        if 'link' in args:
            return json.dumps([{'linkinfo':{'info_kind':'bridge'}}])
        if 'addr' in args:
            return json.dumps([{'addr_info':[{'local':'172.30.0.1'}]}])
        if 'show' in args:
            result = self.routes
            if 'proto' in args:
                result = [item for item in result if item.get('protocol') == broker.PROTOCOL]
            return json.dumps(result)
        if 'get' in args:
            target = ipaddress.IPv4Address(args[args.index('get')+1])
            matches = [item for item in self.routes if item['dst'] != 'default'
                       and target in ipaddress.IPv4Network(item['dst'])]
            if self.policy_override and target != ipaddress.IPv4Address('172.30.0.2'):
                matches = []
            return json.dumps([max(matches,key=lambda r:ipaddress.IPv4Network(r['dst']).prefixlen)
                               if matches else self.routes[0]])
        action = args[3]
        route = {'dst':args[4],'gateway':args[args.index('via')+1],'dev':args[args.index('dev')+1],
                 'prefsrc':args[args.index('src')+1],'metric':int(args[args.index('metric')+1]),
                 'protocol':args[args.index('proto')+1]}
        self.changes.append((action, route))
        if action == 'add':
            if route['dst'] == self.fail_add or any(item['dst']==route['dst'] and item.get('metric')==route['metric'] for item in self.routes):
                raise broker.RouteError('Synthetic kernel add failure')
            self.routes.append(route)
            if ipaddress.IPv4Network(route['dst']).prefixlen == 32:
                route['dst'] = str(ipaddress.IPv4Network(route['dst']).network_address)
        elif action == 'del':
            self.routes = [item for item in self.routes if broker.route_key(item) != broker.route_key(route)]
        else:
            raise AssertionError('Unexpected mutation')
        return ''


def test_discovery_uses_bridge_source_inside_negotiated_selector():
    assert broker.discover(Kernel(),1000) == [PLAN]


@pytest.mark.parametrize('scenario', ['no_child','wrong_local','overlap','peer_transport','no_forwarding','remote_docker'])
def test_unsafe_or_unusable_route_is_rejected(scenario):
    kernel = Kernel()
    if scenario == 'no_child': kernel.child['state'] = 'CREATED'
    elif scenario == 'wrong_local': kernel.child['local-ts'] = ['172.30.0.2/32']
    elif scenario == 'overlap': kernel.child['remote-ts'] = ['172.30.0.0/24']
    elif scenario == 'peer_transport': kernel.child['remote-ts'] = ['192.168.81.0/24']
    elif scenario == 'no_forwarding': kernel.forwarding = '0'
    elif scenario == 'remote_docker': kernel.gateway['networks']['vpn-edge']['IPAddress'] = '10.200.0.2'
    with pytest.raises(broker.RouteError):
        broker.discover(kernel,1000)
    assert not kernel.changes


def test_apply_is_idempotent_and_remove_keeps_unrelated_routes(tmp_path):
    kernel = Kernel()
    original = copy.deepcopy(kernel.routes)
    result = broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    assert result['ready']
    assert result['routes'][0]['prefsrc'] == '172.30.0.1'
    broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    assert len([action for action,_ in kernel.changes if action=='add']) == 1
    broker.change('remove',[],OWNER,tmp_path,kernel,1000)
    assert kernel.routes == original


@pytest.mark.parametrize('destination', ['172.16.250.0/24','172.16.250.10/32'])
def test_foreign_and_more_specific_routes_are_never_overwritten(tmp_path,destination):
    kernel = Kernel()
    kernel.routes.append({'dst':destination,'gateway':'192.168.81.9','dev':'ens33'})
    before = copy.deepcopy(kernel.routes)
    with pytest.raises(broker.RouteError,match='conflicts'):
        broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    assert kernel.routes == before and not kernel.changes


def test_another_owner_cannot_adopt_or_delete_a_managed_route(tmp_path):
    kernel = Kernel()
    broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    other = '1000:' + 'b'*32
    with pytest.raises(broker.RouteError):
        broker.change('apply',[PLAN],other,tmp_path,kernel,1000)
    broker.change('remove',[],other,tmp_path,kernel,1000)
    assert any(item['dst']==PLAN['dst'] for item in kernel.routes)


def test_failed_verification_rolls_back_only_new_owned_routes(tmp_path):
    kernel = Kernel()
    original = copy.deepcopy(kernel.routes)
    kernel.policy_override = True
    with pytest.raises(broker.RouteError,match='Kernel route lookup'):
        broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    assert kernel.routes == original


def test_partial_apply_rolls_back_and_changed_foreign_route_is_preserved(tmp_path):
    kernel = Kernel()
    second = {**PLAN,'dst':'172.16.251.0/24'}
    kernel.fail_add = second['dst']
    with pytest.raises(broker.RouteError):
        broker.change('apply',[PLAN,second],OWNER,tmp_path,kernel,1000)
    assert not any(item['dst']==PLAN['dst'] for item in kernel.routes)
    kernel.fail_add = None
    broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    route = next(item for item in kernel.routes if item['dst']==PLAN['dst'])
    route['protocol'] = 'static'
    before = copy.deepcopy(kernel.routes)
    result = broker.change('remove',[],OWNER,tmp_path,kernel,1000)
    assert result['not_removed'] == [PLAN['dst']]
    assert kernel.routes == before


def test_ownership_intent_recovers_an_interrupted_apply(tmp_path):
    kernel = Kernel()
    broker.write_state(tmp_path,{OWNER:[PLAN]})
    kernel(broker.route_args('add',PLAN))
    assert broker.change('inspect',[PLAN],OWNER,tmp_path,kernel,1000)['ready']
    broker.change('remove',[],OWNER,tmp_path,kernel,1000)
    assert not any(item['dst']==PLAN['dst'] for item in kernel.routes)


def test_kernel_host_route_without_cidr_suffix_is_still_owned(tmp_path):
    kernel = Kernel()
    route = {**PLAN,'dst':'172.16.250.10/32'}
    assert broker.change('apply',[route],OWNER,tmp_path,kernel,1000)['ready']
    assert broker.change('inspect',[route],OWNER,tmp_path,kernel,1000)['ready']
    broker.change('remove',[],OWNER,tmp_path,kernel,1000)
    assert not any(item['dst']=='172.16.250.10' for item in kernel.routes)


def test_refresh_changes_only_an_owned_gateway_and_recovers_on_add_failure(tmp_path):
    kernel = Kernel()
    broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)
    changed = {**PLAN,'gateway':'172.30.0.3'}
    kernel.fail_add = PLAN['dst']
    with pytest.raises(broker.RouteError):
        broker.change('apply',[changed],OWNER,tmp_path,kernel,1000)
    # The synthetic failure also blocks restoring the old route. Its intent is
    # retained so a subsequent controlled apply can reconcile it.
    kernel.fail_add = None
    assert broker.change('apply',[PLAN],OWNER,tmp_path,kernel,1000)['ready']
    assert broker.change('apply',[changed],OWNER,tmp_path,kernel,1000)['ready']
    assert next(item for item in kernel.routes if item['dst']==PLAN['dst'])['gateway']=='172.30.0.3'
