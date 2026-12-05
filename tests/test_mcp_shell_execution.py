import asyncio
import logging
import os
from pathlib import Path
import shlex
import signal
import sys

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from utils.shell_execution import run_shell_command


@pytest.mark.asyncio
async def test_success_and_nonzero_exit_are_distinct_with_output_preserved(caplog):
    assert await run_shell_command("printf diagnostic-ok") == 'diagnostic-ok'
    with caplog.at_level(logging.INFO):
        with pytest.raises(ToolError) as caught:
            await run_shell_command("printf synthetic-private-output; exit 7")
    assert 'synthetic-private-output' in str(caught.value)
    assert 'return code 7' in str(caught.value)
    assert 'synthetic-private-output' not in caplog.text
    record=next(record for record in caplog.records if getattr(record,'event',None)=='mcp_tool_execution' and record.reason=='nonzero_exit')
    assert record.reason=='nonzero_exit' and record.exit_code==7


@pytest.mark.asyncio
async def test_missing_executable_is_a_tool_error():
    with pytest.raises(ToolError,match='return code 127'):
        await run_shell_command('workerxy_missing_fixture_binary')


@pytest.mark.asyncio
async def test_start_failure_does_not_disclose_command_or_exception(monkeypatch,caplog):
    async def fail(*args,**kwargs):raise OSError('synthetic-private-exception')
    monkeypatch.setattr(asyncio,'create_subprocess_shell',fail)
    with pytest.raises(ToolError) as caught:await run_shell_command('synthetic-private-command')
    assert 'synthetic-private-' not in str(caught.value)+caplog.text
    assert 'OSError' in str(caught.value)


def alive(pid):
    try:
        stat=Path('/proc')/str(pid)/'stat'
        if stat.exists() and stat.read_text().split()[2]=='Z':return False
        os.kill(pid,0);return True
    except ProcessLookupError:return False


async def child_pid(path):
    for _ in range(200):
        if path.is_file():return int(path.read_text())
        await asyncio.sleep(.01)
    pytest.fail('Child process did not start')


def sleeping_child(path):
    code='import os,time;from pathlib import Path;Path('+repr(str(path))+').write_text(str(os.getpid()));time.sleep(60)'
    return shlex.quote(sys.executable)+' -c '+shlex.quote(code)+' & wait'


@pytest.mark.asyncio
async def test_timeout_stops_the_entire_process_group(tmp_path):
    marker=tmp_path/'child.pid'
    task=asyncio.create_task(run_shell_command(sleeping_child(marker),timeout=1))
    pid=await child_pid(marker)
    try:
        with pytest.raises(ToolError,match='timed out'):await task
        for _ in range(100):
            if not alive(pid):break
            await asyncio.sleep(.01)
        assert not alive(pid), 'Timed out diagnostic left a live child process'
    finally:
        if alive(pid):os.kill(pid,signal.SIGKILL)


@pytest.mark.asyncio
async def test_cancellation_stops_the_entire_process_group(tmp_path):
    marker=tmp_path/'child.pid'
    task=asyncio.create_task(run_shell_command(sleeping_child(marker)))
    pid=await child_pid(marker)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
        for _ in range(100):
            if not alive(pid):break
            await asyncio.sleep(.01)
        assert not alive(pid), 'Cancelled diagnostic left a live child process'
    finally:
        if alive(pid):os.kill(pid,signal.SIGKILL)


@pytest.mark.asyncio
async def test_invalid_timeout_fails_before_spawning(monkeypatch):
    async def unexpected(*args,**kwargs):pytest.fail('Unexpected spawn')
    monkeypatch.setattr(asyncio,'create_subprocess_shell',unexpected)
    with pytest.raises(ToolError,match='positive'):await run_shell_command('unused',timeout=0)
