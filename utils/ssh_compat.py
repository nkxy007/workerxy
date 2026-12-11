"""Network-device SSH compatibility, scoped to each DeviceSSHSession transport.

Paramiko 5 removed SHA-1 KEX. Reuse its maintained DH protocol implementations
with the legacy hash/group parameters, leaving its global defaults untouched.
Modern algorithms always precede these compatibility choices.
"""
from hashlib import sha1
from cryptography.hazmat.primitives import hashes

import paramiko
from paramiko.kex_group14 import KexGroup14SHA256
from paramiko.kex_gex import KexGexSHA256


class _Group14SHA1(KexGroup14SHA256):
    name = "diffie-hellman-group14-sha1"
    hash_algo = sha1


class _Group1SHA1(_Group14SHA1):
    name = "diffie-hellman-group1-sha1"
    # RFC 2409 section 6.2, Oakley group 2 (1024 bits).
    P = int(
        "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024"
        "E088A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD"
        "3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7E"
        "C6F44C42E9A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE"
        "9F24117C4B1FE649286651ECE65381FFFFFFFFFFFFFFFF", 16
    )


class _GroupExchangeSHA1(KexGexSHA256):
    name = "diffie-hellman-group-exchange-sha1"
    hash_algo = sha1
    min_bits = 1024


LEGACY_KEX = (_Group14SHA1.name, _GroupExchangeSHA1.name, _Group1SHA1.name)


class LegacyHostRSAKey(paramiko.RSAKey):
    """Verify a legacy RSA/SHA-1 host signature without changing RSA globally."""

    HASHES = {**paramiko.RSAKey.HASHES, "ssh-rsa": hashes.SHA1}


class NetworkDeviceTransport(paramiko.Transport):
    """Offer legacy KEX and RSA host keys after modern choices, without global edits."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._key_info = dict(self._key_info)
        self._key_info["ssh-rsa"] = LegacyHostRSAKey
        self._preferred_keys = tuple(k for k in self._preferred_keys if k != "ssh-rsa") + ("ssh-rsa",)
        self._kex_info = dict(self._kex_info)
        for implementation in (_Group14SHA1, _GroupExchangeSHA1, _Group1SHA1):
            self._kex_info.setdefault(implementation.name, implementation)
        modern = tuple(name for name in self._preferred_kex if name not in LEGACY_KEX)
        self._preferred_kex = modern + LEGACY_KEX
