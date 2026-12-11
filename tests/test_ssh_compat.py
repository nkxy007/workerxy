"""Real SSH negotiation against independently selected server KEX choices."""
import socket
import threading
from unittest.mock import patch

import paramiko
import pytest

from utils.ssh_compat import LEGACY_KEX, NetworkDeviceTransport, LegacyHostRSAKey
from utils.ssh_executor import DeviceSSHSession


@pytest.mark.parametrize('algorithm', [*LEGACY_KEX, 'diffie-hellman-group14-sha256'])
@pytest.mark.parametrize('hostkey', ['rsa-sha2-512', 'ssh-rsa'])
def test_real_device_connection(algorithm, hostkey):
    client_socket, server_socket = socket.socketpair()
    # Paramiko 4 provides independent legacy implementations; on Paramiko 5
    # the server uses the compatibility transport to emulate an older peer.
    server_type = paramiko.Transport if algorithm in paramiko.Transport._kex_info and hostkey in paramiko.Transport._key_info else NetworkDeviceTransport
    server = server_type(server_socket)
    server.get_security_options().kex = (algorithm,)
    server.get_security_options().key_types = (hostkey,)
    key_type = paramiko.RSAKey if hostkey in paramiko.RSAKey.HASHES else LegacyHostRSAKey
    server.add_server_key(key_type(key=paramiko.RSAKey.generate(2048).key))
    if 'exchange' in algorithm:
        from paramiko.kex_group14 import KexGroup14SHA256
        from paramiko.primes import ModulusPack
        moduli = ModulusPack()
        moduli.pack = {2048: [(2, KexGroup14SHA256.P)]}
        server._modulus_pack = moduli

    class PasswordServer(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL

    errors = []
    done = threading.Event()

    def serve():
        try:
            server.start_server(server=PasswordServer())
            done.wait(10)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        # Exercise the actual DeviceSSHSession connect path, bypassing only
        # the device's interactive shell and pagination after SSH authentication.
        with patch('socket.create_connection', return_value=client_socket), \
             patch.object(paramiko.SSHClient, 'invoke_shell'), \
             patch.object(DeviceSSHSession, '_drain'), \
             patch.object(DeviceSSHSession, '_send_and_wait'):
            # SSHClient creates its socket directly, so pass the connected socket
            # through the genuine connect method rather than mocking SSH itself.
            original = paramiko.SSHClient.connect
            def connect(client, hostname, **kwargs):
                return original(client, hostname, sock=client_socket, **kwargs)
            with patch.object(paramiko.SSHClient, 'connect', connect):
                device = DeviceSSHSession('fixture', username='test', password='test')
                device.connect()
                assert device._ssh.get_transport().is_authenticated()
                assert isinstance(device._ssh.get_transport(), NetworkDeviceTransport)
                assert device._ssh.get_transport().host_key_type == hostkey
                device.disconnect()
        assert not errors
    finally:
        done.set()
        server.close()
        client_socket.close()
        thread.join(5)
        assert not thread.is_alive()


def test_modern_first_and_no_global_mutation():
    before = (paramiko.Transport._preferred_kex, dict(paramiko.Transport._kex_info))
    key_before = (paramiko.Transport._preferred_keys, dict(paramiko.Transport._key_info), dict(paramiko.RSAKey.HASHES))
    left, right = socket.socketpair()
    transport = NetworkDeviceTransport(left, disabled_algorithms={'kex': [LEGACY_KEX[-1]], 'keys': ['ssh-rsa']})
    try:
        assert transport.get_security_options().kex[-3:] == LEGACY_KEX
        assert LEGACY_KEX[-1] not in transport.preferred_kex
        assert transport.get_security_options().key_types[-1] == 'ssh-rsa'
        assert 'ssh-rsa' not in transport.preferred_keys
        assert (paramiko.Transport._preferred_keys, paramiko.Transport._key_info, paramiko.RSAKey.HASHES) == key_before
        assert (paramiko.Transport._preferred_kex, paramiko.Transport._kex_info) == before
    finally:
        transport.close()
        right.close()


def test_legacy_host_signature_is_verified():
    key = LegacyHostRSAKey(key=paramiko.RSAKey.generate(2048).key)
    signature = key.sign_ssh_data(b'authentic exchange', 'ssh-rsa').asbytes()
    public = LegacyHostRSAKey(data=key.asbytes())
    assert public.verify_ssh_sig(b'authentic exchange', paramiko.Message(signature))
    assert not public.verify_ssh_sig(b'tampered exchange', paramiko.Message(signature))
