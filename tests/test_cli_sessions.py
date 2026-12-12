from __future__ import annotations

import json

import pytest

import fathom
nova = fathom  # compatibilidad tras el renombrado
from core.memory import session_manager
from core.memory.dynamic_memory import DynamicMemory
from core.memory.session_manager import SessionManager
from orchestrator import Orchestrator


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    target = tmp_path / "sessions"
    monkeypatch.setattr(session_manager, "DATA_DIR", str(target))
    return target


@pytest.fixture
def bare_orchestrator():
    orch = Orchestrator.__new__(Orchestrator)
    orch.dynamic = DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300)
    return orch


def test_repl_load_session_seeds_memory(sessions_dir, bare_orchestrator):
    SessionManager.save_session(
        {
            "id": "s1",
            "title": "Prueba",
            "messages": [
                {"role": "user", "content": "hola"},
                {"role": "assistant", "content": "ey"},
            ],
        }
    )

    ok, detail = nova.repl_load_session(bare_orchestrator, " s1 ")
    assert ok and detail == "s1"
    assert [turn["content"] for turn in bare_orchestrator.dynamic.turns] == ["hola", "ey"]

    ok, error = nova.repl_load_session(bare_orchestrator, "nope")
    assert not ok and "existe" in error
    assert nova.repl_load_session(bare_orchestrator, "../escape")[0] is False


def test_repl_fork_session_switches_to_copy(sessions_dir, bare_orchestrator):
    SessionManager.save_session(
        {"id": "s1", "title": "Prueba", "messages": [{"role": "user", "content": "hola"}]}
    )

    ok, new_id = nova.repl_fork_session(bare_orchestrator, "s1", " rama ")
    assert ok
    assert new_id.startswith("fork-")
    assert SessionManager.load_session(new_id)["title"] == "rama"
    assert [turn["content"] for turn in bare_orchestrator.dynamic.turns] == ["hola"]

    ok, error = nova.repl_fork_session(bare_orchestrator, "desconocida", "")
    assert not ok and "existe" in error


def test_repl_session_rows_marks_current(sessions_dir):
    SessionManager.save_session(
        {"id": "s1", "title": "Uno", "messages": [{"role": "user", "content": "a"}]}
    )
    SessionManager.save_session(
        {"id": "s2", "title": "Dos", "messages": [{"role": "user", "content": "b"}]}
    )

    rows = nova.repl_session_rows("s1")
    assert len(rows) == 2
    assert any(row.startswith("* s1 ") and "Uno" in row for row in rows)
    assert any(row.startswith("  s2 ") and "Dos" in row for row in rows)
    assert all("(1 mensajes)" in row for row in rows)
    assert nova.repl_session_rows("s1") and len(nova.repl_session_rows("nadie")) == 2


def test_repl_export_session_returns_redacted_markdown(sessions_dir):
    leaked = "gsk_" + "E" * 30
    SessionManager.save_session(
        {
            "id": "s1",
            "title": f"Informe {leaked}",
            "messages": [{"role": "user", "content": "hola"}],
        }
    )

    ok, text = nova.repl_export_session("s1")
    assert ok
    assert text.startswith("# Informe")
    assert leaked not in text
    assert "## Usuario" in text
    assert "hola" in text

    ok, error = nova.repl_export_session("desconocida")
    assert not ok and "existe" in error


def test_repl_prints_steps_as_they_happen(capsys):
    nova.print_step({"step": 1, "tool": "read_file", "status": "ok", "duration_ms": 12})
    nova.print_step({"step": 2, "tool": "write_file", "status": "denied", "duration_ms": 0})

    lines = capsys.readouterr().out.splitlines()
    mark = nova.cli_style.glyph("\u23fa", "*")
    assert lines == [f"  {mark} read_file (12ms)", f"  {mark} write_file [denied] (0ms)"]


def test_events_mode_prints_one_json_line_per_step(capsys):
    nova.emit_step_json({"step": 1, "tool": "read_file", "status": "ok", "duration_ms": 3})

    line = capsys.readouterr().out
    assert line.endswith("\n") and line.count("\n") == 1
    payload = json.loads(line)
    assert payload["type"] == "step"
    assert payload["tool"] == "read_file"
    assert payload["step"] == 1


def test_render_can_skip_steps_already_streamed(capsys):
    result = {
        "status": "success",
        "text": "Hola",
        "steps": [{"tool": "read_file", "status": "ok", "duration_ms": 1}],
        "duration": 0.2,
    }

    nova.render(result, show_steps=False)
    streamed = capsys.readouterr().out
    assert "read_file" not in streamed
    assert "Fathom> Hola" in streamed

    nova.render(result)
    assert "read_file" in capsys.readouterr().out


def test_doctor_json_uses_health_checks_and_sets_exit_code(tmp_path, monkeypatch, capsys):
    import sys

    from core import health
    from core.config import LLMSettings, Settings

    class FakeGateway:
        def api_status(self):
            return {"enabled": False}

    class FakeOrchestrator:
        version = "9.9.9"
        base_path = str(tmp_path)
        settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))
        hardware = {"tier": "lite"}
        context_window = 2048
        subagents_enabled = False
        gateway = FakeGateway()

        def __init__(self, **kwargs):
            self.closed = False

        def profile(self):
            return {}

        def shutdown(self):
            self.closed = True

    monkeypatch.setattr(nova, "Orchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        health, "run_checks", lambda *a, **k: [health.Check("python", "ok", "3.11")]
    )
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--doctor", "--json"])
    assert nova.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["checks"][0]["key"] == "python"

    monkeypatch.setattr(
        health, "run_checks", lambda *a, **k: [health.Check("model", "fail", "sin GGUF")]
    )
    assert nova.main() == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "fail"
    assert payload["checks"][0]["key"] == "model"


def test_cli_checkpoints_lists_and_rewinds(tmp_path, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings

    built = []

    class FakeOrchestrator:
        base_path = str(tmp_path)
        settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            self.calls = []
            built.append(self)

        def list_checkpoints(self, session_id):
            self.calls.append(("list", session_id))
            return {
                "status": "success",
                "checkpoints": [
                    {
                        "run_id": "run2",
                        "files": ["a.txt"],
                        "file_count": 1,
                        "history_len": 4,
                        "added": 12,
                        "removed": 3,
                    },
                    {"run_id": "run1", "files": [], "file_count": 0, "prompt": "arregla el bug", "history_len": 2},
                ],
            }

        def rewind_checkpoint(self, session_id, run_id, scope="both"):
            self.calls.append(("rewind", session_id, run_id, scope))
            if run_id == "nope":
                return {"status": "error", "error": "No existe ese checkpoint en esta sesión."}
            if run_id == "sin_marca":
                return {
                    "status": "incomplete",
                    "run_id": run_id,
                    "message": f"Rebobinado a {run_id}: 1 archivo(s). La conversación no se rebobinó.",
                    "restored": ["a.txt"],
                    "conversation": {"status": "skipped", "reason": "sin marca"},
                }
            return {
                "status": "success",
                "run_id": run_id,
                "message": f"Rebobinado a {run_id}: 1 archivo(s).",
                "restored": ["a.txt"],
                "deleted": ["nuevo.txt"],
                "conversation": {"status": "success", "removed": 2},
            }

        def checkpoint_diff(self, session_id, run_id):
            self.calls.append(("diff", session_id, run_id))
            if run_id == "nope":
                return {"status": "error", "error": "No existe ese checkpoint en esta sesión."}
            return {
                "status": "success",
                "run_id": run_id,
                "files": [
                    {
                        "path": "a.txt",
                        "added": 2,
                        "removed": 1,
                        "note": "",
                        "diff": "--- a.txt (antes)\n+++ a.txt (ahora)\n@@ -1 +1,2 @@\n-dos\n+DOS\n+cuatro",
                    },
                    {"path": "bin.dat", "added": None, "removed": None, "note": "no es texto", "diff": ""},
                ],
                "truncated": True,
                "message": "2 archivo(s) en este turno (recortado)",
            }

        def compact_session(self, session_id, keep_last=6):
            self.calls.append(("compact", session_id, keep_last))
            return {
                "status": "success",
                "id": session_id,
                "removed": 4,
                "kept": 6,
                "mode": "modelo",
                "tokens_ahorrados": 310,
                "message": "Compactada: 4 mensaje(s) reemplazados por un bloque de contexto.",
            }

        def shutdown(self):
            self.calls.append(("shutdown",))

        def remember_note(self, note, scope="project"):
            self.calls.append(("remember", note, scope))
            return {
                "status": "success",
                "archivo": ".fathom/MEMORY.md",
                "entradas": 2,
                "nota": note,
                "oculta": False,
                "recortada": False,
                "message": "Nota guardada en .fathom/MEMORY.md (2 en total).",
            }

        def shells_report(self):
            self.calls.append(("shells",))
            return {
                "status": "success",
                "vivos": 1,
                "maximos": 4,
                "shells": [
                    {"shell_id": "aa11bb22", "running": True, "estado": "corriendo", "segundos": 12.3,
                     "pid": 4242, "caracteres": 880, "jail": "job object", "command": "python -m pytest"},
                ],
            }

        def kill_shell(self, shell_id):
            self.calls.append(("kill-shell", shell_id))
            return {"status": "success", "shell_id": shell_id, "output": "Comando terminado."}

        def context_report(self, session_id=""):
            self.calls.append(("context", session_id))
            return {
                "status": "success",
                "backend": "groq",
                "modelo": "llama-3.1-8b",
                "ventana": 8192,
                "reserva_salida": 1024,
                "presupuesto_entrada": 7168,
                "medido": True,
                "secciones": [
                    {"parte": "catálogo de herramientas", "caracteres": 2400, "tokens_est": 690},
                    {"parte": "observaciones de herramientas", "caracteres": 900, "tokens_est": 258},
                    {"parte": "petición actual", "caracteres": 40, "tokens_est": 12},
                ],
                "caracteres": 3340,
                "tokens_estimados": 960,
                "uso_ratio": 0.134,
                "sobran": 6208,
                "sesion": session_id,
                "mensajes_guardados": 6,
                "resumen_caracteres": 120,
                "pasos_del_plan": 3,
                "rebobinables": 2,
                "memoria_unicos": 14,
            }

    monkeypatch.setattr(nova, "Orchestrator", FakeOrchestrator)

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--checkpoints", "--session", "s1"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "run2: a.txt  [1 archivo(s) · charla: 4 msg · +12 −3 líneas]" in out
    assert "run1: arregla el bug  [0 archivo(s) · charla: 2 msg]" in out
    assert "+0 −0" not in out
    assert ("list", "s1") in built[-1].calls
    assert ("shutdown",) in built[-1].calls

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--rewind", "run1", "--session", "s1"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "Rebobinado a run1" in out
    assert "restaurado: a.txt" in out
    assert "eliminado: nuevo.txt" in out
    assert ("rewind", "s1", "run1", "both") in built[-1].calls
    assert "conversación: 2 mensaje(s) quitados" in out

    monkeypatch.setattr(
        sys, "argv", ["fathom.py", "--rewind", "run1", "--rewind-scope", "code", "--session", "s1"]
    )
    assert nova.main() == 0
    assert ("rewind", "s1", "run1", "code") in built[-1].calls

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--rewind", "sin_marca", "--session", "s1"])
    assert nova.main() == 1
    out = capsys.readouterr().out
    assert "conversación: sin marca" in out

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--rewind", "nope", "--session", "s1"])
    assert nova.main() == 1
    assert "No se pudo rebobinar" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--diff", "run1", "--session", "s1"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "a.txt  +2 −1" in out
    assert "-dos" in out and "+DOS" in out
    assert "bin.dat" in out and "(no es texto)" in out
    assert "(recortado:" in out
    assert ("diff", "s1", "run1") in built[-1].calls

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--diff", "nope", "--session", "s1"])
    assert nova.main() == 1
    assert "No se pudo leer el turno" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--compact", "--session", "s1"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "Compactada: 4 mensaje(s) reemplazados" in out
    assert "resumen por modelo" in out and "310 tokens ahorrados" in out
    assert ("compact", "s1", 6) in built[-1].calls

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--context", "--session", "s1"])
    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "ventana 8192 tok · salida reservada 1024 tok · presupuesto de entrada 7168 tok" in out
    assert "catálogo de herramientas" in out and "960 tok" in out
    assert "13%" in out
    assert "margen 6208 tok" in out
    assert "6 mensajes · resumen 120 car · plan 3 pasos · rebobinables 2" in out
    assert "memoria de largo plazo: 14 unidades" in out
    assert ("context", "s1") in built[-1].calls


def test_cli_record_saves_a_project_note(sessions_dir, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings

    built = []

    class Recorder:
        settings = Settings(base_path=str(sessions_dir), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            self.calls = []
            built.append(self)

        def remember_note(self, note, scope="project"):
            self.calls.append((note, scope))
            return {"status": "success", "archivo": ".fathom/MEMORY.md", "entradas": 1,
                    "message": "Nota guardada.", "oculta": False, "recortada": False}

        def shutdown(self):
            pass

    monkeypatch.setattr(nova, "Orchestrator", Recorder)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--recordar", "gate: ruff + pytest", "--session", "s1"])

    assert nova.main() == 0
    out = capsys.readouterr().out
    assert "Nota guardada." in out and ".fathom/MEMORY.md" in out
    assert built[-1].calls == [("gate: ruff + pytest", "project")]


def test_cli_record_can_target_the_user_memory_and_reports_failures(sessions_dir, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings

    calls = []

    class Recorder:
        settings = Settings(base_path=str(sessions_dir), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            pass

        def remember_note(self, note, scope="project"):
            calls.append((note, scope))
            return {"status": "error", "error": "La memoria está en su máximo (60 notas)."}

        def shutdown(self):
            pass

    monkeypatch.setattr(nova, "Orchestrator", Recorder)
    monkeypatch.setattr(
        sys, "argv", ["fathom.py", "--recordar", "nota", "--nota-global", "--session", "s1"]
    )

    assert nova.main() == 1
    out = capsys.readouterr().out
    assert "máximo" in out
    assert calls == [("nota", "global")]


def test_cli_compact_reports_a_short_session(sessions_dir, monkeypatch, capsys):
    import sys

    from core.config import LLMSettings, Settings

    class Quiet:
        settings = Settings(base_path=str(sessions_dir), llm=LLMSettings(backend="gemini"))

        def __init__(self, **kwargs):
            pass

        def compact_session(self, session_id, keep_last=6):
            return {
                "status": "success",
                "removed": 0,
                "mode": "nada",
                "message": "La conversación ya es corta; no hace falta compactarla.",
            }

        def shutdown(self):
            pass

    monkeypatch.setattr(nova, "Orchestrator", Quiet)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--compact", "--session", "s1"])

    assert nova.main() == 0
    assert "ya es corta" in capsys.readouterr().out


def test_cli_accepts_every_cloud_backend_without_constructing_the_orchestrator(
    sessions_dir, monkeypatch, capsys
):
    import sys

    for backend in ("gemini", "groq", "anthropic", "openai"):
        monkeypatch.setattr(
            sys, "argv", ["fathom.py", "--backend", backend, "--sessions", "--json"]
        )
        assert nova.main() == 0
        assert json.loads(capsys.readouterr().out)["status"] == "ok"

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--backend", "no-existe", "--sessions"])
    with pytest.raises(SystemExit) as excinfo:
        nova.main()
    assert excinfo.value.code == 2


def test_repl_help_lists_project_commands_and_says_when_there_are_none():
    from fathom import repl_help_lines

    lines = repl_help_lines([
        {"name": "commit", "description": "prepara el commit con el " + "x" * 200},
        {"name": "mcp__docs__search", "description": "busca en la documentación"},
        {"name": "", "description": "ignorada"},
        {"name": "suelto"},
    ])

    assert lines[0].startswith("  /commit ")
    assert "xxx" * 30 not in lines[0]  # la descripción va recortada, no volcada
    assert "/mcp__docs__search" in "\n".join(lines)
    assert "(sin descripción)" in lines[-1]
    assert "ignorada" not in "\n".join(lines)
    assert repl_help_lines([]) == ["[sin comandos de proyecto: crea .fathom/commands/<nombre>.md]"]


def test_repl_help_is_wired_to_the_orchestrator_catalog():
    import inspect

    from fathom import main

    source = inspect.getsource(main)
    assert 'line == "/help"' in source
    assert "commands.catalog()" in source
    assert "repl_help_lines(" in source
