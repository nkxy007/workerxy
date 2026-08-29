from utils.file_handler import FileHandler


def test_upload_directory_expands_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    handler = FileHandler("~/.net-deepagent/user_chat_files")

    assert handler.base_upload_dir == tmp_path / ".net-deepagent" / "user_chat_files"
    assert handler.base_upload_dir.is_dir()
