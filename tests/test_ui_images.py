from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _bridge_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


def _bridge(app_module, process_request):
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(process_request=process_request)
    bridge.session_id = ""
    bridge.get_system_telemetry = lambda: {}
    bridge._seed_session_memory = lambda sid: None
    return bridge


def _write_png(tmp_path, name="pixel.png"):
    path = tmp_path / name
    path.write_bytes(PNG_1X1)
    return path


def test_send_prompt_forwards_image_paths_and_caps_them(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    calls = []

    def process_request(text, session_id="", cancel=None, images=None):
        calls.append({"text": text, "session_id": session_id, "images": images})
        return {"status": "success", "text": "ok"}

    bridge = _bridge(app_module, process_request)
    paths = [str(_write_png(tmp_path, f"pixel{i}.png")) for i in range(6)]

    result = bridge.send_prompt("mira", "sesion-1", paths)

    assert result["status"] == "success"
    assert bridge.session_id == "sesion-1"
    assert calls == [{"text": "mira", "session_id": "sesion-1", "images": paths[:4]}]


def test_send_prompt_ignores_images_that_are_not_a_list(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    calls = []
    bridge = _bridge(
        app_module,
        lambda text, session_id="", cancel=None, images=None: calls.append(images)
        or {"status": "success"},
    )

    bridge.send_prompt("hola", "", "no-soy-una-lista.png")
    bridge.send_prompt("hola", "", [])
    bridge.send_prompt("hola", "", ["   "])

    assert calls == [None, None, None]


def test_pick_images_validates_before_sending(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    monkeypatch.setattr(app_module, "webview", SimpleNamespace(OPEN_DIALOG="open"))
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    good = _write_png(tmp_path)
    bad = tmp_path / "falsa.png"
    bad.write_text("no es una imagen", encoding="utf-8")

    bridge.window = SimpleNamespace(create_file_dialog=lambda *a, **k: [str(good)])
    assert bridge.pick_images() == {"status": "success", "paths": [str(good)]}

    bridge.window = SimpleNamespace(create_file_dialog=lambda *a, **k: None)
    assert bridge.pick_images()["status"] == "cancelled"

    bridge.window = SimpleNamespace(create_file_dialog=lambda *a, **k: [str(bad)])
    error = bridge.pick_images()
    assert error["status"] == "error"
    assert "no parece una imagen" in error["error"]
    assert error["paths"] == []

    bridge.window = None
    assert bridge.pick_images()["status"] == "error"


def test_the_composer_has_an_image_button_that_sends_attachments():
    html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(
        encoding="utf-8"
    )

    assert 'id="attach-btn"' in html
    assert 'id="attach-tray"' in html
    assert "#attach-btn" in html and "pickImages" in html
    assert "send_prompt(promptText, state.sessionId, attachments)" in html
    assert "state.attachments" in html
    assert "Analiza la imagen adjunta." in html


def test_add_image_paths_keeps_valid_files_and_reports_the_rest(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    good = _write_png(tmp_path)
    fake = tmp_path / "falsa.png"
    fake.write_text("no es una imagen", encoding="utf-8")
    notes = tmp_path / "notas.txt"
    notes.write_text("texto", encoding="utf-8")

    result = bridge.add_image_paths([str(good), str(fake), str(notes)])

    assert result["status"] == "success"
    assert result["paths"] == [str(good)]
    assert len(result["errors"]) == 2
    assert any("no parece una imagen" in error for error in result["errors"])


def test_add_image_paths_rejects_a_drop_without_images(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    notes = tmp_path / "notas.txt"
    notes.write_text("texto", encoding="utf-8")

    result = bridge.add_image_paths([str(notes)])

    assert result["status"] == "error"
    assert result["paths"] == []
    assert "Formato no soportado (.txt)" in result["error"]

    assert bridge.add_image_paths([])["status"] == "error"
    assert bridge.add_image_paths(["   "])["status"] == "error"


def test_add_image_paths_caps_a_large_drop_at_four(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    paths = [str(_write_png(tmp_path, f"pixel{i}.png")) for i in range(6)]

    result = bridge.add_image_paths(paths)

    assert result["status"] == "success"
    assert result["paths"] == paths[:4]
    assert any("4 imágenes" in error for error in result["errors"])


def test_drop_handler_forwards_full_paths_to_the_page(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    good = _write_png(tmp_path)
    scripts = []
    bridge.window = SimpleNamespace(evaluate_js=lambda script: scripts.append(script) or True)

    bridge._on_files_dropped(
        {
            "type": "drop",
            "dataTransfer": {
                "files": [
                    {"name": "pixel.png", "pywebviewFullPath": str(good)},
                    {"name": "sin-ruta.png"},
                ]
            },
        }
    )

    assert len(scripts) == 1
    script = scripts[0]
    assert "__novaAttachDropped" in script
    assert str(good).replace("\\", "\\\\") in script

    bridge._on_files_dropped({"dataTransfer": {"files": []}})
    bridge._on_files_dropped({})
    assert len(scripts) == 1


def test_drop_handler_survives_a_dead_window(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    good = _write_png(tmp_path)
    bridge.window = SimpleNamespace(
        evaluate_js=lambda script: (_ for _ in ()).throw(RuntimeError("ventana cerrada"))
    )

    bridge._on_files_dropped(
        {"dataTransfer": {"files": [{"name": "pixel.png", "pywebviewFullPath": str(good)}]}}
    )


class _DropEvents:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


def test_install_drop_target_registers_a_python_dom_listener(monkeypatch):
    app_module = _bridge_module(monkeypatch)
    bridge = _bridge(app_module, lambda *a, **k: {"status": "success"})
    events = _DropEvents()
    bridge.window = SimpleNamespace(
        dom=SimpleNamespace(body=SimpleNamespace(events=SimpleNamespace(drop=events)))
    )

    bridge._install_drop_target()

    assert events.handlers == [bridge._on_files_dropped]

    bridge.window = SimpleNamespace()
    bridge._install_drop_target()


def test_the_page_exposes_the_drop_callback_and_highlight():
    html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(
        encoding="utf-8"
    )

    assert "window.__novaAttachDropped = addDroppedImages;" in html
    assert "function bindDropHighlight()" in html
    assert "bindDropHighlight();" in html
    assert ".composer-box.dragging" in html
    assert '"dragover"' in html and "preventDefault" in html
