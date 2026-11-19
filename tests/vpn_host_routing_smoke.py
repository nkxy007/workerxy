"""NAT-free forwarding through IPsec from a separate simulated WorkerXY host.

Only disposable containers/private Docker networks are changed. The real host's
managed routes, live gateway and operator credentials are never used.
"""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from utils.vpn_negotiation import connection_events


def main():
    tag = uuid.uuid4().hex[:10]
    lan, wan = 'workerxy-route-lan-'+tag, 'workerxy-route-wan-'+tag
    gateway, peer, host = ('workerxy-route-'+name+'-'+tag for name in ('gw','peer','host'))
    names = [gateway,peer,host]
    base = Path(tempfile.mkdtemp(prefix='workerxy-host-route-smoke-'))
    psk,password = 'synthetic-route-psk-123456789','synthetic-route-admin-123456789'
    for name,value in [('psk',psk),('password',password)]:
        (base/name).write_text(value)
        (base/name).chmod(0o600)
    def docker(*args,check=True):
        result = subprocess.run(['docker',*args],capture_output=True,text=True,timeout=60)
        if check and result.returncode:
            raise RuntimeError('Private route test failed: '+result.stderr[-1500:])
        return result
    def network(name):
        docker('network','create','--internal',name)
        return json.loads(docker('network','inspect',name).stdout)[0]['IPAM']['Config'][0]
    try:
        local,transport = network(lan),network(wan)
        local_net,wan_net = ipaddress.ip_network(local['Subnet']),ipaddress.ip_network(transport['Subnet'])
        gw_lan,host_lan = (str(local_net.network_address+i) for i in (2,3))
        gw_wan,peer_wan,host_wan = (str(wan_net.network_address+i) for i in (2,3,4))
        for index,name in enumerate((gateway,peer)):
            data = base/str(index)
            data.mkdir(mode=0o700)
            docker('run','-d','--name',name,'--network',wan,'--ip',gw_wan if index==0 else peer_wan,
                '--cap-add','NET_ADMIN','--sysctl','net.ipv4.ip_forward=1',
                '--mount',f'type=bind,src={data},dst=/var/lib/strongman',
                '--mount',f'type=bind,src={base/"psk"},dst=/run/secrets/vpn_psk,readonly',
                '--mount',f'type=bind,src={base/"password"},dst=/run/secrets/strongman_admin_password,readonly',
                '-e','VPN_BOOTSTRAP_ENABLED=true','-e','VPN_START_ACTION=none',
                '-e','VPN_REMOTE_ADDRESS='+(peer_wan if index==0 else gw_wan),
                '-e','VPN_LOCAL_ID='+('fqdn:gateway.test' if index==0 else 'keyid:peer.test'),
                '-e','VPN_REMOTE_ID='+('keyid:peer.test' if index==0 else 'fqdn:gateway.test'),
                '-e','VPN_LOCAL_SUBNET='+(local['Subnet'] if index==0 else '198.18.0.1/32'),
                '-e','VPN_REMOTE_SUBNET='+('198.18.0.1/32' if index==0 else local['Subnet']),
                '-e','VPN_IKE_PROPOSALS=aes256gcm16-prfsha384-ecp384',
                '-e','VPN_ESP_PROPOSALS=aes256gcm16','workerxy-strongswan:vpn-setup-check')
        docker('network','connect','--ip',gw_lan,lan,gateway)
        docker('exec',peer,'ip','addr','add','198.18.0.1/32','dev','lo')
        docker('run','-d','--name',host,'--network',wan,'--ip',host_wan,'--cap-add','NET_ADMIN',
               '--entrypoint','sleep','workerxy-strongswan:vpn-setup-check','300')
        docker('network','connect','--ip',host_lan,lan,host)
        transport_lookup=json.loads(docker('exec',host,'ip','-j','-4','route','get',peer_wan).stdout)[0]
        docker('exec',host,'ip','route','replace','default','via',transport['Gateway'],'dev',transport_lookup['dev'])
        before=json.loads(docker('exec',host,'ip','-j','-4','route','get','198.18.0.1').stdout)[0]
        assert before['prefsrc']==host_wan
        for name in (gateway,peer):
            for _ in range(45):
                if docker('exec',name,'/usr/local/bin/strongswan-healthcheck',check=False).returncode==0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Private VPN peer did not become healthy')
        events=list(connection_events(['docker','exec',gateway,'stdbuf','-oL','-eL','swanctl',
            '--initiate','--child','protected-subnets','--timeout','20'],
            cwd=ROOT,env=os.environ.copy(),secrets=[psk,password],timeout=30))
        if events[-1]['status']!='connected':
            raise RuntimeError('Private IPsec tunnel failed: '+'\n'.join(events[-1]['lines']))
        print('PASS: private VPN forwarding tunnel installed; simulated host initially uses its normal route',flush=True)
        docker('cp',str(ROOT/'scripts/workerxy-vpn-route'),host+':/tmp/route-broker.py')
        apply = """import json,runpy,subprocess
from pathlib import Path
h=runpy.run_path('/tmp/route-broker.py')
def run(args):
 p=subprocess.run(args,capture_output=True,text=True,check=True); return p.stdout
lookup=json.loads(run(['ip','-j','-4','route','get',GW]))[0]
plan=[{'dst':'198.18.0.1/32','gateway':GW,'dev':lookup['dev'],'prefsrc':SRC,'metric':h['METRIC']}]
state=Path('/tmp/route-state'); state.mkdir(mode=0o700,exist_ok=True)
assert h['change']('apply',plan,'0:'+'a'*32,state,run,0)['ready']
Path('/tmp/route-plan').write_text(json.dumps(plan))
actual=json.loads(run(['ip','-j','-4','route','get','198.18.0.1']))[0]
assert actual['gateway']==GW and actual['prefsrc']==SRC
""".replace('GW',repr(gw_lan)).replace('SRC',repr(host_lan))
        docker('exec',host,'python3','-c',apply)
        nat=docker('exec',gateway,'iptables','-t','nat','-S').stdout
        # Docker's loopback DNS proxy rewrites its ephemeral source port to 53.
        # Those rules cannot match forwarded application traffic.
        translations=[line for line in nat.splitlines() if '-j SNAT' in line or '-j MASQUERADE' in line]
        assert all('-s 127.0.0.11/32 ' in line and '--to-source :53' in line
                   for line in translations), nat
        receiver="""import json,socket
from pathlib import Path
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.settimeout(20)
s.bind(('198.18.0.1',39099));Path('/tmp/receiver-ready').touch()
data,address=s.recvfrom(100);s.sendto(json.dumps({'source':address[0],'data':data.decode()}).encode(),address)
"""
        docker('exec','-d',peer,'python3','-c',receiver)
        for _ in range(50):
            if docker('exec',peer,'test','-f','/tmp/receiver-ready',check=False).returncode==0:
                break
            time.sleep(.1)
        sender="""import json,socket
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.settimeout(10)
s.sendto(b'host-route-check',('198.18.0.1',39099));reply=json.loads(s.recvfrom(1000)[0])
assert reply['source']==SRC and reply['data']=='host-route-check',reply
""".replace('SRC',repr(host_lan))
        docker('exec',host,'python3','-c',sender)
        print('PASS: unbound application traffic crosses IPsec with the protected source unchanged; no SNAT',flush=True)
        remove="""import json,runpy,subprocess
from pathlib import Path
h=runpy.run_path('/tmp/route-broker.py')
def run(args): return subprocess.run(args,capture_output=True,text=True,check=True).stdout
h['change']('remove',[],'0:'+'a'*32,Path('/tmp/route-state'),run,0)
actual=json.loads(run(['ip','-j','-4','route','get','198.18.0.1']))[0]
assert actual['prefsrc']==SRC
""".replace('SRC',repr(host_wan))
        docker('exec',host,'python3','-c',remove)
        assert 'INSTALLED' in docker('exec',gateway,'swanctl','--list-sas').stdout
        print('PASS: removing the owned route restores normal routing and leaves the VPN installed',flush=True)
    finally:
        for name in names:
            docker('rm','-f',name,check=False)
        for name in (lan,wan):
            docker('network','rm',name,check=False)


if __name__=='__main__':
    main()
