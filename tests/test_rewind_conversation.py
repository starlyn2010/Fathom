from __future__ import annotations

import pytest

from core.config import PolicySettings
from core.memory import session_manager as session_module
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from core.security.checkpoints import CheckpointStore
from core.security.policy import PolicyEngine
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    target = tmp_path / "sessions"
    monkeypatch.setattr(session_module, "DATA_DIR", str(target))
    return target


def _store(tmp_path) -> CheckpointStore:
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return CheckpointStore(str(tmp_path / "data"), policy)


def _bare_orchestrator(tmp_path, store: CheckpointStore) -> Orchestrator:
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = store
    orch.dynamic = DynamicMemory(
        token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300
    )
    orch.tracer = Tracer(
        str(tmp_path / "logs" / "traces.jsonl"), str(tmp_path / "logs" / "audit.jsonl")
    )
    return orch


def _save_session(session_id: str, count: int) -> None:
    SessionManager.save_session(
        {
            "id": session_id,
            "title": "Proyecto",
            "pinned": True,
            "folder": "work",
            "messages": [
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"m{index}"}
                for index in range(count)
            ],
        }
    )


def test_history_marker_needs_a_snapshot(tmp_path):
    store = _store(tmp_path)
    assert store.mark_history("s1", "run1", 3) is False

    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    assert store.mark_history("s1", "run1", 3) is True
    assert store.history_len_for("s1", "run1") == 3
    assert store.list_for_session("s1")[0]["history_len"] == 3
    assert store.history_len_for("s1", "otro-run") is None

    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    assert store.rewind("s1", "run1")["history_len"] == 3


def test_truncate_drops_newest_and_keeps_metadata(sessions_dir):
    _save_session("s1", 4)
    result = SessionManager.truncate("s1", 2)
    assert result["status"] == "success" and result["removed"] == 2

    stored = SessionManager.load_session("s1")
    assert [message["content"] for message in stored["messages"]] == ["m0", "m1"]
    assert stored["pinned"] is True
    assert stored["title"] == "Proyecto"

    assert SessionManager.truncate("s1", 9)["status"] == "error"
    assert SessionManager.truncate("../escape", 1)["status"] == "error"


def test_rewind_conversation_only_leaves_files_and_snapshots(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    store.mark_history("s1", "run1", 2)
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    _save_session("s1", 4)

    result = orch.rewind_checkpoint("s1", "run1", "conversation")

    assert result["status"] == "success"
    assert result["conversation"] == {"status": "success", "removed": 2, "messages": 2}
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v2"
    assert len(store.list_for_session("s1")) == 1
    assert [turn["content"] for turn in orch.dynamic.turns] == ["m0", "m1"]
    assert [message["content"] for message in SessionManager.load_session("s1")["messages"]] == [
        "m0",
        "m1",
    ]


def test_rewind_both_restores_files_and_transcript(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    store.mark_history("s1", "run1", 2)
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    _save_session("s1", 4)

    result = orch.rewind_checkpoint("s1", "run1", "both")

    assert result["status"] == "success"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"
    assert result["conversation"]["removed"] == 2
    assert store.list_for_session("s1") == []
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_rewind_both_without_marker_reports_incomplete(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    _save_session("s1", 4)

    result = orch.rewind_checkpoint("s1", "run1", "both")

    assert result["status"] == "incomplete"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"
    assert "conversación" in result["conversation"]["reason"]
    assert len(SessionManager.load_session("s1")["messages"]) == 4


def test_rewind_conversation_without_marker_is_not_success(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})

    result = orch.rewind_checkpoint("s1", "run1", "conversation")

    assert result["status"] == "incomplete"
    assert result["conversation"]["status"] == "skipped"


def test_rewind_rejects_an_unknown_scope(tmp_path):
    orch = _bare_orchestrator(tmp_path, _store(tmp_path))
    result = orch.rewind_checkpoint("s1", "run1", "pantalla")
    assert result["status"] == "error"
    assert "code, conversation o both" in result["error"]


def test_rewind_reports_a_transcript_that_no_longer_matches(tmp_path, sessions_dir):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    store.mark_history("s1", "run1", 6)
    _save_session("s1", 2)

    result = orch.rewind_checkpoint("s1", "run1", "conversation")

    assert result["status"] == "error"
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_mark_checkpoint_history_ledgers_runs_without_snapshots(tmp_path):
    store = _store(tmp_path)
    orch = _bare_orchestrator(tmp_path, store)
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})

    orch._mark_checkpoint_history("s1", "run1", 2)
    orch._mark_checkpoint_history("s1", "run-ajena", 5, "hola")
    orch._mark_checkpoint_history("", "run-vacia", 5)

    # The manifest marker still needs a snapshot; the ledger covers the rest.
    assert store.history_len_for("s1", "run1") == 2
    assert store.history_len_for("s1", "run-ajena") == 5
    assert store.turn_record("s1", "run-ajena")["prompt"] == "hola"
    assert store.turn_record("s1", "run-vacia") is None
    rows = {item["run_id"]: item for item in store.list_for_session("s1")}
    assert rows["run-ajena"]["files"] == []
    assert rows["run-ajena"]["file_count"] == 0
    assert rows["run-ajena"]["history_len"] == 5
    assert rows["run-ajena"]["prompt"] == "hola"
    assert rows["run1"]["file_count"] == 1
    assert rows["run1"]["history_len"] == 2
