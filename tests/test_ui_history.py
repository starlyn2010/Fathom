from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

UI_HTML = Path(__file__).resolve().parent.parent / "ui" / "index.html"


def _app_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


def _bridge(app_module, list_checkpoints=None, rewind_checkpoint=None, checkpoint_diff=None):
    calls = []
    orchestrator = SimpleNamespace(
        list_checkpoints=lambda session_id: calls.append(("list", session_id))
        or (list_checkpoints or {"status": "success", "checkpoints": []}),
        rewind_checkpoint=lambda session_id, run_id, scope: calls.append(("rewind", session_id, run_id, scope))
        or (rewind_checkpoint or {"status": "success", "run_id": run_id, "scope": scope}),
        checkpoint_diff=lambda session_id, run_id: calls.append(("diff", session_id, run_id))
        or (checkpoint_diff or {"status": "success", "run_id": run_id, "files": []}),
    )
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = orchestrator
    bridge.session_id = "session-from-bridge"
    return bridge, calls


def test_list_turn_snapshots_uses_the_bridge_session_when_none_is_sent(monkeypatch):
    checkpoints = [{"run_id": "r1", "file_count": 2, "history_len": 0}]
    bridge, calls = _bridge(_app_module(monkeypatch), {"status": "success", "checkpoints": checkpoints})

    result = bridge.list_turn_snapshots("")

    assert result == {"status": "success", "checkpoints": checkpoints}
    assert calls == [("list", "session-from-bridge")]


def test_list_turn_snapshots_reports_a_generic_error(monkeypatch):
    app_module = _app_module(monkeypatch)

    def explode(session_id):
        raise RuntimeError("ruta /secreta/with-token sk-live")

    bridge, _ = _bridge(app_module)
    bridge.orchestrator = SimpleNamespace(list_checkpoints=explode)

    result = bridge.list_turn_snapshots("s1")

    assert result["status"] == "error"
    assert "sk-live" not in result["error"]
    assert "secreta" not in result["error"]


def test_rewind_to_snapshot_forwards_the_requested_scope(monkeypatch):
    bridge, calls = _bridge(_app_module(monkeypatch))

    result = bridge.rewind_to_snapshot("s1", "r7", "code")

    assert result["status"] == "success"
    assert result["scope"] == "code"
    assert calls == [("rewind", "s1", "r7", "code")]


def test_rewind_to_snapshot_rejects_unknown_scopes_and_missing_ids(monkeypatch):
    bridge, calls = _bridge(_app_module(monkeypatch))

    bad_scope = bridge.rewind_to_snapshot("s1", "r1", "todo")
    blank_run = bridge.rewind_to_snapshot("s1", "   ", "both")

    assert bad_scope["status"] == "error"
    assert "conversation" in bad_scope["error"]
    assert blank_run["status"] == "error"
    assert calls == []


def test_rewind_to_snapshot_normalises_case_and_hides_the_failure(monkeypatch):
    app_module = _app_module(monkeypatch)
    seen = []

    def explode(session_id, run_id, scope):
        seen.append((session_id, run_id, scope))
        raise RuntimeError("boom sk-live")

    bridge, _ = _bridge(app_module)
    bridge.orchestrator = SimpleNamespace(rewind_checkpoint=explode)

    result = bridge.rewind_to_snapshot("s1", "r1", " BOTH ")

    assert result == {"status": "error", "error": "No se pudo rebobinar el turno."}
    assert "sk-live" not in result["error"]
    assert seen == [("s1", "r1", "both")]


def test_turn_changes_falls_back_to_the_bridge_session(monkeypatch):
    changes = {
        "status": "success",
        "run_id": "r1",
        "files": [{"path": "a.txt", "added": 2, "removed": 1, "note": "", "diff": "-dos\n+DOS"}],
        "truncated": False,
    }
    bridge, calls = _bridge(_app_module(monkeypatch), checkpoint_diff=changes)

    result = bridge.turn_changes("", "r1")

    assert result == changes
    assert calls == [("diff", "session-from-bridge", "r1")]


def test_turn_changes_requires_an_id_and_hides_the_failure(monkeypatch):
    app_module = _app_module(monkeypatch)
    bridge, calls = _bridge(app_module)

    assert bridge.turn_changes("s1", "  ")["status"] == "error"
    assert calls == []

    def explode(session_id, run_id):
        raise RuntimeError("boom /ruta/private sk-live")

    bridge.orchestrator = SimpleNamespace(checkpoint_diff=explode)
    result = bridge.turn_changes("s1", "r1")

    assert result == {"status": "error", "error": "No se pudo leer el cambio del turno."}
    assert "sk-live" not in result["error"]


def test_the_diff_viewer_is_wired_in_the_ui():
    html = UI_HTML.read_text(encoding="utf-8")

    assert 'id="history-diff"' in html
    assert "api().turn_changes(state.sessionId, runId)" in html
    # el diff se pinta con textContent: un nombre de archivo hostil no puede inyectar HTML
    assert "box.textContent = historyDiffText(result)" in html
    assert 'const peek = event.target.closest(".history-peek");' in html
    assert "toggleTurnDiff(peek.dataset.run)" in html
    # tras rebobinar o cerrar el panel no puede quedar un diff de un turno que ya no existe
    assert "hideTurnDiff();" in html


def test_history_picker_is_wired_in_the_ui():
    html = UI_HTML.read_text(encoding="utf-8")

    assert 'id="history-btn"' in html
    assert 'id="history-panel"' in html
    assert "api().list_turn_snapshots(state.sessionId)" in html
    assert "api().rewind_to_snapshot(state.sessionId, runId, scope)" in html
    # rebobinar la charla exige recargar el transcript: saveSession() reescribe la lista local
    assert 'if (conversation.status === "success") await reloadTranscript();' in html
    assert "await api().load_session_history(state.sessionId)" in html


def test_history_rows_are_labelled_by_prompt_not_only_files():
    html = UI_HTML.read_text(encoding="utf-8")

    # El registro de turnos trae el prompt; un turno sin archivos se ve igual que uno con ellos.
    assert 'String(item.prompt || "").trim()' in html
    assert "return truncate(prompt, 60)" in html
    assert 'return "turno de conversación"' in html
    assert 'bits = [files ? files + " archivo(s)" : "sin archivos"]' in html
    # Sin marca de creación no hay edad que mostrar: "hace 20758 d" sería mentira.
    assert "if (!Number(created) || !Number.isFinite(seconds)" in html
    # El diffstat medido al cerrar el turno avisa qué se pierde al rebobinar.
    assert 'return "+" + Number(added) + " −" + Number(removed) + " líneas"' in html
    assert "if (changed) bits.push(changed);" in html
    assert 'historyDiffLabel(historyRows.get(String(runId)))' in html
