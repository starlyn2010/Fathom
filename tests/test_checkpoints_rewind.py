import time

from core.security.checkpoints import CheckpointStore
from core.security.policy import PolicyEngine, PolicySettings


def _store(tmp_path):
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return CheckpointStore(str(tmp_path / "data"), policy)


def _capture(store, run_id, session, path):
    assert store.capture(run_id, session, "write_file", {"path": path})
    time.sleep(0.01)


def test_list_checkpoints_is_newest_first(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("v1", encoding="utf-8")
    _capture(store, "run1", "s1", "a.txt")
    target.write_text("v2", encoding="utf-8")
    _capture(store, "run2", "s1", "a.txt")
    target.write_text("v3", encoding="utf-8")
    _capture(store, "run3", "s1", "a.txt")

    entries = store.list_for_session("s1")

    assert [item["run_id"] for item in entries] == ["run3", "run2", "run1"]
    assert all(item["files"] == ["a.txt"] for item in entries)
    assert all(item["file_count"] == 1 for item in entries)


def test_rewind_restores_state_before_the_target_run(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("v0", encoding="utf-8")
    _capture(store, "run1", "s1", "a.txt")
    target.write_text("v1", encoding="utf-8")
    _capture(store, "run2", "s1", "a.txt")
    target.write_text("v2", encoding="utf-8")
    _capture(store, "run3", "s1", "a.txt")
    target.write_text("v3", encoding="utf-8")

    result = store.rewind("s1", "run2")

    assert result["status"] == "success", result
    assert result["discarded"] == 2
    assert target.read_text(encoding="utf-8") == "v1"
    assert [item["run_id"] for item in store.list_for_session("s1")] == ["run1"]


def test_rewind_to_first_run_is_like_a_full_undo(tmp_path):
    store = _store(tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("v0", encoding="utf-8")
    _capture(store, "run1", "s1", "a.txt")
    target.write_text("v1", encoding="utf-8")
    _capture(store, "run2", "s1", "a.txt")
    target.write_text("v2", encoding="utf-8")

    result = store.rewind("s1", "run1")

    assert result["status"] == "success"
    assert target.read_text(encoding="utf-8") == "v0"
    assert store.list_for_session("s1") == []


def test_rewind_removes_files_created_by_newer_runs(tmp_path):
    store = _store(tmp_path)
    created = tmp_path / "nuevo.txt"
    _capture(store, "run1", "s1", "nuevo.txt")
    created.write_text("creado", encoding="utf-8")

    result = store.rewind("s1", "run1")

    assert result["status"] == "success"
    assert not created.exists()
    assert result["deleted"] == ["nuevo.txt"]


def test_rewind_rejects_unknown_or_missing_ids(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    _capture(store, "run1", "s1", "a.txt")
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")

    unknown = store.rewind("s1", "run-inexistente")
    assert unknown["status"] == "error"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v2"
    assert [item["run_id"] for item in store.list_for_session("s1")] == ["run1"]

    empty = store.rewind("s1", "")
    assert empty["status"] == "error"
    assert store.rewind("otra", "run1")["status"] == "error"


def test_rewind_never_touches_secrets(tmp_path):
    store = _store(tmp_path)
    env = tmp_path / ".env"
    env.write_text("TOKEN=abc\n", encoding="utf-8")
    assert store.capture("run1", "s1", "write_file", {"path": ".env"}) is None
    env.write_text("TOKEN=xyz\n", encoding="utf-8")

    result = store.rewind("s1", "run1")

    assert result["status"] == "error"
    assert env.read_text(encoding="utf-8") == "TOKEN=xyz\n"
