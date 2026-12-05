import pytest
from utils import mcp_runtime,mcp_transport_patch


def test_missing_required_command_fails_visibly(monkeypatch):
    monkeypatch.setattr(mcp_runtime.shutil,'which',lambda name:None if name=='curl' else '/bin/'+name)
    with pytest.raises(RuntimeError,match='missing: curl'):mcp_runtime.check_commands()


def test_complete_command_contract_passes(monkeypatch):
    monkeypatch.setattr(mcp_runtime.shutil,'which',lambda name:'/bin/'+name)
    assert mcp_runtime.check_commands()
    contract=mcp_runtime.command_contract()
    assert {'ping','curl','ssh','ip','dig','tshark','capinfos'}<=set(sum(contract['packages'].values(),[]))


def test_transport_backport_rejects_source_drift():
    with pytest.raises(ValueError,match='source changed'):mcp_transport_patch.patched_source(b'unreviewed transport')


def test_transport_backport_rejects_dependency_version_drift(monkeypatch,tmp_path):
    from types import SimpleNamespace
    monkeypatch.setattr(mcp_transport_patch.importlib.metadata,'distribution',lambda name:SimpleNamespace(version='other'))
    with pytest.raises(ValueError,match='version changed'):mcp_transport_patch.apply(tmp_path/'receipt.json')
    assert not (tmp_path/'receipt.json').exists()
