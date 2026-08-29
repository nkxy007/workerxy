import asyncio
import errno
import logging
import threading

from ui import voice_server


def _reset_server_thread(monkeypatch):
    monkeypatch.setattr(voice_server, "_SERVER_THREAD", None)


def test_voice_server_thread_is_reused_across_streamlit_reruns(monkeypatch):
    _reset_server_thread(monkeypatch)
    release = threading.Event()

    async def fake_run_server(agent_service):
        while not release.is_set():
            await asyncio.sleep(0.01)

    monkeypatch.setattr(voice_server, "run_server", fake_run_server)
    first = voice_server.start_server_thread(object())
    second = voice_server.start_server_thread(object())
    assert second is first
    release.set()
    first.join(timeout=2)
    assert not first.is_alive()


def test_existing_voice_listener_is_a_controlled_condition(monkeypatch, caplog):
    _reset_server_thread(monkeypatch)

    async def address_in_use(agent_service):
        raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(voice_server, "run_server", address_in_use)
    with caplog.at_level(logging.WARNING):
        thread = voice_server.start_server_thread(object())
        thread.join(timeout=2)
    assert not thread.is_alive()
    assert "already in use" in caplog.text
