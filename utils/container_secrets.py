"""Explicit credential sources; legacy launches remain unchanged.

Files are a read-only JSON object or allow-listed individual secret files. Never
scan arbitrary home directories, log values or execute a credential file.
"""
import json
import logging
import os
from pathlib import Path
import stat

ALLOWED_KEYS=frozenset('''OPENAI_KEY OPENAI_API_KEY ANTHROPIC_KEY ANTHROPIC_API_KEY
GEMINI_KEY GEMINI_API_KEY GOOGLE_API_KEY GROQ_KEY GROQ_API_KEY DEEPSEEK_KEY
DEEPSEEK_API_KEY GROK_KEY XAI_KEY XAI_API_KEY CEREBRAS_KEY CEREBRAS_API_KEY QWEN_CLOUD_API_KEY TAVILY_SEARCH_KEY
TAVILY_API_KEY LLM_PROXY_API_KEY LLM_PROXY_BASE_URL DISCORDID DISCORD_API_THINGY
DISCORD_API_KEY DISCORD_URI DISCORD_PERMISSION_CHANNEL DISCORD_PERMISSION_WEBHOOK
SLACK_PERMISSION_WEBHOOK SLACK_BOT_AUTH_TOKEN SLACK_BOT_SOCKET_TOKEN RABBITMQUSER
RABBITMQ_USER RABBITMQ_PASSWORD RABBITMQ_HOST RABBITMQ_PORT RABBITMQ_URL RABBITMQ_VHOST
DEVICES_SSH_USERNAME DEVICES_SSH_PASSWORD DEVICES_SSH_ENABLE_PASSWORD SERVER_USERNAME
SERVER_PASSWORD SERVER_NAME CLOUD_DESKTOP_USER CLOUD_DESKTOP_PASSWORD EVE_NG_HOST
EVE_NG_PORT EVE_NG_PROTOCOL EVE_NG_USERNAME EVE_NG_PASSWORD EVE_NG_LAB_PATH
API_AC5_MIST_COM_ORGID API_AC5_MIST_COM_TOKEN API_AC5_MIST_COM_TOKEN_SCHEME
SERVICENOW_INSTANCE_URL SERVICENOW_ACCESS_TOKEN SERVICENOW_SERVER_NAME JIRA_BASE_URL JIRA_USER JIRA_API_TOKEN JIRA_API_TOKEN_SCOPED
WORKERXY_CONTEXT_ARCHIVE_KEY WORKERXY_SECRET_KEY WORKERXY_ROUTING_SAFETY_SECRET
VOICE_SECRET_KEY KC_CLIENT_SECRET VAULT_ADDR VAULT_TOKEN VAULT_MOUNT VAULT_PATH'''.split())


def configured():
    return bool(os.getenv('WORKERXY_CREDENTIALS_BACKEND') or os.getenv('WORKERXY_CREDS_FILE')
                or os.getenv('WORKERXY_CREDENTIALS_DIR'))


def _read_bytes(path, limit=65536):
    try:
        descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(descriptor,'rb') as stream:
            metadata=os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size>limit or metadata.st_mode & 0o022:
                raise ValueError()
            value=stream.read(limit+1)
        if len(value)>limit:raise ValueError()
        return value
    except (OSError,ValueError):
        raise ValueError('Configured credential input is missing, unreadable, oversized or not a regular file') from None


def _read(path):
    try:
        return _read_bytes(path).decode('utf-8').strip()
    except UnicodeError:
        raise ValueError('Configured credential input must be UTF-8') from None


# Alias families must be treated as one setting when an individual file
# overrides a JSON value; otherwise the legacy spelling can shadow the override.
ALIASES = (
    ('OPENAI_KEY', 'OPENAI_API_KEY'), ('ANTHROPIC_KEY', 'ANTHROPIC_API_KEY'),
    ('GEMINI_KEY', 'GOOGLE_API_KEY', 'GEMINI_API_KEY'),
    ('GROQ_KEY', 'GROQ_API_KEY'), ('DEEPSEEK_KEY', 'DEEPSEEK_API_KEY'),
    ('GROK_KEY', 'XAI_KEY', 'XAI_API_KEY'), ('CEREBRAS_KEY', 'CEREBRAS_API_KEY'),
    ('TAVILY_SEARCH_KEY', 'TAVILY_API_KEY'),
)
_LOG = logging.getLogger(__name__)


def _json(path, *, strict):
    try:
        values = json.loads(_read(path))
    except json.JSONDecodeError:
        raise ValueError('Configured credential JSON is malformed') from None
    return _accepted(values, strict=strict)


def _accepted(values, *, strict=False):
    if not isinstance(values, dict):
        raise ValueError('Configured credential JSON must be an object')
    unknown = set(values) - ALLOWED_KEYS
    if unknown and strict:
        raise ValueError('Configured credentials contain unsupported names')
    if unknown:
        _LOG.warning('Unsupported fields in compatible credential JSON were ignored',
            extra={'event': 'credential_fields_ignored', 'credential_count': len(unknown)})
    values = {key: value for key, value in values.items() if key in ALLOWED_KEYS}
    _validate(values)
    return values


def _scope_path(directory, filename):
    root = Path(directory) if directory else None
    if root is None or not root.is_dir() or root.is_symlink():
        raise ValueError('Configure a regular credential directory or an explicit secret path')
    return root / filename


def _local_vault(directory):
    from utils.vault_credentials import decrypt_local_vault
    vault = os.getenv('WORKERXY_VAULT_FILE')
    password_file = os.getenv('WORKERXY_VAULT_PASSWORD_FILE')
    vault = Path(vault) if vault else _scope_path(directory, '.creds.vault')
    password_file = Path(password_file) if password_file else _scope_path(directory, 'VAULT_PASSWORD')
    try:
        password = _read_bytes(password_file).decode('utf-8').rstrip('\r\n')
    except UnicodeError:
        raise ValueError('Local Vault password file must be UTF-8') from None
    if not password:
        raise ValueError('Local Vault requires a nonempty password file')
    try:
        values = decrypt_local_vault(_read_bytes(vault, 131072), password)
    except Exception:
        raise ValueError('Local Vault could not be unlocked; check file, password and encrypted format') from None
    return _accepted(values)


def _hashicorp(directory):
    from utils.vault_credentials import read_hashicorp
    token_file = os.getenv('VAULT_TOKEN_FILE')
    # Compose always supplies the scoped file reference. Direct SDK callers may
    # retain the existing VAULT_TOKEN environment workflow.
    if token_file:
        token = _read(Path(token_file))
    elif os.getenv('VAULT_TOKEN'):
        token = os.environ['VAULT_TOKEN']
    else:
        token = _read(_scope_path(directory, 'VAULT_TOKEN'))
    try:
        values = read_hashicorp(token)
    except Exception:
        raise ValueError('HashiCorp Vault could not load credentials; check address, authentication, TLS, mount and path') from None
    return _accepted(values)


def _validate(values):
    if any(not isinstance(value, str) or len(value) > 65536 or '\0' in value for value in values.values()):
        raise ValueError('Configured credentials contain non-string or oversized values')
    for names in ALIASES:
        if len({values[name] for name in names if name in values}) > 1:
            raise ValueError('Configured credential aliases conflict')
    # creds.py and CredentialsHelper must both honor installer-owned secrets.
    for key in ('WORKERXY_SECRET_KEY', 'WORKERXY_ROUTING_SAFETY_SECRET',
                'WORKERXY_CONTEXT_ARCHIVE_KEY', 'KC_CLIENT_SECRET'):
        if key in values and os.getenv(key + '_FILE') and os.getenv(key) not in (None, values[key]):
            raise ValueError('Credential source conflicts with a deployment secret')


def load():
    json_file = os.getenv('WORKERXY_CREDS_FILE')
    directory = os.getenv('WORKERXY_CREDENTIALS_DIR')
    mode = os.getenv('WORKERXY_CREDENTIALS_BACKEND') or 'files'
    if not configured():
        return {}
    values, source = {}, 'none'
    try:
        if mode not in {'files', 'local-vault', 'hashicorp', 'environment'}:
            raise ValueError('Unsupported credential source; select files, local-vault, hashicorp or environment')
        if json_file and (directory or mode != 'files'):
            raise ValueError('Explicit credential JSON cannot be combined with another source')
        if mode == 'local-vault':
            source = mode
            values = _local_vault(directory)
        elif mode == 'hashicorp':
            source = mode
            values = _hashicorp(directory)
        elif mode == 'environment':
            source = mode
            values = {key: os.environ[key] for key in ALLOWED_KEYS if key in os.environ}
        elif json_file:
            source = 'explicit-json'
            values = _json(Path(json_file), strict=True)
        elif directory:
            root = Path(directory)
            if not root.is_dir() or root.is_symlink():
                raise ValueError('Configured credential directory is unavailable or a symbolic link')
            combined = root / 'creds.json'
            if combined.exists() or combined.is_symlink():
                source = 'directory-json'
                values = _json(combined, strict=False)
            individual = {}
            for key in sorted(ALLOWED_KEYS):
                path = root / key
                if path.exists() or path.is_symlink():
                    individual[key] = _read(path)
            _validate(individual)
            if individual:
                for names in ALIASES:
                    if set(names) & individual.keys():
                        values = {key: value for key, value in values.items() if key not in names}
                values.update(individual)
                if source == 'none': source = 'directory'
            # An explicitly populated service directory remains exclusive.
            # Only an empty directory may use the supported shared home file.
            if source == 'none' and os.getenv('WORKERXY_CREDENTIALS_LEGACY_FALLBACK') == 'true':
                legacy = Path.home() / '.net-deepagent' / 'creds.json'
                if legacy.parent.is_symlink():
                    raise ValueError('Legacy credential directory must not be a symbolic link')
                if legacy.exists() or legacy.is_symlink():
                    source = 'home-json'
                    values = _json(legacy, strict=False)
        else:
            raise ValueError('File credential source requires a file or directory')
        _validate(values)
    except ValueError:
        _LOG.error('Credential source rejected; check JSON, permissions and alias consistency',
            extra={'event': 'credential_source_rejected', 'credential_source': source})
        raise
    _LOG.info('Credential source loaded', extra={'event': 'credential_source_loaded',
        'credential_source': source, 'credential_count': sum(bool(value) for value in values.values())})
    return values
