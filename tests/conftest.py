"""Opt-in isolated runtime for legacy communication/service unit tests."""
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def packaging_test_state(tmp_path,monkeypatch):
    home=tmp_path/'home';home.mkdir()
    secret_dir=tmp_path/'empty-secrets';secret_dir.mkdir(mode=0o700)
    monkeypatch.setattr(Path,'home',lambda:home)
    monkeypatch.setenv('HOME',str(home))
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR',str(secret_dir))
    monkeypatch.delenv('WORKERXY_CREDS_FILE',raising=False)
    monkeypatch.setenv('WORKERXY_DEFER_MODEL_CLIENTS','true')
    from utils import credentials_helper
    monkeypatch.setattr(credentials_helper,'_instance',None)
    import net_deepagent_cli.communication.session as sessions
    monkeypatch.setattr(sessions,'SESSIONS_DIR',home/'online_chat_sessions')
    import net_deepagent_cli.communication.logger as logger
    monkeypatch.setattr(logger,'DEFAULT_LOG_DIR',home/'logs')
    import net_deepagent_cli.loop as loop
    monkeypatch.setattr(loop,'fire_and_forget_archive',Mock())
    yield home
