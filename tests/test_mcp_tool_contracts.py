import inspect

import pytest

import mcp_servers


def test_execute_shell_command_intention_is_optional_metadata():
    parameter = inspect.signature(mcp_servers.execute_shell_command).parameters["intention"]
    assert parameter.default == ""
    advertised = mcp_servers.mcp._tool_manager._tools["execute_shell_command"].parameters
    assert advertised["required"] == ["command"]
    assert advertised["properties"]["intention"]["default"] == ""


@pytest.mark.asyncio
async def test_execute_shell_command_supplies_bounded_fallback_intention(monkeypatch):
    recorded = {}

    def capture(tool_name, intention, **kwargs):
        recorded.update(tool_name=tool_name, intention=intention, arguments=kwargs)

    class Process:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def create_process(*args, **kwargs):
        return Process()

    monkeypatch.setattr(mcp_servers, "log_tool_call_to_csv", capture)
    monkeypatch.setattr(mcp_servers.asyncio, "create_subprocess_shell", create_process)

    result = await mcp_servers.execute_shell_command("printf ok")

    assert result == "ok"
    assert recorded == {
        "tool_name": "execute_shell_command",
        "intention": "Execute the operator-requested host diagnostic command",
        "arguments": {"command": "printf ok", "timeout": 60},
    }
