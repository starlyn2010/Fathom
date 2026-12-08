from __future__ import annotations

import io
import json
import os
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from conftest import ScriptedGateway, build_loop
from core.agent import todos as plan
from core.config import PolicySettings
from core.security.policy import ACTION_ALLOW, ACTION_APPROVAL, ACTION_DENY, PolicyEngine
from core.tools import diagnostics, web


# ── Plan normalization ───────────────────────────────────────────────
def test_plan_accepts_strings_checks_and_objects():
    normalized = plan.normalize_todos(
        [
            "1. Explora el repo",
            "[x] Lee README.md",
            "[>] Escribe la corrección",
            {"title": "Ejecuta tests", "status": "done"},
        ]
    )
    assert [item["status"] for item in normalized] == [
        "pending",
        "completed",
        "in_progress",
        "completed",
    ]
    assert normalized[0]["title"] == "Explora el repo"
    assert normalized[1]["title"] == "Lee README.md"


def test_plan_accepts_spanish_object_fields():
    normalized = plan.normalize_todos(
        {
            "pasos": [
                {"paso": "Verifica el archivo", "estado": "pendiente"},
                {"paso": "Renombra el archivo", "estado": "en curso"},
            ]
        }
    )
    assert [item["title"] for item in normalized] == [
        "Verifica el archivo",
        "Renombra el archivo",
    ]
    assert [item["status"] for item in normalized] == ["pending", "in_progress"]


def test_plan_normalizes_wrappers_and_caps_size():
    normalized = plan.normalize_todos(
        {"plan": ["paso " + str(index) for index in range(30)]}
    )
    assert len(normalized) == plan.MAX_TODOS
    long_title = plan.normalize_todos(["x" * 400])[0]["title"]
    assert len(long_title) == plan.MAX_TITLE_CHARS
    assert plan.normalize_todos("") == []
    assert plan.normalize_todos(None) == []


def test_plan_rendering_and_summary():
    todos = [
        {"title": "A", "status": "completed"},
        {"title": "B", "status": "in_progress"},
    ]
    assert "1. [hecho] A" in plan.render_plan(todos)
    assert plan.plan_summary(todos) == "1/2 hechos"
    assert plan.plan_summary([]) == "sin pasos"


# ── todo_write tool + plan context ──────────────────────────────────
def test_todo_write_persists_and_reaches_the_prompt(tmp_path):
    _, tools, _, _, _ = build_loop(ScriptedGateway(), tmp_path)
    saved = {}
    tools.attach_plan(
        provider=lambda session_id: saved.get(session_id, []),
        writer=lambda session_id, todos: saved.__setitem__(session_id, todos),
    )
    tools.set_session("s1")

    result = tools.execute("todo_write", {"todos": ["Investiga", "[x] Corrige"]})
    assert result["status"] == "success"
    assert saved["s1"] == [
        {"title": "Investiga", "status": "pending"},
        {"title": "Corrige", "status": "completed"},
    ]
    context = tools.plan_context("s1")
    assert "<plan>" in context
    assert "Investiga" in context

    cleared = tools.execute("todo_write", {"todos": []})
    assert cleared["status"] == "success"
    assert saved["s1"] == []


def test_plan_mode_hides_mutating_tools(tmp_path):
    _, tools, _, _, _ = build_loop(ScriptedGateway(), tmp_path)
    tools.plan_mode = True
    names = set(tools.tool_names())
    assert "todo_write" in names
    assert "run_diagnostics" in names
    assert "write_file" not in names
    assert "run_command" not in names
    assert "spawn_subagent" not in names


def test_plan_mode_denies_mutation_without_stopping(tmp_path):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"x.txt","content":"hola"}}</action>',
            "<final>plan listo</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, tmp_path)
    tools.plan_mode = True

    result = loop.start("escribe x.txt", session_id="s1")

    assert result.status == "success"
    assert result.steps[0]["tool"] == "write_file"
    assert result.steps[0]["status"] == "denied"
    assert not (tmp_path / "x.txt").exists()


def test_resume_after_enabling_plan_mode_does_not_write(tmp_path):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"x.txt","content":"hola"}}</action>',
            "<final>no escribí nada</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, tmp_path, require=("write",))
    first = loop.start("escribe x.txt", session_id="s1")
    assert first.status == "needs_approval"

    tools.plan_mode = True
    result = loop.resume(first.approval["id"], True)

    assert result.status == "success"
    assert result.steps[0]["status"] == "denied"
    assert not (tmp_path / "x.txt").exists()


def test_todo_write_without_list_keeps_plan(tmp_path):
    _, tools, _, _, _ = build_loop(ScriptedGateway(), tmp_path)
    saved = {}
    tools.attach_plan(
        provider=lambda session_id: saved.get(session_id, []),
        writer=lambda session_id, todos: saved.__setitem__(session_id, todos),
    )
    tools.set_session("s1")
    tools.execute("todo_write", {"todos": ["Paso A"]})

    result = tools.execute("todo_write", {})

    assert result["status"] == "error"
    assert "Paso A" in tools.plan_context("s1")
    assert saved["s1"] == [{"title": "Paso A", "status": "pending"}]


# ── Diagnostics ─────────────────────────────────────────────────────
def test_diagnostics_fallback_detects_syntax_errors(tmp_path, monkeypatch):
    (tmp_path / "ok.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "ignored.py").write_text("def nope(:\n", encoding="utf-8")

    monkeypatch.setattr(diagnostics, "pyright_command", lambda: [])
    result = diagnostics.diagnose(str(tmp_path), str(tmp_path))

    assert result["status"] == "success"
    assert result["engine"] == "py_compile"
    assert result["checked"] == 2
    assert result["errors"] == 1
    assert result["diagnostics"][0]["path"] == "bad.py"
    assert result["diagnostics"][0]["line"] == 1
    assert "bad.py:1" in result["message"]


def test_diagnostics_parses_pyright_json(tmp_path):
    monkeypatch_payload = {
        "generalDiagnostics": [
            {
                "file": str(tmp_path / "app.py"),
                "severity": "error",
                "message": "  incompatible\ntype ",
                "range": {"start": {"line": 9, "character": 4}},
            }
        ]
    }
    parsed = diagnostics._parse_json("noise\n" + __import__("json").dumps(monkeypatch_payload))
    assert parsed is not None
    items = diagnostics._pyright_diagnostics(parsed, str(tmp_path))
    assert items == [
        {
            "path": "app.py",
            "line": 10,
            "column": 5,
            "severity": "error",
            "message": "incompatible type",
        }
    ]


def test_diagnostics_tool_denies_env(tmp_path):
    _, tools, _, _, _ = build_loop(ScriptedGateway(), tmp_path)
    result = tools.execute("run_diagnostics", {"path": ".env"})
    assert result["status"] == "denied"


def test_run_diagnostics_tool_reports_files(tmp_path, monkeypatch):
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    monkeypatch.setattr(diagnostics, "pyright_command", lambda: [])
    _, tools, _, _, _ = build_loop(ScriptedGateway(), tmp_path)
    result = tools.execute("run_diagnostics", {"path": "."})
    assert result["status"] == "success"
    assert result["errors"] == 1
    assert "bad.py" in result["message"]


def test_diagnostics_reports_the_file_cap(tmp_path, monkeypatch):
    for index in range(30):
        (tmp_path / f"f{index:02d}.py").write_text("value = 1\n", encoding="utf-8")
    monkeypatch.setattr(diagnostics, "pyright_command", lambda: [])

    result = diagnostics.diagnose(str(tmp_path), str(tmp_path), max_files=5)

    assert result["checked"] == 5
    assert "primeros 5 archivos" in result["message"]


def test_diagnostics_skips_and_reports_oversized_files(tmp_path, monkeypatch):
    (tmp_path / "small.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "huge.py").write_text("#" * (diagnostics.FILE_LIMIT_BYTES + 1), encoding="utf-8")
    monkeypatch.setattr(diagnostics, "pyright_command", lambda: [])

    result = diagnostics.diagnose(str(tmp_path), str(tmp_path))

    assert result["checked"] == 1
    assert "1 archivo(s) omitidos" in result["message"]
    assert "400 KB" in result["message"]


def test_diagnostics_bounds_pyright_to_the_file_list(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "b.py").write_text("other = 2\n", encoding="utf-8")
    monkeypatch.setattr(diagnostics, "pyright_command", lambda: ["pyright"])
    seen = {}

    def fake_run_argv(argv, cwd=None, timeout=None, max_output=None):
        seen["argv"] = list(argv)
        seen["cwd"] = cwd
        return SimpleNamespace(output=json.dumps({"generalDiagnostics": []}), timed_out=False)

    monkeypatch.setattr(diagnostics, "run_argv", fake_run_argv)

    result = diagnostics.diagnose(str(tmp_path), str(tmp_path))

    assert result["engine"] == "pyright"
    assert result["checked"] == 2
    files = seen["argv"][1:]
    assert seen["argv"][0] == "pyright"
    assert str(tmp_path) not in files
    assert sorted(os.path.basename(path) for path in files) == ["a.py", "b.py"]
    assert seen["cwd"] == str(tmp_path) or os.path.realpath(seen["cwd"]) == os.path.realpath(tmp_path)


# ── Network allowlist ───────────────────────────────────────────────
def _policy(tmp_path, hosts=("docs.python.org", "*.github.com"), mode="balanced"):
    return PolicyEngine(
        PolicySettings(workspace_root=str(tmp_path), network_allow=hosts, permission_mode=mode)
    )


def test_network_allow_cleaner():
    cleaned = PolicyEngine.clean_network_allow(
        "https://Docs.Python.org:443/library/, *.GitHub.com, malísimo.com, docs.python.org"
    )
    assert cleaned == ("docs.python.org", "*.github.com")
    assert PolicyEngine.clean_network_allow(["x" * 200]) == ()


def test_network_allowlist_normalizes_settings(tmp_path):
    policy = _policy(tmp_path, hosts=("https://Example.com/page", "*.GitHub.com"))
    assert policy.network_allowlist() == ("example.com", "*.github.com")
    assert policy.host_allowed("example.com")
    assert not policy.host_allowed("evil.com")


def test_workspace_prefix_is_treated_as_root(tmp_path):
    policy = _policy(tmp_path)
    (tmp_path / "nota.txt").write_text("hola", encoding="utf-8")

    assert policy.resolve_path("Workspace/nota.txt") == os.path.realpath(
        str(tmp_path / "nota.txt")
    )
    assert policy.resolve_path("Workspace") == os.path.realpath(str(tmp_path))

    (tmp_path / "Workspace").mkdir()
    assert policy.resolve_path("Workspace/nota.txt") == os.path.realpath(
        str(tmp_path / "Workspace" / "nota.txt")
    )


def test_host_matching_supports_wildcards_and_www(tmp_path):
    policy = _policy(tmp_path)
    assert policy.host_allowed("docs.python.org")
    assert policy.host_allowed("www.docs.python.org")
    assert policy.host_allowed("api.github.com")
    assert not policy.host_allowed("evil.com")
    assert not policy.host_allowed("")


def test_network_verdicts_follow_the_mode(tmp_path):
    policy = _policy(tmp_path, mode="strict")
    assert policy.network_verdict("fetch_url", {"url": "https://docs.python.org/x"}) == (
        "allow",
        "docs.python.org",
    )
    assert policy.network_verdict("fetch_url", {"url": "https://evil.com/x"})[0] == "deny"
    assert policy.network_verdict("search_web", {"query": "x"}) == ("", "")

    assert _policy(tmp_path, mode="balanced").network_verdict(
        "fetch_url", {"url": "https://evil.com"}
    )[0] == "ask"
    assert _policy(tmp_path, mode="autonomous").network_verdict(
        "fetch_url", {"url": "https://evil.com"}
    )[0] == "allow"
    assert _policy(tmp_path, hosts=()).network_verdict(
        "fetch_url", {"url": "https://evil.com"}
    ) == ("", "")


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("strict", ACTION_DENY), ("balanced", ACTION_APPROVAL), ("autonomous", ACTION_ALLOW)],
)
def test_authorize_enforces_the_allowlist(tmp_path, mode, expected):
    policy = _policy(tmp_path, mode=mode)
    decision = policy.authorize("fetch_url", {"url": "https://evil.com/page"})
    assert decision.action == expected
    allowed = policy.authorize("fetch_url", {"url": "https://docs.python.org/3/"})
    assert allowed.action == ACTION_ALLOW


def test_network_guard_blocks_disallowed_redirects(tmp_path, monkeypatch):
    def fake_open(url, timeout):
        raise HTTPError(
            url,
            302,
            "Found",
            {"Location": "https://evil.com/landing"},
            io.BytesIO(b""),
        )

    monkeypatch.setattr(web, "_open", fake_open)
    monkeypatch.setattr(web, "validate_url", lambda url: url)

    with pytest.raises(web.WebError, match="Redirección bloqueada"):
        web.fetch_url("https://docs.python.org/", host_guard=lambda host: host == "docs.python.org")

    # Without the guard the same redirect is followed; the fake server never
    # answers, so the failure is the redirect loop, not the allowlist.
    with pytest.raises(web.WebError, match="Demasiadas redirecciones"):
        web.fetch_url("https://docs.python.org/")


def test_plan_mode_rejects_claiming_a_change_it_did_not_make(tmp_path):
    gateway = ScriptedGateway(
        [
            "<final>El archivo saludo.py se ha renombrado a hola.py.</final>",
            "<final>El archivo saludo.py ya se ha renombrado.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, tmp_path)
    tools.plan_mode = True

    result = loop.start("planifica renombrar saludo.py a hola.py", session_id="plan-claim")

    assert result.status == "incomplete"
    assert result.stop_reason == "unverified_claim"
    assert not (tmp_path / "hola.py").exists()


def test_plan_mode_nudges_the_model_to_register_a_todo_list(tmp_path):
    gateway = ScriptedGateway(
        [
            "<final>El archivo contiene hola mundo.</final>",
            '<action>{"tool":"todo_write","args":{"todos":["Leer saludo.py","Escribir hola.py"]}}</action>',
            "<final>Plan listo: leer saludo.py y escribir hola.py.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, tmp_path)
    tools.plan_mode = True

    result = loop.start("planifica cómo renombrar saludo.py", session_id="plan-todos")

    assert result.status == "success"
    assert result.steps[-1]["tool"] == "todo_write"
    assert len(tools.ensure_plan("plan-todos")) == 2


def test_plan_mode_without_todo_list_ends_incomplete(tmp_path):
    gateway = ScriptedGateway(
        [
            "<final>El archivo contiene hola mundo.</final>",
            "<final>Ya está planificado.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, tmp_path)
    tools.plan_mode = True

    result = loop.start("planifica cómo renombrar saludo.py", session_id="plan-empty")

    assert result.status == "incomplete"
    assert result.stop_reason == "incomplete_plan"
