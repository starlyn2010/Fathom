"""Comandos en segundo plano: lanzar la gate, seguir trabajando, leerla después."""

from __future__ import annotations

import json
import os
import sys
import time
from types import SimpleNamespace

import fathom
nova = fathom  # compatibilidad tras el renombrado
import pytest
from conftest import ScriptedGateway, build_loop
from core.agent.subagent import SubagentRunner, _ReadOnlyRegistry
from core.config import AgentLimits, LLMSettings, PolicySettings, Settings
from core.llm.types import LLMResult
from core.observability.trace import Tracer
from core.security.policy import Capability, PolicyEngine
from core.tools import shells
from core.tools.registry import ToolRegistry

IS_WINDOWS = os.name == "nt"
FAST = "Write-Output listo" if IS_WINDOWS else "echo listo"
SLOW = "Start-Sleep -Seconds 5" if IS_WINDOWS else "sleep 5"
SPEAKS_LATE = (
    "Start-Sleep -Milliseconds 900; Write-Output listo" if IS_WINDOWS
    else "sleep 0.9; echo listo"
)
SECRET = 'python -c "print(\'clave sk-abcdefghijklmnopqrst\')"'


def _registry(tmp_path, **limits) -> ToolRegistry:
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return ToolRegistry(policy, AgentLimits(**limits))


def _wait_done(registry, shell_id, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = registry.shells.read(shell_id)
        if not state["running"]:
            return state
        time.sleep(0.1)
    return registry.shells.read(shell_id)


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "a.txt").write_text("hola mundo\n", encoding="utf-8")
    return tmp_path


def test_a_background_command_returns_at_once_and_is_readable_later(tmp_path):
    registry = _registry(tmp_path)

    started = time.monotonic()
    result = registry.execute("run_command", {"command": FAST, "background": True}, approved=True)
    elapsed = time.monotonic() - started

    assert result["status"] == "started"
    assert result["shell_id"]
    assert elapsed < 2.0, "en segundo plano no se espera al proceso"
    final = _wait_done(registry, result["shell_id"])
    assert final["running"] is False and final["returncode"] == 0
    assert "listo" in final["output"]
    registry.shells.close_all()


def test_the_cursor_only_returns_what_is_new(tmp_path):
    registry = _registry(tmp_path)
    started = registry.execute("run_command", {"command": FAST, "background": True}, approved=True)
    first = _wait_done(registry, started["shell_id"])

    second = registry.shells.read(started["shell_id"], first["siguiente_cursor"])

    assert second["output"] == "(sin salida nueva)"
    registry.shells.close_all()


def test_a_blocking_command_still_blocks_as_before(tmp_path):
    registry = _registry(tmp_path)

    result = registry.execute("run_command", {"command": FAST}, approved=True)

    assert result["status"] == "success"
    assert "listo" in result["output"] and "shell_id" not in result


def test_shell_output_never_keeps_a_credential(tmp_path):
    registry = _registry(tmp_path)

    started = registry.execute("run_command", {"command": SECRET, "background": True}, approved=True)
    final = _wait_done(registry, started["shell_id"])

    assert "sk-abcdefghijklmnopqrst" not in final["output"]
    assert "[REDACTED]" in final["output"]
    registry.shells.close_all()


def test_the_registry_stops_at_the_concurrent_shell_cap(tmp_path):
    registry = _registry(tmp_path)
    live = []
    for _ in range(shells.MAX_SHELLS):
        started = registry.execute("run_command", {"command": SLOW, "background": True}, approved=True)
        assert started["status"] == "started"
        live.append(started["shell_id"])

    overflow = registry.execute("run_command", {"command": SLOW, "background": True}, approved=True)

    assert overflow["status"] == "error" and "máximo" in overflow["error"]
    assert len(overflow["activos"]) == shells.MAX_SHELLS

    assert registry.execute("shell_kill", {"shell_id": live[0]}, approved=True)["status"] == "success"
    assert registry.shells.read(live[0])["estado"] == "matado"
    freed = registry.execute("run_command", {"command": FAST, "background": True}, approved=True)
    assert freed["status"] == "started"
    registry.shells.close_all()


def test_a_shell_that_outruns_its_wall_limit_is_killed(tmp_path):
    registry = _registry(tmp_path)
    registry.shells.wall_limit = 1

    started = registry.execute("run_command", {"command": SLOW, "background": True}, approved=True)
    time.sleep(1.7)
    state = registry.shells.read(started["shell_id"])

    assert state["running"] is False
    assert state["estado"] == "agotó su tiempo límite"
    registry.shells.close_all()


def test_unknown_shell_ids_fail_cleanly(tmp_path):
    registry = _registry(tmp_path)

    assert "No existe el shell" in registry.shells.read("deadbeef")["error"]
    assert registry.shells.kill("deadbeef")["status"] == "error"


def test_the_ring_buffer_keeps_the_tail_and_reports_what_it_dropped(tmp_path):
    shell = shells.Shell("id1", "eco", _DeadProcess(), time.time())
    for _ in range(1400):
        shell.append("x" * 200 + "\n")

    piece, cursor, note = shell.read_after(0)

    assert shell._size <= shells.BUFFER_CHARS
    assert shell.dropped > 0 and "descartados" in note
    assert len(piece) <= shells.TAIL_CHARS + 80
    assert cursor == len(shell.snapshot())


class _DeadProcess:
    def poll(self):
        return 0


def test_aliases_and_schema_reach_small_models(tmp_path):
    registry = _registry(tmp_path)
    names = {item["function"]["name"] for item in registry.get_tools_schema()}

    assert {"shell_output", "shell_kill", "run_command"} <= names
    assert registry.canonicalize("bash_output", {"shell_id": "ab12"})[0] == "shell_output"
    assert registry.canonicalize("get_output", {"shell_id": "ab12"})[0] == "shell_output"
    assert registry.canonicalize("kill_shell", {"shell_id": "ab12"})[0] == "shell_kill"
    run_schema = next(
        item for item in registry.get_tools_schema() if item["function"]["name"] == "run_command"
    )
    assert "background" in run_schema["function"]["parameters"]["properties"]


def test_plan_mode_hides_and_refuses_the_shell_tools(tmp_path):
    registry = _registry(tmp_path)
    registry.plan_mode = True
    names = {item["function"]["name"] for item in registry.get_tools_schema()}

    assert "shell_output" not in names and "shell_kill" not in names
    assert registry.plan_denies("shell_output") and registry.plan_denies("shell_kill")


def test_a_read_only_subagent_cannot_use_shells(tmp_path):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="groq"),
        limits=AgentLimits(),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )
    policy = PolicyEngine(settings.policy)
    blocked = _ReadOnlyRegistry(policy, settings.limits)

    assert blocked.execute("shell_kill", {"shell_id": "x"})["status"] == "denied"
    assert blocked.execute("shell_output", {"shell_id": "x"})["status"] == "denied"
    assert blocked.execute("run_command", {"command": FAST, "background": True})["status"] == "denied"


def test_launching_and_killing_ask_for_approval_but_reading_does_not(tmp_path):
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))

    read = policy.authorize("shell_output", {"shell_id": "abc"})
    start = policy.authorize("run_command", {"command": FAST, "background": True})
    kill = policy.authorize("shell_kill", {"shell_id": "abc"})

    assert read.action == "allow" and read.capability == Capability.READ
    assert start.action == "approval"
    assert kill.action == "approval"


def test_the_loop_starts_a_long_command_and_reads_it_on_the_next_step(workspace):
    """El agente real: arranca, pregunta pronto (sin salida aún) y luego la ve.

    La primera lectura llega antes de que el proceso haya escrito: eso es lo que
    pasa con un comando largo y el contrato lo dice con "(sin salida nueva)" en
    vez de fingir que el comando falló.
    """
    import json
    import re

    class IdFromTheObservation:
        def __init__(self):
            self.calls = 0
            self.cursor = 0

        def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                text = '<action>{"tool":"run_command","args":{"command":"%s","background":true}}</action>' % SPEAKS_LATE
            else:
                shell_id = re.search(r"[0-9a-f]{8}", json.dumps(messages)).group(0)
                text = '<action>{"tool":"shell_output","args":{"shell_id":"%s","cursor":%d}}</action>' % (
                    shell_id,
                    self.cursor,
                )
                if self.calls == 2:
                    time.sleep(1.3)  # lo que tardaría el modelo en volver a preguntar
            if self.calls > 2:
                text = "<final>lanzado y leído</final>"
            return LLMResult(text=text, prompt_tokens=40, completion_tokens=10, duration=0, backend="fake")

    loop, tools, _, _, _ = build_loop(ScriptedGateway([]), workspace)
    loop.gateway = IdFromTheObservation()
    loop.approval_callback = lambda preview, tool, args: True

    result = loop.start("corre el gate en segundo plano y léelo")

    tools_used = [step.get("tool") for step in result.steps]
    assert tools_used[:2] == ["run_command", "shell_output"]
    assert result.steps[0]["status"] == "started"
    assert re.search(r"[0-9a-f]{8}", result.steps[0]["observation"])
    assert result.status == "success"
    # la primera lectura fue temprana y lo dice; la del proceso terminado trae la salida
    assert "sin salida nueva" in result.steps[1]["observation"]
    shell_id = re.search(r"[0-9a-f]{8}", result.steps[0]["observation"]).group(0)
    final = _wait_done(tools, shell_id)
    assert final["estado"] == "terminado"
    assert "listo" in final["output"]
    tools.shells.close_all()


def test_the_summary_reports_the_lifecycle_and_the_jail(tmp_path):
    registry = _registry(tmp_path, command_memory_mb=256)

    assert registry.shells.summary() == []
    started = registry.execute(
        "run_command", {"command": FAST, "background": True}, approved=True
    )
    rows = registry.shells.summary()
    assert rows and rows[0]["running"] in {True, False}

    assert len(rows) == 1
    row = rows[0]
    assert row["shell_id"] == started["shell_id"] and row["pid"] == started["pid"]
    assert row["jail"] in {"job object", "rlimit"}
    assert row["estado"] in {"corriendo", "terminado"}
    assert row["caracteres"] >= 0
    registry.shells.close_all()
    assert registry.shells.summary() == []


def test_the_bridge_lists_and_stops_shells_and_hides_the_detail(monkeypatch, tmp_path):
    import importlib.util

    from types import SimpleNamespace

    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    registry = _registry(tmp_path, command_memory_mb=256)
    started = registry.execute("run_command", {"command": FAST, "background": True}, approved=True)
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(tools=SimpleNamespace(shells=registry.shells))

    listed = bridge.get_shells()
    assert listed["status"] == "success"
    assert listed["maximos"] == 4
    assert listed["shells"][0]["shell_id"] == started["shell_id"]

    killed = bridge.kill_shell(started["shell_id"])
    assert killed["status"] == "success"
    assert bridge.kill_shell("deadbeef")["status"] == "error"

    boom = object.__new__(app_module.NovaWebBridge)
    boom.orchestrator = SimpleNamespace(tools=SimpleNamespace(
        shells=SimpleNamespace(summary=lambda: (_ for _ in ()).throw(RuntimeError("ruta /secreta sk-live")),
                               kill=lambda sid: {"status": "error", "error": "No existe el shell 'x'."})
    ))
    assert boom.get_shells() == {"status": "error", "error": "No se pudieron listar los comandos."}
    assert boom.kill_shell("x") == {"status": "error", "error": "No existe el shell 'x'."}
    registry.shells.close_all()


def test_the_server_lists_and_kills_shells_over_http(tmp_path):
    import json as _json
    import threading as _threading
    import urllib.error
    import urllib.request

    from core.server.local import build_server

    registry = _registry(tmp_path, command_memory_mb=256)
    orchestrator = SimpleNamespace(tools=SimpleNamespace(shells=registry.shells))
    server, token = build_server(orchestrator, host="127.0.0.1", port=0, token="t")
    _threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]

    def call(method, path, payload=None):
        data = _json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            method=method,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return response.status, _json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, _json.loads(error.read())

    try:
        empty = call("GET", "/shells")
        assert empty[0] == 200 and empty[1]["shells"] == [] and empty[1]["maximos"] == 4

        started = registry.shells.start(FAST)
        listed = call("GET", "/shells")
        assert listed[0] == 200
        assert listed[1]["shells"][0]["shell_id"] == started["shell_id"]
        assert "jail" in listed[1]["shells"][0]

        killed = call("POST", "/shells/kill", {"shell_id": started["shell_id"]})
        assert killed[0] == 200 and killed[1]["status"] == "success"
        missing = call("POST", "/shells/kill", {"shell_id": "cafebabe"})
        assert missing[0] == 404
        assert call("POST", "/shells/kill", {"otro": 1})[0] == 404
    finally:
        server.shutdown()
        server.server_close()
        registry.shells.close_all()


def test_the_cli_reports_and_stops_background_commands(tmp_path, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings
    from fathom import render_shell_lines

    calls = []

    class WithShells:
        settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            pass

        def shells_report(self):
            calls.append("report")
            return {
                "status": "success", "vivos": 1, "maximos": 4,
                "shells": [{"shell_id": "aa11bb22", "running": True, "estado": "corriendo",
                            "segundos": 12.3, "pid": 4242, "caracteres": 880,
                            "jail": "job object", "command": "python -m pytest -q"}],
            }

        def kill_shell(self, shell_id):
            calls.append(("kill", shell_id))
            return {"status": "success", "output": "Comando terminado."}

        def shutdown(self):
            pass

    monkeypatch.setattr(nova, "Orchestrator", WithShells)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--shells"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "1 de 4 plazas en uso" in out
    assert "aa11bb22" in out and "corriendo" in out and "pid 4242" in out
    assert "en jaula" in out and "880 car" in out
    assert "--matar-shell" in out and "/parar" in out
    assert "python -m pytest -q" in out

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--shells", "--json"])
    assert nova.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["vivos"] == 1 and payload["shells"][0]["shell_id"] == "aa11bb22"

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--kill-shell", "aa11bb22"])
    assert nova.main() == 0
    assert "Comando terminado." in capsys.readouterr().out
    assert calls[0] == "report" or calls[0] == ("kill", "aa11bb22")
    assert ("kill", "aa11bb22") in calls


def test_the_cli_reports_a_failed_kill_without_a_traceback(tmp_path, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings

    class Failing:
        settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            pass

        def kill_shell(self, shell_id):
            return {"status": "error", "error": "No existe el shell 'zz'."}

        def shells_report(self):
            return {"status": "error", "error": "sin registro"}

        def shutdown(self):
            pass

    monkeypatch.setattr(nova, "Orchestrator", Failing)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--matar-shell", "zz"])
    assert nova.main() == 1
    assert "No existe el shell" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--shells"])
    assert nova.main() == 1


def test_render_shell_lines_distinguishes_vivos_de_terminados():
    from fathom import render_shell_lines

    text = "\n".join(render_shell_lines({
        "status": "success", "vivos": 1, "maximos": 4,
        "shells": [
            {"shell_id": "a1", "estado": "corriendo", "segundos": 2, "pid": 10, "caracteres": 5,
             "jail": "job object", "command": "pytest", "running": True},
            {"shell_id": "b2", "estado": "agotó su tiempo límite", "segundos": 9, "pid": 11,
             "caracteres": 0, "jail": "", "command": "otro", "running": False},
        ],
    }))
    assert "1 de 4 plazas" in text
    assert "corriendo" in text and "agotó su tiempo límite" in text
    assert "sin jaula" in text and "en jaula" in text
    assert "--matar-shell" in text

    solo_terminados = "\n".join(render_shell_lines({
        "status": "success", "vivos": 0, "maximos": 4,
        "shells": [{"shell_id": "b2", "estado": "terminado", "segundos": 1, "pid": 3, "caracteres": 1,
                    "jail": "job object", "command": "x", "running": False}],
    }))
    assert "0 de 4 plazas" in solo_terminados
    assert "--matar-shell" not in solo_terminados
