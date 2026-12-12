import json
import sys
from types import SimpleNamespace

import pytest
from conftest import ScriptedGateway, build_loop
from core.agent.subagent import SubagentRunner
from core.config import AgentLimits, LLMSettings
from core.llm.types import LLMResult
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from core.observability.trace import Tracer
from core.security.hooks import BLOCKING_EVENTS, EVENTS, HookResult, HookRunner
from core.security.policy import PolicyEngine, PolicySettings
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    import core.memory.session_manager as session_module

    monkeypatch.setattr(session_module, "DATA_DIR", str(tmp_path / "sessions"))
    return tmp_path


def _runner(tmp_path, event, body, matcher="*"):
    script = tmp_path / "hook.py"
    script.write_text(body, encoding="utf-8")
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir(exist_ok=True)
    (hooks_dir / "hooks.json").write_text(
        json.dumps(
            {"hooks": {event: [{"matcher": matcher, "command": [sys.executable, str(script)]}]}}
        ),
        encoding="utf-8",
    )
    return HookRunner(str(tmp_path), enabled=True)


def _loop(tmp_path, responses):
    gateway = ScriptedGateway(responses)
    loop, _, _, _, _ = build_loop(gateway, tmp_path)
    return loop, gateway


def test_prompt_hook_denial_blocks_before_the_model(tmp_path):
    runner = _runner(
        tmp_path,
        "UserPromptSubmit",
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'sin permiso'}))\n",
    )
    loop, gateway = _loop(tmp_path, ["<final>no debería llegar</final>"])
    loop.hooks = runner

    result = loop.start("hola")

    assert result.status == "denied"
    assert result.stop_reason == "hook_denied"
    assert gateway.calls == []
    assert "sin permiso" in result.text


def test_broken_prompt_hook_fails_closed(tmp_path):
    runner = _runner(tmp_path, "UserPromptSubmit", "import sys\nsys.exit(1)\n")
    loop, gateway = _loop(tmp_path, ["<final>no debería llegar</final>"])
    loop.hooks = runner

    result = loop.start("hola")

    assert result.status == "denied"
    assert result.stop_reason == "hook_denied"
    assert gateway.calls == []


def test_prompt_hook_plain_output_becomes_context(tmp_path):
    runner = _runner(
        tmp_path,
        "UserPromptSubmit",
        "import sys\nsys.stdin.read()\nprint('rama: main')\n",
    )
    loop, gateway = _loop(tmp_path, ["<final>ok</final>"])
    loop.hooks = runner

    result = loop.start("hola")

    assert result.status == "success"
    first = gateway.calls[0]
    assert "<hook_context>" in first[0]["content"]
    assert "rama: main" in first[0]["content"]
    assert first[-1]["content"] == "hola"


def test_prompt_hook_exit_two_denies_with_its_output(tmp_path):
    runner = _runner(
        tmp_path,
        "UserPromptSubmit",
        "import sys\nprint('no puedes pasar')\nsys.exit(2)\n",
    )
    loop, gateway = _loop(tmp_path, ["<final>no debería llegar</final>"])
    loop.hooks = runner

    result = loop.start("hola")

    assert result.status == "denied"
    assert "no puedes pasar" in result.text
    assert gateway.calls == []


def test_stop_hook_forces_one_more_turn(tmp_path):
    runner = _runner(
        tmp_path,
        "Stop",
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'block', 'reason': 'faltan pruebas'}))\n",
    )
    loop, gateway = _loop(tmp_path, ["<final>hecho</final>", "<final>revisado</final>"])
    loop.hooks = runner

    result = loop.start("termina")

    assert result.status == "success"
    assert result.text == "revisado"
    assert len(gateway.calls) == 2
    assert "faltan pruebas" in json.dumps(gateway.calls[1], ensure_ascii=False)


def test_stop_hook_crash_does_not_block_the_final_answer(tmp_path):
    runner = _runner(tmp_path, "Stop", "import sys\nsys.exit(1)\n")
    loop, gateway = _loop(tmp_path, ["<final>ok</final>"])
    loop.hooks = runner

    result = loop.start("termina")

    assert result.status == "success"
    assert len(gateway.calls) == 1


def test_stop_hook_cannot_loop_forever(tmp_path):
    runner = _runner(
        tmp_path,
        "Stop",
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'sigue pendiente'}))\n",
    )
    loop, gateway = _loop(tmp_path, ["<final>uno</final>", "<final>dos</final>", "<final>tres</final>"])
    loop.hooks = runner

    result = loop.start("termina")

    assert result.status == "success"
    assert result.text == "dos"
    assert len(gateway.calls) == 2


def test_subagent_stop_matcher_uses_the_role(tmp_path):
    runner = _runner(
        tmp_path,
        "SubagentStop",
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'block', 'reason': 'faltan evidencias'}))\n",
        matcher="explorer",
    )

    blocked = runner.subagent_stop("explorer", "resumen")
    assert blocked.denied
    assert "faltan evidencias" in blocked.reason

    assert runner.subagent_stop("verifier", "resumen").ran == 0


class _DenySubagentStop:
    enabled = True

    def subagent_stop(self, role, summary, session_id=""):
        return HookResult(decision="deny", reason="faltan evidencias")


class _StubSettings:
    limits = AgentLimits()
    llm = LLMSettings()


def test_subagent_result_is_blocked_by_the_hook(workspace):
    gateway = ScriptedGateway(["<final>hecho</final>"])
    tracer = Tracer(
        str(workspace / "logs" / "traces.jsonl"),
        str(workspace / "logs" / "audit.jsonl"),
        enabled=False,
    )
    runner = SubagentRunner(
        gateway=gateway,
        policy=PolicyEngine(PolicySettings(workspace_root=str(workspace))),
        tracer=tracer,
        settings=_StubSettings(),
        hooks=_DenySubagentStop(),
    )

    result = runner.run("revisa a.txt", role="explorer")

    assert result["status"] == "blocked"
    assert "faltan evidencias" in result["error"]


def test_session_start_runs_once_per_session(tmp_path):
    runner = _runner(
        tmp_path,
        "SessionStart",
        "import sys\nsys.stdin.read()\nprint('entorno listo')\n",
    )
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.hooks = runner
    orchestrator.tracer = Tracer(
        str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False
    )

    assert orchestrator._session_start_context("s1") == "entorno listo"
    assert orchestrator._session_start_context("s1") == ""
    assert orchestrator._session_start_context("s2") == "entorno listo"


def test_session_context_reaches_the_first_prompt(tmp_path):
    loop, gateway = _loop(tmp_path, ["<final>ok</final>"])

    loop.start("hola", session_id="s1", hook_context="rama: dev")

    assert "rama: dev" in gateway.calls[0][0]["content"]


# ── PreCompact, SessionEnd y Notification ────────────────────────────────────
class _Gateway:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
        self.calls.append([dict(message) for message in messages])
        return LLMResult(
            text=self.text, prompt_tokens=40, completion_tokens=10, duration=0.01, backend="fake"
        )


def _compact_orchestrator(tmp_path, runner, text="- resumen del modelo"):
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.hooks = runner
    orchestrator.tracer = Tracer(
        str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False
    )
    orchestrator.dynamic = DynamicMemory(token_limit=2048)
    orchestrator.loop = SimpleNamespace(gateway=_Gateway(text))
    return orchestrator


def _long_session(count=8):
    SessionManager.save_session(
        {
            "id": "s1",
            "title": "Sesión con hooks",
            "messages": [
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"turno {index} con cuerpo"}
                for index in range(count)
            ],
        }
    )


def test_pre_compact_denial_cancels_the_compaction(tmp_path, sessions_dir):
    _long_session()
    runner = _runner(
        tmp_path,
        "PreCompact",
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'no compactes ' + str(data['arguments']['messages_removed'])}))\n",
    )
    orchestrator = _compact_orchestrator(tmp_path, runner)

    result = orchestrator.compact_session("s1", keep_last=2)

    assert result["status"] == "denied"
    assert "no compactes 6" in result["error"]
    assert len(SessionManager.load_session("s1")["messages"]) == 8
    assert orchestrator.loop.gateway.calls == []


def test_pre_compact_context_reaches_the_stored_summary(tmp_path, sessions_dir):
    _long_session()
    runner = _runner(
        tmp_path,
        "PreCompact",
        "import sys\nsys.stdin.read()\nprint('decisión firme: no tocar core/')\n",
    )
    orchestrator = _compact_orchestrator(tmp_path, runner)

    result = orchestrator.compact_session("s1", keep_last=2)

    assert result["status"] == "success", result
    summary = SessionManager.load_session("s1")["summary"]
    assert "decisión firme: no tocar core/" in summary
    assert "resumen del modelo" in summary


def test_pre_compact_matcher_filters_the_trigger(tmp_path, sessions_dir):
    _long_session()
    runner = _runner(
        tmp_path,
        "PreCompact",
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'vetado'}))\n",
        matcher="auto",
    )
    orchestrator = _compact_orchestrator(tmp_path, runner)

    assert orchestrator.compact_session("s1", keep_last=2)["status"] == "success"


def test_broken_pre_compact_hook_fails_closed(tmp_path, sessions_dir):
    _long_session()
    runner = _runner(tmp_path, "PreCompact", "import sys\nsys.exit(1)\n")
    orchestrator = _compact_orchestrator(tmp_path, runner)

    result = orchestrator.compact_session("s1", keep_last=2)

    assert result["status"] == "denied"
    assert "falló" in result["error"]
    assert len(SessionManager.load_session("s1")["messages"]) == 8


def test_session_end_fires_on_shutdown_and_a_broken_hook_is_ignored(tmp_path):
    marker = tmp_path / "fin.txt"
    runner = _runner(
        tmp_path,
        "SessionEnd",
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        f"open(r{str(marker)!r}, 'w', encoding='utf-8').write(data['tool'] + ':' + data['session_id'])\n",
    )
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.hooks = runner
    orchestrator._last_session_id = "s9"
    orchestrator.mcp = None
    orchestrator.memory = SimpleNamespace(flush=lambda: None)

    orchestrator.shutdown()

    assert marker.read_text(encoding="utf-8") == "shutdown:s9"

    orchestrator.hooks = _runner(tmp_path, "SessionEnd", "import sys\nsys.exit(3)\n")
    orchestrator.shutdown()


def test_notification_reports_the_pending_action(tmp_path):
    received = tmp_path / "notif.json"
    runner = _runner(
        tmp_path,
        "Notification",
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        f"open(r{str(received)!r}, 'w', encoding='utf-8').write(json.dumps(data['arguments']))\n",
    )
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.hooks = runner
    orchestrator.tracer = Tracer(
        str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False
    )

    orchestrator._notify_hook("Nova espera aprobación para write_file (write)", "s1")

    assert "write_file" in received.read_text(encoding="utf-8")


def test_a_broken_notification_hook_does_not_break_the_turn(tmp_path):
    runner = _runner(tmp_path, "Notification", "import sys\nsys.exit(4)\n")
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.hooks = runner
    orchestrator.tracer = Tracer(
        str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False
    )

    orchestrator._notify_hook("aviso", "s1")


def test_a_typo_in_an_event_name_is_reported_not_swallowed(tmp_path):
    script = tmp_path / "hook.py"
    script.write_text("import sys\nsys.stdin.read()\nprint('allow')\n", encoding="utf-8")
    hooks_dir = tmp_path / ".fathom"
    hooks_dir.mkdir(exist_ok=True)
    (hooks_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreCompact": [{"command": [sys.executable, str(script)]}],
                    "precompactor": [{"command": [sys.executable, str(script)]}],
                    "PostToolUses": [{"command": [sys.executable, str(script)]}],
                }
            }
        ),
        encoding="utf-8",
    )

    runner = HookRunner(str(tmp_path), enabled=True)

    assert runner.describe()["hooks"]["PreCompact"] == 1
    warnings = " ".join(runner.errors)
    assert "precompactor" in warnings and "PostToolUses" in warnings


def test_the_nine_events_are_registered():
    assert set(EVENTS) == {
        "PreToolUse",
        "PostToolUse",
        "UserPromptSubmit",
        "Stop",
        "SubagentStop",
        "SessionStart",
        "PreCompact",
        "SessionEnd",
        "Notification",
    }
    assert "PreCompact" in BLOCKING_EVENTS
    assert "SessionEnd" not in BLOCKING_EVENTS
    assert "Notification" not in BLOCKING_EVENTS


