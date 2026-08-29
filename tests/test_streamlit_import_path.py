"""Regression coverage for Streamlit's script-directory import semantics."""

from pathlib import Path
import subprocess
import sys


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
