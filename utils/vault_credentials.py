"""Vault readers shared by explicit packaged credential sources.

No logging, interactive input, credential caching or implicit fallback here.
"""
import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


def decrypt_local_vault(data, password):
    """Read the existing WorkerXY salt(16) + Fernet format without changing it."""
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if len(data) <= 16:
        raise ValueError('Invalid local vault')
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=data[:16], iterations=100000)
    key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
    plaintext = Fernet(key).decrypt(data[16:])
    if len(plaintext) > 65536:
        raise ValueError('Vault data is oversized')
    return json.loads(plaintext.decode('utf-8'))


def encrypt_local_vault(values, password):
    """Write the existing salt(16) + Fernet format without loading credentials."""
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    plaintext = json.dumps(values).encode('utf-8')
    if not password or len(plaintext) > 65536:
        raise ValueError('Vault requires a password and bounded credential JSON')
    salt = os.urandom(16)
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=100000)
    key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
    return salt + Fernet(key).encrypt(plaintext)


def hashicorp_client(token, settings=None):
    """Share bounded, verified client settings between readers and onboarding."""
    import hvac
    settings = os.environ if settings is None else settings
    address = settings.get('VAULT_ADDR', '')
    parsed = urlsplit(address)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or not token):
        raise ValueError('Invalid Vault address or token')
    timeout = float(settings.get('VAULT_TIMEOUT') or '10')
    if not 0 < timeout <= 120:
        raise ValueError('Invalid Vault timeout')
    ca = settings.get('VAULT_CACERT')
    if ca and not Path(ca).is_file():
        raise ValueError('Vault CA certificate is unavailable')
    return hvac.Client(url=address, token=token, verify=ca or True, timeout=timeout,
                       namespace=settings.get('VAULT_NAMESPACE') or None, allow_redirects=False)


def read_hashicorp(token):
    """Read the existing KV v2 backend with bounded requests and TLS validation."""
    client = hashicorp_client(token)
    try:
        response = client.secrets.kv.v2.read_secret_version(
            path=os.getenv('VAULT_PATH') or 'workerxy',
            mount_point=os.getenv('VAULT_MOUNT') or 'secret', raise_on_deleted_version=True)
        values = response['data']['data']
        if len(json.dumps(values).encode('utf-8')) > 65536:
            raise ValueError('Vault data is oversized')
        return values
    finally:
        client.adapter.close()
