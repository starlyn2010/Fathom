"""Editar un mensaje: la conversación vuelve a ese punto y el código también."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from core.config import PolicySettings
from core.memory import session_manager as session_module
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from core.security.checkpoints import CheckpointStore
from core.security.policy import PolicyEngine
from orchestrator import Orchestrator

REL = "nota_edit.txt"


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "DATA_DIR", str(tmp_path / "sessions"))
    return tmp_path


def _orchestrator(tmp_path):
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = CheckpointStore(str(tmp_path / "data"), policy)
    orch.policy = policy
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    orch.tracer = Tracer(str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False)
    orch.tools = SimpleNamespace(ensure_plan=lambda sid: [])
    return orch


def _save(session_id, pairs):
    messages = []
    for user, assistant in pairs:
        messages.append({"role": "user", "content": user})
        messages.append({"role": "assistant", "content": assistant})
    SessionManager.save_session({"id": session_id, "title": "Edición", "messages": messages})


def _turn(orch, tmp_path, session_id, run_id, history_len, prompt, content):
    """Un turno que escribe el archivo, con su marcador en el ledger."""
    target = tmp_path / REL
    if not target.exists():
        target.write_text("ORIGINAL\n", encoding="utf-8")
    time.sleep(0.01)
    orch.checkpoints.capture(run_id, session_id, "write_file", {"path": REL})
    target.write_text(content, encoding="utf-8")
    orch.checkpoints.mark_history(session_id, run_id, history_len)
    orch.checkpoints.record_turn(session_id, run_id, history_len, prompt)
    orch.checkpoints._prune(session_id)


def test_editing_rolls_back_the_files_and_the_transcript(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("primero", "r1"), ("segundo", "r2"), ("tercero", "r3")])
    _turn(orch, tmp_path, "s1", "run2", 4, "segundo", "CAMBIO\n")

    result = orch.edit_from_message("s1", 4, "code")

    assert result["status"] == "success"
    assert result["run_id"] == "run2"
    assert result["removed"] == 2
    assert result["messages"] == 4
    assert result["prompt"] == "tercero"
    assert (tmp_path / REL).read_text(encoding="utf-8") == "ORIGINAL\n"
    stored = SessionManager.load_session("s1")
    assert [m["content"] for m in stored["messages"]] == ["primero", "r1", "segundo", "r2"]
    assert "revertidos" in result["message"]


def test_editing_the_first_turn_restores_everything_written_since(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("uno", "dos"), ("tres", "cuatro"), ("cinco", "seis")])
    _turn(orch, tmp_path, "s1", "runA", 0, "uno", "A\n")
    time.sleep(0.01)
    _turn(orch, tmp_path, "s1", "runB", 2, "tres", "B\n")

    result = orch.edit_from_message("s1", 0, "code")

    assert result["status"] == "success"
    assert result["run_id"] == "runA"
    assert result["messages"] == 0
    assert (tmp_path / REL).read_text(encoding="utf-8") == "ORIGINAL\n"
    assert SessionManager.load_session("s1")["messages"] == []
    # el ledger quedó limpio: no queda nada que rebobinar
    assert orch.checkpoints.list_for_session("s1") == []


def test_without_a_snapshot_the_transcript_still_moves_back_and_says_so(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("uno", "dos"), ("tres", "cuatro")])
    (tmp_path / REL).write_text("INTOCABLE\n", encoding="utf-8")

    result = orch.edit_from_message("s1", 2, "code")

    assert result["status"] == "success"
    assert result["run_id"] == ""
    assert result["code"] == {"status": "skipped", "reason": "ese turno ya no tiene snapshot"}
    assert result["removed"] == 2
    assert (tmp_path / REL).read_text(encoding="utf-8") == "INTOCABLE\n"
    assert "sin tocar archivos" in result["message"]


def test_scope_conversation_never_touches_the_files(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("uno", "dos"), ("tres", "cuatro")])
    _turn(orch, tmp_path, "s1", "runX", 2, "tres", "CAMBIO\n")

    result = orch.edit_from_message("s1", 2, "conversation")

    assert result["status"] == "success"
    assert result["code"] == {"status": "skipped", "reason": "sin solicitud"}
    assert (tmp_path / REL).read_text(encoding="utf-8") == "CAMBIO\n"
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_bad_index_scope_and_session_are_refused_without_damage(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("uno", "dos")])
    (tmp_path / REL).write_text("BIEN\n", encoding="utf-8")

    for index in (-1, 2, 99, "dos"):
        result = orch.edit_from_message("s1", index, "code")
        assert result["status"] == "error", index
    assert "no existe" in orch.edit_from_message("s1", 5, "code")["error"]
    assert "Alcance inválido" in orch.edit_from_message("s1", 0, "todo")["error"]
    assert orch.edit_from_message("../otro", 0, "code")["status"] == "error"
    assert (tmp_path / REL).read_text(encoding="utf-8") == "BIEN\n"
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_working_memory_is_reseeded_at_the_edit_point(tmp_path, sessions_dir):
    orch = _orchestrator(tmp_path)
    _save("s1", [("uno", "dos"), ("tres", "cuatro")])

    orch.edit_from_message("s1", 2, "none")

    assert [turn["content"] for turn in orch.dynamic.turns] == ["uno", "dos"]
    assert orch.dynamic.summary == ""


def test_the_bridge_validates_before_calling_the_engine(monkeypatch, tmp_path):
    import importlib.util
    import sys
    from types import SimpleNamespace

    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    sys.path.insert(0, str(tmp_path))
    import ui.app_modern as app_module

    seen = []
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.session_id = "sesion-puente"
    bridge.orchestrator = SimpleNamespace(
        edit_from_message=lambda sid, index, scope="code": seen.append((sid, index, scope))
        or {"status": "success", "index": index}
    )

    assert bridge.edit_message("", 3, "code")["status"] == "success"
    assert seen == [("sesion-puente", 3, "code")]
    assert bridge.edit_message("s1", "dos")["status"] == "error"
    assert bridge.edit_message("s1", 1, "todo")["status"] == "error"
    assert len(seen) == 1, "los rechazos no deben llegar al motor"

    def explode(sid, index, scope="code"):
        raise RuntimeError("boom /ruta/privada sk-live")

    bridge.orchestrator = SimpleNamespace(edit_from_message=explode)
    result = bridge.edit_message("s1", 2)

    assert result == {"status": "error", "error": "No se pudo editar desde ese mensaje."}
    assert "sk-live" not in result["error"] and "privada" not in result["error"]


def test_the_edit_button_is_wired_in_the_ui():
    import pathlib

    html = pathlib.Path(__file__).resolve().parent.parent.joinpath("ui", "index.html").read_text(encoding="utf-8")

    assert 'class="mini-btn edit-btn"' in html
    assert "api().edit_message(state.sessionId, index, scope)" in html
    assert "await reloadTranscript();" in html
    assert "input.value = result.prompt || original;" in html
    # el aviso dice cuántos mensajes se descartan y si el código también vuelve
    assert "Se descartan " in html
    assert "if (state.thinking)" in html
