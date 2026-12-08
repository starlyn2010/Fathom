from __future__ import annotations

import os
import pytest
from types import SimpleNamespace

from core.memory import session_manager
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    target = tmp_path / "sessions"
    monkeypatch.setattr(session_manager, "DATA_DIR", str(target))
    return target


def test_append_turn_creates_session_with_title(sessions_dir):
    assert SessionManager.append_turn(
        "s1",
        [
            {"role": "user", "content": "crea el informe"},
            {"role": "assistant", "content": "Listo."},
        ],
        title_hint="crea el informe",
    )

    stored = SessionManager.load_session("s1")
    assert stored["title"] == "crea el informe"
    assert [item["role"] for item in stored["messages"]] == ["user", "assistant"]
    assert SessionManager.session_exists("s1")
    assert not SessionManager.session_exists("s2")


def test_append_turn_keeps_metadata_and_first_title(sessions_dir):
    assert SessionManager.save_session(
        {"id": "s1", "title": "Mi título", "messages": [], "pinned": True, "folder": "código"}
    )
    assert SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], title_hint="otro")

    stored = SessionManager.load_session("s1")
    assert stored["title"] == "Mi título"
    assert stored["pinned"] is True
    assert stored["folder"] == "código"
    assert SessionManager.append_turn("s1", [{"role": "assistant", "content": "ey"}])
    assert len(SessionManager.load_session("s1")["messages"]) == 2


def test_append_turn_redacts_secrets(sessions_dir):
    leaked = "gsk_" + "C" * 30
    assert SessionManager.append_turn(
        "s1",
        [{"role": "user", "content": f"usa {leaked}"}],
        title_hint=f"clave {leaked}",
    )
    stored = SessionManager.load_session("s1")
    assert leaked not in stored["title"]
    assert "[REDACTED]" in stored["title"]
    assert leaked not in stored["messages"][0]["content"]


@pytest.mark.parametrize("bad", ["../escape", "bad id", "", "x" * 65])
def test_append_turn_rejects_invalid_id(sessions_dir, bad):
    with pytest.raises(ValueError):
        SessionManager.append_turn(bad, [{"role": "user", "content": "hola"}])


def test_latest_session_id_uses_most_recent(sessions_dir, monkeypatch):
    assert SessionManager.latest_session_id() == ""
    SessionManager.append_turn("old", [{"role": "user", "content": "a"}])
    SessionManager.append_turn("new", [{"role": "user", "content": "b"}])
    data = SessionManager.load_session("new")
    data["updated_at"] = 9_999_999_999
    SessionManager.save_session(data)

    assert SessionManager.latest_session_id() == "new"


def test_set_session_title_persists_and_redacts(sessions_dir):
    SessionManager.save_session({"id": "s1", "title": "viejo", "messages": []})

    result = SessionManager.set_session_title("s1", "  nuevo   título  ")
    assert result["status"] == "success"
    assert result["title"] == "nuevo título"
    assert SessionManager.load_session("s1")["title"] == "nuevo título"

    SessionManager.set_session_title("s1", "token: abcdef123456")
    stored = SessionManager.load_session("s1")
    assert "abcdef123456" not in stored["title"]
    assert "[REDACTED]" in stored["title"]

    SessionManager.set_session_title("s1", "   ")
    assert SessionManager.load_session("s1")["title"] == stored["title"]

    assert SessionManager.set_session_title("desconocida", "x")["status"] == "error"


def test_orchestrator_session_crud_wrappers(sessions_dir, bare_orchestrator):
    SessionManager.save_session({"id": "s1", "title": "Prueba", "messages": [{"role": "user", "content": "hola"}]})

    assert "existe" in SessionManager.fork_session("desconocida")["error"]

    forked = bare_orchestrator.fork_session("s1", "rama")
    assert forked["status"] == "success"
    assert bare_orchestrator.session_exists(forked["session"]["id"])

    updated = bare_orchestrator.update_session("s1", title="renombrada", pinned=True)
    assert updated["status"] == "success"
    assert "renombrada" in [item["title"] for item in bare_orchestrator.list_sessions()]
    assert bare_orchestrator.update_session("s1")["status"] == "error"

    exported = bare_orchestrator.export_session("s1")
    assert exported["status"] == "success"
    assert exported["text"].startswith("# renombrada")
    assert "hola" in exported["text"]

    assert bare_orchestrator.delete_session("s1")["status"] == "success"
    assert not bare_orchestrator.session_exists("s1")


def test_export_markdown_renders_transcript(sessions_dir):
    leaked = "gsk_" + "D" * 30
    SessionManager.save_session(
        {
            "id": "s1",
            "title": f"Informe {leaked}",
            "messages": [
                {"role": "user", "content": "lee a.txt"},
                {"role": "assistant", "content": "Contenido leído."},
                {"role": "system", "content": "nota"},
                {"role": "user", "content": "   "},
            ],
        }
    )

    result = SessionManager.export_markdown("s1")
    assert result["status"] == "success"
    assert result["id"] == "s1"
    assert leaked not in result["title"]
    assert "[REDACTED]" in result["title"]

    text = result["text"]
    assert text.startswith(f"# {result['title']}")
    assert "> Sesión `s1` · 4 mensajes" in text
    assert "## Usuario\n\nlee a.txt" in text
    assert "## Nova\n\nContenido leído." in text
    assert "## Sistema\n\nnota" in text
    assert text.endswith("\n")
    assert "\n## \n" not in text


def test_export_markdown_rejects_unknown_and_invalid(sessions_dir):
    assert "existe" in SessionManager.export_markdown("desconocida")["error"]
    assert SessionManager.export_markdown("../escape")["status"] == "error"


@pytest.fixture
def bare_orchestrator(tmp_path):
    orch = Orchestrator.__new__(Orchestrator)
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    # Cada turno guarda la carpeta del proyecto, así que el esqueleto necesita raíz.
    orch.policy = SimpleNamespace(root=os.path.realpath(str(tmp_path / "proyecto")))
    return orch


def test_persist_turn_writes_user_and_assistant(sessions_dir, bare_orchestrator):
    bare_orchestrator._persist_turn("s1", "lee a.txt", "Contenido leído.", "success")
    stored = SessionManager.load_session("s1")
    assert [item["role"] for item in stored["messages"]] == ["user", "assistant"]
    assert stored["workspace"] == bare_orchestrator.policy.root

    bare_orchestrator._persist_turn("s1", "y ahora", "", "needs_approval")
    stored = SessionManager.load_session("s1")
    assert [item["role"] for item in stored["messages"]] == ["user", "assistant", "user"]


def test_persist_turn_ignores_empty_and_invalid(sessions_dir, bare_orchestrator):
    bare_orchestrator._persist_turn("s1", "", "", "success")
    assert not SessionManager.session_exists("s1")
    bare_orchestrator._persist_turn("../escape", "hola", "respuesta", "success")
    assert not SessionManager.session_exists("escape")


def test_seed_session_memory_loads_stored_turns(sessions_dir, bare_orchestrator):
    bare_orchestrator._persist_turn("s1", "primera", "respuesta", "success")
    bare_orchestrator.dynamic.reset()

    bare_orchestrator._seed_session_memory("s1")
    contents = [turn["content"] for turn in bare_orchestrator.dynamic.turns]
    assert contents == ["primera", "respuesta"]

    bare_orchestrator._seed_session_memory("desconocida")
    assert bare_orchestrator.dynamic.turns == []
