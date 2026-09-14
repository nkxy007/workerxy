"""
WorkerXY Token Generation & Verification Module.
Provides HMAC-SHA256 signed tokens for securing internal interfaces (such as Voice WebSockets).
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("rbac.tokens")

_DEFAULT_CONFIG_DIR = Path.home() / ".net-deepagent" / "rbac"


def get_server_secret_key(config_dir: Optional[Path] = None) -> bytes:
    """
    Retrieve or generate the centralized Server Secret Key.
    Checks WORKERXY_SECRET_KEY / VOICE_SECRET_KEY environment variables first.
    Falls back to persistent key file at ~/.net-deepagent/rbac/secret.key.
    """
    env_secret = os.environ.get("WORKERXY_SECRET_KEY") or os.environ.get("VOICE_SECRET_KEY")
    if env_secret:
        return env_secret.encode("utf-8")

    if config_dir is None:
        config_dir = _DEFAULT_CONFIG_DIR
    config_dir = Path(config_dir)
    key_file = config_dir / "secret.key"

    if key_file.exists():
        try:
            return key_file.read_bytes().strip()
        except Exception as e:
            logger.error(f"Failed to read secret key from {key_file}: {e}")

    # Generate and persist new server secret key
    new_key = secrets.token_hex(32).encode("utf-8")
    try:
        config_dir.mkdir(parents=True, exist_ok=True)
        key_file.write_bytes(new_key)
        os.chmod(key_file, 0o600)
        logger.info(f"Generated new server secret key at {key_file}")
    except Exception as e:
        logger.error(f"Failed to save secret key to {key_file}: {e}")

    return new_key


def generate_voice_token(
    username: str,
    session_id: str,
    roles: List[str],
    ttl_seconds: int = 86400,
    config_dir: Optional[Path] = None,
) -> str:
    """
    Generate an HMAC-SHA256 signed voice authentication token.
    """
    secret_key = get_server_secret_key(config_dir)
    exp = int(time.time()) + ttl_seconds
    payload = {
        "username": username,
        "session_id": session_id,
        "roles": roles,
        "exp": exp,
    }
    payload_json = json.dumps(payload, sort_keys=True)
    payload_b64 = base64.urlsafe_b64encode(payload_json.encode("utf-8")).decode("utf-8").rstrip("=")

    sig = hmac.new(secret_key, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def verify_voice_token(token: str, config_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """
    Verify an HMAC-SHA256 signed voice authentication token.
    Returns the payload dictionary if valid and unexpired, otherwise None.
    """
    if not token or "." not in token:
        return None

    parts = token.split(".", 1)
    if len(parts) != 2:
        return None

    payload_b64, sig = parts
    secret_key = get_server_secret_key(config_dir)
    expected_sig = hmac.new(secret_key, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(sig, expected_sig):
        logger.warning("Token verification failed: invalid signature")
        return None

    try:
        # Re-add base64 padding if needed
        padding = "=" * (-len(payload_b64) % 4)
        payload_json = base64.urlsafe_b64decode((payload_b64 + padding).encode("utf-8")).decode("utf-8")
        payload = json.loads(payload_json)
    except Exception as e:
        logger.warning(f"Token verification failed: corrupt payload - {e}")
        return None

    exp = payload.get("exp", 0)
    if time.time() > exp:
        logger.warning(f"Token verification failed: token expired at {exp}")
        return None

    return payload
