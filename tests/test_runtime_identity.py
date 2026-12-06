import os
from pathlib import Path
import pytest
from utils import runtime_identity as identity


def test_missing_numeric_owner_is_mapped_without_changing_base_accounts():
    passwd,groups=identity.identity_records('root:x:0:0:root:/root:/bin/sh\n','root:x:0:\n',12345,23456,'/data/home')
    assert passwd.startswith('root:x:0:0:root:/root:/bin/sh\n')
    assert 'workerxy-12345:x:12345:23456:WorkerXY runtime:/data/home:/bin/sh' in passwd
    assert 'workerxy-23456:x:23456:' in groups


def test_existing_numeric_owner_uses_runtime_home_and_group():
    passwd,_=identity.identity_records('nobody:x:65534:65534::/nonexistent:/bin/false\n','nogroup:x:65534:\n',65534,12345,'/data/home')
    assert passwd=='nobody:x:65534:12345::/data/home:/bin/false\n'


@pytest.mark.parametrize('home',['relative','/data:bad','/data\nbad'])
def test_record_fields_cannot_inject_accounts(home):
    with pytest.raises(ValueError):identity.identity_records('','',1000,1000,home)


def configure(tmp_path,monkeypatch):
    root=tmp_path/'records'
    monkeypatch.setattr(identity,'IDENTITY_ROOT',root)
    monkeypatch.setenv('NSS_WRAPPER_PASSWD',str(root/'passwd'))
    monkeypatch.setenv('NSS_WRAPPER_GROUP',str(root/'group'))
    monkeypatch.setenv('HOME','/data/home')
    return root


def test_native_launch_is_unchanged_when_wrapper_is_not_configured(monkeypatch):
    monkeypatch.delenv('NSS_WRAPPER_PASSWD',raising=False);monkeypatch.delenv('NSS_WRAPPER_GROUP',raising=False)
    identity.prepare_runtime_identity()


def test_records_are_private_and_idempotent(tmp_path,monkeypatch):
    root=configure(tmp_path,monkeypatch);identity.prepare_runtime_identity()
    before={p.name:p.read_bytes() for p in root.iterdir()}
    identity.prepare_runtime_identity()
    assert before=={p.name:p.read_bytes() for p in root.iterdir()}
    assert root.stat().st_mode&0o777==0o700
    assert all(p.stat().st_mode&0o777==0o600 for p in root.iterdir())
    assert os.getuid()==root.stat().st_uid


def test_atomic_replacement_does_not_follow_an_existing_file_link(tmp_path,monkeypatch):
    root=configure(tmp_path,monkeypatch);root.mkdir(mode=0o700)
    protected=tmp_path/'protected';protected.write_text('preserve-content')
    (root/'passwd').symlink_to(protected)
    identity.prepare_runtime_identity()
    assert protected.read_text()=='preserve-content'
    assert not (root/'passwd').is_symlink()


def test_unsafe_directory_is_rejected(tmp_path,monkeypatch):
    root=configure(tmp_path,monkeypatch);root.mkdir(mode=0o755)
    with pytest.raises(ValueError,match='unsafe'):identity.prepare_runtime_identity()
