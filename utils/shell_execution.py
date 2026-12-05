"""MCP shell diagnostics with explicit failure results and bounded process lifetime."""
import asyncio
import logging
import os
import signal
import time
from mcp.server.fastmcp.exceptions import ToolError

logger = logging.getLogger('workerxy.mcp.shell')


async def run_shell_command(command: str, timeout: int = 60) -> str:
    if timeout <= 0:
        raise ToolError('Shell timeout must be positive')
    started = time.monotonic()

    def record(reason, exit_code=None):
        fields = {'event': 'mcp_tool_execution', 'tool_name': 'execute_shell_command',
                  'reason': reason, 'duration_ms': round((time.monotonic()-started)*1000, 2)}
        if exit_code is not None: fields['exit_code'] = exit_code
        logger.log(logging.INFO if reason == 'success' else logging.WARNING,
                   'Shell diagnostic completed', extra=fields)

    try:
        process = await asyncio.create_subprocess_shell(command, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, start_new_session=True)
    except Exception as exc:
        record('spawn_failed')
        raise ToolError('Shell command could not be started ('+type(exc).__name__+')') from None

    async def stop():
        try: os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        await asyncio.shield(process.communicate())

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await stop()
        record('timeout')
        raise ToolError(f'Command timed out after {timeout} seconds') from None
    except asyncio.CancelledError:
        await stop()
        record('cancelled')
        raise
    except Exception as exc:
        await stop()
        record('execution_failed')
        raise ToolError('Shell execution failed ('+type(exc).__name__+')') from None

    output = stdout.decode(errors='replace').strip() if stdout else ''
    if stderr:
        output += ('\nSTDERR:\n' if output else '') + stderr.decode(errors='replace').strip()
    if process.returncode:
        record('nonzero_exit', process.returncode)
        raise ToolError(output+f'\nCommand failed with return code {process.returncode}')
    record('success', 0)
    return output
