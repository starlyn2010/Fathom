from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

import pytest

from core.memory import session_manager as session_module
from core.memory.session_manager import SessionManager


@pytest.fixture
def session_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "sessions"
    data_dir.mkdir()
    config = tmp_path / "user_settings.json"
    monkeypatch.setattr(session_module, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(session_module, "CONFIG_FILE", str(config))
    return data_dir, config


def test_model_file_is_validated_and_persisted(session_env):
    assert SessionManager.save_user_settings(
        {"model_file": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"}
    )
    assert SessionManager.get_user_settings()["model_file"] == (
        "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"
    )

    # Invalid names are ignored and never overwrite the stored value.
    assert SessionManager.save_user_settings({"model_file": "../evil.gguf"})
    assert SessionManager.get_user_settings()["model_file"].endswith(".gguf")
    assert SessionManager.save_user_settings({"model_file": "notes.txt"})
    assert SessionManager.get_user_settings()["model_file"].endswith(".gguf")


def test_rag_file_limit_is_persisted_and_clamped(session_env):
    assert SessionManager.get_user_settings()["rag_max_file_mb"] == 0
    assert SessionManager.save_user_settings({"rag_max_file_mb": 24})
    assert SessionManager.get_user_settings()["rag_max_file_mb"] == 24

    assert SessionManager.save_user_settings({"rag_max_file_mb": 999})
    assert SessionManager.get_user_settings()["rag_max_file_mb"] == 256

    assert SessionManager.save_user_settings({"rag_max_file_mb": 0})
    assert SessionManager.get_user_settings()["rag_max_file_mb"] == 0


def _bridge_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


def test_bridge_applies_every_stored_setting(monkeypatch):
    app_module = _bridge_module(monkeypatch)
    monkeypatch.setattr(
        app_module.SessionManager,
        "get_user_settings",
        staticmethod(
            lambda: {
                "context_window": 2560,
                "enable_rag": False,
                "enable_subagents": False,
                "permission_mode": "autonomous",
                "model_file": "lfm2.5-2.6b-q4_k_m.gguf",
                "rag_max_file_mb": 24,
            }
        ),
    )

    applied = {}
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = ""
    bridge.orchestrator = SimpleNamespace(
        settings=SimpleNamespace(llm=SimpleNamespace(context_window=4096)),
        gateway=SimpleNamespace(embedded=SimpleNamespace(model_path="")),
        set_context_window=lambda value: applied.setdefault("context", value),
        set_rag_enabled=lambda value: applied.setdefault("rag", value),
        set_subagents_enabled=lambda value: applied.setdefault("subagents", value),
        set_permission_mode=lambda mode: applied.setdefault("mode", mode),
        set_rag_file_limit=lambda value: applied.setdefault("rag_file", value),
    )
    bridge._resolve_model_file = lambda name: "C:/models/" + name

    bridge._apply_stored_settings()

    assert applied == {
        "context": 2560,
        "rag": False,
        "subagents": False,
        "mode": "autonomous",
        "rag_file": 24,
    }
    assert bridge.active_model_file == "lfm2.5-2.6b-q4_k_m.gguf"
    assert bridge.orchestrator.gateway.embedded.model_path == "C:/models/lfm2.5-2.6b-q4_k_m.gguf"


def test_bridge_applies_the_rag_limit_immediately(session_env, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    applied = {}
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        set_rag_file_limit=lambda mb: applied.setdefault("mb", mb)
    )

    result = bridge.update_user_settings({"rag_max_file_mb": 32})

    assert result["status"] == "success"
    assert applied["mb"] == 32
    assert SessionManager.get_user_settings()["rag_max_file_mb"] == 32
    assert result["applied"]["rag_limits"] == 32


def test_bridge_detects_the_engine_model_not_directory_order(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    models = tmp_path / "models"
    models.mkdir()
    (models / "aaa-first.gguf").write_bytes(b"x")
    (models / "real-active.gguf").write_bytes(b"x")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(models))

    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        settings=SimpleNamespace(llm=SimpleNamespace(model_path="")),
        gateway=SimpleNamespace(embedded=SimpleNamespace(model_path=str(models / "real-active.gguf"))),
    )

    assert bridge._detect_initial_model() == "real-active.gguf"


def test_plan_mode_and_network_allow_are_persisted(session_env):
    assert SessionManager.get_user_settings()["plan_mode"] is False
    assert SessionManager.get_user_settings()["network_allow"] is None

    assert SessionManager.save_user_settings({"plan_mode": True})
    assert SessionManager.get_user_settings()["plan_mode"] is True

    assert SessionManager.save_user_settings(
        {"network_allow": ["https://Docs.Python.org:443/x", "*.github.com"]}
    )
    assert SessionManager.get_user_settings()["network_allow"] == [
        "docs.python.org",
        "*.github.com",
    ]


def test_session_todos_survive_saving_and_forking(session_env):
    sid = "sess-plan"
    result = SessionManager.set_session_todos(sid, ["Investiga", "[x] Corrige"])
    assert result["status"] == "success"

    stored = SessionManager.load_session(sid)
    assert stored["todos"] == [
        {"title": "Investiga", "status": "pending"},
        {"title": "Corrige", "status": "completed"},
    ]

    assert SessionManager.save_session(
        {"id": sid, "title": "Plan", "messages": [{"role": "user", "content": "hola"}]}
    )
    assert SessionManager.load_session(sid)["todos"] == stored["todos"]

    forked = SessionManager.fork_session(sid)
    assert forked["status"] == "success"
    assert forked["session"]["todos"] == stored["todos"]


def test_bridge_applies_plan_mode_and_allowlist(session_env, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    monkeypatch.setattr(
        app_module.SessionManager,
        "get_user_settings",
        staticmethod(lambda: {"plan_mode": True, "network_allow": ["docs.python.org"]}),
    )
    applied = {}
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = ""
    bridge.orchestrator = SimpleNamespace(
        settings=SimpleNamespace(llm=SimpleNamespace(context_window=4096)),
        gateway=SimpleNamespace(embedded=SimpleNamespace(model_path="")),
        set_context_window=lambda value: None,
        set_rag_enabled=lambda value: None,
        set_subagents_enabled=lambda value: None,
        set_permission_mode=lambda mode: None,
        set_rag_file_limit=lambda value: None,
        set_plan_mode=lambda value: applied.setdefault("plan", value),
        set_network_allow=lambda hosts: applied.setdefault("net", list(hosts)),
    )
    bridge._resolve_model_file = lambda name: ""

    bridge._apply_stored_settings()

    assert applied == {"plan": True, "net": ["docs.python.org"]}


def test_bridge_updates_plan_mode_and_allowlist(session_env, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    applied = {}
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        set_plan_mode=lambda value: applied.setdefault("plan", value),
        set_network_allow=lambda hosts: applied.setdefault("net", ["docs.python.org"]),
    )

    result = bridge.update_user_settings(
        {"plan_mode": True, "network_allow": ["docs.python.org", "bad host!"]}
    )

    assert result["status"] == "success"
    assert applied == {"plan": True, "net": ["docs.python.org"]}
    assert result["applied"]["plan_mode"] is True
    assert result["applied"]["network_allow"] == ["docs.python.org"]
    assert SessionManager.get_user_settings()["plan_mode"] is True
    assert SessionManager.get_user_settings()["network_allow"] == ["docs.python.org"]
