"""Explicit container credential source; legacy launches remain unchanged.

Files are a read-only JSON object or allow-listed individual secret files. Never
scan arbitrary home directories, log values or execute a credential file.
"""
import json
import os
from pathlib import Path
import stat

ALLOWED_KEYS=frozenset('''OPENAI_KEY OPENAI_API_KEY ANTHROPIC_KEY ANTHROPIC_API_KEY
GEMINI_KEY GEMINI_API_KEY GOOGLE_API_KEY GROQ_KEY GROQ_API_KEY DEEPSEEK_KEY
DEEPSEEK_API_KEY GROK_KEY XAI_KEY XAI_API_KEY CEREBRAS_KEY CEREBRAS_API_KEY TAVILY_SEARCH_KEY
TAVILY_API_KEY LLM_PROXY_API_KEY LLM_PROXY_BASE_URL DISCORDID DISCORD_API_THINGY
DISCORD_API_KEY DISCORD_URI DISCORD_PERMISSION_CHANNEL DISCORD_PERMISSION_WEBHOOK
SLACK_PERMISSION_WEBHOOK SLACK_BOT_AUTH_TOKEN SLACK_BOT_SOCKET_TOKEN RABBITMQUSER
RABBITMQ_USER RABBITMQ_PASSWORD RABBITMQ_HOST RABBITMQ_PORT RABBITMQ_URL RABBITMQ_VHOST
DEVICES_SSH_USERNAME DEVICES_SSH_PASSWORD DEVICES_SSH_ENABLE_PASSWORD SERVER_USERNAME
SERVER_PASSWORD SERVER_NAME CLOUD_DESKTOP_USER CLOUD_DESKTOP_PASSWORD EVE_NG_HOST
EVE_NG_PORT EVE_NG_PROTOCOL EVE_NG_USERNAME EVE_NG_PASSWORD EVE_NG_LAB_PATH
API_AC5_MIST_COM_ORGID API_AC5_MIST_COM_TOKEN API_AC5_MIST_COM_TOKEN_SCHEME
SERVICENOW_INSTANCE_URL SERVICENOW_ACCESS_TOKEN JIRA_BASE_URL JIRA_USER JIRA_API_TOKEN
WORKERXY_CONTEXT_ARCHIVE_KEY WORKERXY_SECRET_KEY WORKERXY_ROUTING_SAFETY_SECRET
VOICE_SECRET_KEY KC_CLIENT_SECRET VAULT_ADDR VAULT_TOKEN VAULT_MOUNT VAULT_PATH'''.split())


def configured():
    return bool(os.getenv('WORKERXY_CREDS_FILE') or os.getenv('WORKERXY_CREDENTIALS_DIR'))


def _read(path):
    try:
        descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(descriptor,'rb') as stream:
            metadata=os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size>65536 or metadata.st_mode & 0o022:
                raise ValueError()
            value=stream.read(65537)
        if len(value)>65536:raise ValueError()
        return value.decode('utf-8').strip()
    except (OSError,UnicodeError,ValueError):
        raise ValueError('Configured credential input is missing, unreadable, oversized or not a regular UTF-8 file') from None


def load():
    json_file=os.getenv('WORKERXY_CREDS_FILE')
    directory=os.getenv('WORKERXY_CREDENTIALS_DIR')
    if json_file and directory:
        raise ValueError('Configure one container credential source, not both file and directory')
    if not json_file and not directory:return {}
    values={}
    if json_file:
        try:values=json.loads(_read(Path(json_file)))
        except (TypeError,json.JSONDecodeError):
            raise ValueError('Configured credential JSON must be an object of allow-listed string values') from None
        if not isinstance(values,dict):raise ValueError('Configured credential JSON must be an object')
    else:
        root=Path(directory)
        if not root.is_dir() or root.is_symlink():raise ValueError('Configured credential directory is unavailable or a symbolic link')
        for key in sorted(ALLOWED_KEYS):
            path=root/key
            if path.exists() or path.is_symlink():values[key]=_read(path)
    if any(key not in ALLOWED_KEYS or not isinstance(value,str) or len(value)>65536 or '\0' in value for key,value in values.items()):
        raise ValueError('Configured credentials contain unsupported names or non-string/oversized values')
    return values
