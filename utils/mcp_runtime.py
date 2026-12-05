"""Shared command contract for packaged network executors."""
import importlib.resources
import json
import shutil


def command_contract():
    return json.loads(importlib.resources.files('config').joinpath('mcp_runtime_tools.json').read_text())


def check_commands():
    missing = sorted({command for commands in command_contract()['packages'].values()
                      for command in commands if shutil.which(command) is None})
    if missing:
        raise RuntimeError('Required MCP command binaries missing: '+', '.join(missing))
    return True


if __name__ == '__main__':
    check_commands()
    print('Required MCP command binaries are available')
