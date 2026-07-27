"""
Keycloak OIDC Integration Module for WorkerXY RBAC.

URL handling split:
  keycloak_internal_url — server-to-server only (token exchange, discovery, JWKS).
                          Can be localhost. Never seen by the browser.
  keycloak_public_url   — browser-facing Keycloak URL.
                          Must be reachable from user browsers (LAN IP, public hostname).
                          Points directly to the Keycloak port (default 8090).
  redirect_uri          — derived from WORKERXY_PUBLIC_URL (Streamlit public URL).
                          Points to the Streamlit page itself; no extra port required.

Environment variable priority (highest first):
  WORKERXY_PUBLIC_URL   → streamlit_public_url  (redirect_uri)
  KC_PUBLIC_URL         → keycloak_public_url   (e.g. http://192.168.1.100:8090)
  KC_INTERNAL_URL       → keycloak_internal_url (server-side token exchange)
  KC_LISTENING_PORT     → fallback internal port (used if KC_INTERNAL_URL not set)

Example for remote access (LAN or NAT with port-forwarding):
  export WORKERXY_PUBLIC_URL=http://192.168.1.100:8080   # Streamlit via Caddy
  export KC_PUBLIC_URL=http://192.168.1.100:8090          # Keycloak direct port
  export KC_INTERNAL_URL=http://localhost:8090             # server-side only
"""

import json
import os
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List
import httpx
from rbac.schemas import UserConfigModel
from rbac.repository import RBACRepository

logger = logging.getLogger("rbac.sso")

_DEFAULT_CONFIG_DIR = Path.home() / ".net-deepagent" / "rbac"

DEFAULT_SSO_CONFIG = {
    "enabled": True,
    # Server-side URL — for token exchange and OIDC discovery.
    # Can be localhost; never exposed to browsers.
    "keycloak_internal_url": "http://localhost:8090",
    # Browser-facing URL — what the user's browser navigates to for KC login.
    # Set to a LAN IP / public hostname via KC_PUBLIC_URL env var for remote access.
    # Defaults to keycloak_internal_url if not set (local/dev mode).
    "keycloak_public_url": "",
    # Base URL of Streamlit — used as the redirect_uri.
    # Set via WORKERXY_PUBLIC_URL env var for remote access.
    "streamlit_public_url": "http://localhost:8501",
    "realm": "workerxy",
    "client_id": "workerxy-ui",
    "auto_provision": True,
    "default_role_on_provision": "viewer",
    "group_role_mapping": {
        "noc_engineers": "noc_engineer",
        "lab_admins": "lab_admin",
        "admins": "admin",
        "cloud_engineers": "cloud_engineer"
    }
}

_oidc_cache: Dict[str, Any] = {}


def load_sso_config(config_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """
    Load SSO configuration from ~/.net-deepagent/rbac/sso.json.

    Environment variable overrides (applied after reading the file):
      WORKERXY_PUBLIC_URL  → streamlit_public_url
      KC_PUBLIC_URL        → keycloak_public_url
      KC_INTERNAL_URL      → keycloak_internal_url
      KC_LISTENING_PORT    → keycloak_internal_url port fallback
    """
    if config_dir is None:
        config_dir = _DEFAULT_CONFIG_DIR
    config_dir = Path(config_dir)
    sso_file = config_dir / "sso.json"

    if not sso_file.exists():
        try:
            config_dir.mkdir(parents=True, exist_ok=True)
            with open(sso_file, "w") as f:
                json.dump(DEFAULT_SSO_CONFIG, f, indent=2)
            os.chmod(sso_file, 0o600)
            config = DEFAULT_SSO_CONFIG.copy()
        except Exception as e:
            logger.error(f"Failed to create seed sso.json: {e}")
            return None
    else:
        try:
            with open(sso_file, "r") as f:
                config = json.load(f)
        except Exception as e:
            logger.error(f"Failed to read {sso_file}: {e}")
            return None

    if not config.get("enabled", True):
        return None

    # --- Env var overrides (highest precedence) ---

    # Internal KC URL (server-to-server only)
    kc_internal = os.environ.get("KC_INTERNAL_URL")
    if kc_internal:
        config["keycloak_internal_url"] = kc_internal.rstrip("/")
    elif os.environ.get("KC_LISTENING_PORT"):
        config["keycloak_internal_url"] = f"http://localhost:{os.environ['KC_LISTENING_PORT']}"
    # Public KC URL (browser-facing authorize redirect)
    kc_public = os.environ.get("KC_PUBLIC_URL")
    if kc_public:
        config["keycloak_public_url"] = kc_public.rstrip("/")

    # If no public KC URL set, fall back to internal URL (works for local / same-machine use)
    if not config.get("keycloak_public_url"):
        config["keycloak_public_url"] = config.get("keycloak_internal_url", "http://localhost:8090")

    # Streamlit public URL → becomes redirect_uri
    workerxy_public = os.environ.get("WORKERXY_PUBLIC_URL")
    if workerxy_public:
        config["streamlit_public_url"] = workerxy_public.rstrip("/")

    return config


def save_sso_config(config_dict: Dict[str, Any], config_dir: Optional[Path] = None) -> bool:
    """
    Save SSO configuration dictionary back to ~/.net-deepagent/rbac/sso.json.
    """
    if config_dir is None:
        config_dir = _DEFAULT_CONFIG_DIR
    config_dir = Path(config_dir)
    sso_file = config_dir / "sso.json"
    try:
        config_dir.mkdir(parents=True, exist_ok=True)
        with open(sso_file, "w") as f:
            json.dump(config_dict, f, indent=2)
        os.chmod(sso_file, 0o600)
        return True
    except Exception as e:
        logger.error(f"Failed to save sso.json: {e}")
        return False


def get_redirect_uri(config: Dict[str, Any]) -> str:
    """
    Return the redirect_uri value to use in OAuth requests.
    This is always the Streamlit public URL — no extra port required.
    """
    return config.get("streamlit_public_url", "http://localhost:8501").rstrip("/")


def is_keycloak_reachable(config: Dict[str, Any], timeout: float = 2.0) -> bool:
    """
    Check server-side reachability of Keycloak (internal URL).
    This is a server-to-server probe — not a browser-facing check.
    """
    kc_url = config.get("keycloak_internal_url", "").rstrip("/")
    realm = config.get("realm", "workerxy")
    discovery_url = f"{kc_url}/realms/{realm}/.well-known/openid-configuration"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(discovery_url)
            return resp.status_code == 200
    except Exception as e:
        logger.debug(f"Keycloak reachability check failed: {e}")
        return False


def get_oidc_config(config: Dict[str, Any], timeout: float = 5.0) -> Dict[str, Any]:
    """
    Fetch and cache OIDC discovery metadata using the internal Keycloak URL
    (server-to-server). The token_endpoint and jwks_uri returned by Keycloak
    will use Keycloak's own hostname — we rewrite them to internal_url so that
    token exchange works even when KC is behind a proxy.
    """
    kc_internal = config.get("keycloak_internal_url", "").rstrip("/")
    realm = config.get("realm", "workerxy")
    cache_key = f"{kc_internal}:{realm}"

    if cache_key in _oidc_cache:
        return _oidc_cache[cache_key]

    discovery_url = f"{kc_internal}/realms/{realm}/.well-known/openid-configuration"
    with httpx.Client(timeout=timeout) as client:
        resp = client.get(discovery_url)
        resp.raise_for_status()
        data = resp.json()

    # Rewrite issuer-relative URLs to use the internal URL.
    # When KC is behind a reverse proxy its discovery doc may contain
    # public hostnames that the server cannot resolve. We force them
    # to the known-good internal URL.
    kc_public = config.get("keycloak_public_url", kc_internal).rstrip("/")
    for key in ("token_endpoint", "jwks_uri", "userinfo_endpoint", "end_session_endpoint"):
        if key in data:
            data[key] = data[key].replace(kc_public, kc_internal)

    _oidc_cache[cache_key] = data
    return data


def build_auth_url(config: Dict[str, Any], state: str, force_reauth: bool = True) -> str:
    """
    Build the Keycloak authorization URL that the user's BROWSER navigates to.

    Uses keycloak_public_url for the endpoint (browser-facing),
    and streamlit_public_url as the redirect_uri (browser-facing).
    Both must be reachable from the user's machine.
    force_reauth=True adds prompt=login so Keycloak forces user credential re-entry.
    """
    oidc = get_oidc_config(config)
    kc_internal = config.get("keycloak_internal_url", "").rstrip("/")
    kc_public = config.get("keycloak_public_url", kc_internal).rstrip("/")
    auth_endpoint = oidc["authorization_endpoint"].replace(kc_internal, kc_public)

    client_id = config.get("client_id", "workerxy-ui")
    redirect_uri = get_redirect_uri(config)

    from urllib.parse import urlencode
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
    }
    if force_reauth:
        params["prompt"] = "login"

    return f"{auth_endpoint}?{urlencode(params)}"


def exchange_code(config: Dict[str, Any], code: str) -> Dict[str, Any]:
    """
    Exchange authorization code for tokens (server-to-server via internal URL).
    """
    oidc = get_oidc_config(config)
    token_endpoint = oidc["token_endpoint"]
    client_id = config.get("client_id", "workerxy-ui")
    redirect_uri = get_redirect_uri(config)

    payload = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "redirect_uri": redirect_uri,
    }
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(token_endpoint, data=payload)
        resp.raise_for_status()
        return resp.json()


def validate_id_token(id_token: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate ID Token via JWKS (server-to-server, internal URL).
    """
    from authlib.jose import jwt
    oidc = get_oidc_config(config)
    jwks_uri = oidc["jwks_uri"]

    with httpx.Client(timeout=10.0) as client:
        jwks_resp = client.get(jwks_uri)
        jwks_resp.raise_for_status()
        jwks = jwks_resp.json()

    claims = jwt.decode(id_token, jwks)
    claims.validate()
    return dict(claims)


def map_groups_to_roles(groups: List[str], mapping: Dict[str, str], valid_roles: Optional[List[str]] = None) -> List[str]:
    """
    Map Keycloak groups to WorkerXY roles using the config mapping dictionary.
    Normalizes Keycloak group paths (e.g., '/noc_engineer' -> 'noc_engineer').
    If not in mapping, checks if normalized group name matches a valid role name.
    """
    roles = []
    for grp in groups:
        clean_grp = grp.lstrip("/")
        if clean_grp in mapping:
            roles.append(mapping[clean_grp])
        elif grp in mapping:
            roles.append(mapping[grp])
        elif valid_roles and clean_grp in valid_roles:
            roles.append(clean_grp)
        elif valid_roles is None and clean_grp == grp and clean_grp in mapping.values():
            roles.append(clean_grp)
    return list(dict.fromkeys(roles))


def resolve_sso_user(
    claims: Dict[str, Any],
    config: Dict[str, Any],
    repo: RBACRepository,
) -> UserConfigModel:
    """
    Resolve Keycloak ID token claims to a WorkerXY UserConfigModel.
    Links existing users by sso_sub, falls back to username, or auto-provisions.
    """
    sso_sub = claims.get("sub")
    preferred_username = claims.get("preferred_username") or claims.get("email") or sso_sub
    display_name = claims.get("name") or preferred_username
    groups = claims.get("groups", [])

    mapping = config.get("group_role_mapping", {})
    valid_roles = [r.name for r in repo.list_roles()] if hasattr(repo, "list_roles") else None
    mapped_roles = map_groups_to_roles(groups, mapping, valid_roles=valid_roles)
    if not mapped_roles:
        mapped_roles = [config.get("default_role_on_provision", "viewer")]

    # 1. Lookup by Keycloak subject (stable across username renames)
    user = repo.get_user_by_sso_sub(sso_sub)
    if user:
        user.roles = mapped_roles
        repo.save_user(user)
        return user

    # 2. Lookup by username — link the existing local account to SSO
    user = repo.get_user(preferred_username)
    if user:
        user.sso_sub = sso_sub
        user.roles = mapped_roles
        repo.save_user(user)
        return user

    # 3. Auto-provision
    if config.get("auto_provision", True):
        new_user = UserConfigModel(
            username=preferred_username,
            display_name=display_name,
            roles=mapped_roles,
            active=True,
            sso_sub=sso_sub,
        )
        repo.save_user(new_user)
        return new_user

    raise PermissionError(f"User '{preferred_username}' is not provisioned in WorkerXY.")
