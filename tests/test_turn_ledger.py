"""Turn ledger: pure-chat turns stay rewindable even without a file snapshot."""

from __future__ import annotations

import json
import time

import pytest

from core.config import PolicySettings
from core.memory import session_manager as session_module
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from core.security.checkpoints import (
    DIFF_MAX_LINES,
    MAX_FILE_BYTES,
    MAX_SNAPSHOTS_PER_SESSION,
    CheckpointStore,
)
from core.security.policy import PolicyEngine
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "DATA_DIR", str(tmp_path / "sessions"))
    return tmp_path


def _store(tmp_path) -> CheckpointStore:
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return CheckpointStore(str(tmp_path / "data"), policy)


def _bare_orchestrator(tmp_path, store: CheckpointStore) -> Orchestrator:
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = store
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    orch.tracer = Tracer(str(tmp_path / "logs" / "t.jsonl"), str(tmp_path / "logs" / "a.jsonl"))
    return orch


def _save_session(session_id: str, count: int) -> None:
    SessionManager.save_session(
        {
            "id": session_id,
            "title": "Proyecto",
            "messages": [
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"m{index}"}
                for index in range(count)
            ],
        }
    )


def _turns_raw(tmp_path, session_id: str = "s1"):
    path = tmp_path / "data" / "checkpoints" / session_id / "turns.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_record_turn_redacts_flattens_and_dedupes(tmp_path):
    store = _store(tmp_path)

    assert store.record_turn("s1", "", 3) is False
    assert store.record_turn("s1", "run1", 3, "usa  sk-abcdefghijklmnopqrst  y\n varias   líneas") is True
    assert store.record_turn("s1", "run1", 7, "repetido") is True

    items = _turns_raw(tmp_path)
    assert [item["run_id"] for item in items] == ["run1"]
    assert items[0]["history_len"] == 7
    assert "sk-" not in items[0]["prompt"]
    assert "\n" not in items[0]["prompt"]
    assert store.turn_record("s1", "run1")["history_len"] == 7


def test_record_turn_caps_the_ledger(tmp_path):
    store = _store(tmp_path)
    for index in range(MAX_SNAPSHOTS_PER_SESSION + 5):
        store.record_turn("s1", f"run{index}", index)

    items = _turns_raw(tmp_path)
    assert len(items) == MAX_SNAPSHOTS_PER_SESSION
    assert items[0]["run_id"] == f"run{(MAX_SNAPSHOTS_PER_SESSION + 5) - MAX_SNAPSHOTS_PER_SESSION}"
    assert items[-1]["run_id"] == f"run{MAX_SNAPSHOTS_PER_SESSION + 4}"


def test_history_len_falls_back_to_the_ledger(tmp_path):
    store = _store(tmp_path)
    store.record_turn("s1", "run-chat", 4)

    assert store.manifest_exists("s1", "run-chat") is False
    assert store.history_len_for("s1", "run-chat") == 4
    assert store.history_len_for("s1", "run-inexistente") is None


def test_a_broken_ledger_is_ignored(tmp_path):
    store = _store(tmp_path)
    path = tmp_path / "data" / "checkpoints" / "s1" / "turns.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{no es una lista", encoding="utf-8")

    assert store.history_len_for("s1", "run1") is None
    assert store.list_for_session("s1") == []


def test_list_merges_snapshots_with_the_ledger(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    store.record_turn("s1", "run1", 2, "escribe a.txt")
    time.sleep(0.01)
    store.record_turn("s1", "run2", 4, "solo charla")

    rows = store.list_for_session("s1")
    assert [row["run_id"] for row in rows] == ["run2", "run1"]
    assert rows[1]["file_count"] == 1
    assert rows[1]["prompt"] == "escribe a.txt"
    assert rows[1]["history_len"] == 2
    assert rows[1] == {
        "run_id": "run1",
        "created": pytest.approx(rows[1]["created"]),
        "files": ["a.txt"],
        "file_count": 1,
        "history_len": 2,
        "prompt": "escribe a.txt",
        "added": 0,
        "removed": 0,
        "otra_carpeta": "",
    }
    assert rows[0] == {
        "run_id": "run2",
        "created": pytest.approx(rows[0]["created"]),
        "files": [],
        "file_count": 0,
        "history_len": 4,
        "prompt": "solo charla",
        "added": None,
        "removed": None,
        "otra_carpeta": "",
    }


def test_the_ledger_counts_the_lines_a_turn_changed(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("uno\ndos\ntres\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("uno\ncuatro\ntres\ncinco\n", encoding="utf-8")

    assert store.record_turn("s1", "run1", 2, "edita a.txt") is True

    item = store.turn_record("s1", "run1")
    assert (item["added"], item["removed"]) == (2, 1)
    row = store.list_for_session("s1")[0]
    assert (row["added"], row["removed"]) == (2, 1)


def test_a_file_created_by_the_turn_counts_only_additions(tmp_path):
    store = _store(tmp_path)
    store.capture("run1", "s1", "write_file", {"path": "nuevo.txt"})
    (tmp_path / "nuevo.txt").write_text("a\nb\nc\n", encoding="utf-8")

    store.record_turn("s1", "run1", 1)

    item = store.turn_record("s1", "run1")
    assert (item["added"], item["removed"]) == (3, 0)


def test_a_file_deleted_after_the_turn_counts_only_removals(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("uno\ndos\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").unlink()

    store.record_turn("s1", "run1", 1)

    item = store.turn_record("s1", "run1")
    assert (item["added"], item["removed"]) == (0, 2)


def test_an_unmeasurable_change_reports_no_diffstat(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "gordo.bin").write_bytes(b"x" * (MAX_FILE_BYTES + 1))

    store.capture("run1", "s1", "write_file", {"path": "gordo.bin"})
    store.record_turn("s1", "run1", 1)

    assert "added" not in store.turn_record("s1", "run1")
    row = store.list_for_session("s1")[0]
    assert row["added"] is None and row["removed"] is None


def test_too_many_lines_reports_no_diffstat(tmp_path):
    store = _store(tmp_path)
    big = "x\n" * (DIFF_MAX_LINES + 5)
    (tmp_path / "largo.txt").write_text(big, encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "largo.txt"})
    (tmp_path / "largo.txt").write_text(big.replace("x", "yy"), encoding="utf-8")

    store.record_turn("s1", "run1", 1)

    assert "added" not in store.turn_record("s1", "run1")


def test_rewind_of_a_chat_turn_restores_later_writes(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    time.sleep(0.01)
    store.record_turn("s1", "run2", 2, "solo charla")
    time.sleep(0.01)
    store.capture("run3", "s1", "write_file", {"path": "a.txt"})
    store.capture("run3", "s1", "write_file", {"path": "b.txt"})
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    (tmp_path / "b.txt").write_text("nuevo", encoding="utf-8")

    result = store.rewind("s1", "run2")

    assert result["status"] == "success"
    assert result["history_len"] == 2
    assert result["restored"] == ["a.txt"] and result["deleted"] == ["b.txt"]
    assert result["discarded"] == 1
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"
    assert not (tmp_path / "b.txt").exists()
    # Only the ledgered turns survive: run1 never wrote one.
    assert _turns_raw(tmp_path) == []


def test_rewind_without_files_or_snapshots_still_reports_the_marker(tmp_path):
    store = _store(tmp_path)
    store.record_turn("s1", "run-chat", 3)

    result = store.rewind("s1", "run-chat")

    assert result["status"] == "success"
    assert result["history_len"] == 3
    assert result["restored"] == [] and result["discarded"] == 0


def test_rewind_fills_a_missing_marker_from_the_ledger(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    store.record_turn("s1", "run1", 5, "escribe a.txt")
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")

    result = store.rewind("s1", "run1")

    # The manifest never got a marker, so the ledger supplies it.
    assert result["status"] == "success" and result["history_len"] == 5


def test_rewind_of_an_unknown_run_is_an_error(tmp_path):
    store = _store(tmp_path)
    store.record_turn("s1", "run1", 1)

    assert "No existe ese checkpoint" in store.rewind("s1", "run-fantasma")["error"]
    assert store.rewind("s1", "  ")["status"] == "error"


def test_conversation_rewind_uses_the_ledger(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    store.record_turn("s1", "run-chat", 2, "solo charla")
    _save_session("s1", 6)

    result = orch.rewind_checkpoint("s1", "run-chat", "conversation")

    assert result["status"] == "success"
    assert result["conversation"] == {"status": "success", "removed": 4, "messages": 2}
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_both_rewind_of_a_chat_turn_restores_files_and_transcript(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.record_turn("s1", "run-chat", 2, "solo charla")
    time.sleep(0.01)
    store.capture("run-luego", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    _save_session("s1", 6)

    result = orch.rewind_checkpoint("s1", "run-chat", "both")

    assert result["status"] == "success"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"
    assert result["conversation"]["removed"] == 4
    assert store.list_for_session("s1") == []
