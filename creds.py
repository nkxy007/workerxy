import json
import sys
import logging
from pathlib import Path
import os

#TODO: the bolw variables need to be in .env file and this file is only used for laoding .env no reference to what vars are in there
# we can use pydantic settings to control what vars to accept

OPENAI_KEY = ""
GROQ_KEY = ""
ANTHROPIC_KEY = ""
TAVILY_SEARCH_KEY = ""
GEMINI_KEY = ""
GROK_KEY = ""
DEEPSEEK_API_KEY = ""
LLM_PROXY_API_KEY = ""
LLM_PROXY_BASE_URL = ""
DISCORDID = ""
DISCORD_API_THINGY = ""
DISCORD_API_KEY = ""
DISCORD_URI = ""
RABBITMQUSER = ""
RABBITMQ_PASSWORD = ""
DEVICES_SSH_USERNAME = ""
DEVICES_SSH_PASSWORD = ""
SERVER_USERNAME = ""
SERVER_PASSWORD = ""
CLOUD_DESKTOP_USER = ""
CLOUD_DESKTOP_PASSWORD = ""
API_AC5_MIST_COM_ORGID = ""
API_AC5_MIST_COM_TOKEN = ""
API_AC5_MIST_COM_TOKEN_SCHEME = ""
EVE_NG_USERNAME=""
EVE_NG_PASSWORD=""
SERVICENOW_INSTANCE_URL = ""
SERVICENOW_ACCESS_TOKEN = ""
SERVER_NAME = ""
DISCORD_PERMISSION_CHANNEL = ""
DISCORD_PERMISSION_WEBHOOK = ""
SLACK_PERMISSION_WEBHOOK = ""
SLACK_BOT_AUTH_TOKEN = ""
SLACK_BOT_SOCKET_TOKEN = ""

CREDS_FILE = Path.home() / ".net-deepagent" / "creds.json"

from utils.container_secrets import configured as _container_configured, load as _container_load

if _container_configured():
    _data = _container_load()
    globals().update(_data)
    _aliases = {"OPENAI_KEY":"OPENAI_API_KEY", "ANTHROPIC_KEY":"ANTHROPIC_API_KEY",
                "GEMINI_KEY":"GEMINI_API_KEY", "GROQ_KEY":"GROQ_API_KEY",
                "TAVILY_SEARCH_KEY":"TAVILY_API_KEY"}
    for _key, _value in _data.items():
        if _value:
            os.environ[_key] = _value
            if _key in _aliases: os.environ[_aliases[_key]] = _value
    for _legacy, _canonical in _aliases.items():
        _effective = _data.get(_legacy) or _data.get(_canonical) or os.environ.get(_legacy) or os.environ.get(_canonical)
        if _effective:
            globals()[_legacy] = globals()[_canonical] = _effective
            os.environ[_canonical] = _effective
else:
    if not CREDS_FILE.exists():
        logging.error(f"CRITICAL: Credentials file not found at {CREDS_FILE}")
        logging.error("The agent cannot work without credentials. Please create the file and try again.")
        sys.exit(1)

    try:
        with open(CREDS_FILE, "r") as f:
            _data = json.load(f)
            globals().update(_data)
            if ANTHROPIC_KEY:
                os.environ["ANTHROPIC_API_KEY"] = ANTHROPIC_KEY
            if OPENAI_KEY:
                os.environ["OPENAI_API_KEY"] = OPENAI_KEY
            if GEMINI_KEY:
                os.environ["GEMINI_API_KEY"] = GEMINI_KEY
            if GROQ_KEY:
                os.environ["GROQ_API_KEY"] = GROQ_KEY
            if TAVILY_SEARCH_KEY:
                os.environ["TAVILY_API_KEY"] = TAVILY_SEARCH_KEY
            if DISCORDID:
                os.environ["DISCORDID"] = DISCORDID
            if DISCORD_API_KEY:
                os.environ["DISCORD_API_KEY"] = DISCORD_API_KEY
            if LLM_PROXY_API_KEY:
                os.environ["LLM_PROXY_API_KEY"] = LLM_PROXY_API_KEY
            if LLM_PROXY_BASE_URL:
                os.environ["LLM_PROXY_BASE_URL"] = LLM_PROXY_BASE_URL
    except Exception as e:
        logging.error(f"CRITICAL: Failed to parse credentials file {CREDS_FILE}: {e}")
        sys.exit(1)
