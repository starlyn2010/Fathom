import pytest

import core.memory.session_manager as session_module
from core.memory.session_manager import SessionManager


@pytest.fixture
def store(tmp_path, monkeypatch):
    data_dir = tmp_path / "sessions"
    data_dir.mkdir()
    config = tmp_path / "user_settings.json"
    monkeypatch.setattr(session_module, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(session_module, "CONFIG_FILE", str(config))
    return data_dir, config


def _save(session_id, title, content):
    return SessionManager.save_session(
        {"id": session_id, "title": title, "messages": [{"role": "user", "content": content}]}
    )


def test_corrupt_session_is_recovered_from_backup(store):
    data_dir, _ = store
    assert _save("s1", "primera", "uno")
    assert _save("s1", "segunda", "dos")

    (data_dir / "s1.json").write_text("{ roto", encoding="utf-8")

    loaded = SessionManager.load_session("s1")
    assert loaded["title"] == "primera"
    assert loaded["messages"][0]["content"] == "uno"


def test_saves_are_atomic_and_keep_backups(store):
    data_dir, _ = store
    assert _save("s1", "primera", "uno")
    assert not any(path.name.startswith(".tmp-") for path in data_dir.iterdir())

    assert _save("s1", "segunda", "dos")
    names = {path.name for path in data_dir.iterdir()}
    assert "s1.json" in names and "s1.json.bak" in names
    assert not any(name.startswith(".tmp-") for name in names)


def test_session_list_ignores_backups(store):
    data_dir, _ = store
    assert _save("s1", "primera", "uno")
    assert _save("s1", "segunda", "dos")

    listed = SessionManager.list_sessions()
    assert [item["id"] for item in listed] == ["s1"]
    assert SessionManager.load_session("s1")["title"] == "segunda"


def test_settings_are_recovered_from_backup(store):
    _, config = store
    assert SessionManager.save_user_settings({"context_window": 1024})
    assert SessionManager.save_user_settings({"dark_mode": True})
    assert config.with_name(config.name + ".bak").is_file()

    config.write_text("{ roto", encoding="utf-8")

    settings = SessionManager.get_user_settings()
    assert settings["context_window"] == 1024
    assert settings["dark_mode"] is False
