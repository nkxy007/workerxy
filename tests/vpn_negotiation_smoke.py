"""Opt-in two-container IPsec/streaming check on a private internal network.

Uses synthetic secrets, publishes no host ports, and never uses the live gateway.
Run after building workerxy-strongswan:vpn-setup-check.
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
sys.path.insert(0, str(ROOT))
from utils.vpn_negotiation import connection_events


def main():
    suffix = uuid.uuid4().hex[:10]
    network = 'workerxy-negotiation-' + suffix
    names = ['workerxy-neg-server-' + suffix, 'workerxy-neg-client-' + suffix]
    base = Path(tempfile.mkdtemp(prefix='workerxy-negotiation-'))
    psk, password = 'synthetic-pair-psk-123456789', 'synthetic-pair-admin-123456789'
    for filename, value in [('psk', psk), ('password', password)]:
        (base / filename).write_text(value)
        (base / filename).chmod(0o600)

    def docker(*args, check=True):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=60)
        if check and result.returncode:
            raise RuntimeError('Docker pair check failed: ' + result.stderr[-1500:])
        return result

    try:
        docker('network', 'create', '--internal', network)
        subnet = json.loads(docker('network', 'inspect', network).stdout)[0]['IPAM']['Config'][0]['Subnet']
        addresses = [str(ipaddress.ip_network(subnet).network_address + index) for index in (2, 3)]
        identities = ['keyid:server.test', 'fqdn:client.test']
        for index, name in enumerate(names):
            data = base / str(index)
            data.mkdir(mode=0o700)
            docker('run', '-d', '--name', name, '--network', network, '--ip', addresses[index],
                '--cap-add', 'NET_ADMIN',
                '--mount', f'type=bind,src={data},dst=/var/lib/strongman',
                '--mount', f'type=bind,src={base / "psk"},dst=/run/secrets/vpn_psk,readonly',
                '--mount', f'type=bind,src={base / "password"},dst=/run/secrets/strongman_admin_password,readonly',
                '-e', 'VPN_BOOTSTRAP_ENABLED=true', '-e', 'VPN_START_ACTION=none',
                '-e', 'VPN_REMOTE_ADDRESS=' + addresses[1-index],
                '-e', 'VPN_LOCAL_ID=' + identities[index], '-e', 'VPN_REMOTE_ID=' + identities[1-index],
                '-e', f'VPN_LOCAL_SUBNET=198.18.0.{index+1}/32',
                '-e', f'VPN_REMOTE_SUBNET=198.18.0.{2-index}/32',
                '-e', 'VPN_IKE_PROPOSALS=aes256gcm16-prfsha384-ecp384',
                '-e', 'VPN_ESP_PROPOSALS=aes256gcm16', 'workerxy-strongswan:vpn-setup-check')
            docker('exec', name, 'ip', 'addr', 'add', f'198.18.0.{index+1}/32', 'dev', 'lo')
        for name in names:
            for _ in range(45):
                if docker('exec', name, '/usr/local/bin/strongswan-healthcheck', check=False).returncode == 0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Private test peer did not become healthy')
        print('PASS: two private gateway peers ready; no host ports published', flush=True)
        events = list(connection_events(['docker', 'exec', names[1], 'stdbuf', '-oL', '-eL', 'swanctl',
                     '--initiate', '--child', 'protected-subnets', '--timeout', '20'],
                     cwd=ROOT, env=os.environ.copy(), secrets=[psk, password], timeout=30))
        result = events[-1]
        if result['status'] != 'connected':
            raise RuntimeError('Private negotiation did not establish: ' + '\n'.join(result['lines']))
        assert result['phase'] == 'Protected tunnel established'
        assert result['elapsed'] < 30
        assert 'INSTALLED' in docker('exec', names[1], 'swanctl', '--list-sas').stdout
        assert psk not in str(events) and password not in str(events)
        print('PASS: live progress reaches CHILD_SA success and observation stops', flush=True)
        receiver = """import socket
from pathlib import Path
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(20)
s.bind(('198.18.0.1',39099)); Path('/tmp/udp-ready').touch()
data,address=s.recvfrom(100); s.sendto(data,address)
"""
        docker('exec', '-d', names[0], 'python3', '-c', receiver)
        for _ in range(50):
            if docker('exec', names[0], 'test', '-f', '/tmp/udp-ready', check=False).returncode == 0:
                break
            time.sleep(.1)
        sender = """import socket
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.settimeout(10)
s.bind(('198.18.0.2',0)); s.sendto(b'vpn-check',('198.18.0.1',39099))
assert s.recvfrom(100)[0]==b'vpn-check'
"""
        docker('exec', names[1], 'python3', '-c', sender)
        assert 'INSTALLED' in docker('exec', names[1], 'swanctl', '--list-sas').stdout
        print('PASS: protected-subnet traffic still works after log observation ends', flush=True)
    finally:
        for name in names:
            docker('rm', '-f', name, check=False)
        docker('network', 'rm', network, check=False)


if __name__ == '__main__':
    main()
