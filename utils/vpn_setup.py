"""Admin-only setup for the host's optional Compose VPN gateway."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets as secret_generator
import shlex
import subprocess
import tempfile

DEFAULTS = {
    'VPN_REMOTE_ADDRESS': '', 'VPN_LOCAL_ID': '', 'VPN_REMOTE_ID': '',
    'VPN_LOCAL_SUBNET': '172.30.0.0/24', 'VPN_REMOTE_SUBNET': '',
    'VPN_IKE_PROPOSALS': 'aes256gcm16-prfsha384-ecp384',
    'VPN_ESP_PROPOSALS': 'aes256gcm16-ecp384', 'VPN_START_ACTION': 'none',
    'STRONGMAN_BIND_ADDRESS': '127.0.0.1', 'STRONGMAN_PORT': '1515',
    'STRONGMAN_ADMIN_USERNAME': 'admin', 'RABBITMQ_USER': 'workerxy',
    'VPN_HOST_ROUTING': 'false',
}
SECRET_FILES = {'psk': 'vpn.psk', 'admin_password': 'strongman-admin-password',
                'rabbitmq_password': 'rabbitmq-password'}

# Complete IKEv2 suites keep AEAD separate from CBC/integrity proposals.
# Keywords: https://docs.strongswan.org/docs/5.9/config/proposals.html
IKE_PROPOSALS = {
    'aes256gcm16-prfsha384-ecp384': 'AES-256-GCM · PRF SHA-384 · ECDH 384 (group 20)',
    'aes128gcm16-prfsha256-ecp256': 'AES-128-GCM · PRF SHA-256 · ECDH 256 (group 19)',
    'aes192gcm16-prfsha384-ecp384': 'AES-192-GCM · PRF SHA-384 · ECDH 384 (group 20)',
    'aes256gcm16-prfsha256-modp2048': 'AES-256-GCM · PRF SHA-256 · DH 2048 (group 14)',
    'aes256-sha256-prfsha256-modp2048': 'AES-256-CBC · SHA-256 · PRF SHA-256 · DH 2048 (group 14)',
    'aes128-sha256-prfsha256-modp2048': 'AES-128-CBC · SHA-256 · PRF SHA-256 · DH 2048 (group 14)',
    'aes256-sha384-prfsha384-modp3072': 'AES-256-CBC · SHA-384 · PRF SHA-384 · DH 3072 (group 15)',
    'aes256-sha512-prfsha512-modp4096': 'AES-256-CBC · SHA-512 · PRF SHA-512 · DH 4096 (group 16)',
    'chacha20poly1305-prfsha256-curve25519': 'ChaCha20-Poly1305 · PRF SHA-256 · Curve25519 (group 31)',
    'aes256-sha1-prfsha1-modp1536': 'Legacy compatibility · AES-256-CBC · SHA-1 · PRF SHA-1 · DH 1536 (group 5)',
    'aes256-sha1-prfsha1-modp1024': 'Legacy compatibility · AES-256-CBC · SHA-1 · PRF SHA-1 · DH 1024 (group 2)',
}
ESP_PROPOSALS = {
    'aes256gcm16-ecp384': 'AES-256-GCM · PFS ECDH 384 (group 20)',
    'aes128gcm16-ecp256': 'AES-128-GCM · PFS ECDH 256 (group 19)',
    'aes256gcm16-modp2048': 'AES-256-GCM · PFS DH 2048 (group 14)',
    'aes256-sha256-modp2048': 'AES-256-CBC · SHA-256 · PFS DH 2048 (group 14)',
    'aes128-sha256-modp2048': 'AES-128-CBC · SHA-256 · PFS DH 2048 (group 14)',
    'aes256-sha384-modp3072': 'AES-256-CBC · SHA-384 · PFS DH 3072 (group 15)',
    'chacha20poly1305-curve25519': 'ChaCha20-Poly1305 · PFS Curve25519 (group 31)',
    'aes256gcm16': 'AES-256-GCM · no separate PFS exchange',
    'aes128gcm16': 'AES-128-GCM · no separate PFS exchange',
    'aes256-sha256': 'AES-256-CBC · SHA-256 · no separate PFS exchange',
    'aes128-sha256': 'AES-128-CBC · SHA-256 · no separate PFS exchange',
}


def proposal_choices(protocol, saved):
    """Keep existing custom CLI proposals selectable without silently replacing them."""
    options = dict({'ike': IKE_PROPOSALS, 'esp': ESP_PROPOSALS}[protocol])
    selected = list(dict.fromkeys(value.strip() for value in saved.split(',') if value.strip()))
    for proposal in selected:
        options.setdefault(proposal, 'Saved custom proposal: ' + proposal)
    return options, selected


IDENTITY_TYPES = {'auto': 'Automatic', 'fqdn': 'FQDN (domain name)', 'keyid': 'Key ID'}


def split_ike_identity(value):
    """Separate supported explicit types while preserving existing auto syntax."""
    for kind in ('fqdn', 'keyid'):
        if value.startswith(kind + ':'):
            return kind, value[len(kind) + 1:]
    return 'auto', value


def format_ike_identity(kind, value):
    if kind not in IDENTITY_TYPES:
        raise VpnSetupError('Choose Automatic, FQDN or Key ID for the IKE identity type')
    value = value.strip()
    return kind + ':' + value if value and kind != 'auto' else value


class VpnSetupError(ValueError):
    pass


def _operation_failure(action, result):
    """Expose fixed diagnostic messages, never raw provider output or secrets."""
    if action in ('connect', 'disconnect'):
        diagnostic = ((getattr(result, 'stdout', '') or '') + '\n'
                      + (getattr(result, 'stderr', '') or ''))[:65536].lower()
        # Identity failures can follow an authenticated response containing a
        # CHILD_SA proposal error. Report the local constraint failure first.
        if 'constraint check failed: identity' in diagnostic or 'constraint checking failed' in diagnostic:
            return ('VPN peer identity mismatch. Match the Remote IKE identity text and type. '
                    'For a Cisco key-id, choose Key ID as the Remote IKE identity type.')
        if 'authentication_failed' in diagnostic or 'auth_failed' in diagnostic:
            return 'VPN authentication failed. Check the PSK and the IKE identities on both peers.'
        if 'no_proposal_chosen' in diagnostic or re.search(r'\bno_prop\b', diagnostic):
            return ('VPN peer rejected the offered proposal (NO_PROPOSAL_CHOSEN). '
                    'Check IKE algorithms for IKE_SA_INIT failures, or ESP/PFS policy for CHILD_SA failures.')
        if 'ts_unacceptable' in diagnostic:
            return 'VPN peer rejected the traffic selectors (TS_UNACCEPTABLE). Check local and remote protected subnets.'
        if 'peer not responding' in diagnostic or 'giving up after' in diagnostic:
            return 'VPN peer did not respond. Check the peer address and UDP 500/4500 reachability.'
        if 'is not running' in diagnostic or 'no such container' in diagnostic:
            return 'VPN gateway is not running. Use Start / apply gateway before connecting.'
    return 'Docker operation failed. Check saved settings, Docker access, available ports and gateway logs on the host.'


def require_admin(authz):
    if not authz or not (getattr(authz, 'is_admin', False)
                         or 'admin' in (getattr(authz, 'roles', None) or [])):
        raise PermissionError('VPN setup requires an administrator')


def validate_config(values):
    config = {key: str(values.get(key, value)).strip() for key, value in DEFAULTS.items()}
    for key in ('VPN_REMOTE_ADDRESS', 'VPN_LOCAL_ID', 'VPN_REMOTE_ID'):
        if not re.fullmatch(r'[A-Za-z0-9_@:.+-]{1,253}', config[key]):
            raise VpnSetupError(f'{key} requires a peer address or IKE identity without configuration syntax')
        if key != 'VPN_REMOTE_ADDRESS' and config[key] in ('fqdn:', 'keyid:'):
            raise VpnSetupError(f'{key} requires an identity value after the type')
    for key in ('VPN_IKE_PROPOSALS', 'VPN_ESP_PROPOSALS'):
        if not 1 <= len(config[key]) <= 4096:
            raise VpnSetupError(f'{key} must contain between 1 and 4096 characters across all selected suites')
        if not re.fullmatch(r'[A-Za-z0-9_,!-]+', config[key]):
            raise VpnSetupError(f'{key} contains unsupported proposal syntax')
    for key in ('STRONGMAN_ADMIN_USERNAME', 'RABBITMQ_USER'):
        if not re.fullmatch(r'[A-Za-z0-9_.@+-]{1,64}', config[key]):
            raise VpnSetupError(f'{key} contains unsupported username syntax')
    try:
        local = ipaddress.IPv4Network(config['VPN_LOCAL_SUBNET'])
        remote = ipaddress.IPv4Network(config['VPN_REMOTE_SUBNET'])
        if local.prefixlen > 29 or local.overlaps(remote):
            raise ValueError()
        ipaddress.IPv4Address(config['STRONGMAN_BIND_ADDRESS'])
        port = int(config['STRONGMAN_PORT'])
        if not 1024 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise VpnSetupError('Use non-overlapping IPv4 subnets, a local subnet /29 or larger, an IPv4 management bind address and port 1024–65535') from None
    if config['VPN_START_ACTION'] not in ('none', 'trap', 'start'):
        raise VpnSetupError('Select none, trap or start for the tunnel startup action')
    if config['VPN_HOST_ROUTING'] not in ('true', 'false'):
        raise VpnSetupError('Host routing must be enabled or disabled')
    config.update(VPN_DOCKER_SUBNET=str(local), VPN_GATEWAY_ADDRESS=str(local.network_address + 2))
    return config


class VpnSetup:
    def __init__(self, authz, *, state_dir=None, root=None):
        require_admin(authz)
        self.authz = authz
        import sysconfig
        source_root = Path(__file__).resolve().parents[1]
        installed_root = Path(sysconfig.get_path("data")) / "share" / "workerxy"
        self.root = Path(root) if root else (source_root if (source_root / "docker-compose.vpn.yml").is_file() else installed_root)
        self.directory = Path(state_dir) if state_dir else Path(
            os.environ.get('WORKERXY_VPN_CONFIG_DIR', Path.home() / '.net-deepagent' / 'vpn'))
        self.directory = self.directory.expanduser().absolute()

    @contextmanager
    def _lock(self):
        require_admin(self.authz)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        with (self.directory / '.lock').open('a') as handle:
            os.chmod(handle.name, 0o600)
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def _write(self, name, content):
        fd, temporary = tempfile.mkstemp(dir=self.directory)
        try:
            with os.fdopen(fd, 'w') as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.directory / name)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def load(self):
        require_admin(self.authz)
        try:
            values = json.loads((self.directory / 'settings.json').read_text())
            return {key: str(values.get(key, default)) for key, default in DEFAULTS.items()}
        except FileNotFoundError:
            return dict(DEFAULTS)
        except (ValueError, OSError):
            raise VpnSetupError('Saved VPN settings could not be read') from None

    def secret_status(self):
        require_admin(self.authz)
        return {key: (self.directory / name).is_file() and (self.directory / name).stat().st_size > 0
                for key, name in SECRET_FILES.items()}

    def initialize_idle(self):
        """Prepare a private, peer-free gateway without replacing saved settings."""
        with self._lock():
            if (self.directory / '.env.vpn').exists() or (self.directory / 'settings.json').exists():
                return False
            if not (self.directory / SECRET_FILES['psk']).exists():
                self._write(SECRET_FILES['psk'], '')
            if not self.secret_status()['admin_password']:
                self._write(SECRET_FILES['admin_password'], secret_generator.token_urlsafe(32))
            environment = {
                'VPN_BOOTSTRAP_ENABLED': 'false', 'VPN_START_ACTION': 'none',
                'VPN_DOCKER_SUBNET': DEFAULTS['VPN_LOCAL_SUBNET'],
                'VPN_GATEWAY_ADDRESS': '172.30.0.2',
                'STRONGMAN_BIND_ADDRESS': DEFAULTS['STRONGMAN_BIND_ADDRESS'],
                'STRONGMAN_PORT': DEFAULTS['STRONGMAN_PORT'],
                'STRONGMAN_ADMIN_USERNAME': DEFAULTS['STRONGMAN_ADMIN_USERNAME'],
                'VPN_PSK_SOURCE': str(self.directory / SECRET_FILES['psk']),
                'STRONGMAN_PASSWORD_SOURCE': str(self.directory / SECRET_FILES['admin_password']),
            }
            self._write('.env.vpn', ''.join(f'{key}={json.dumps(value)}\n' for key, value in environment.items()))
            return True

    def save(self, values, **secrets):
        require_admin(self.authz)
        config = validate_config(values)
        with self._lock():
            for key, name in SECRET_FILES.items():
                value = secrets.get(key, '')
                minimum = 12 if key == 'admin_password' else 16
                if value and (len(value) < minimum or len(value) > 4096 or '\n' in value or '\r' in value or '\0' in value):
                    raise VpnSetupError(f'{key} must be {minimum}–4096 characters on one line')
                if not value and not self.secret_status()[key]:
                    raise VpnSetupError(f'{key} is required for initial setup')
            for key, name in SECRET_FILES.items():
                if secrets.get(key):
                    self._write(name, secrets[key])
            env = {**config, 'VPN_BOOTSTRAP_ENABLED': 'true', 'VPN_PSK_SOURCE': str(self.directory / SECRET_FILES['psk']),
                   'STRONGMAN_PASSWORD_SOURCE': str(self.directory / SECRET_FILES['admin_password']),
                   'RABBITMQ_PASSWORD': (self.directory / SECRET_FILES['rabbitmq_password']).read_text()}
            # Double quotes encode backslashes (including trailing ones), while
            # doubled dollars prevent interpolation of secret contents.
            quoted = lambda value: json.dumps(value, ensure_ascii=False).replace('$', '$$')
            self._write('.env.vpn', ''.join(f'{key}={quoted(value)}\n' for key, value in env.items()))
            self._write('settings.json', json.dumps(config, indent=2) + '\n')
        return self.load()

    def command(self, action):
        require_admin(self.authz)
        commands = {
            'validate': ['config', '--quiet'],
            'start': ['up', '-d', '--build', '--force-recreate', '--wait', '--wait-timeout', '90', 'vpn-gateway'],
            'stop': ['stop', 'vpn-gateway'],
            'status': ['ps', '--format', 'json', 'vpn-gateway'],
            'connections': ['exec', '-T', 'vpn-gateway', 'swanctl', '--list-conns'],
            'tunnels': ['exec', '-T', 'vpn-gateway', 'swanctl', '--list-sas'],
            'recent_logs': ['logs', '--no-color', '--no-log-prefix', '--tail', '400', 'vpn-gateway'],
            'connect': ['exec', '-T', 'vpn-gateway', 'swanctl', '--initiate', '--child', 'protected-subnets', '--timeout', '20'],
            'disconnect': ['exec', '-T', 'vpn-gateway', 'swanctl', '--terminate', '--child', 'protected-subnets', '--timeout', '20'],
        }
        if action not in commands:
            raise VpnSetupError('Unknown VPN operation')
        return ['docker', 'compose', '--project-name', 'workerxy-vpn', '--env-file',
                str(self.directory / '.env.vpn'), '-f', str(self.root / 'docker-compose.vpn.yml'), *commands[action]]

    def shell_command(self, action):
        return shlex.join(self.command(action))

    def host_routes(self, action):
        require_admin(self.authz)
        from .vpn_host_routing import HostRoutingError, installed, operate
        if action not in ('inspect', 'apply', 'remove'):
            raise VpnSetupError('Unknown host routing operation')
        with self._lock():
            if action == 'apply' and self.load()['VPN_HOST_ROUTING'] != 'true':
                raise VpnSetupError('Enable and save host routing before applying routes')
            owner_path = self.directory / 'host-route-owner'
            if action == 'remove' and not owner_path.exists():
                return {'ok':True,'ready':False,'removed':[],'message':'No host routes owned by this setup'}
            if action == 'apply' and not installed():
                raise VpnSetupError('A one-time OS administrator installation of the host-route helper is required')
            if action == 'apply' and not owner_path.exists():
                self._write('host-route-owner', secret_generator.token_hex(16))
            owner = owner_path.read_text().strip() if owner_path.exists() else '0'*32
            if not re.fullmatch(r'[0-9a-f]{32}', owner):
                raise VpnSetupError('Host route owner file is invalid')
            try:
                if action == 'apply':
                    preview = operate('inspect', owner, self.root)
                    settings = self.load()
                    expected = ipaddress.IPv4Network(settings['VPN_REMOTE_SUBNET'])
                    local = ipaddress.IPv4Network(settings['VPN_LOCAL_SUBNET'])
                    if not preview.get('routes') or any(
                            not ipaddress.IPv4Network(route['dst']).subnet_of(expected)
                            or ipaddress.IPv4Address(route['prefsrc']) not in local
                            for route in preview['routes']):
                        raise VpnSetupError('Loaded VPN selectors do not match saved settings. Apply the gateway configuration before host routes')
                return operate(action, owner, self.root)
            except HostRoutingError as error:
                raise VpnSetupError(str(error)) from None

    def recent_negotiation_logs(self):
        """Read bounded, redacted diagnostics without connecting or following."""
        from collections import deque
        from types import SimpleNamespace
        from .vpn_negotiation import _redactor
        command = self.command('recent_logs')
        with self._lock():
            if not (self.directory / '.env.vpn').is_file():
                raise VpnSetupError('The VPN gateway has not been initialized')
            secrets = [(self.directory / name).read_text() for name in SECRET_FILES.values()
                       if (self.directory / name).is_file()]
            redact = _redactor(secrets)
            env = {key:value for key,value in os.environ.items()
                   if not key.startswith(('VPN_', 'STRONGMAN_', 'RABBITMQ_', 'COMPOSE_'))}
            try:
                result = subprocess.run(command, cwd=self.root, env=env,
                                        capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                raise VpnSetupError('Could not read gateway logs. Check Docker access and gateway availability.') from None
            if result.returncode:
                raise VpnSetupError('Could not read gateway logs. Check Docker access and gateway availability.')
            lines = []
            for line in ((result.stdout or '') + '\n' + (result.stderr or '')).splitlines():
                if len(line) <= 8192 and re.match(r'^\s*\d{0,3}\[(?:IKE|CFG|ENC|NET|KNL)\]', line):
                    lines.append(redact(line))
            starts = [index for index,line in enumerate(lines)
                      if re.search(r'initiating IKE_SA workerxy-site-to-site\[', line)]
            if starts:
                lines = lines[starts[-1]:]
            lines = list(deque(lines, maxlen=200))
            diagnostic = '\n'.join(lines)
            child_up = bool(re.search(r'CHILD_SA protected-subnets\{\d+\} established\b', diagnostic))
            failure = None
            if not child_up and any(token in diagnostic.lower() for token in (
                    'constraint check failed', 'constraint checking failed', 'auth_failed',
                    'authentication_failed', 'no_prop', 'no_proposal_chosen',
                    'ts_unacceptable', 'giving up after', 'peer not responding')):
                failure = _operation_failure('connect', SimpleNamespace(stdout=diagnostic,stderr=''))
            return {'lines':lines, 'reason':failure}

    def connect_events(self):
        """Observe exactly one Connect action, not all gateway/container logs."""
        from types import SimpleNamespace
        from .vpn_negotiation import connection_events
        command = self.command('connect')
        # swanctl is a C client: keep each VICI log line visible through pipes.
        position = command.index('swanctl')
        command[position:position] = ['stdbuf', '-oL', '-eL']
        with self._lock():
            if not (self.directory / '.env.vpn').is_file() or not all(self.secret_status().values()):
                raise VpnSetupError('Save complete VPN settings before connecting')
            secrets = [(self.directory / name).read_text() for name in SECRET_FILES.values()]
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('VPN_', 'STRONGMAN_', 'RABBITMQ_', 'COMPOSE_'))}
            for update in connection_events(command, cwd=self.root, env=env, secrets=secrets):
                if update['type'] == 'result':
                    status = update['status']
                    if status == 'connected':
                        update['message'] = 'Protected VPN tunnel established. Negotiation logging has stopped.'
                    elif status == 'timeout':
                        update['message'] = 'No tunnel confirmation before the observation timeout. Logging stopped; check active tunnels before retrying.'
                    elif status == 'output_limit':
                        update['message'] = 'Negotiation output limit reached. Logging stopped; check active tunnels and gateway diagnostics.'
                    elif status == 'unavailable':
                        update['message'] = 'Could not observe the connection. Check Docker access and gateway availability.'
                    else:
                        update['message'] = _operation_failure('connect', SimpleNamespace(
                            stdout='\n'.join(update['lines']), stderr=''))
                yield update

    def run(self, action):
        command = self.command(action)
        with self._lock():
            if not (self.directory / '.env.vpn').is_file():
                raise VpnSetupError('The VPN gateway has not been initialized')
            if action in ('start', 'connect') and not all(self.secret_status().values()):
                raise VpnSetupError('Save complete VPN settings before running gateway operations')
            # Parent process variables must not silently override the saved form.
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('VPN_', 'STRONGMAN_', 'RABBITMQ_', 'COMPOSE_'))}
            try:
                result = subprocess.run(command, cwd=self.root, env=env, capture_output=True,
                                        text=True, timeout=600 if action == 'start' else 40)
            except (OSError, subprocess.TimeoutExpired):
                raise VpnSetupError('Docker is unavailable, inaccessible or the operation timed out. Check Docker access on the Streamlit host.') from None
            if result.returncode:
                raise VpnSetupError(_operation_failure(action, result))
            output = result.stdout[:20000] if action in ('status', 'connections', 'tunnels') else 'Operation completed.'
            for name in SECRET_FILES.values():
                path = self.directory / name
                secret = path.read_text() if path.is_file() else ''
                if secret:
                    output = output.replace(secret, '[redacted]')
            return output or 'No running gateway or active tunnel was reported.'
