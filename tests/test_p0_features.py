from __future__ import annotations

import json
import sys

from core.config import AgentLimits, PermissionRule, PolicySettings
from core.memory import session_manager
from core.memory.session_manager import SessionManager
from core.security.checkpoints import CheckpointStore
from core.security.hooks import HookRunner
from core.security.policy import ACTION_ALLOW, ACTION_APPROVAL, ACTION_DENY, PolicyEngine

from conftest import ScriptedGateway, build_loop


# ── Permission rules ────────────────────────────────────────────────
def test_rules_last_match_wins(tmp_path):
    rules = (
        PermissionRule(tool="run_command", pattern="git status*", action="deny"),
        PermissionRule(tool="run_command", pattern="git status*", action="allow"),
    )
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path), rules=rules))
    assert policy.authorize("run_command", {"command": "git status"}).action == ACTION_ALLOW

    rules = tuple(reversed(rules))
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path), rules=rules))
    assert policy.authorize("run_command", {"command": "git status"}).action == ACTION_DENY


def test_rule_ask_and_path_globs(tmp_path):
    rules = (
        PermissionRule(tool="write_file", pattern="*.md", action="ask"),
        PermissionRule(tool="write_file", pattern="*.txt", action="allow"),
    )
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path), rules=rules))
    assert policy.authorize("write_file", {"path": "nota.md", "content": "x"}).action == ACTION_APPROVAL
    assert policy.authorize("write_file", {"path": "nota.txt", "content": "x"}).action == ACTION_ALLOW
    # A rule never handles private keys.
    assert policy.authorize("read_file", {"path": "id_rsa"}).action == ACTION_DENY


def test_external_directory_modes(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("fuera", encoding="utf-8")

    ask = PolicyEngine(PolicySettings(workspace_root=str(workspace), external_directory="ask"))
    decision = ask.authorize("read_file", {"path": str(outside)})
    assert decision.action == ACTION_APPROVAL and decision.outside is True

    allow = PolicyEngine(PolicySettings(workspace_root=str(workspace), external_directory="allow"))
    assert allow.authorize("read_file", {"path": str(outside)}).action == ACTION_ALLOW

    secret = tmp_path / "secret" / ".env"
    secret.parent.mkdir()
    secret.write_text("TOKEN=abc\n", encoding="utf-8")
    decision = allow.authorize("read_file", {"path": str(secret)})
    assert decision.action == ACTION_APPROVAL and decision.secret == "env"

    private = tmp_path / "secret" / "id_rsa"
    private.write_text("key", encoding="utf-8")
    assert allow.authorize("read_file", {"path": str(private)}).action == ACTION_DENY

    deny = PolicyEngine(PolicySettings(workspace_root=str(workspace), external_directory="deny"))
    assert deny.authorize("read_file", {"path": str(outside)}).action == ACTION_DENY

    # search_text outside stays a hard denial even when external dirs are allowed.
    assert allow.authorize("search_text", {"query": "x", "path": str(outside)}).action == ACTION_DENY

    # A path-specific rule can allow a folder even when external_directory asks.
    pattern = str(tmp_path / "outside*.txt").replace("\\", "/")
    ruled = PolicyEngine(
        PolicySettings(
            workspace_root=str(workspace),
            external_directory="ask",
            rules=(PermissionRule(tool="read_file", pattern=pattern, action="allow"),),
        )
    )
    assert ruled.authorize("read_file", {"path": str(outside)}).action == ACTION_ALLOW


# ── Hooks ───────────────────────────────────────────────────────────
def _hook_repo(tmp_path, body: str):
    script = tmp_path / "hook.py"
    script.write_text(body, encoding="utf-8")
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir(exist_ok=True)
    command = [sys.executable, str(script)]
    (hooks_dir / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "write_file", "command": command}]}}),
        encoding="utf-8",
    )
    return HookRunner(str(tmp_path), enabled=True)


def test_hook_deny_reads_json_stdin(tmp_path):
    runner = _hook_repo(
        tmp_path,
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "open('payload.json', 'w', encoding='utf-8').write(json.dumps(data))\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'no tocar ' + data['tool']}))\n",
    )
    result = runner.pre("write_file", {"path": "a.txt", "content": "x"}, {"mode": "balanced"})
    assert result.decision == "deny"
    assert "write_file" in result.reason
    payload = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))
    assert payload["event"] == "PreToolUse"
    assert payload["arguments"]["path"] == "a.txt"
    assert payload["mode"] == "balanced"


def test_hook_ask_and_argument_rewrite(tmp_path):
    runner = _hook_repo(
        tmp_path,
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'ask', 'reason': 'revisa'}))\n",
    )
    result = runner.pre("write_file", {"path": "a.txt", "content": "x"})
    assert result.decision == "ask"
    assert result.reason == "revisa"

    runner = _hook_repo(
        tmp_path,
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "args = dict(data['arguments']); args['path'] = 'safe.txt'\n"
        "print(json.dumps({'decision': 'allow', 'arguments': args}))\n",
    )
    result = runner.pre("write_file", {"path": "a.txt", "content": "x"})
    assert result.decision == ""
    assert result.arguments["path"] == "safe.txt"


def test_hook_failures_fail_closed(tmp_path):
    runner = _hook_repo(tmp_path, "print('esto no es una decisión')\n")
    assert runner.pre("write_file", {"path": "a.txt"}).decision == "deny"

    runner = _hook_repo(tmp_path, "import sys\nsys.exit(2)\n")
    assert runner.pre("write_file", {"path": "a.txt"}).decision == "deny"

    runner = _hook_repo(tmp_path, "print('allow')\n")
    assert runner.pre("write_file", {"path": "a.txt"}).decision == ""


def test_disabled_hooks_never_run(tmp_path):
    script = tmp_path / "hook.py"
    script.write_text("print('deny')\n", encoding="utf-8")
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "command": [sys.executable, str(script)]}]}}),
        encoding="utf-8",
    )
    runner = HookRunner(str(tmp_path), enabled=False)
    assert runner.pre("write_file", {"path": "a.txt"}).ran == 0


def test_loop_blocks_tool_when_hook_denies_even_in_autonomous(tmp_path):
    runner = _hook_repo(
        tmp_path,
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'bloqueado por hook'}))\n",
    )
    gateway = ScriptedGateway(
        responses=[
            '<action>{"tool": "write_file", "arguments": {"path": "x.txt", "content": "hola"}}</action>',
            "<final>no se pudo</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, tmp_path, permission_mode="autonomous")
    loop.hooks = runner

    result = loop.start("escribe x.txt")
    assert result.steps[0]["status"] == "denied"
    assert "hook" in result.steps[0]["observation"].lower()
    assert not (tmp_path / "x.txt").exists()


# ── Checkpoints ─────────────────────────────────────────────────────
def test_checkpoint_undo_restores_files_and_removes_new_ones(tmp_path):
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    store = CheckpointStore(str(tmp_path / "data"), policy)
    target = tmp_path / "a.txt"
    target.write_text("v1", encoding="utf-8")

    assert store.capture("run1", "sess1", "write_file", {"path": "a.txt"})
    target.write_text("v2", encoding="utf-8")
    assert store.capture("run1", "sess1", "write_file", {"path": "nuevo.txt"})
    (tmp_path / "nuevo.txt").write_text("creado", encoding="utf-8")

    assert store.last_for_session("sess1")["files"] == ["a.txt", "nuevo.txt"]
    result = store.undo_last("sess1")
    assert result["status"] == "success"
    assert target.read_text(encoding="utf-8") == "v1"
    assert not (tmp_path / "nuevo.txt").exists()
    assert store.undo_last("sess1")["status"] == "error"


def test_loop_captures_before_write_and_undo_restores(tmp_path):
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    gateway = ScriptedGateway(
        responses=[
            '<action>{"tool": "read_file", "arguments": {"path": "a.txt"}}</action>',
            '<action>{"tool": "write_file", "arguments": {"path": "a.txt", "content": "nuevo"}}</action>',
            "<final>listo</final>",
        ]
    )
    loop, _, policy, _, _ = build_loop(gateway, tmp_path, permission_mode="autonomous")
    store = CheckpointStore(str(tmp_path / "data"), policy)
    loop.checkpoints = store

    loop.start("escribe a.txt", session_id="s1")
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "nuevo"
    result = store.undo_last("s1")
    assert result["status"] == "success"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"


def test_checkpoint_never_copies_secrets_or_outside_files(tmp_path):
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    store = CheckpointStore(str(tmp_path / "data"), policy)
    (tmp_path / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
    outside = tmp_path.parent / "outside_secret.txt"
    outside.write_text("x", encoding="utf-8")

    assert store.capture("r", "s", "write_file", {"path": ".env"}) is None
    assert store.capture("r", "s", "write_file", {"path": str(outside)}) is None
    assert store.last_for_session("s") is None


# ── Session fork ────────────────────────────────────────────────────
def test_fork_session_copies_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(session_manager, "DATA_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(session_manager, "CONFIG_FILE", str(tmp_path / "settings.json"))
    messages = [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": "qué tal"},
    ]
    assert SessionManager.save_session({"id": "orig", "title": "Original", "messages": messages})

    result = SessionManager.fork_session("orig")
    assert result["status"] == "success"
    fork = result["session"]
    assert fork["id"] != "orig"
    assert fork["title"] == "Copia de Original"
    assert [m["content"] for m in fork["messages"]] == ["hola", "qué tal"]

    original = SessionManager.load_session("orig")
    assert len(original["messages"]) == 2
    assert len(SessionManager.list_sessions()) == 2

    empty = SessionManager.fork_session("nope")
    assert empty["status"] == "error"
