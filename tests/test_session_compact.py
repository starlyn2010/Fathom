"""/compact: el resumen reemplaza a los turnos viejos y sigue vivo en la sesión."""

from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

import pytest

from core.llm.types import LLMResult
from core.memory import session_manager as session_module
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "DATA_DIR", str(tmp_path / "sessions"))
    return tmp_path


def _save(session_id: str, count: int, **extra) -> None:
    SessionManager.save_session(
        {
            "id": session_id,
            "title": "Depuración",
            "messages": [
                {
                    "role": "user" if index % 2 == 0 else "assistant",
                    "content": f"mensaje {index} con detalle suficiente para contar tokens",
                }
                for index in range(count)
            ],
            **extra,
        }
    )


def _orchestrator(tmp_path, gateway) -> Orchestrator:
    orch = Orchestrator.__new__(Orchestrator)
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=600)
    orch.tracer = Tracer(str(tmp_path / "logs" / "t.jsonl"), str(tmp_path / "logs" / "a.jsonl"))
    orch.loop = SimpleNamespace(gateway=gateway)
    orch.hooks = None
    return orch


class _Gateway:
    def __init__(self, text="", boom=False):
        self.text = text
        self.boom = boom
        self.calls = []

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
        self.calls.append([dict(m) for m in messages])
        if self.boom:
            raise RuntimeError("el motor no contesta")
        return LLMResult(
            text=self.text,
            prompt_tokens=50,
            completion_tokens=10,
            duration=0.01,
            backend="fake",
        )


def test_compact_stores_the_summary_and_keeps_the_tail(sessions_dir):
    _save("s1", 6, pinned=True, folder="trabajo", todos=[{"title": "paso", "status": "pending"}])

    result = SessionManager.compact("s1", "Resumen del historial compactado:\n- se buscó el bug", keep_last=2)

    assert result["status"] == "success"
    assert result["removed"] == 4
    assert [m["content"] for m in result["messages"]] == ["mensaje 4 con detalle suficiente para contar tokens",
                                                          "mensaje 5 con detalle suficiente para contar tokens"]
    stored = SessionManager.load_session("s1")
    assert stored["summary"] == "Resumen del historial compactado:\n- se buscó el bug"
    assert len(stored["messages"]) == 2
    # la sesión sigue siendo la misma sesión: título, fijado, carpeta y plan intactos
    assert stored["title"] == "Depuración"
    assert stored["pinned"] is True
    assert stored["folder"] == "trabajo"
    assert stored["todos"] == [{"title": "paso", "status": "pending"}]


def test_compact_refuses_an_empty_summary(sessions_dir):
    _save("s1", 4)

    assert SessionManager.compact("s1", "   ", keep_last=2)["status"] == "error"
    assert len(SessionManager.load_session("s1")["messages"]) == 4


def test_compact_of_a_short_session_changes_nothing(sessions_dir):
    _save("s1", 2)

    result = SessionManager.compact("s1", "resumen", keep_last=6)

    assert result["status"] == "success" and result["removed"] == 0
    assert len(SessionManager.load_session("s1")["messages"]) == 2
    assert SessionManager.load_session("s1")["summary"] == ""


def test_an_unknown_session_id_is_rejected(sessions_dir):
    assert SessionManager.compact("../../etc", "resumen")["status"] == "error"


def test_secrets_never_reach_the_stored_summary(sessions_dir):
    _save("s1", 4)

    SessionManager.compact("s1", "clave sk-abcdefghijklmnopqrst usada en el turno", keep_last=1)

    stored = SessionManager.load_session("s1")
    assert "sk-abcdefghijklmnopqrst" not in stored["summary"]
    assert "sk-" not in str(stored)


def test_a_later_plain_save_keeps_the_summary(sessions_dir):
    """La GUI guarda su copia sin mandar `summary`: el resumen no se pierde."""
    _save("s1", 4)
    SessionManager.compact("s1", "resumen que debe sobrevivir", keep_last=2)

    SessionManager.save_session(
        {"id": "s1", "title": "Depuración", "messages": SessionManager.load_session("s1")["messages"]}
    )

    assert SessionManager.load_session("s1")["summary"] == "resumen que debe sobrevivir"


def test_compact_session_asks_the_model_and_seeds_memory(sessions_dir, tmp_path):
    _save("s1", 8)
    gateway = _Gateway(text="- el usuario buscaba el bug\n- Nova leyó 3 archivos")
    orch = _orchestrator(tmp_path, gateway)

    result = orch.compact_session("s1", keep_last=2)

    assert result["status"] == "success"
    assert result["mode"] == "modelo"
    assert result["removed"] == 6
    assert result["tokens_ahorrados"] > 0
    assert "messages" not in result
    assert "el usuario buscaba el bug" in SessionManager.load_session("s1")["summary"]
    # la memoria de trabajo arranca con el resumen y solo los dos últimos turnos
    assert orch.dynamic.summary.startswith("- Resumen del historial compactado")
    assert len(orch.dynamic.turns) == 2
    assert "[RESUMEN PREVIO]" in orch.dynamic.snapshot()[0]["content"]
    # solo se resume la parte vieja: los dos turnos que se conservan no van al prompt
    assert "mensaje 7" not in gateway.calls[0][1]["content"]
    assert "mensaje 0" in gateway.calls[0][1]["content"]


def test_compact_session_falls_back_to_extraction_when_the_model_fails(sessions_dir, tmp_path):
    _save("s1", 6)
    orch = _orchestrator(tmp_path, _Gateway(boom=True))

    result = orch.compact_session("s1", keep_last=2)

    assert result["status"] == "success" and result["mode"] == "extractivo"
    summary = SessionManager.load_session("s1")["summary"]
    assert "extraído tal cual" in summary
    assert "mensaje 0" in summary


def test_a_rambly_model_answer_is_not_used_as_a_summary(sessions_dir, tmp_path):
    _save("s1", 6)
    orch = _orchestrator(tmp_path, _Gateway(text="x" * 2000))

    result = orch.compact_session("s1", keep_last=2)

    assert result["mode"] == "extractivo"


def test_the_transcript_sent_to_the_model_is_bounded(sessions_dir, tmp_path):
    SessionManager.save_session(
        {
            "id": "s1",
            "title": "Larga",
            "messages": [{"role": "user", "content": "y" * 4000} for _ in range(20)],
        }
    )
    gateway = _Gateway(text="- corta")
    orch = _orchestrator(tmp_path, gateway)

    orch.compact_session("s1", keep_last=2)

    sent = gateway.calls[0][1]["content"]
    assert len(sent) < 7000
    assert "…" in sent


def test_a_short_session_says_there_is_nothing_to_compact(sessions_dir, tmp_path):
    _save("s1", 2)
    gateway = _Gateway(text="- no debería llamarse")
    orch = _orchestrator(tmp_path, gateway)

    result = orch.compact_session("s1", keep_last=6)

    assert result["status"] == "success" and result["removed"] == 0
    assert result["mode"] == "nada"
    assert gateway.calls == []


def test_compact_session_needs_a_session_id(sessions_dir, tmp_path):
    orch = _orchestrator(tmp_path, _Gateway(text="-x"))

    assert orch.compact_session("", 2)["status"] == "error"


def test_seeding_applies_the_stored_summary(sessions_dir, tmp_path):
    _save("s1", 4)
    SessionManager.compact("s1", "Resumen del historial compactado:\n- decisión tomada", keep_last=2)
    orch = _orchestrator(tmp_path, _Gateway())

    length = orch._seed_session_memory("s1")

    assert length == 2
    assert "decisión tomada" in orch.dynamic.summary
    assert "MEMORIA_RESUMIDA" in orch.dynamic.build_prompt_context()


def test_set_session_history_keeps_the_old_single_argument_call(tmp_path):
    orch = _orchestrator(tmp_path, _Gateway())

    result = orch.set_session_history([{"role": "user", "content": "hola"}])

    assert result == {"status": "success", "turns": 1, "summary": False}


def _bridge(monkeypatch, compact_session):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(compact_session=compact_session)
    bridge.session_id = "session-from-bridge"
    return bridge


def test_the_bridge_compacts_with_the_orchestrator(monkeypatch):
    seen = []

    def compact(session_id, keep_last=6):
        seen.append((session_id, keep_last))
        return {"status": "success", "removed": 4, "mode": "modelo"}

    bridge = _bridge(monkeypatch, compact)

    result = bridge.compact_session("")

    assert result == {"status": "success", "removed": 4, "mode": "modelo"}
    assert seen == [("session-from-bridge", 6)]


def test_the_bridge_hides_the_compaction_failure(monkeypatch):
    def explode(session_id, keep_last=6):
        raise RuntimeError("boom sk-live")

    bridge = _bridge(monkeypatch, explode)

    result = bridge.compact_session("s1")

    assert result == {"status": "error", "error": "No se pudo compactar la conversación."}
    assert "sk-live" not in result["error"]


def test_loading_a_session_seeds_its_summary(monkeypatch, sessions_dir, tmp_path):
    """La GUI siembra el resumen guardado, no solo los mensajes que quedan."""
    _save("s1", 6)
    SessionManager.compact("s1", "Resumen del historial compactado:\n- se revisó el bug", keep_last=2)
    calls = []

    def set_history(messages, summary=""):
        calls.append((len(messages), summary))
        return {"status": "success"}

    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(set_session_history=set_history)
    bridge.session_id = ""

    payload = bridge.load_session_history("s1")

    assert payload["summary"].startswith("Resumen del historial compactado")
    assert calls == [(2, payload["summary"])]
