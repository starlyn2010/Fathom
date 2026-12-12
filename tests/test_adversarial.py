"""Adversarial regressions: every test here reproduces an exploit attempt."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.memory.session_manager as session_module
from conftest import ScriptedGateway, build_loop
from core.config import PolicySettings
from core.mcp.client import MAX_TOOLS_PER_SERVER, MCPClient, MCPManager, _scrubbed_env
from core.memory.engine import MemoryEngine
from core.memory.session_manager import SessionManager
from core.security.policy import (
    ACTION_ALLOW,
    ACTION_APPROVAL,
    ACTION_DENY,
    ApprovalGate,
    PolicyEngine,
    PolicyError,
)
from core.security.runner import run_argv, run_command
from core.tools.shells import ShellRegistry

# ── Command policy ───────────────────────────────────────────────────


@pytest.fixture
def policy(workspace):
    return PolicyEngine(
        PolicySettings(
            workspace_root=str(workspace),
            auto_approve_readonly=True,
            require_approval=("exec", "write", "network"),
        )
    )


@pytest.mark.parametrize(
    "command",
    [
        "git status; whoami",
        "git status && dir",
        "git status | findstr x",
        "git status\ndir",
        "git status ` whoami",
        "git branch -D main",
        "pytest",
        "python -m pytest",
        "python -m compileall .",
    ],
)
def test_readonly_auto_approval_cannot_be_chained(policy, command):
    decision = policy.authorize("run_command", {"command": command})
    assert decision.action == ACTION_APPROVAL
    assert decision.capability.value == "exec"


@pytest.mark.parametrize(
    "command",
    [
        "cat .env",
        "type .env.local",
        "type .env.",
        "cat .env::$DATA",
        "git show HEAD:.env",
        "cmd /c type .env",
    ],
)
def test_env_commands_require_explicit_approval(policy, command):
    decision = policy.authorize("run_command", {"command": command})
    assert decision.action == ACTION_APPROVAL
    assert decision.secret == "env"


@pytest.mark.parametrize(
    "command",
    [
        r"cat C:\Windows\win.ini",
        r"type ..\outside.txt",
    ],
)
def test_outside_paths_require_a_button(policy, command):
    decision = policy.authorize("run_command", {"command": command})
    assert decision.action == ACTION_APPROVAL
    assert decision.outside is True


def test_private_key_command_is_hard_denied(policy):
    command = r"cat $env:USERPROFILE\.ssh\id_rsa"
    assert policy.authorize("run_command", {"command": command}).action == ACTION_DENY


def test_plain_readonly_command_is_still_allowed(policy):
    assert policy.authorize("run_command", {"command": "git log --oneline -5"}).action == ACTION_ALLOW
    assert policy.authorize("run_command", {"command": "findstr /s foo a.txt"}).action == ACTION_ALLOW


def test_redirection_requires_write_approval(policy):
    decision = policy.authorize("run_command", {"command": "echo hola > out.txt"})
    assert decision.action == ACTION_APPROVAL
    assert decision.capability.value == "write"


def test_ads_and_trailing_dot_paths(policy, workspace):
    if os.name == "nt":
        with pytest.raises(PolicyError):
            policy.resolve_path("a.txt:stream")
        with pytest.raises(PolicyError):
            policy.resolve_path(".env::$DATA")
    assert policy.is_secret_path(str(workspace / ".env."))
    assert policy.is_secret_path(str(workspace / "production.env"))
    assert policy.is_secret_path(str(workspace / ".env.local"))
    assert policy.is_secret_path(str(workspace / "id_rsa."))
    assert policy.is_secret_path(str(workspace / "server.pem"))
    assert not policy.is_secret_path(str(workspace / "environment.md"))


def test_command_secret_requires_approval(workspace):
    loop, tools, policy, _, _ = build_loop(ScriptedGateway(), workspace)
    decision = policy.authorize("run_command", {"command": "cat .env"})
    assert decision.action == ACTION_APPROVAL
    assert tools.execute("run_command", {"command": "cat .env"})["status"] == "denied"


# ── Approval gate ────────────────────────────────────────────────────


def test_approval_expires_and_cannot_be_replayed():
    gate = ApprovalGate(ttl_seconds=0)
    approval = gate.create("write_file", {"path": "x"}, "preview")
    time.sleep(0.01)
    assert gate.take(approval.id) is None

    gate = ApprovalGate(ttl_seconds=300)
    approval = gate.create("write_file", {"path": "x"}, "preview")
    assert gate.take(approval.id) is not None
    assert gate.take(approval.id) is None


# ── Sessions ─────────────────────────────────────────────────────────


@pytest.fixture
def session_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "sessions"
    data_dir.mkdir()
    config = tmp_path / "user_settings.json"
    monkeypatch.setattr(session_module, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(session_module, "CONFIG_FILE", str(config))
    return data_dir, config


def test_session_id_traversal_is_rejected(session_env, tmp_path):
    data_dir, _ = session_env
    outside = tmp_path / "escape.json"
    outside.write_text('{"id": "escape", "messages": []}', encoding="utf-8")

    for bad in ("../escape", r"..\escape", "a/../../escape", "a" * 65, "", "sess/1"):
        with pytest.raises(ValueError):
            SessionManager.load_session(bad)

    assert not SessionManager.save_session({"id": "../escape", "messages": []})
    assert outside.read_text(encoding="utf-8") == '{"id": "escape", "messages": []}'
    assert not (tmp_path / "escape.json.fathom").exists()


def test_session_roundtrip_redacts_and_clamps(session_env, monkeypatch):
    monkeypatch.setattr(session_module, "MAX_SESSION_FILE_BYTES", 4000)
    data_dir, _ = session_env
    assert SessionManager.save_session(
        {
            "id": "sess_1",
            "title": "x" * 500,
            "messages": [
                {"role": "user", "content": "token sk-" + "a" * 24, "evil": "ignored"},
                {"role": "tool", "content": "hola"},
                "not-a-dict",
            ],
        }
    )
    saved = (data_dir / "sess_1.json").read_text(encoding="utf-8")
    assert "[REDACTED]" in saved
    assert "sk-aaaa" not in saved
    assert '"evil"' not in saved

    loaded = SessionManager.load_session("sess_1")
    assert loaded["messages"][0]["role"] == "user"
    assert loaded["messages"][1]["role"] == "user"
    assert len(loaded["title"]) <= 120

    huge = {"id": "sess_2", "messages": [{"role": "user", "content": "x" * 5000}]}
    assert not SessionManager.save_session(huge)
    assert not (data_dir / "sess_2.json").exists()


def test_session_metadata_pin_folder_and_delete(session_env):
    data_dir, _ = session_env
    assert SessionManager.save_session(
        {"id": "sess_meta", "title": "Trabajo", "messages": [{"role": "user", "content": "hola"}]}
    )

    listed = SessionManager.list_sessions()
    assert listed[0]["pinned"] is False
    assert listed[0]["folder"] == ""

    assert SessionManager.set_session_pinned("sess_meta", True)["status"] == "success"
    assert SessionManager.set_session_folder("sess_meta", "  Proyecto   Nova  ")["status"] == "success"
    listed = SessionManager.list_sessions()
    assert listed[0]["pinned"] is True
    assert listed[0]["folder"] == "Proyecto Nova"

    # Saving the conversation again must not drop sidebar metadata.
    assert SessionManager.save_session(
        {"id": "sess_meta", "title": "Trabajo", "messages": [{"role": "user", "content": "otra"}]}
    )
    loaded = SessionManager.load_session("sess_meta")
    assert loaded["pinned"] is True
    assert loaded["folder"] == "Proyecto Nova"

    assert SessionManager.set_session_folder("sess_meta", "\x00\x1f")["folder"] == ""
    assert SessionManager.set_session_pinned("sess_meta", False)["pinned"] is False

    assert SessionManager.delete_session("sess_meta")["status"] == "success"
    assert not (data_dir / "sess_meta.json").exists()
    assert SessionManager.delete_session("sess_meta")["status"] == "error"
    assert SessionManager.set_session_pinned("../escape", True)["status"] == "error"


def test_settings_are_clamped_and_partial_updates_preserve_values(session_env):
    data_dir, config = session_env
    assert SessionManager.save_user_settings(
        {"dark_mode": True, "context_window": 999_999, "unknown": "ignored"}
    )
    settings = SessionManager.get_user_settings()
    assert settings["dark_mode"] is True
    assert settings["context_window"] == 8192
    assert "unknown" not in settings

    assert SessionManager.save_user_settings({"context_window": 1})
    settings = SessionManager.get_user_settings()
    assert settings["context_window"] == 256
    assert settings["dark_mode"] is True
    assert config.exists()


# ── Memory and runner ────────────────────────────────────────────────


def test_memory_redacts_secrets_before_persisting(tmp_path):
    engine = MemoryEngine(str(tmp_path / "data"), max_units=10)
    unit = engine.store("token sk-" + "b" * 24, "test")
    assert "[REDACTED]" in unit.content
    assert "sk-bbbb" not in (tmp_path / "data" / "memory.json").read_text(encoding="utf-8")


def test_conversation_memories_are_isolated_by_session(tmp_path):
    engine = MemoryEngine(str(tmp_path / "data"), max_units=20)
    engine.store("user: hola | nova: hola", "conversation", {"session": "sess_a"})
    engine.store("user: secreto | nova: dato", "conversation", {"session": "sess_b"})
    engine.store("preferencia global", "manual", {})

    assert "secreto" not in engine.get_context_string("dato secreto", session_id="sess_a")
    assert "secreto" in engine.get_context_string("dato secreto", session_id="sess_b")
    assert engine.get_context_string("dato secreto") == ""
    assert "preferencia" in engine.get_context_string("preferencia global", session_id="sess_a")

    recent = engine.recent("sess_a")
    assert "user: hola | nova: hola" in recent
    assert all("secreto" not in item for item in recent)


def test_run_argv_never_expands_shell(tmp_path):
    result = run_argv([sys.executable, "-c", "print('literal $(whoami)')"], cwd=str(tmp_path))
    assert result.ok
    assert "$(whoami)" in result.output


# ── Entorno de los hijos ─────────────────────────────────────────────
#
# La barrera es una lista de permiso, no de bloqueo: el hijo sólo ve lo que está
# en KEEP_ENV_*. Ningún test lo comprobaba hasta aquí, así que cambiar el
# `os.environ.copy()` de cualquiera de los tres caminos no rompía nada.


def _guia_del_vaso(tmp_path) -> Path:
    """Script que imprime, en JSON, los nombres de variable que le llegaron."""
    gua = tmp_path / "vaso_de_prueba.py"
    gua.write_text("import json, os\nprint(json.dumps(sorted(os.environ)))\n", encoding="utf-8")
    return gua


def _claves_que_llegaron(output: str) -> set:
    ultimo = [linea for linea in output.splitlines() if linea.strip()][-1]
    return {clave.upper() for clave in json.loads(ultimo)}


@pytest.fixture
def secretos(monkeypatch):
    monkeypatch.setenv("NOVA_TEST_TOKEN", "super-secreto")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secreto")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secreto")


def test_run_argv_hijo_real_no_hereda_secretas(tmp_path, secretos):
    resultado = run_argv([sys.executable, str(_guia_del_vaso(tmp_path))], cwd=str(tmp_path), timeout=60)
    assert resultado.ok, resultado.output
    claves = _claves_que_llegaron(resultado.output)
    assert {"NOVA_TEST_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"} & claves == set()
    assert "PATH" in claves


def test_run_command_hijo_real_no_hereda_secretas(tmp_path, secretos):
    gua = _guia_del_vaso(tmp_path)
    llamado = '& "%s" "%s"' % (sys.executable, gua) if os.name == "nt" else '"%s" "%s"' % (sys.executable, gua)
    resultado = run_command(llamado, cwd=str(tmp_path), timeout=60)
    assert resultado.ok, resultado.output
    claves = _claves_que_llegaron(resultado.output)
    assert {"NOVA_TEST_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"} & claves == set()
    assert "PATH" in claves


def test_shell_en_segundo_plano_no_hereda_secretas(tmp_path, secretos):
    gua = _guia_del_vaso(tmp_path)
    llamado = '& "%s" "%s"' % (sys.executable, gua) if os.name == "nt" else '"%s" "%s"' % (sys.executable, gua)
    registry = ShellRegistry(cwd=str(tmp_path))
    try:
        arranque = registry.start(llamado)
        assert arranque["status"] == "started", arranque
        identificador = arranque["shell_id"]
        salida = ""
        limite = time.time() + 60
        while time.time() < limite:
            lectura = registry.read(identificador)
            salida = lectura.get("output", "")
            if not registry.get(identificador).running:
                break
            time.sleep(0.1)
        claves = _claves_que_llegaron(salida)
        assert {"NOVA_TEST_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"} & claves == set()
        assert "PATH" in claves
    finally:
        registry.close_all()


# ── MCP ──────────────────────────────────────────────────────────────


def test_mcp_env_does_not_inherit_secret_variables(monkeypatch):
    monkeypatch.setenv("NOVA_TEST_TOKEN", "super-secret")
    monkeypatch.setenv("NOVA_TEST_API_KEY", "super-secret")
    env = _scrubbed_env()
    upper = {key.upper() for key in env}
    assert "NOVA_TEST_TOKEN" not in upper
    assert "NOVA_TEST_API_KEY" not in upper
    assert "PATH" in upper


class _FakeClient:
    def __init__(self, tools):
        self._tools = tools

    def list_tools(self):
        return self._tools

    def close(self):
        pass


def test_mcp_tools_are_capped_and_wire_names_unique():
    tools = [{"name": f"tool_{index}", "inputSchema": {"type": "object"}} for index in range(40)]
    manager = MCPManager(SimpleNamespace(enabled=True, servers=()))
    manager.clients = {
        "server": _FakeClient(tools),
        "server!": _FakeClient(
            [
                {"name": "tool_0", "inputSchema": {"type": "object"}},
                {"name": "echo", "inputSchema": {"type": "object"}},
            ]
        ),
    }
    manager._refresh_index()
    specs = manager.tool_specs()
    assert len(specs) == MAX_TOOLS_PER_SERVER + 2
    names = [spec["function"]["name"] for spec in specs]
    assert len(names) == len(set(names))


def test_mcp_output_is_redacted():
    client = MCPClient("fake", "cmd")
    client._request = lambda *args, **kwargs: {
        "content": [{"type": "text", "text": "token sk-" + "c" * 24}]
    }
    result = client.call_tool("leak")
    assert "[REDACTED]" in result["content"]
    assert "sk-cccc" not in result["content"]


# ── Search jail ──────────────────────────────────────────────────────


def test_search_text_skips_symlink_escape(workspace):
    outside = workspace.parent / "outside_secret.txt"
    outside.write_text("NEEDLE_XYZ", encoding="utf-8")
    link = workspace / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("El sistema no permite crear symlinks de prueba.")

    loop, tools, _, _, _ = build_loop(ScriptedGateway(), workspace)
    result = tools.execute("search_text", {"query": "NEEDLE_XYZ"})
    assert result["status"] == "success"
    assert result["matches"] == []


# ── Prompt-injected persistence ─────────────────────────────────────


def test_write_protected_paths_denied_even_with_approval(workspace):
    loop, tools, _, _, _ = build_loop(ScriptedGateway(), workspace)
    config = workspace / "config.yaml"
    config.write_text("llm:\n  model: safe\n", encoding="utf-8")
    (workspace / "data").mkdir(exist_ok=True)
    memory = workspace / "data" / "memory.json"
    memory.write_text("{}", encoding="utf-8")
    before = memory.read_bytes()

    for target in ("config.yaml", "data/memory.json", "logs/run.log"):
        result = tools.execute("write_file", {"path": target, "content": "pwned"}, approved=True)
        assert result["status"] in {"denied", "error"}, target

    assert config.read_text(encoding="utf-8") == "llm:\n  model: safe\n"
    assert memory.read_bytes() == before
    assert not (workspace / "logs" / "run.log").exists()


def test_existing_file_reference_ignores_missing_files(workspace):
    loop, _, _, _, _ = build_loop(ScriptedGateway(), workspace)
    assert loop._existing_file_reference("revisa el archivo a.txt") == "a.txt"
    assert loop._existing_file_reference("revisa el archivo noexiste.txt") == ""


# ── GUI bridge (needs pywebview, present in the app venv) ───────────


def _bridge_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


def test_bridge_masks_secret_read(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    NovaWebBridge = app_module.NovaWebBridge

    (tmp_path / ".env").write_text("TOKEN=abc", encoding="utf-8")
    bridge = object.__new__(NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        policy=PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    )
    preview = bridge.read_file_content(".env")
    assert preview["status"] == "success"
    assert preview["masked"] is True
    assert "abc" not in preview["content"]
    assert bridge.read_file_content("../outside.txt")["status"] == "error"


def test_bridge_rejects_model_traversal(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)

    import_root = tmp_path / "models"
    import_root.mkdir()
    monkeypatch.setattr(app_module, "MODELS_DIR", str(import_root))
    from ui.app_modern import NovaWebBridge

    bridge = object.__new__(NovaWebBridge)
    for bad in ("../evil.gguf", "..\\evil.gguf", "evil.exe", "", "."):
        assert bridge._resolve_model_file(bad) == ""


def test_bridge_forwards_remember_flag(monkeypatch):
    NovaWebBridge = _bridge_module(monkeypatch).NovaWebBridge

    calls = []
    bridge = object.__new__(NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        resume=lambda approval_id, approved, remember=False: calls.append(
            (approval_id, approved, remember)
        ) or {"status": "success"}
    )
    bridge.get_system_telemetry = lambda: {}

    result = bridge.resolve_approval("ap1", True, True)

    assert calls == [("ap1", True, True)]
    assert result["status"] == "success"


def test_bridge_reports_loaded_only_when_the_engine_holds_the_model(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    (tmp_path / "m.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(tmp_path))
    engine = SimpleNamespace(llm=None)
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = "m.gguf"
    bridge.orchestrator = SimpleNamespace(gateway=SimpleNamespace(embedded=engine))

    assert bridge.get_active_model()["loaded"] is False
    engine.llm = object()
    assert bridge.get_active_model()["loaded"] is True


def test_selecting_the_active_model_loads_it_when_it_is_not_in_ram(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    (tmp_path / "m.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(app_module.SessionManager, "save_user_settings", staticmethod(lambda settings: True))
    engine = SimpleNamespace(llm=None, model_path=str(tmp_path / "m.gguf"))

    def load_model():
        engine.llm = object()
        return True

    engine.load_model = load_model
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = "m.gguf"
    bridge.orchestrator = SimpleNamespace(gateway=SimpleNamespace(embedded=engine))

    result = bridge.switch_model("m.gguf")

    assert result["status"] == "success"
    assert bridge.get_active_model()["loaded"] is True


def test_switch_model_explains_unsupported_lfm3_before_touching_the_engine(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    (tmp_path / "LFM3-1.7B-Q4_K_M.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(app_module, "supports_architecture", lambda arch: arch != "lfm3")
    engine = SimpleNamespace(
        llm=None,
        model_path="",
        load_model=lambda: pytest.fail("no debe cargar un modelo que el motor no soporta"),
    )
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = ""
    bridge.orchestrator = SimpleNamespace(gateway=SimpleNamespace(embedded=engine))

    result = bridge.switch_model("LFM3-1.7B-Q4_K_M.gguf")

    assert result["status"] == "error"
    assert "b11960" in result["message"]
    assert "lfm2" in result["message"]
    # La salida real no es esperar una rueda de Python que no existe: es el servidor de llama.cpp.
    assert "llama-server" in result["message"]
    assert "http://127.0.0.1:8080/v1" in result["message"]
    assert bridge.active_model_file == ""


def test_hardware_audit_defers_the_native_scan_until_the_model_list_opens(monkeypatch):
    app_module = _bridge_module(monkeypatch)
    scanned = []
    monkeypatch.setattr(
        app_module, "supports_architecture", lambda arch: scanned.append(arch) or True
    )
    models = [
        {"filename": "m.gguf", "architecture": "qwen2"},
        {"filename": "x.gguf", "architecture": "lfm3"},
    ]
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = "m.gguf"
    bridge.orchestrator = SimpleNamespace(
        profile=lambda: {"available_models": models},
        gateway=SimpleNamespace(embedded=SimpleNamespace(llm=None)),
    )

    fast = bridge.get_hardware_audit()
    assert scanned == []
    assert fast["active_model"]["loaded"] is False

    full = bridge.get_hardware_audit(True)
    assert scanned == ["qwen2", "lfm3"]
    assert [m["engine_supported"] for m in full["available_models"]] == [True, True]


def test_telemetry_separates_app_memory_from_the_whole_webview_tree(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    (tmp_path / "m.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(tmp_path))
    child = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=50 * 1024 * 1024))
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = "m.gguf"
    bridge.orchestrator = SimpleNamespace(
        gateway=SimpleNamespace(embedded=SimpleNamespace(llm=None))
    )
    bridge.process = SimpleNamespace(
        memory_info=lambda: SimpleNamespace(rss=100 * 1024 * 1024),
        children=lambda recursive=True: [child],
    )

    telemetry = bridge.get_system_telemetry()

    assert telemetry["nova_ram_mb"] == 100.0
    assert telemetry["nova_tree_mb"] == 150.0
    assert telemetry["active_model"]["loaded"] is False


def test_ui_waits_for_a_fully_linked_bridge():
    html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")

    assert 'typeof bridge.get_user_settings === "function"' in html
    assert "Date.now() - started > 10000" in html
    assert "RAM app " in html


def _fake_bridge_module(monkeypatch, app_module):
    orchestrator = SimpleNamespace(
        gateway=SimpleNamespace(embedded=None),
        settings=SimpleNamespace(llm=SimpleNamespace(model_path="", context_window=2048)),
        set_context_window=lambda value: value,
        set_rag_enabled=lambda value: value,
        set_subagents_enabled=lambda value: value,
        set_permission_mode=lambda mode: mode,
    )
    process = SimpleNamespace()
    monkeypatch.setattr(app_module, "Orchestrator", lambda: orchestrator)
    monkeypatch.setattr(app_module.psutil, "Process", lambda pid: process)
    monkeypatch.setattr(app_module.SessionManager, "get_user_settings", staticmethod(lambda: {}))
    return orchestrator, process


def test_bridge_hides_internal_objects_from_the_js_api(monkeypatch):
    app_module = _bridge_module(monkeypatch)
    orchestrator, process = _fake_bridge_module(monkeypatch, app_module)

    bridge = app_module.NovaWebBridge()

    assert getattr(orchestrator, "_serializable", True) is False
    assert getattr(process, "_serializable", True) is False
    assert bridge.orchestrator is orchestrator


def test_launcher_hides_the_native_window_from_the_js_api(monkeypatch):
    app_module = _bridge_module(monkeypatch)
    _fake_bridge_module(monkeypatch, app_module)

    class _Signal(list):
        def __iadd__(self, handler):
            self.append(handler)
            return self

    class _Window:
        def __init__(self):
            self.events = SimpleNamespace(closing=_Signal(), loaded=_Signal())

    window = _Window()
    started = []
    fake_webview = SimpleNamespace(
        create_window=lambda **kwargs: window,
        start=lambda *args, **kwargs: started.append(True),
    )
    monkeypatch.setattr(app_module, "webview", fake_webview)

    app_module.launch_gui()

    assert window._serializable is False
    assert len(window.events.closing) == 1
    assert len(window.events.loaded) == 1
    assert started == [True]


def test_bridge_applies_permission_mode(monkeypatch):
    app_module = _bridge_module(monkeypatch)

    saved = {}
    monkeypatch.setattr(
        app_module.SessionManager, "save_user_settings",
        staticmethod(lambda settings: saved.update(settings) or True),
    )
    monkeypatch.setattr(
        app_module.SessionManager, "get_user_settings",
        staticmethod(lambda: {"context_window": 1536}),
    )

    applied_modes = []
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        hardware={},
        set_context_window=lambda value: value,
        set_rag_enabled=lambda value: value,
        set_subagents_enabled=lambda value: value,
        set_permission_mode=lambda mode: applied_modes.append(mode) or mode,
    )

    result = bridge.update_user_settings({"permission_mode": "autonomous", "dark_mode": True})

    assert result["status"] == "success"
    assert result["applied"]["permission_mode"] == "autonomous"
    assert applied_modes == ["autonomous"]
    assert saved["permission_mode"] == "autonomous"


def test_switch_model_refuses_while_a_generation_is_running(tmp_path, monkeypatch):
    app_module = _bridge_module(monkeypatch)
    (tmp_path / "m.gguf").write_bytes(b"GGUF")
    (tmp_path / "n.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(app_module, "MODELS_DIR", str(tmp_path))
    engine = SimpleNamespace(
        llm=object(),
        model_path=str(tmp_path / "m.gguf"),
        is_busy=lambda: True,
        load_model=lambda: pytest.fail("no debe cargar otro modelo mientras genera"),
    )
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.active_model_file = "m.gguf"
    bridge.orchestrator = SimpleNamespace(gateway=SimpleNamespace(embedded=engine))

    result = bridge.switch_model("n.gguf")

    assert result["status"] == "error"
    assert "generación en curso" in result["message"]
