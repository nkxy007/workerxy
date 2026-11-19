"""Bounded, connection-scoped swanctl output; no daemon-wide log follower."""
from collections import deque
import base64
import os
import re
import selectors
import signal
import subprocess
import time

MAX_LINES = 200
MAX_LINE_BYTES = 8192
MAX_OUTPUT_BYTES = 262144
MAX_EVENTS = 400
_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_CHILD_UP = re.compile(r'^\s*(?:\d*\[IKE\]\s*)?CHILD_SA protected-subnets\{\d+\} established\b')


def _redactor(secrets):
    variants = set()
    for secret in secrets:
        if not secret:
            continue
        data = secret.encode()
        variants.update((secret, data.hex(), data.hex().upper(), base64.b64encode(data).decode()))
    pattern = re.compile('|'.join(re.escape(value) for value in sorted(variants, key=len, reverse=True))) if variants else None

    def redact(line):
        if pattern:
            line = pattern.sub('[redacted]', line)
        line = _ANSI.sub('', line)
        line = ''.join(character for character in line if character.isprintable() or character == '\t')
        return line[:1000]
    return redact


def _phase(line, current):
    if _CHILD_UP.search(line):
        return 'Protected tunnel established'
    if 'IKE_SA ' in line and ' established between ' in line:
        return 'IKE session established'
    if 'authentication of ' in line and 'successful' in line:
        return 'Peer authenticated'
    if 'selected proposal: IKE:' in line:
        return 'IKE algorithms negotiated'
    return current


def connection_events(command, *, cwd, env, secrets=(), timeout=40):
    """Yield sanitized progress and one terminal result, cleaning up on rerun.

    Only the swanctl client process group is stopped. The gateway daemon and
    established tunnel are not stopped. A timed-out observer does not claim that
    the underlying daemon has cancelled its own negotiation/retries.
    """
    started = time.monotonic()
    deadline = started + timeout
    redact = _redactor(secrets)
    lines = deque(maxlen=MAX_LINES)
    phase = 'Contacting VPN peer'
    status = None
    process = None
    selector = selectors.DefaultSelector()
    pending = b''
    dropping = False
    total = 0
    emitted = 0

    def event(line):
        nonlocal phase, emitted
        emitted += 1
        # Interpret only this connection's literal CHILD_SA success line, never
        # an IKE-only success or an identity containing the word established.
        phase = _phase(line, phase)
        safe = redact(line)
        if safe:
            lines.append(safe)
        return {'type': 'log', 'phase': phase, 'line': safe,
                'elapsed': round(time.monotonic() - started, 1)}

    try:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        yield {'type': 'log', 'phase': phase, 'line': 'Starting a bounded VPN connection attempt.', 'elapsed': 0}
        while status is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = 'timeout'
                break
            if not selector.select(min(.25, remaining)):
                continue
            try:
                chunk = os.read(process.stdout.fileno(), 4096)
            except BlockingIOError:
                continue
            if not chunk:
                child_up = False
                if pending and not dropping:
                    line = pending.decode('utf-8', errors='replace')
                    yield event(line)
                    child_up = bool(_CHILD_UP.search(line))
                status = 'connected' if child_up or process.wait(timeout=1) == 0 else 'failed'
                break
            total += len(chunk)
            if total > MAX_OUTPUT_BYTES:
                status = 'output_limit'
                break
            for part in chunk.splitlines(keepends=True):
                ends = part.endswith(b'\n')
                if dropping:
                    if ends:
                        dropping = False
                    continue
                pending += part
                if len(pending) > MAX_LINE_BYTES:
                    yield event('[Oversized diagnostic line omitted]')
                    pending = b''
                    dropping = not ends
                    continue
                if ends:
                    line = pending.decode('utf-8', errors='replace').rstrip('\r\n')
                    pending = b''
                    yield event(line)
                    if _CHILD_UP.search(line):
                        status = 'connected'
                        break
                    if emitted >= MAX_EVENTS:
                        status = 'output_limit'
                        break
    except (OSError, subprocess.TimeoutExpired):
        status = 'unavailable'
    finally:
        selector.close()
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=1)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=1)
            process.stdout.close()
    if status == 'connected':
        phase = 'Protected tunnel established'
    yield {'type': 'result', 'status': status, 'lines': list(lines), 'phase': phase,
           'elapsed': round(time.monotonic() - started, 1)}
