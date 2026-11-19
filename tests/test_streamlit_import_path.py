"""Regression coverage for Streamlit's script-directory import semantics."""

from pathlib import Path
import subprocess
import sys
import pytest


@pytest.mark.parametrize('command', ['ui', 'start-gui', 'start-all'])
def test_ui_launches_use_current_python_and_scoped_source_path(monkeypatch, command):
    import os
    import time
    from types import ModuleType
    from unittest.mock import Mock
    from net_deepagent_cli import entrypoint

    root = str(Path(entrypoint.__file__).resolve().parents[1])
    previous_path = os.pathsep.join(['/another/application', root])
    monkeypatch.setenv('PYTHONPATH', previous_path)
    monkeypatch.setenv('WORKERXY_MULTI_USER', '0')
    monkeypatch.setattr(sys, 'argv', ['workerxy', command, '--multi-user', '--server.port', '8502'])
    monkeypatch.setitem(sys.modules, 'creds', ModuleType('creds'))
    monkeypatch.setattr(time, 'sleep', lambda *_: None)
    run, popen = Mock(), Mock()
    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(subprocess, 'Popen', popen)
    entrypoint.main()
    calls = run.call_args_list if command == 'ui' else popen.call_args_list
    launch = next(call for call in calls if call.args[0][:4] == [sys.executable, '-m', 'streamlit', 'run'])
    assert launch.kwargs['cwd'] == root
    assert launch.kwargs['env']['PYTHONPATH'].split(os.pathsep) == [root, '/another/application']
    assert launch.kwargs['env']['WORKERXY_MULTI_USER'] == '1'
    assert launch.args[0][-2:] == ['--server.port', '8502']
    assert '--multi-user' not in launch.args[0]
    assert os.environ['PYTHONPATH'] == previous_path


@pytest.mark.parametrize('entry', ['ui/app.py', 'ui/pages/admin_panel.py'])
def test_streamlit_bootstraps_before_a_dependency_caches_another_credentials_helper(tmp_path, entry):
    root = Path(__file__).resolve().parents[1]
    foreign = tmp_path / 'foreign'
    (foreign / 'utils').mkdir(parents=True)
    (foreign / 'utils' / '__init__.py').write_text('')
    (foreign / 'utils' / 'credentials_helper.py').write_text(
        'def get_helper(password=None, use_vault=True):\n    return None\n')
    (foreign / 'streamlit.py').write_text('from utils.credentials_helper import get_helper\n')
    script = '''
import ast, inspect, sys
from pathlib import Path
from unittest.mock import patch
root, entry, foreign = map(Path, sys.argv[1:])
sys.path[:] = [p for p in sys.path if p != str(root)]
sys.path.insert(0, str(foreign))
nodes = []
for node in ast.parse(entry.read_text()).body:
    nodes.append(node)
    if isinstance(node, ast.Import) and any(n.name == 'streamlit' for n in node.names):
        break
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(entry), 'exec'), {'__file__': str(entry)})
import utils.credentials_helper as helper
assert Path(helper.__file__).resolve() == root / 'utils' / 'credentials_helper.py', helper.__file__
assert 'use_hashicorp' in inspect.signature(helper.get_helper).parameters
helper._instance = None
with patch.object(helper, 'CredentialsHelper') as factory:
    assert helper.get_helper(use_vault=False, use_hashicorp=True) is factory.return_value
    factory.assert_called_once_with(None, False, True)
'''
    result = subprocess.run([sys.executable, '-c', script, str(root), str(root / entry), str(foreign)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout


def test_streamlit_launch_resolves_workerxy_graph_before_editable_collisions():
    root = Path(__file__).resolve().parents[1]
    app_source = (root / "ui" / "app.py").read_text()
    assert app_source.index("sys.path.insert(0, WORKERXY_ROOT)") < app_source.index(
        "from services.trace_db import"
    )
    script = """
import inspect
import sys
from pathlib import Path

workerxy_root = str(Path.cwd().resolve().parent)
while workerxy_root in sys.path:
    sys.path.remove(workerxy_root)
sys.path.insert(0, workerxy_root)

from graphs.design_interpretor import get_design_interpretor_subagent

module_path = Path(inspect.getmodule(get_design_interpretor_subagent).__file__).resolve()
assert module_path == Path(workerxy_root) / "graphs" / "design_interpretor.py", module_path
assert "vision_model" in inspect.signature(get_design_interpretor_subagent).parameters
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root / "ui",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr or result.stdout
