"""The GUI never persists server-side, so its turns must still be rewindable."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from core.memory import session_manager as session_module
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from core.security.checkpoints import CheckpointStore
from core.config import PolicySettings
from core.security.policy import PolicyEngine
from orchestrator import Orchestrator


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "DATA_DIR", str(tmp_path / "sessions"))
    return tmp_path


def _gui_orchestrator(tmp_path, run_id: str) -> Orchestrator:
    """Bare orchestrator whose loop is a stub: only the turn wiring is exercised."""
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = CheckpointStore(str(tmp_path / "data"), policy)
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    orch.tracer = Tracer(str(tmp_path / "logs" / "t.jsonl"), str(tmp_path / "logs" / "a.jsonl"), enabled=False)
    orch.plan_mode = False
    orch.tools = SimpleNamespace(ensure_plan=lambda session_id: [])
    orch._last_session_id = ""
    orch._load_request_images = lambda images: []
    orch._prepare_input = lambda text: {"status": "ok", "text": text, "command": ""}
    orch._session_start_context = lambda session_id: ""
    orch._persist_turn = lambda *args: pytest.fail("persist=False no debe escribir la sesión")
    orch.loop = SimpleNamespace(
        start=lambda *args, **kwargs: SimpleNamespace(
            to_dict=lambda: {"status": "success", "text": "listo", "trace_id": run_id, "steps": []},
            trace_id=run_id,
        )
    )
    return orch


def _save(session_id: str, count: int) -> None:
    SessionManager.save_session(
        {
            "id": session_id,
            "title": "GUI",
            "messages": [
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"m{index}"}
                for index in range(count)
            ],
        }
    )


def test_gui_turn_without_persist_still_marks_the_transcript(isolated):
    _save("gui-1", 2)
    orch = _gui_orchestrator(isolated, "run-gui")

    # La GUI llama así: sesión real y persist=False porque ella guarda su copia.
    result = orch.process_request("explicame el bug", session_id="gui-1", persist=False)
    assert result["status"] == "success"

    entries = json.loads(
        (isolated / "data" / "checkpoints" / "gui-1" / "turns.json").read_text(encoding="utf-8")
    )
    assert [item["run_id"] for item in entries] == ["run-gui"]
    assert entries[0]["history_len"] == 2
    assert entries[0]["prompt"] == "explicame el bug"
    assert len(SessionManager.load_session("gui-1")["messages"]) == 2

    rows = orch.list_checkpoints("gui-1")["checkpoints"]
    assert rows[0]["run_id"] == "run-gui" and rows[0]["file_count"] == 0

    rewound = orch.rewind_checkpoint("gui-1", "run-gui", "conversation")
    assert rewound["status"] == "success"
    assert rewound["conversation"]["removed"] == 0
    assert orch.list_checkpoints("gui-1")["checkpoints"] == []


def test_gui_turn_rewinds_the_chat_after_a_later_written_file(isolated):
    _save("gui-1", 2)
    orch = _gui_orchestrator(isolated, "run-gui")
    orch.process_request("hablemos", session_id="gui-1", persist=False)

    # Un turno posterior escribe un archivo: al rebobinar la charla ese cambio revierte.
    (isolated / "a.txt").write_text("v2", encoding="utf-8")
    orch.checkpoints.capture("run-luego", "gui-1", "write_file", {"path": "a.txt"})
    (isolated / "a.txt").write_text("v3", encoding="utf-8")
    _save("gui-1", 6)

    rewound = orch.rewind_checkpoint("gui-1", "run-gui", "both")

    assert rewound["status"] == "success"
    assert (isolated / "a.txt").read_text(encoding="utf-8") == "v2"
    assert rewound["conversation"]["removed"] == 4
    assert len(SessionManager.load_session("gui-1")["messages"]) == 2
