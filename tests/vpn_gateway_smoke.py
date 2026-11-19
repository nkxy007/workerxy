"""Opt-in Docker smoke check. No host ports or external network are enabled.

Build workerxy-strongswan:vpn-setup-check, then run this file directly.
Only the randomly named test container is removed. Synthetic state stays in /tmp.
"""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import uuid
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.vpn_setup import IKE_PROPOSALS, ESP_PROPOSALS


PROBE = '''
import hashlib, json, os, re, sys, urllib.request
from pathlib import Path
page = urllib.request.urlopen('http://127.0.0.1:1515/login/').read().decode()
assert 'csrfmiddlewaretoken' in page
assets = re.findall(r'(?:href|src)=["\\\'](/static/[^"\\\']+)', page)
assert assets, 'No static assets referenced'
for path in assets[:3]:
    response = urllib.request.urlopen('http://127.0.0.1:1515' + path)
    assert response.status == 200 and len(response.read()) > 0, path
root = Path('/var/lib/strongman')
assert (root / 'db.sqlite3').stat().st_size > 0
os.chdir(root)
sys.path.insert(0, '/opt/strongman')
os.environ['DJANGO_SETTINGS_MODULE'] = 'strongMan.settings.production'
import django
django.setup()
from django.contrib.auth import get_user_model
user = get_user_model().objects.get(username='admin')
assert user.is_superuser and user.check_password(Path('/run/secrets/strongman_admin_password').read_text())
marker = root / 'persistence-probe'
if marker.exists():
    assert user.first_name == 'VPN persistence probe', 'Database did not persist'
else:
    user.first_name = 'VPN persistence probe'
    user.save()
    marker.write_text('initialized')
print(json.dumps({name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                 for name in ('secret_key.txt', 'db_key.txt')}))
'''


def main():
    idle = '--idle' in sys.argv
    typed = '--typed-identities' in sys.argv
    name = 'workerxy-vpn-check-' + uuid.uuid4().hex[:10]
    base = Path(tempfile.mkdtemp(prefix='workerxy-vpn-smoke-'))
    (base / 'data').mkdir(mode=0o700)
    for filename, value in [('psk', '' if idle else 'synthetic-vpn-psk-123456789'),
                            ('password', 'synthetic-admin-password-12345')]:
        (base / filename).write_text(value)
        (base / filename).chmod(0o600)

    def docker(*args, check=True):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=90)
        if check and result.returncode:
            raise RuntimeError('Docker test command failed: ' + result.stderr[-1600:])
        return result

    try:
        docker('run', '-d', '--name', name, '--cap-add', 'NET_ADMIN', '--network', 'none',
               '--mount', f'type=bind,src={base / "data"},dst=/var/lib/strongman',
               '--mount', f'type=bind,src={base / "psk"},dst=/run/secrets/vpn_psk,readonly',
               '--mount', f'type=bind,src={base / "password"},dst=/run/secrets/strongman_admin_password,readonly',
               '-e', 'VPN_REMOTE_ADDRESS=203.0.113.10',
               '-e', 'VPN_LOCAL_ID=' + ('fqdn:' if typed else '') + 'local.example.com',
               '-e', 'VPN_REMOTE_ID=' + ('keyid:' if typed else '') + 'remote.example.com',
               '-e', 'VPN_LOCAL_SUBNET=172.30.0.0/24',
               '-e', 'VPN_REMOTE_SUBNET=10.20.0.0/16', '-e', 'VPN_START_ACTION=none',
               '-e', 'VPN_BOOTSTRAP_ENABLED=' + ('false' if idle else 'true'),
               '-e', 'VPN_IKE_PROPOSALS=' + ','.join(IKE_PROPOSALS),
               '-e', 'VPN_ESP_PROPOSALS=' + ','.join(ESP_PROPOSALS),
               'workerxy-strongswan:vpn-setup-check')
        initial = None
        for generation in range(5):
            for _ in range(45):
                if docker('exec', name, '/usr/local/bin/strongswan-healthcheck', check=False).returncode == 0:
                    break
                if docker('inspect', '--format', '{{.State.Running}}', name).stdout.strip() != 'true':
                    logs = docker('logs', name)
                    raise RuntimeError((logs.stdout + logs.stderr)[-5000:])
                time.sleep(1)
            else:
                raise RuntimeError('Gateway did not become healthy')
            response = docker('exec', name, '/opt/strongman/venv/bin/python', '-c', PROBE)
            hashes = json.loads(response.stdout.strip().splitlines()[-1])
            connections = docker('exec', name, 'swanctl', '--list-conns').stdout
            assert ('workerxy-site-to-site' not in connections) if idle else ('workerxy-site-to-site' in connections)
            assert not docker('exec', name, 'swanctl', '--list-sas').stdout.strip()
            if generation == 0:
                initial = hashes
                print('PASS: gateway, VICI, bootstrap, administrator, login and static assets', flush=True)
            else:
                assert hashes == initial, 'Keys changed across restart'
                print('PASS: persistent database and keys after restart ' + str(generation), flush=True)
            if generation < 4:
                docker('restart', name)
        docker('stop', '--time', '10', name)
        assert docker('inspect', '--format', '{{.State.ExitCode}}', name).stdout.strip() == '0'
        print('PASS: clean shutdown', flush=True)
    finally:
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    main()
