"""Unprivileged client for the fixed, root-owned VPN route broker."""
import json
import os
from pathlib import Path
import pwd
import shlex
import subprocess
import sys

HELPER = Path('/usr/local/libexec/workerxy-vpn-route')


class HostRoutingError(ValueError):
    pass


def installed():
    try:
        return (not HELPER.is_symlink() and HELPER.is_file() and HELPER.stat().st_uid == 0
                and not HELPER.stat().st_mode & 0o022 and HELPER.parent.stat().st_uid == 0
                and not HELPER.parent.stat().st_mode & 0o022)
    except OSError:
        return False


def install_command(root):
    user = pwd.getpwuid(os.getuid()).pw_name
    return shlex.join(['sudo', str(Path(root)/'scripts/install-vpn-host-routing.sh'), '--user', user])


def operate(action, owner, root):
    if action not in ('inspect','apply','remove'):
        raise HostRoutingError('Unknown host routing operation')
    if installed():
        command = [str(HELPER), action, '--owner', owner]
        if os.geteuid() != 0:
            command = ['/usr/bin/sudo','-n',*command]
    elif action == 'inspect':
        source = Path(root)/'scripts/workerxy-vpn-route'
        if not source.is_file():
            raise HostRoutingError('Host routing broker is not installed or packaged')
        command = [sys.executable,'-I',str(source),action,'--owner',owner]
    else:
        raise HostRoutingError('Install the command-specific OS host-routing helper before applying or removing host routes')
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError,subprocess.TimeoutExpired):
        raise HostRoutingError('Host routing helper unavailable or timed out; inspect owned routes before retrying') from None
    try:
        payload = json.loads(result.stdout)
    except (TypeError,ValueError):
        raise HostRoutingError('OS route authorization is unavailable. Install the host-routing helper for the Streamlit OS user; no password is collected by the UI') from None
    if not isinstance(payload,dict):
        raise HostRoutingError('Host routing helper returned an invalid response')
    if result.returncode or not payload.get('ok'):
        raise HostRoutingError(payload.get('error','Host route operation failed'))
    if payload.get('version') != 1:
        raise HostRoutingError('Host route helper version does not match; reinstall the matching helper')
    if action in ('inspect','apply') and (not isinstance(payload.get('routes'),list)
            or any(not isinstance(route,dict) or not all(key in route for key in ('dst','gateway','dev','prefsrc'))
                   for route in payload['routes'])):
        raise HostRoutingError('Host routing helper returned an invalid route plan')
    return payload
