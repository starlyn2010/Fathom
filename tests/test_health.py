from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from core import health
from core.config import (
    AgentLimits,
    LLMSettings,
    MCPServerSettings,
    MCPSettings,
    PolicySettings,
    Settings,
)


def make_settings(tmp_path, backend="llama_cpp", policy=None, **llm_extra):
    return Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend=backend, **llm_extra),
        policy=policy or PolicySettings(workspace_root=str(tmp_path)),
    )


def module_presence(present):
    present = set(present)
    return lambda name: name in present


def test_python_check_reports_the_running_interpreter():
    check = health.check_python()

    assert check.status == "ok"
    assert check.detail.split()[0].count(".") == 2


def test_missing_required_dependency_fails_with_a_hint(monkeypatch):
    monkeypatch.setattr(health, "_module_available", module_presence({"requests"}))

    check = health.check_deps("llama_cpp")

    assert check.status == "fail"
    assert "llama_cpp" in check.detail
    assert "pip install llama_cpp" in check.hint


def test_missing_gui_dependency_only_warns(monkeypatch):
    monkeypatch.setattr(health, "_module_available", module_presence({"requests"}))

    check = health.check_deps("gemini")

    assert check.status == "warn"
    assert "pywebview" in check.detail


def test_all_dependencies_present_is_ok(monkeypatch):
    monkeypatch.setattr(
        health, "_module_available", module_presence({"requests", "webview"})
    )

    assert health.check_deps("groq").status == "ok"


def test_unknown_backend_fails(tmp_path):
    check = health.check_backend(make_settings(tmp_path, backend="mystery"))

    assert check.status == "fail"
    assert "mystery" in check.detail


def test_output_budget_at_or_above_context_warns(tmp_path):
    settings = make_settings(tmp_path, context_window=1024, max_tokens=1024)

    check = health.check_backend(settings)

    assert check.status == "warn"
    assert "max_tokens" in check.hint


def test_local_model_is_found_explicitly_or_in_models(tmp_path):
    missing = health.check_model(make_settings(tmp_path), str(tmp_path))
    assert missing.status == "fail"
    assert "GGUF" in missing.detail

    models = tmp_path / "models"
    models.mkdir()
    (models / "tiny.gguf").write_bytes(b"x" * 2048)
    discovered = health.check_model(make_settings(tmp_path), str(tmp_path))
    assert discovered.status == "ok"
    assert "tiny.gguf" in discovered.detail

    (tmp_path / "custom.gguf").write_bytes(b"y" * 2048)
    explicit = health.check_model(
        make_settings(tmp_path, model_path="custom.gguf"), str(tmp_path)
    )
    assert explicit.status == "ok"
    assert "custom.gguf" in explicit.detail

    broken = health.check_model(
        make_settings(tmp_path, model_path="nope.gguf"), str(tmp_path)
    )
    assert broken.status == "fail"
    assert "no existe" in broken.detail


def test_cloud_model_needs_a_name_and_knows_the_default(tmp_path):
    missing = health.check_model(make_settings(tmp_path, backend="openai"), str(tmp_path))
    assert missing.status == "fail"
    assert "api_model" in missing.hint

    default = health.check_model(make_settings(tmp_path, backend="gemini"), str(tmp_path))
    assert default.status == "ok"
    assert "gemini-2.5-flash" in default.detail

    explicit = health.check_model(
        make_settings(tmp_path, backend="groq", api_model="llama-x"), str(tmp_path)
    )
    assert explicit.status == "ok"
    assert "llama-x" in explicit.detail


def test_local_backend_needs_no_credentials(tmp_path):
    check = health.check_credentials(make_settings(tmp_path), str(tmp_path), {})

    assert check.status == "ok"
    assert "no usa claves" in check.detail


def test_missing_cloud_key_names_the_variable_and_never_leaks(tmp_path):
    check = health.check_credentials(
        make_settings(tmp_path, backend="gemini"), str(tmp_path), {}
    )

    assert check.status == "fail"
    assert "NOVA_GEMINI_API_KEY" in check.detail
    assert "AIza" not in check.detail


def test_present_cloud_key_is_reported_without_echoing_it(tmp_path):
    secret = "AIza" + "B" * 32
    check = health.check_credentials(
        make_settings(tmp_path, backend="gemini"), str(tmp_path), {"NOVA_GEMINI_API_KEY": secret}
    )

    assert check.status == "ok"
    assert "NOVA_GEMINI_API_KEY" in check.detail
    assert secret not in check.detail


def test_env_file_wins_over_the_process_environment(tmp_path):
    (tmp_path / ".env").write_text("NOVA_GROQ_API_KEY=from-dotenv-123\n", encoding="utf-8")

    check = health.check_credentials(
        make_settings(tmp_path, backend="groq"),
        str(tmp_path),
        {"GROQ_API_KEY": "sk-process-key"},
    )

    assert check.status == "ok"


def test_api_backend_resolves_whichever_provider_has_a_key(tmp_path):
    check = health.check_credentials(
        make_settings(tmp_path, backend="api"), str(tmp_path), {"NOVA_GROQ_API_KEY": "gsk_" + "C" * 24}
    )
    assert check.status == "ok"
    assert "NOVA_GROQ_API_KEY" in check.detail

    empty = health.check_credentials(make_settings(tmp_path, backend="api"), str(tmp_path), {})
    assert empty.status == "fail"
    assert "NOVA_" in empty.detail


def test_workspace_must_exist(tmp_path):
    settings = make_settings(tmp_path, policy=PolicySettings(workspace_root=str(tmp_path / "gone")))

    check = health.check_workspace(settings)

    assert check.status == "fail"
    assert "no existe" in check.detail


def test_existing_workspace_is_ok(tmp_path):
    assert health.check_workspace(make_settings(tmp_path)).status == "ok"


def test_sessions_dir_is_checked_without_creating_it(tmp_path):
    target = tmp_path / "data" / "sessions"

    check = health.check_sessions(str(target))

    assert check.status == "ok"
    assert "se creará" in check.detail
    assert not target.exists()


def test_sessions_inside_a_file_cannot_be_created(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")

    check = health.check_sessions(str(blocker / "sessions"))

    assert check.status == "warn"


def test_a_misspelled_hook_event_is_a_warning_not_silence(tmp_path):
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text(
        json.dumps({"PreCompactor": [{"command": "echo hola"}]}), encoding="utf-8"
    )
    enabled = Settings(
        base_path=str(tmp_path),
        policy=PolicySettings(workspace_root=str(tmp_path)),
        hooks_enabled=True,
    )

    check = health.check_hooks(enabled)

    assert check.status == "warn"
    assert "PreCompactor" in check.detail


def test_the_hooks_check_counts_http_handlers(tmp_path):
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "write_file", "url": "http://127.0.0.1:9099/hook", "allow_local": True},
                        {"matcher": "*", "command": "echo hola"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    enabled = Settings(
        base_path=str(tmp_path),
        policy=PolicySettings(workspace_root=str(tmp_path)),
        hooks_enabled=True,
    )

    check = health.check_hooks(enabled)

    assert check.status == "ok"
    assert "2 hook(s)" in check.detail and "1 por HTTP" in check.detail


def test_an_unreachable_hook_url_is_reported_not_silently_dropped(tmp_path):
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "url": "http://10.0.0.5/hook"}]}}),
        encoding="utf-8",
    )
    enabled = Settings(
        base_path=str(tmp_path),
        policy=PolicySettings(workspace_root=str(tmp_path)),
        hooks_enabled=True,
    )

    check = health.check_hooks(enabled)

    assert check.status == "warn"
    assert "hook" in check.detail.lower()


def test_hooks_disabled_are_fine_and_broken_hooks_fail(tmp_path):
    settings = make_settings(tmp_path)
    assert health.check_hooks(settings).status == "ok"

    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text("{nope", encoding="utf-8")
    enabled = Settings(
        base_path=str(tmp_path),
        policy=PolicySettings(workspace_root=str(tmp_path)),
        hooks_enabled=True,
    )
    assert health.check_hooks(enabled).status == "fail"

    (hooks_dir / "hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "write_file", "command": "echo"}]}),
        encoding="utf-8",
    )
    check = health.check_hooks(enabled)
    assert check.status == "ok"
    assert "1 hook" in check.detail


def test_lsp_needs_an_installed_server_when_enabled(tmp_path):
    enabled = make_settings(tmp_path, policy=PolicySettings(workspace_root=str(tmp_path), lsp_enabled=True))

    assert health.check_lsp(enabled, which=lambda name: None).status == "warn"
    found = health.check_lsp(enabled, which=lambda name: "C:/bin/pyright" if name == "pyright-langserver" else None)
    assert found.status == "ok"
    assert "pyright-langserver" in found.detail
    assert health.check_lsp(make_settings(tmp_path), which=lambda name: None).status == "ok"


def test_mcp_checks_commands_and_urls_without_network(tmp_path):
    def settings_with(*servers):
        return Settings(
            base_path=str(tmp_path),
            policy=PolicySettings(workspace_root=str(tmp_path)),
            mcp=MCPSettings(enabled=True, servers=tuple(servers)),
        )

    assert health.check_mcp(settings_with(), which=lambda name: None).status == "warn"

    missing = health.check_mcp(
        settings_with(MCPServerSettings(name="local", command="missing-binary")),
        which=lambda name: None,
    )
    assert missing.status == "warn"
    assert "local" in missing.detail

    present = health.check_mcp(
        settings_with(MCPServerSettings(name="local", command="node")),
        which=lambda name: "C:/bin/node",
    )
    assert present.status == "ok"

    insecure = health.check_mcp(
        settings_with(
            MCPServerSettings(name="remote", transport="http", url="http://example.com/mcp")
        ),
        which=lambda name: None,
    )
    assert insecure.status == "fail"
    assert "remote" in insecure.detail

    loopback = health.check_mcp(
        settings_with(
            MCPServerSettings(name="local-http", transport="http", url="http://127.0.0.1:9000/mcp")
        ),
        which=lambda name: None,
    )
    assert loopback.status == "ok"
    assert health.check_mcp(make_settings(tmp_path), which=lambda name: None).status == "ok"


def test_low_disk_space_warns(tmp_path, monkeypatch):
    class Usage:
        free = 100 * 1024 * 1024

    monkeypatch.setattr(health.shutil, "disk_usage", lambda path: Usage())

    check = health.check_disk(str(tmp_path))

    assert check.status == "warn"
    assert "GB libres" in check.detail


def test_overall_status_and_payload_aggregate_the_worst_check():
    checks = [
        health.Check("a", "ok", "bien"),
        health.Check("b", "warn", "ojo", "revisa"),
        health.Check("c", "ok", "bien"),
    ]
    assert health.overall_status(checks) == "warn"
    assert health.overall_status([health.Check("a", "ok", "bien")]) == "ok"

    payload = health.to_payload(checks)
    assert payload["status"] == "warn"
    assert [item["key"] for item in payload["checks"]] == ["a", "b", "c"]
    assert health.format_check(checks[1]) == "[warn] b: ojo -> revisa"
    assert health.format_check(checks[0]) == "[ok] a: bien"

    assert health.overall_status([health.Check("x", "fail", "roto")]) == "fail"


def test_run_checks_covers_every_area_and_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_module_available", module_presence({"llama_cpp", "webview"}))
    settings = make_settings(tmp_path)

    checks = health.run_checks(
        settings,
        project_root=str(tmp_path),
        env={},
        which=lambda name: None,
        session_dir=str(tmp_path / "sessions"),
    )

    keys = [check.key for check in checks]
    assert keys == [
        "python",
        "deps",
        "tls",
        "backend",
        "model",
        "credentials",
        "workspace",
        "sessions",
        "hooks",
        "sandbox",
        "lsp",
        "mcp",
        "disk",
    ]
    assert health.overall_status(checks) == "fail"
    model = next(check for check in checks if check.key == "model")
    assert model.status == "fail"


def _sandbox_settings(tmp_path, memory_mb=768):
    return Settings(
        base_path=str(tmp_path),
        policy=PolicySettings(workspace_root=str(tmp_path)),
        limits=AgentLimits(command_memory_mb=memory_mb),
    )


def test_the_sandbox_check_measures_enforcement_on_this_machine(tmp_path):
    """Una vez, de verdad: el chequeo tiene que probar el tope, no anunciarlo."""
    check = health.check_sandbox(_sandbox_settings(tmp_path))

    assert check.status == "ok"
    assert "verificado" in check.detail
    assert "64 MB" in check.detail


def test_a_jail_that_does_not_bite_is_a_warning_not_a_pass(tmp_path):
    fake = SimpleNamespace(output="ASIGNADO", ok=True, returncode=0, jail="job object")
    check = health.check_sandbox(
        _sandbox_settings(tmp_path), probe=lambda ceiling: {"aplicada": False, "techo_mb": ceiling,
                                                             "pidio_mb": 200, "codigo_salida": 0, "mecanismo": "job object"}
    )

    assert check.status == "warn"
    assert "no se está aplicando" in check.detail
    assert "otro job" in check.hint



def test_an_unmeasurable_jail_warns_instead_of_claiming_safety(tmp_path):
    check = health.check_sandbox(
        _sandbox_settings(tmp_path), probe=lambda ceiling: {"aplicada": None, "motivo": "el hijo no arrancó"}
    )

    assert check.status == "warn"
    assert "el hijo no arrancó" in check.hint


def test_a_raising_probe_is_reported_and_does_not_break_the_suite(tmp_path):
    def explode(ceiling):
        raise RuntimeError("estalló")

    check = health.check_sandbox(_sandbox_settings(tmp_path), probe=explode)

    assert check.status == "warn"
    assert "RuntimeError" in check.detail


def test_a_turned_off_jail_is_still_reported_honestly(tmp_path):
    check = health.check_sandbox(_sandbox_settings(tmp_path, memory_mb=0))

    assert check.status == "warn"
    assert "apagado" in check.detail


def test_verify_enforcement_uses_the_runner_it_is_given(tmp_path):
    from core.security.job import verify_enforcement

    granted = SimpleNamespace(output="ASIGNADO", ok=True, returncode=0, jail="job object")
    refused = SimpleNamespace(output="MemoryError", ok=False, returncode=1, jail="job object")
    boom = SimpleNamespace(output="", ok=False, returncode=0, jail="")

    assert verify_enforcement(runner=lambda *a, **k: granted)["aplicada"] is False
    assert verify_enforcement(runner=lambda *a, **k: refused)["aplicada"] is True
    result = verify_enforcement(runner=lambda *a, **k: boom)
    assert result["aplicada"] is True and result["codigo_salida"] == 0
    assert verify_enforcement(runner=lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))["aplicada"] is None
