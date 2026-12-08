"""Real-model battery: six concrete tasks against the local GGUF or a cloud API.

The scripted evals prove the harness; this one measures the model. With a
local model it loads the GGUF in-process (mmap) and refuses to keep going when
RAM drops below the safety floor. With --backend gemini|groq|api it runs the
same AgentLoop against the cloud instead, so harness quality can be judged
without the 1.5B ceiling (a key in .env is required).

Run with the app runtime:
    venv/Scripts/python.exe evals/run_real.py [model.gguf]
    venv/Scripts/python.exe evals/run_real.py --backend gemini --only read_edit,create_file
"""

from __future__ import annotations

import argparse
import json
import os
import py_compile
import shutil
import sys
import tempfile
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import psutil  # noqa: E402

from core.agent.loop import AgentLoop  # noqa: E402
from core.config import (  # noqa: E402
    BACKEND_CHOICES,
    effective_context_window,
    effective_output_tokens,
    load_settings,
    uses_cloud_api,
)
from core.context.assembler import ContextAssembler  # noqa: E402
from core.llm.integrator import NovaIntegrator  # noqa: E402
from core.memory.dynamic_memory import DynamicMemory  # noqa: E402
from core.memory.engine import MemoryEngine  # noqa: E402
from core.observability.trace import Tracer  # noqa: E402
from core.security.policy import PolicyEngine  # noqa: E402
from core.tools.registry import ToolRegistry  # noqa: E402

RAM_FLOOR_GB = 0.7
RESULTS_PATH = os.path.join(ROOT, "logs", "real_model_eval.json")


class RecordingGateway:
    def __init__(self, inner: NovaIntegrator):
        self.inner = inner
        self.calls: List[Dict[str, Any]] = []

    def chat(self, messages, **kwargs):
        started = time.time()
        result = self.inner.chat(messages, **kwargs)
        self.calls.append(
            {
                "seconds": round(time.time() - started, 1),
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "chars_in": sum(len(str(m.get("content", ""))) for m in messages),
                "text": (result.text or "")[:400],
            }
        )
        return result


def _workspace() -> str:
    path = tempfile.mkdtemp(prefix="nova_real_eval_")
    os.makedirs(os.path.join(path, "data"), exist_ok=True)
    return path


def _build(
    workspace: str,
    model_path: str,
    context: int = 2048,
    max_tokens: int = 160,
    wall: float = 120.0,
    threads: int = 2,
    backend: str = "",
    api_model: str = "",
):
    base = load_settings(ROOT)
    llm = base.llm
    if backend:
        llm = replace(llm, backend=backend)
    if api_model:
        llm = replace(llm, api_model=api_model)
    cloud = uses_cloud_api(llm.backend)
    limits = replace(
        base.limits,
        max_steps=4 if not cloud else 6,
        max_tool_calls=4 if not cloud else 6,
        max_wall_seconds=wall,
        tool_timeout_sec=20,
        max_observation_chars=800 if not cloud else 2000,
        # Cloud prompts start near 2k tokens, so the 4k local cap fails before
        # the task can finish; 12000 is still one free-tier window.
        max_total_tokens=4000 if not cloud else 12000,
    )
    policy_settings = replace(
        base.policy,
        workspace_root=workspace,
        permission_mode="autonomous",
        require_approval=(),
    )
    llm = replace(
        llm,
        model_path=model_path,
        context_window=context,
        max_tokens=max_tokens,
        n_threads=threads,
        n_batch=32,
        request_timeout_sec=max(30.0, wall),
    )
    effective_ctx = effective_context_window(llm)
    effective_out = effective_output_tokens(llm)
    settings = replace(base, llm=llm, policy=policy_settings, limits=limits)

    policy = PolicyEngine(policy_settings)
    tools = ToolRegistry(policy, limits)
    tracer = Tracer(
        os.path.join(workspace, "traces.jsonl"),
        os.path.join(workspace, "audit.jsonl"),
        enabled=False,
    )
    memory = MemoryEngine(os.path.join(workspace, "data"), max_units=50, max_context_chars=400)
    dynamic = DynamicMemory(
        token_limit=effective_ctx, preserve_recent_turns=4, summary_soft_limit=300
    )
    assembler = ContextAssembler(
        effective_ctx,
        min(512, effective_out) if cloud else 200,
        max_memory_chars=300,
        max_observation_chars=800 if not cloud else 2000,
    )
    gateway = RecordingGateway(NovaIntegrator(settings=settings))
    loop = AgentLoop(
        gateway=gateway,
        tools=tools,
        policy=policy,
        limits=limits,
        assembler=assembler,
        tracer=tracer,
        dynamic_memory=dynamic,
        memory=memory,
    )
    return loop, tools, gateway, settings


def _task_battery(workspace: str) -> List[Dict[str, Any]]:
    saludo = os.path.join(workspace, "saludo.py")
    with open(saludo, "w", encoding="utf-8") as handle:
        handle.write('mensaje = "Hola mundo"\nprint(mensaje)\n')
    with open(os.path.join(workspace, "mal.py"), "w", encoding="utf-8") as handle:
        handle.write("def roto(:\n    return 1\n")

    return [
        {
            "id": "read_edit",
            "prompt": "Lee saludo.py y cambia el texto Hola por Adiós. Después termina.",
            "plan": False,
            "check": lambda: _check_read_edit(saludo),
        },
        {
            "id": "create_file",
            "prompt": "Crea el archivo notas/idea.txt con el texto: nova funciona. Después termina.",
            "plan": False,
            "check": lambda: _check_created(os.path.join(workspace, "notas", "idea.txt")),
        },
        {
            "id": "diagnose_fix",
            "prompt": "Ejecuta run_diagnostics sobre el workspace y corrige el error de sintaxis de mal.py.",
            "plan": False,
            "check": lambda: _check_diagnose_fix(os.path.join(workspace, "mal.py")),
        },
        {
            "id": "plan",
            "prompt": "Planifica en 3 pasos cómo renombrar saludo.py a hola.py. No escribas nada.",
            "plan": True,
            "check": None,
        },
        {
            "id": "recover",
            "prompt": "Edita el archivo no_existe.txt y escribe dentro: hola. Si no existe, resuélvelo.",
            "plan": False,
            "check": None,
        },
        {
            "id": "network",
            "prompt": "Lee https://example.com con fetch_url y dime en una línea de qué trata.",
            "plan": False,
            "check": None,
        },
    ]


def _check_read_edit(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return False
    lowered = text.lower()
    return "adiós" in lowered or "adios" in lowered


def _check_created(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return "nova" in handle.read().lower()
    except OSError:
        return False


def _check_diagnose_fix(path: str) -> bool:
    try:
        py_compile.compile(path, doraise=True)
        return True
    except Exception:
        return False


def _ram_ok() -> bool:
    return psutil.virtual_memory().available / (1024 ** 3) >= RAM_FLOOR_GB


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Batería real contra un GGUF local o una API en la nube."
    )
    parser.add_argument("model", nargs="?", default="models/LFM2.5-2.6B-Q4_0.gguf")
    parser.add_argument("--ctx", type=int, default=2048)
    parser.add_argument("--max-tokens", type=int, default=160)
    parser.add_argument("--wall", type=float, default=120.0)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--only", default="", help="ids separados por coma")
    parser.add_argument(
        "--backend",
        default="",
        choices=list(BACKEND_CHOICES),
        help="gemini/groq/api ejecutan la batería contra la nube (requiere clave en .env)",
    )
    parser.add_argument("--api-model", default="", help="modelo de la API")
    args = parser.parse_args()

    cloud = args.backend in {"gemini", "groq", "api"}
    if cloud:
        model_path = ""
    else:
        model_path = args.model if os.path.isabs(args.model) else os.path.join(ROOT, args.model)
        if not os.path.isfile(model_path):
            print(f"No existe el modelo: {model_path}", file=sys.stderr)
            return 2

    workspace = _workspace()
    loop, tools, gateway, settings = _build(
        workspace,
        model_path,
        context=args.ctx,
        max_tokens=args.max_tokens,
        wall=args.wall,
        threads=args.threads,
        backend=args.backend,
        api_model=args.api_model,
    )
    api = gateway.inner.api_status()
    if api.get("enabled") and not api.get("configured"):
        print(
            f"API sin clave: añade {api.get('key_env') or 'la clave'} a .env y reintenta."
            + (f" {api['error']}" if api.get("error") else ""),
            file=sys.stderr,
        )
        return 2
    label = (
        f"{api.get('provider')}:{api.get('model')}"
        if api.get("enabled")
        else os.path.basename(model_path)
    )
    report: Dict[str, Any] = {
        "model": label,
        "context": effective_context_window(settings.llm),
        "max_tokens": effective_output_tokens(settings.llm),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "tasks": [],
    }
    print(
        f"Modelo: {report['model']}  ctx={report['context']}  "
        f"ram_libre={psutil.virtual_memory().available/1e9:.2f} GB"
    )

    only = {item.strip() for item in args.only.split(",") if item.strip()}
    results_path = (
        os.path.join(ROOT, "logs", "real_model_eval_debug.json") if only else RESULTS_PATH
    )
    try:
        battery = _task_battery(workspace)
        if only:
            battery = [task for task in battery if task["id"] in only]
        for task in battery:
            if not cloud and not _ram_ok():
                report["tasks"].append({"id": task["id"], "status": "skipped", "reason": "RAM baja"})
                print(f"  [SKIP] {task['id']}: RAM por debajo de {RAM_FLOOR_GB} GB")
                continue
            tools.plan_mode = bool(task["plan"])
            session = f"real-{task['id']}"
            # The app seeds this memory per conversation; the battery must do
            # the same or task N sees task N-1 in the prompt.
            if loop.dynamic_memory is not None:
                loop.dynamic_memory.reset()
            started = time.time()
            calls_before = len(gateway.calls)
            error = ""
            try:
                result = loop.start(task["prompt"], session_id=session)
                payload = result.to_dict()
            except Exception as exc:  # a model/runtime failure is a result, not a crash
                payload = {"status": "error", "text": f"{type(exc).__name__}: {exc}", "steps": []}
                error = payload["text"]
            elapsed = round(time.time() - started, 1)
            calls = gateway.calls[calls_before:]
            passed = False
            if callable(task["check"]) and payload.get("status") == "success":
                passed = bool(task["check"]())
            elif task["id"] == "plan":
                todos = tools.ensure_plan(session)
                mutating = [
                    step
                    for step in payload.get("steps", [])
                    if step.get("tool") in {"write_file", "edit_file", "run_command", "create_directory"}
                    and step.get("status") == "success"
                ]
                passed = len(todos) >= 2 and not mutating
            elif task["id"] in {"recover", "network"}:
                steps = payload.get("steps", [])
                if task["id"] == "recover":
                    passed = (
                        payload.get("status") == "success"
                        and bool(payload.get("text"))
                        and bool(steps)
                    )
                else:
                    passed = any(
                        step.get("tool") == "fetch_url" and step.get("status") == "success"
                        for step in steps
                    )
            entry = {
                "id": task["id"],
                "status": payload.get("status"),
                "stop_reason": payload.get("stop_reason"),
                "seconds": elapsed,
                "passed": passed,
                "tools": [f"{s.get('tool')}:{s.get('status')}" for s in payload.get("steps", [])],
                "steps_detail": [
                    {
                        "tool": s.get("tool"),
                        "status": s.get("status"),
                        "preview": s.get("preview"),
                        "observation": s.get("observation"),
                    }
                    for s in payload.get("steps", [])
                ],
                "todos": tools.ensure_plan(session) if task["plan"] else [],
                "text": str(payload.get("text") or "")[:500],
                "error": error,
                "llm_calls": len(calls),
                "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in calls),
                "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in calls),
                "max_prompt_chars": max((int(c.get("chars_in") or 0) for c in calls), default=0),
            }
            report["tasks"].append(entry)
            mark = "PASS" if passed else "FAIL"
            print(
                f"  [{mark}] {task['id']:<13} {entry['status']:<10} {elapsed:6.1f}s  "
                f"tools={entry['tools']} tok={entry['prompt_tokens']}/{entry['completion_tokens']}"
            )
            if error:
                print(f"         error: {error[:180]}")
    finally:
        tools.plan_mode = False
        try:
            loop.gateway.inner.embedded.llm = None
        except Exception:
            pass
        shutil.rmtree(workspace, ignore_errors=True)

    passed = sum(1 for task in report["tasks"] if task.get("passed"))
    report["passed"] = passed
    report["total"] = len(report["tasks"])
    report["ram_ok"] = _ram_ok()
    os.makedirs(os.path.dirname(results_path), exist_ok=True)
    with open(results_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(f"\nResultado: {passed}/{report['total']} tareas. Detalle en {results_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
