"""Interactive credential onboarding shared by source and packaged installs."""
import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

# Keep one spelling per alias family; the runtime resolves provider aliases.
CREDENTIAL_KEYS = (
    'OPENAI_KEY', 'GROQ_KEY', 'ANTHROPIC_KEY', 'GEMINI_KEY', 'GROK_KEY',
    'DEEPSEEK_API_KEY', 'CEREBRAS_KEY', 'QWEN_CLOUD_API_KEY', 'TAVILY_SEARCH_KEY',
    'LLM_PROXY_API_KEY', 'LLM_PROXY_BASE_URL', 'DISCORDID', 'DISCORD_API_KEY',
    'DISCORD_URI', 'DISCORD_PERMISSION_CHANNEL', 'DISCORD_PERMISSION_WEBHOOK',
    'SLACK_PERMISSION_WEBHOOK', 'SLACK_BOT_AUTH_TOKEN', 'SLACK_BOT_SOCKET_TOKEN',
    'RABBITMQUSER', 'RABBITMQ_PASSWORD', 'DEVICES_SSH_USERNAME',
    'DEVICES_SSH_PASSWORD', 'DEVICES_SSH_ENABLE_PASSWORD', 'SERVER_USERNAME',
    'SERVER_PASSWORD', 'CLOUD_DESKTOP_USER', 'CLOUD_DESKTOP_PASSWORD',
    'EVE_NG_HOST', 'EVE_NG_USERNAME', 'EVE_NG_PASSWORD', 'EVE_NG_LAB_PATH',
    'API_AC5_MIST_COM_ORGID', 'API_AC5_MIST_COM_TOKEN',
    'API_AC5_MIST_COM_TOKEN_SCHEME', 'SERVICENOW_INSTANCE_URL',
    'SERVICENOW_ACCESS_TOKEN', 'SERVICENOW_SERVER_NAME', 'JIRA_API_TOKEN',
    'JIRA_API_TOKEN_SCOPED', 'JIRA_BASE_URL', 'JIRA_USER',
)
PACKAGED_KEYS = tuple(k for k in CREDENTIAL_KEYS if not k.startswith('RABBITMQ'))


def read_private(path, limit=131072):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_size > limit):
            raise ValueError('Credential input must be a private owned regular file')
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise ValueError('Credential input is oversized')
    return value


def write_private(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Credential destination directory is unsafe')
    if path.exists() or path.is_symlink():
        read_private(path)  # Never replace symlinks, foreign files or malformed paths.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(value.encode() if isinstance(value, str) else value)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_credentials(path):
    path = Path(path)
    values = json.loads(read_private(path)) if path.exists() or path.is_symlink() else {}
    if not isinstance(values, dict) or any(not isinstance(v, str) for v in values.values()):
        raise ValueError('Credentials must be a JSON object with string values')
    return values


def prompt_credentials(values, keys=CREDENTIAL_KEYS):
    values = dict(values)
    from utils.container_secrets import ALIASES
    for key in keys:
        family = next((names for names in ALIASES if key in names), (key,))
        configured = next((values[name] for name in family if values.get(name)), None)
        if configured:
            print(f'[*] {key} is already configured; kept existing value.')
            continue
        value = getpass.getpass(f'[?] {key} (hidden; Enter to skip): ')
        if value:
            for name in family:
                values.pop(name, None)
            values[key] = value
        elif not any(name in values for name in family):
            values[key] = ''
    return values


def save_credentials(path, values):
    data = json.dumps(values, indent=2) + '\n'
    if len(data.encode()) > 65536:
        raise ValueError('Credential JSON is oversized')
    write_private(path, data)


def _settings(path):
    text = read_private(path, 65536).decode()
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            raise ValueError('Installation configuration is malformed')
        if key in values:
            raise ValueError('Installation configuration contains duplicate settings')
        values[key] = value.strip().strip('\"\'')
    return text, values


def _validate_settings(updates):
    for value in updates.values():
        if any(c in value for c in '\r\n\0$\"\''):
            raise ValueError('Credential source settings must be literal single-line values')


def _select_source(path, text, updates):
    _validate_settings(updates)
    lines = [line for line in text.splitlines() if line.partition('=')[0] not in updates]
    lines.extend(f'{name}={value}' for name, value in updates.items())
    write_private(path, '\n'.join(lines) + '\n')


def _local_values(providers, legacy=None):
    from utils import container_secrets as sources
    values = read_credentials(providers / 'creds.json')
    # Existing individual files retain their documented runtime precedence.
    individual = {}
    for key in sorted(sources.ALLOWED_KEYS - {'VAULT_TOKEN'}):
        path = providers / key
        if not path.exists() and not path.is_symlink():
            continue
        individual[key] = read_private(path, 65536).decode().strip()
    sources._validate(individual)
    for key, value in individual.items():
        family = next((names for names in sources.ALIASES if key in names), (key,))
        for alias in family:
            values.pop(alias, None)
        values[key] = value
    if not values and not individual and legacy is not None:
        values = read_credentials(legacy)
    sources._validate(values)
    return values


def _mounted_path(root, path):
    for prefix, folder in (('/run/provider-credentials/', 'providers'), ('/data/home/', 'home')):
        if path.startswith(prefix):
            candidate = root / folder / path.removeprefix(prefix)
            if (root / folder).resolve() not in candidate.resolve().parents:
                raise ValueError('Credential file must stay inside its mounted directory')
            return candidate
    raise ValueError('Credential file must use a mounted provider or home path')


def configure_installation(root, *, template=False):
    root = Path(root)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Use an initialized private installation owned by this user')
    from utils.vault_credentials import decrypt_local_vault, encrypt_local_vault, hashicorp_client
    providers = root / 'providers'
    info = providers.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Provider directory must be private and owned')
    marker = root / 'home/.net-deepagent/interface-installation.json'
    identity = json.loads(read_private(marker))
    if identity['uid'] != os.getuid() or identity['gid'] != os.getgid():
        raise ValueError('Installation owner differs')
    fd = os.open(root / '.credential-setup.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = root / 'compose.env'
        text, settings = _settings(config)
        legacy = (root / 'home/.net-deepagent/creds.json'
                  if settings.get('CREDENTIALS_LEGACY_FALLBACK', 'true') == 'true' else None)
        values = _local_values(providers, legacy)
        if template:
            from utils.container_secrets import ALIASES
            for key in PACKAGED_KEYS:
                family = next((f for f in ALIASES if key in f), (key,))
                if not any(k in values for k in family):
                    values[key] = ''
            save_credentials(providers / 'creds.json', values)
            print('Credential template saved in providers/creds.json; existing values and source selection preserved.')
            return
        current = settings.get('CREDENTIALS_SOURCE', 'files')
        print('Credential source: 1) JSON files  2) Local encrypted Vault  3) HashiCorp Vault')
        default = {'files': '1', 'local-vault': '2', 'hashicorp': '3'}.get(current, '1')
        choice = input(f'Select source [{default}]: ').strip() or default
        if choice not in {'1', '2', '3'}:
            raise ValueError('Select 1, 2 or 3')
        mode = {'1': 'files', '2': 'local-vault', '3': 'hashicorp'}[choice]
        updates = {'CREDENTIALS_SOURCE': mode}
        if choice in {'1', '2'}:
            password_path = _mounted_path(root, settings.get('LOCAL_VAULT_PASSWORD_FILE') or '/run/provider-credentials/VAULT_PASSWORD')
            vault_path = _mounted_path(root, settings.get('LOCAL_VAULT_FILE') or '/run/provider-credentials/.creds.vault')
            saved_password = None
            if current == 'local-vault' and vault_path.exists():
                saved_password = (read_private(password_path).decode().rstrip('\r\n') if password_path.exists()
                                  else getpass.getpass('Existing Vault password: '))
                try:
                    values = decrypt_local_vault(read_private(vault_path), saved_password)
                except Exception:
                    raise ValueError('Existing local Vault could not be unlocked; active source unchanged') from None
            values = prompt_credentials(values, PACKAGED_KEYS)
            from utils.container_secrets import _accepted
            _accepted(values)
            if choice == '1':
                save_credentials(providers / 'creds.json', values)
            else:
                print('The unattended container unlocks the Vault using a private VAULT_PASSWORD file.')
                password = getpass.getpass('Vault password (Enter keeps saved password): ')
                if not password and saved_password:
                    password = saved_password
                elif not password or password != getpass.getpass('Confirm Vault password: '):
                    raise ValueError('Vault passwords must be nonempty and match')
                # Stage both files first; old active Vault/password stay intact
                # until the single atomic source-configuration update commits.
                staged = Path(tempfile.mkdtemp(prefix='.vault-', dir=providers))
                write_private(staged / '.creds.vault', encrypt_local_vault(values, password))
                write_private(staged / 'VAULT_PASSWORD', password)
                updates.update(LOCAL_VAULT_FILE=f'/run/provider-credentials/{staged.name}/.creds.vault',
                               LOCAL_VAULT_PASSWORD_FILE=f'/run/provider-credentials/{staged.name}/VAULT_PASSWORD')
        else:
            for key, label, default_value in (
                ('VAULT_ADDR', 'Vault URL', ''), ('VAULT_MOUNT', 'KV v2 mount', 'secret'),
                ('VAULT_PATH', 'Secret path', 'workerxy'), ('VAULT_NAMESPACE', 'Namespace (optional)', ''),
                ('VAULT_CACERT', 'CA certificate container path (optional)', ''),
            ):
                default_value = settings.get(key, default_value)
                updates[key] = input(f'{label} [{default_value}]: ').strip() or default_value
            updates['VAULT_TIMEOUT'] = settings.get('VAULT_TIMEOUT', '10')
            token_path = _mounted_path(root, settings.get('VAULT_TOKEN_FILE') or '/run/provider-credentials/VAULT_TOKEN')
            token = getpass.getpass('Vault token (Enter keeps saved token): ')
            if not token and token_path.exists():
                token = read_private(token_path).decode().strip()
            if not token:
                raise ValueError('Vault token is required')
            upload = input('Upload local credentials? Requires read/create/update access [y/N]: ').lower() == 'y'
            _validate_settings(updates)
            options = dict(settings, **updates)
            # Runtime container paths refer to this writable setup mount here.
            ca = options.get('VAULT_CACERT', '')
            if ca.startswith('/run/provider-credentials/'):
                options['VAULT_CACERT'] = str(_mounted_path(root, ca))
            client = hashicorp_client(token, options)
            try:
                import hvac
                try:
                    record = client.secrets.kv.v2.read_secret_version(path=updates['VAULT_PATH'],
                        mount_point=updates['VAULT_MOUNT'], raise_on_deleted_version=True)
                except hvac.exceptions.InvalidPath:
                    if not upload:
                        raise ValueError('Vault secret does not exist') from None
                    record = {'data': {'data': {}, 'metadata': {'version': 0}}}
                existing = record['data']['data']
                if not isinstance(existing, dict):
                    raise ValueError('Vault credentials must be a JSON object')
                if upload:
                    from utils.container_secrets import ALIASES
                    values = prompt_credentials(values, PACKAGED_KEYS)
                    save_credentials(providers / 'creds.json', values)
                    merged = dict(existing)
                    for key, value in values.items():
                        if not value or key.startswith('VAULT_'):
                            continue
                        for family in ALIASES:
                            if key in family:
                                for alias in family:
                                    merged.pop(alias, None)
                        merged[key] = value
                    if len(json.dumps(merged).encode()) > 65536:
                        raise ValueError('Vault data is oversized')
                    client.secrets.kv.v2.create_or_update_secret(path=updates['VAULT_PATH'],
                        mount_point=updates['VAULT_MOUNT'], secret=merged,
                        cas=record['data']['metadata']['version'])
                    existing = client.secrets.kv.v2.read_secret_version(path=updates['VAULT_PATH'],
                        mount_point=updates['VAULT_MOUNT'], raise_on_deleted_version=True)['data']['data']
                from utils.container_secrets import _accepted
                if len(json.dumps(existing).encode()) > 65536:
                    raise ValueError('Vault data is oversized')
                if not any(_accepted(existing).values()):
                    raise ValueError('Vault has no configured WorkerXY credentials')
            except Exception:
                raise ValueError('Vault setup failed; check access, TLS and KV v2 settings. Source selection unchanged.') from None
            finally:
                client.adapter.close()
            staged = Path(tempfile.mkdtemp(prefix='.vault-', dir=providers))
            write_private(staged / 'VAULT_TOKEN', token)
            updates['VAULT_TOKEN_FILE'] = f'/run/provider-credentials/{staged.name}/VAULT_TOKEN'
        _select_source(config, text, updates)
        print(f'Credential source saved: {mode}. Existing accounts, application state and runtime keys preserved.')
        if choice in {'2', '3'} and (providers / 'creds.json').exists():
            if input('Remove plaintext providers/creds.json now? [y/N]: ').lower() == 'y':
                (providers / 'creds.json').unlink()
        print('Individual credential files remain unchanged. Restart MCP and the active frontend to reload credentials.')


def main(root='/installation', argv=None):
    parser = argparse.ArgumentParser(description='Configure WorkerXY provider/device credentials and Vault sources')
    parser.add_argument('--template', action='store_true', help='Create/update the credential template without prompts or changing source')
    args = parser.parse_args(argv)
    if not (Path(root) / 'home/.net-deepagent/interface-installation.json').is_file():
        raise ValueError('Run initialize before configuring credentials')
    if not args.template and not sys.stdin.isatty():
        raise ValueError('Interactive credential setup requires a terminal; use --template to create an editable JSON file')
    try:
        configure_installation(root, template=args.template)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        raise ValueError('Credential setup failed; check owned files, source settings and Vault access. Existing source is retained until setup succeeds.') from None
