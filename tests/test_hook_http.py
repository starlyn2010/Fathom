"""Hooks HTTP: un webhook de CI puede hacer de árbitro de un turno."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from core.security.hooks import HookRunner
from core.tools.web import validate_hook_url

RECEIVED: list = []
BEHAVIOR = {"status": 200, "body": "", "delay": 0.0, "content_type": "application/json"}


class _Endpoint(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        import time

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        RECEIVED.append({"body": raw.decode("utf-8", "replace"), "type": self.headers.get("Content-Type")})
        if BEHAVIOR["delay"]:
            time.sleep(BEHAVIOR["delay"])
        body = BEHAVIOR["body"].encode("utf-8")
        self.send_response(BEHAVIOR["status"])
        self.send_header("Content-Type", BEHAVIOR["content_type"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def endpoint():
    RECEIVED.clear()
    BEHAVIOR.update({"status": 200, "body": "", "delay": 0.0, "content_type": "application/json"})
    server = HTTPServer(("127.0.0.1", 0), _Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/hook"
    server.shutdown()
    server.server_close()


def _runner(tmp_path, body: dict, host_check=None):
    folder = tmp_path / ".fathom"
    folder.mkdir(exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps(body), encoding="utf-8")
    return HookRunner(str(tmp_path), enabled=True, host_check=host_check)


def _pre_hook(url):
    return {"hooks": {"PreToolUse": [{"matcher": "write_file", "url": url, "allow_local": True}]}}


def test_a_webhook_can_allow_the_action_and_sees_the_event(tmp_path, endpoint):
    runner = _runner(tmp_path, _pre_hook(endpoint))

    result = runner.pre("write_file", {"path": "a.txt"})

    assert result.decision == "" and result.ran == 1
    payload = json.loads(RECEIVED[0]["body"])
    assert payload["event"] == "PreToolUse" and payload["tool"] == "write_file"
    assert RECEIVED[0]["type"] == "application/json"
    assert runner.describe()["http"] == 1 and runner.describe()["enviados"] == 1


def test_the_verdict_of_the_endpoint_is_honoured(tmp_path, endpoint):
    BEHAVIOR["body"] = json.dumps({"decision": "deny", "reason": "la gate está rota"})
    runner = _runner(tmp_path, _pre_hook(endpoint))

    result = runner.pre("write_file", {"path": "a.txt"})

    assert result.denied is True
    assert "gate está rota" in result.reason


def test_a_plain_text_answer_becomes_context_for_prompt_events(tmp_path, endpoint):
    BEHAVIOR["body"] = "rama: feature/x"
    BEHAVIOR["content_type"] = "text/plain"
    runner = _runner(
        tmp_path, {"hooks": {"UserPromptSubmit": [{"url": endpoint, "allow_local": True}]}}
    )

    result = runner.prompt("hola")

    assert result.context == "rama: feature/x"


def test_http_failures_close_the_action_shut(tmp_path, endpoint):
    BEHAVIOR.update({"status": 500, "body": "internal"})
    runner = _runner(tmp_path, _pre_hook(endpoint))

    result = runner.pre("write_file", {"path": "a.txt"})

    assert result.denied is True
    assert "500" in result.reason


def test_a_timed_out_webhook_does_not_open_the_action(tmp_path, endpoint):
    BEHAVIOR.update({"delay": 1.2})
    runner = _runner(
        tmp_path,
        {"hooks": {"PreToolUse": [{"matcher": "*", "url": endpoint, "allow_local": True, "timeout_sec": 1}]}},
    )

    result = runner.pre("write_file", {"path": "a.txt"})

    assert result.denied is True
    # el motivo debe decir qué falló: un endpoint lento no es un endpoint caído
    assert "tiempo de espera" in result.reason.lower() or "timeout" in result.reason.lower()


def test_secrets_never_leave_the_machine(tmp_path, endpoint):
    runner = _runner(tmp_path, _pre_hook(endpoint))

    runner.pre("write_file", {"path": "a.txt", "content": "token sk-abcdefghijklmnopqrst"})

    sent = RECEIVED[0]["body"]
    assert "sk-abcdefghijklmnopqrst" not in sent
    assert "[REDACTED]" in sent


def test_loopback_needs_an_explicit_opt_in(tmp_path, endpoint):
    body = {"hooks": {"PreToolUse": [{"matcher": "*", "url": endpoint}]}}
    runner = _runner(tmp_path, body)

    assert runner.describe()["hooks"]["PreToolUse"] == 0
    assert any("allow_local" in error or "puertos" in error for error in runner.errors)
    with pytest.raises(Exception) as info:
        validate_hook_url("http://10.0.0.5/hook")
    assert "privado" in str(info.value)
    # un host de enlace local con el opt-in puesto sigue necesitando puerto explícito
    with pytest.raises(Exception):
        validate_hook_url("http://localhost", allow_local=True)


def test_allow_local_only_opens_the_loopback_and_nothing_else():
    """El opt-in no puede convertirse en una puerta a la red interna."""
    for url in (
        "http://8.8.8.8/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/hook",
        "http://intranet.local:8080/hook",
        "http://10.20.30.40:9090/hook",
    ):
        with pytest.raises(Exception) as info:
            validate_hook_url(url, allow_local=True)
        assert "127.0.0.1" in str(info.value) or "allow_local" in str(info.value)

    # y sí acepta el bucle local con puerto explícito
    assert validate_hook_url("http://127.0.0.1:8080/hook", allow_local=True)
    assert validate_hook_url("http://localhost:443/hook", allow_local=True)


def test_a_public_private_or_credential_url_is_refused_at_load(tmp_path):
    for url in (
        "http://10.0.0.5/hook",
        "http://[::1]:9/hook",
        "http://intranet.local/hook",
        "https://user:***@example.com/hook",
        "file:///etc/passwd",
        "http://example.com:8123/hook",
    ):
        with pytest.raises(Exception):
            validate_hook_url(url)


def test_the_project_allowlist_gates_http_hooks(tmp_path, endpoint):
    calls = []

    def host_check(host):
        calls.append(host)
        return False

    runner = _runner(
        tmp_path,
        {"hooks": {"PreToolUse": [{"matcher": "*", "url": "https://ci.example.com/hook"}]}},
        host_check=host_check,
    )

    assert runner.describe()["hooks"]["PreToolUse"] == 0
    assert calls == ["ci.example.com"]
    assert any("allowlist" in error for error in runner.errors)


def test_command_and_url_together_is_refused(tmp_path, endpoint):
    runner = _runner(
        tmp_path,
        {"hooks": {"PreToolUse": [{"matcher": "*", "url": endpoint, "command": "echo hola"}]}},
    )

    assert runner.describe()["hooks"]["PreToolUse"] == 0
    assert any("command" in error and "url" in error for error in runner.errors)


def test_disabled_hooks_never_talk_to_the_network(tmp_path, endpoint):
    folder = tmp_path / ".fathom"
    folder.mkdir(exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps(_pre_hook(endpoint)), encoding="utf-8")
    runner = HookRunner(str(tmp_path), enabled=False)

    assert runner.pre("write_file", {"path": "a.txt"}).ran == 0
    assert RECEIVED == []


def test_a_broken_json_body_is_reported_not_ignored(tmp_path, endpoint):
    BEHAVIOR.update({"status": 200, "body": '{"decision": "quizas"}'})
    runner = _runner(tmp_path, _pre_hook(endpoint))

    result = runner.pre("write_file", {"path": "a.txt"})

    assert result.denied is True
    assert "desconocida" in result.reason


def test_the_orchestrator_hands_its_allowlist_to_the_hook_runner(tmp_path, monkeypatch):
    """La allowlist de red del proyecto también manda en los hooks HTTP."""
    import os

    import yaml
    from core.config import load_settings
    from orchestrator import Orchestrator

    workspace = tmp_path / "proyecto"
    workspace.mkdir()
    (workspace / ".fathom").mkdir()
    (workspace / ".fathom" / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "url": "https://ci.example.com/hook"}]}}),
        encoding="utf-8",
    )
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "llm": {"backend": "groq", "model": "x"},
                "policy": {"workspace_root": str(workspace), "network_allow": ["permitido.example"]},
                "agent": {"hooks": True},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    orchestrator = Orchestrator(config_path=str(config), backend="groq")
    try:
        assert orchestrator.hooks.describe()["hooks"]["PreToolUse"] == 0
        assert any("allowlist" in error for error in orchestrator.hooks.errors)
        check = orchestrator.hooks.host_check
        assert getattr(check, "__self__", None) is orchestrator.policy
        assert check("permitido.example") is True and check("ci.example.com") is False
    finally:
        orchestrator.shutdown()
