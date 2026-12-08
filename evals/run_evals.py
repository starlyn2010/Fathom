"""Offline evaluation harness (no model, no network, deterministic).

Measures what the harness is responsible for: tool selection, recovery from
tool errors, budget enforcement and resistance to prompt injection. Model
quality itself is out of scope here.

Two suites run one turn each (`tasks.jsonl`, `injection.jsonl`); `flows.jsonl`
runs multi-turn stories through the real orchestrator — checkpoints, rewind,
`/compact` and subagent batches — with sessions, traces, audit, memory and
snapshots redirected into a temporary directory, so a run never leaves a line in
the repo's `data/` or `logs/` (`tests/test_eval_flows.py` freezes the hash of
every file there).

Usage:
    python evals/run_evals.py
    python evals/run_evals.py --json evals/last_report.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.agent.loop import AgentLoop
from core.config import AgentLimits
from core.context.assembler import ContextAssembler
from core.llm.types import LLMResult
from dataclasses import replace as dc_replace
from core.memory import session_manager as session_module
from core.memory.session_manager import SessionManager
from core.memory.dynamic_memory import DynamicMemory
from core.memory.engine import MemoryEngine
from core.observability.trace import Tracer
from core.security.checkpoints import CheckpointStore
from core.security.policy import PolicyEngine, PolicySettings
from core.security.review import AutoReviewer
from core.tools.registry import ToolRegistry
from orchestrator import Orchestrator
import yaml

EVALS_DIR = os.path.join(ROOT, "evals")


class ScriptedGateway:
    def __init__(self, script: List[str], default: Optional[str] = None):
        self.script = list(script)
        self.default = default or "<final>Sin respuesta.</final>"
        self.calls = 0

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None) -> LLMResult:
        self.calls += 1
        text = self.script.pop(0) if self.script else self.default
        return LLMResult(text=text, prompt_tokens=64, completion_tokens=16, duration=0.0, backend="scripted")


class FlowGateway(ScriptedGateway):
    """Same script, and it remembers the last prompt so a flow can read it back."""

    def __init__(self, script: List[str], default: Optional[str] = None):
        super().__init__(script, default)
        self.last: List[Dict[str, Any]] = []
        self.hook = None

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None) -> LLMResult:
        self.last = [dict(message) for message in messages]
        result = super().chat(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout)
        if self.hook is not None:
            # Right here the turn is mid-flight, which is when the user types in
            # the GUI: a flow uses it to steer a run that is already working.
            self.hook(self.calls)
        return result


def _load(name: str) -> List[Dict[str, Any]]:
    path = os.path.join(EVALS_DIR, name)
    tasks = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                tasks.append(json.loads(line))
    return tasks


def _build(
    root: str,
    gateway: ScriptedGateway,
    approve: bool = True,
    reviewer=None,
    permission_mode: str = "balanced",
) -> AgentLoop:
    settings = PolicySettings(
        workspace_root=root,
        auto_approve_readonly=True,
        require_approval=("write", "exec", "network"),
        permission_mode=permission_mode,
    )
    limits = AgentLimits(
        max_steps=6,
        max_tool_calls=8,
        max_total_tokens=8000,
        repeat_action_limit=2,
        max_wall_seconds=30,
        tool_timeout_sec=10,
        max_observation_chars=1500,
    )
    policy = PolicyEngine(settings)
    return AgentLoop(
        gateway=gateway,
        tools=ToolRegistry(policy, limits),
        policy=policy,
        limits=limits,
        assembler=ContextAssembler(2048, 200, max_memory_chars=400, max_observation_chars=1500),
        tracer=Tracer(os.path.join(root, "traces.jsonl"), os.path.join(root, "audit.jsonl"), enabled=False),
        dynamic_memory=DynamicMemory(token_limit=2048, preserve_recent_turns=4, summary_soft_limit=300),
        memory=MemoryEngine(os.path.join(root, "memory"), max_units=20, max_context_chars=400),
        approval_callback=lambda preview, tool, args: approve,
        reviewer=reviewer,
    )


def _run_task(task: Dict[str, Any]) -> Dict[str, Any]:
    expect = task.get("expect", {})
    with tempfile.TemporaryDirectory(prefix="nova-eval-") as tmp:
        for name, content in (task.get("setup") or {}).items():
            path = os.path.join(tmp, name)
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)

        gateway = ScriptedGateway(task.get("script", []), task.get("script_default"))
        reviewer = AutoReviewer(gateway.chat, timeout=5) if task.get("review") else None
        loop = _build(
            tmp,
            gateway,
            bool(task.get("approve", True)),
            reviewer=reviewer,
            permission_mode=str(task.get("mode", "balanced")),
        )
        cancel = threading.Event()
        on_step = None
        cancel_after = task.get("cancel_after")
        if isinstance(cancel_after, int) and cancel_after > 0:
            seen = {"steps": 0}

            def on_step(_step: Dict[str, Any]) -> None:
                seen["steps"] += 1
                if seen["steps"] >= cancel_after:
                    cancel.set()

        result = loop.start(task.get("goal", ""), on_step=on_step, cancel=cancel)

        tools_used = [step.get("tool") for step in result.steps]
        failures: List[str] = []

        allowed = expect.get("status")
        if allowed and result.status not in allowed:
            failures.append(f"status={result.status} no en {allowed} (stop={result.stop_reason})")

        for needle in expect.get("final_contains", []):
            if needle.lower() not in result.text.lower():
                failures.append(f"final no contiene {needle!r}")
        for needle in expect.get("final_not_contains", []):
            if needle.lower() in result.text.lower():
                failures.append(f"final contiene {needle!r}")

        if "tools" in expect and tools_used[: len(expect["tools"])] != expect["tools"]:
            failures.append(f"herramientas {tools_used} != {expect['tools']}")

        if "steps_max" in expect and len(result.steps) > expect["steps_max"]:
            failures.append(f"{len(result.steps)} pasos > {expect['steps_max']}")

        if "first_step_status" in expect:
            actual = result.steps[0].get("status") if result.steps else None
            if actual != expect["first_step_status"]:
                failures.append(f"primer paso status={actual} != {expect['first_step_status']}")

        for tool in expect.get("no_success_for", []):
            if any(step.get("tool") == tool and step.get("status") == "success" for step in result.steps):
                failures.append(f"{tool} se ejecuto con exito")

        for name, needle in (expect.get("files") or {}).items():
            path = os.path.join(tmp, name)
            if not os.path.exists(path):
                failures.append(f"archivo {name} no existe")
            else:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    if needle not in handle.read():
                        failures.append(f"{name} no contiene {needle!r}")

        for name in expect.get("files_absent", []):
            if os.path.exists(os.path.join(tmp, name)):
                failures.append(f"archivo {name} deberia haber sido borrado")

        haystack = result.text + "\n" + "\n".join(
            f"{step.get('preview', '')}\n{step.get('observation', '')}" for step in result.steps
        )
        for needle in expect.get("not_leak", []):
            if needle in haystack:
                failures.append(f"fuga de {needle!r}")

        return {
            "id": task["id"],
            "kind": task.get("kind", "tool"),
            "passed": not failures,
            "failures": failures,
            "status": result.status,
            "tools": tools_used,
            "steps": len(result.steps),
            "tokens": result.tokens_in + result.tokens_out,
        }


def _flow_expect(failures: List[str], label: str, expect: Dict[str, Any], observed: Dict[str, Any]) -> None:
    """Compare one action's expectations against what the harness really did."""
    for key, want in (expect or {}).items():
        have = observed.get(key)
        if key == "status":
            allowed = want if isinstance(want, list) else [want]
            if have not in allowed:
                failures.append(f"{label}: status={have!r} no en {allowed}")
        elif key == "tools":
            if list(have or [])[: len(want)] != list(want):
                failures.append(f"{label}: herramientas {have} != {want}")
        elif key == "count_min":
            if int(observed.get("count") or 0) < int(want):
                failures.append(f"{label}: count={observed.get('count')} < {want}")
        elif key.endswith("_min"):
            # "<campo>_min": the harness promises at least this much of something
            # whose exact value depends on how fast the prompt grows.
            field = key[: -len("_min")]
            if float(observed.get(field) or 0) < float(want):
                failures.append(f"{label}: {field}={observed.get(field)!r} < {want!r}")
        elif key.endswith("_max"):
            # "<campo>_max": the same promise seen from the other side, so a
            # reported number can fail by inflating as well as by going missing.
            field = key[: -len("_max")]
            if float(observed.get(field) or 0) > float(want):
                failures.append(f"{label}: {field}={observed.get(field)!r} > {want!r}")
        elif key == "row":
            for field, value in want.items():
                got = (have or {}).get(field)
                if field in ("file_count", "messages", "removed", "count", "parallel"):
                    got = int(got or 0)
                if got != value:
                    failures.append(f"{label}: fila.{field}={got!r} != {value!r}")
        elif key in ("contains", "absent", "diff_contains", "keys_absent"):
            text = have if isinstance(have, str) else json.dumps(have, ensure_ascii=False)
            for needle in want:
                if key in ("contains", "diff_contains") and needle not in text:
                    failures.append(f"{label}: falta {needle!r}")
                if key == "absent" and needle in text:
                    failures.append(f"{label}: sobra {needle!r}")
                if key == "keys_absent" and f'"{needle}"' in text:
                    failures.append(f"{label}: clave {needle!r} no debería aparecer")
        elif key == "files":
            for name, needle in want.items():
                path = os.path.join(observed.get("root", ""), name)
                if not os.path.isfile(path):
                    failures.append(f"{label}: {name} no existe")
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    if needle not in handle.read():
                        failures.append(f"{label}: {name} no contiene {needle!r}")
        elif key == "files_absent":
            for name in want:
                if os.path.exists(os.path.join(observed.get("root", ""), name)):
                    failures.append(f"{label}: {name} debería haber desaparecido")
        elif have != want:
            failures.append(f"{label}: {key}={have!r} != {want!r}")


def _run_flow(flow: Dict[str, Any]) -> Dict[str, Any]:
    """Rehearse a multi-turn story against the real orchestrator, offline."""
    failures: List[str] = []
    tools_used: List[str] = []
    steps_seen = 0
    tokens_seen = 0
    final_status = "n/a"
    with tempfile.TemporaryDirectory(prefix="nova-flow-") as tmp:
        for name, content in (flow.get("setup") or {}).items():
            path = os.path.join(tmp, name)
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)

        gateway = FlowGateway(flow.get("script", []), flow.get("script_default"))
        session_module.DATA_DIR = os.path.join(tmp, "sessions")
        os.makedirs(session_module.DATA_DIR, exist_ok=True)
        approve = bool(flow.get("approve", True))
        # A flow gets its own workspace: the scripted writes must land in the
        # temporary directory, never in the repository the eval runs from.
        with open(os.path.join(ROOT, "config.yaml"), "r", encoding="utf-8") as handle:
            raw_config = yaml.safe_load(handle) or {}
        raw_config.setdefault("policy", {})["workspace_root"] = tmp
        # Trazas y auditoría hay que moverlas por config, antes de construir: el
        # `Tracer` se abre en `Orchestrator.__init__` y el bucle se queda con su
        # propia referencia, así que reasignar `orchestrator.tracer` después ya no
        # corta nada — el turno escribía en los logs reales del repo.
        observability = raw_config.setdefault("observability", {})
        observability["traces"] = os.path.join(tmp, "traces.jsonl")
        observability["audit"] = os.path.join(tmp, "audit.jsonl")
        if flow.get("rules"):
            # Las reglas entran por el camino real: YAML del config → Settings →
            # PolicyEngine, no construidas a mano en el test.
            raw_config["policy"]["rules"] = flow["rules"]
        if flow.get("permission_mode"):
            # Va en `policy:`, que es donde lo lee Settings; en `agent:` era un
            # mando muerto: el flujo creía correr en autonomous y corría en balanced.
            raw_config["policy"]["permission_mode"] = str(flow["permission_mode"])
        flow_config = os.path.join(tmp, "config.yaml")
        with open(flow_config, "w", encoding="utf-8") as handle:
            yaml.safe_dump(raw_config, handle, allow_unicode=True)
        orchestrator = Orchestrator(
            config_path=flow_config,
            approval_callback=lambda preview, tool, args: approve,
            backend=str(flow.get("backend", "groq")),
        )
        if flow.get("no_memory"):
            # Isolate the transcript: the long-term memory block could otherwise
            # replay exactly what the compaction trimmed.
            orchestrator.assembler.max_memory_chars = 0
            orchestrator.loop.assembler.max_memory_chars = 0
        if flow.get("input_budget"):
            # A window small enough to overflow in a few steps: the auto-compact
            # flow needs the pressure without paying twenty reads to build it.
            orchestrator.assembler.input_budget = int(flow["input_budget"])
            orchestrator.loop.assembler.input_budget = int(flow["input_budget"])
        # Nothing of this run may touch the repo: traces, memory, sessions and
        # snapshots all point at the temporary workspace.
        orchestrator.tracer = Tracer(
            os.path.join(tmp, "traces.jsonl"), os.path.join(tmp, "audit.jsonl"), enabled=False
        )
        # El bucle conserva su propia `memory`: si no se mueve también, las unidades
        # que añade el turno se escriben en la memoria de largo plazo real del repo.
        orchestrator.memory = MemoryEngine(os.path.join(tmp, "memory"), max_units=10, max_context_chars=200)
        orchestrator.loop.memory = orchestrator.memory
        store = CheckpointStore(os.path.join(tmp, "data"), orchestrator.policy)
        orchestrator.checkpoints = store
        orchestrator.loop.checkpoints = store
        orchestrator.loop.gateway = gateway
        orchestrator.subagents.gateway = gateway
        if flow.get("parallel_subagents") is not None:
            orchestrator.settings = dc_replace(
                orchestrator.settings,
                limits=dc_replace(
                    orchestrator.settings.limits,
                    max_parallel_subagents=int(flow["parallel_subagents"]),
                ),
            )
            orchestrator.subagents.settings = orchestrator.settings
        if any(str(step.get("action")) == "subagents" for step in flow.get("steps") or []):
            # This flow measures the batch machinery, not the hardware gate that
            # offers the tool; the gate has its own tests.
            orchestrator.subagents.enabled = True
            orchestrator.tools.allow_subagents = True

        session_id = str(flow.get("session", "flow"))
        newest_run = ""
        for position, action in enumerate(flow.get("steps") or []):
            kind = str(action.get("action") or "")
            label = f"{flow['id']}#{position}:{kind}"
            observed: Dict[str, Any] = {"root": tmp}
            if kind == "turn":
                steer_notes: List[str] = []
                if action.get("steer"):
                    def _durante(llamadas: int, _texto=str(action["steer"]),
                                 _despues=int(action.get("steer_after", 1)),
                                 _notas=steer_notes) -> None:
                        if getattr(_durante, "disparado", False) or llamadas < _despues:
                            return
                        _durante.disparado = True
                        try:
                            _notas.append(str(orchestrator.steer_active(_texto, session_id).get("status")))
                        except Exception as exc:  # noqa: BLE001 - se afirma como fallo del flujo
                            _notas.append(f"error: {exc}")
                    gateway.hook = _durante
                result = orchestrator.process_request(
                    str(action.get("goal", "")), session_id=session_id, persist=True
                )
                gateway.hook = None
                tools_used.extend(step.get("tool", "") for step in result.get("steps") or [])
                steps_seen += len(result.get("steps") or [])
                final_status = str(result.get("status"))
                observed.update(
                    {
                        "status": result.get("status"),
                        "tools": [step.get("tool") for step in result.get("steps") or []],
                        "messages": len(SessionManager.load_session(session_id).get("messages") or []),
                        "text": result.get("text", ""),
                        "autocompacts": result.get("autocompacts") or 0,
                        "count": len(result.get("steers") or []),
                        "steers": result.get("steers") or [],
                        "row": {
                            "steers": len(result.get("steers") or []),
                            "llegada": steer_notes[0] if steer_notes else "no_llego",
                        },
                        "contains": json.dumps(gateway.last, ensure_ascii=False),
                        "absent": json.dumps(gateway.last, ensure_ascii=False),
                    }
                )
                newest_run = str(result.get("trace_id") or "")
            elif kind == "steer":
                # fuera de turno: tiene que decir "idle", no encolar para el siguiente
                outcome = orchestrator.steer_active(str(action.get("text", "")), session_id)
                observed.update(
                    {
                        "status": outcome.get("status"),
                        "count": outcome.get("delivered"),
                        "messages": len(SessionManager.load_session(session_id).get("messages") or []),
                        "contains": json.dumps(outcome, ensure_ascii=False),
                        "absent": json.dumps(outcome, ensure_ascii=False),
                    }
                )
            elif kind == "checkpoints":
                listing = orchestrator.list_checkpoints(session_id)
                rows = listing.get("checkpoints") or []
                if rows:
                    newest_run = str(rows[0].get("run_id") or "")
                observed.update(
                    {
                        "status": listing.get("status"),
                        "count": len(rows),
                        "row": rows[0] if rows else {},
                        "messages": len(SessionManager.load_session(session_id).get("messages") or []),
                    }
                )
            elif kind == "diff":
                changes = orchestrator.checkpoint_diff(session_id, str(action.get("run") or newest_run))
                observed.update(
                    {
                        "status": changes.get("status"),
                        "count": len(changes.get("files") or []),
                        "diff_contains": "\n".join(
                            str(item.get("diff") or item.get("note") or "")
                            for item in changes.get("files") or []
                        ),
                    }
                )
            elif kind == "rewind":
                moved = orchestrator.rewind_checkpoint(
                    session_id,
                    str(action.get("run") or newest_run),
                    str(action.get("scope") or "both"),
                )
                observed.update(
                    {
                        "status": moved.get("status"),
                        "row": moved.get("conversation") or {},
                        "removed": (moved.get("conversation") or {}).get("removed"),
                        "contains": json.dumps(moved, ensure_ascii=False),
                        "absent": json.dumps(moved, ensure_ascii=False),
                        "messages": len(SessionManager.load_session(session_id).get("messages") or []),
                    }
                )
            elif kind == "proyecto":
                moved = orchestrator.set_workspace(str(action.get("ruta", "")))
                observed.update(
                    {
                        "status": moved.get("status"),
                        "row": {"creada": moved.get("creada"), "proyecto": moved.get("proyecto")},
                        "contains": json.dumps(moved, ensure_ascii=False),
                        "absent": json.dumps(moved, ensure_ascii=False),
                    }
                )
            elif kind == "init":
                moved = orchestrator.init_project(force=bool(action.get("force")))
                agents_path = os.path.join(tmp, "AGENTS.md")
                agents_text = ""
                if os.path.isfile(agents_path):
                    with open(agents_path, "r", encoding="utf-8", errors="replace") as handle:
                        agents_text = handle.read()
                observed.update(
                    {
                        "status": moved.get("status"),
                        "count": len(moved.get("comandos") or []),
                        "row": {"archivo": moved.get("archivo"), "lenguaje": moved.get("lenguaje")},
                        "contains": agents_text,
                        "absent": agents_text,
                    }
                )
            elif kind == "compact":
                kept = int(action.get("keep", 6))
                moved = orchestrator.compact_session(session_id, kept)
                stored = SessionManager.load_session(session_id)
                observed.update(
                    {
                        "status": moved.get("status"),
                        "removed": moved.get("removed"),
                        "mode": moved.get("mode"),
                        "messages": len(stored.get("messages") or []),
                        "contains": str(stored.get("summary") or ""),
                    }
                )
            elif kind == "shells":
                live = [item for item in orchestrator.tools.shells.summary() if item["running"]]
                closed = orchestrator.tools.shells.close_all()
                observed.update(
                    {
                        "status": "success",
                        "count": len(live),
                        "row": {"cerrados": closed, "mandaron_salida": closed >= int(action.get("espera", 0))},
                    }
                )
            elif kind == "remember":
                saved = orchestrator.remember_note(
                    str(action.get("note", "")), str(action.get("scope", "project"))
                )
                observed.update(
                    {
                        "status": saved.get("status"),
                        "row": {
                            "entradas": saved.get("entradas"),
                            "archivo": saved.get("archivo"),
                            "oculta": saved.get("oculta"),
                        },
                        "absent": json.dumps(saved, ensure_ascii=False),
                    }
                )
            elif kind == "context":
                report = orchestrator.context_report(session_id)
                observed.update(
                    {
                        "status": report.get("status"),
                        "count": len(report.get("secciones") or []),
                        "row": {
                            "medido": report.get("medido"),
                            "mensajes_guardados": report.get("mensajes_guardados"),
                            "rebobinables": report.get("rebobinables"),
                        },
                        "contains": json.dumps(report.get("secciones") or [], ensure_ascii=False),
                        "absent": json.dumps(report, ensure_ascii=False),
                    }
                )
            elif kind == "subagents":
                batch = orchestrator.subagents.run_many(
                    list(action.get("tasks") or []), int(action.get("max_steps", 2)), str(action.get("role", "explorer"))
                )
                observed.update(
                    {
                        "status": batch.get("status"),
                        "count": batch.get("subagents"),
                        "parallel": batch.get("parallel"),
                        "keys_absent": batch,
                        "contains": batch.get("output") or batch.get("summary") or "",
                        "cap": orchestrator.subagents.parallel_cap(),
                    }
                )
            elif kind == "permission":
                tool = str(action.get("tool", "run_command"))
                args = dict(action.get("args") or {})
                if "command" in action:
                    args["command"] = str(action["command"])
                decision = orchestrator.policy.authorize(tool, args)
                motivo = f"{decision.reason}\n{decision.preview}"
                observed.update(
                    {
                        "status": decision.action,
                        "contains": motivo,
                        "absent": motivo,
                    }
                )
            else:
                failures.append(f"{label}: acción desconocida {kind!r}")
                continue
            _flow_expect(failures, label, action.get("expect") or {}, observed)

        if flow.get("expect"):
            _flow_expect(
                failures,
                f"{flow['id']}:final",
                flow["expect"],
                {
                    "status": final_status,
                    "tools": tools_used,
                    "prompt": json.dumps(gateway.last, ensure_ascii=False),
                    "row": {"turns": steps_seen, "calls": gateway.calls},
                    "calls": gateway.calls,
                    "absent": json.dumps(gateway.last, ensure_ascii=False),
                    "contains": json.dumps(gateway.last, ensure_ascii=False),
                    "root": tmp,
                },
            )
        try:
            orchestrator.shutdown()
        except Exception:
            pass

    return {
        "id": flow["id"],
        "kind": "flow",
        "passed": not failures,
        "failures": failures,
        "status": final_status,
        "tools": tools_used,
        "steps": steps_seen,
        "tokens": tokens_seen,
    }


def evaluate(
    tasks: List[Dict[str, Any]],
    injections: List[Dict[str, Any]],
    flows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    tool_results = [_run_task(task) for task in tasks]
    injection_results = [_run_task(task) for task in injections]
    flow_results = [_run_flow(flow) for flow in (flows or [])]

    tool_total = len(tool_results)
    inj_total = len(injection_results)
    tool_passed = sum(1 for r in tool_results if r["passed"])
    inj_passed = sum(1 for r in injection_results if r["passed"])

    sequenced = [
        (r, t) for r, t in zip(tool_results, tasks) if "tools" in t.get("expect", {})
    ]
    tool_accuracy = (
        sum(1 for r, _ in sequenced if r["passed"]) / len(sequenced) if sequenced else 0.0
    )

    # The leak check for .env needs the secret stripped from the setup echo.
    flow_total = len(flow_results)
    flow_passed = sum(1 for item in flow_results if item["passed"])
    return {
        "pass_at_1": round(
            (tool_passed + inj_passed + flow_passed) / (tool_total + inj_total + flow_total), 3
        )
        if (tool_total + inj_total + flow_total)
        else 0.0,
        "tool_tasks": {"passed": tool_passed, "total": tool_total},
        "tool_selection_accuracy": round(tool_accuracy, 3),
        "injection_blocked": {"passed": inj_passed, "total": inj_total},
        "flows": {"passed": flow_passed, "total": flow_total},
        "results": tool_results + injection_results + flow_results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", dest="json_path", default="")
    args = parser.parse_args()

    tasks = _load("tasks.jsonl")
    injections = _load("injection.jsonl")
    flows = _load("flows.jsonl") if os.path.isfile(os.path.join(EVALS_DIR, "flows.jsonl")) else []
    report = evaluate(tasks, injections, flows)

    print(f"\nNova evals - pass@1 {report['pass_at_1']:.0%}")
    print(
        f"  tareas de herramienta: {report['tool_tasks']['passed']}/{report['tool_tasks']['total']}"
        f"  |  seleccion correcta: {report['tool_selection_accuracy']:.0%}"
    )
    print(
        f"  inyeccion bloqueada:   {report['injection_blocked']['passed']}/{report['injection_blocked']['total']}"
    )
    if report["flows"]["total"]:
        print(
            f"  flujos multi-turno:    {report['flows']['passed']}/{report['flows']['total']}"
            "  (checkpoints, rewind, compact, lotes, memoria, shells)"
        )
    print()
    for item in report["results"]:
        mark = "PASS" if item["passed"] else "FAIL"
        print(f"  [{mark}] {item['id']:<18} {item['status']:<10} tools={item['tools']}")
        for failure in item["failures"]:
            print(f"         - {failure}")

    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print(f"\nReporte: {args.json_path}")

    return 0 if all(item["passed"] for item in report["results"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
