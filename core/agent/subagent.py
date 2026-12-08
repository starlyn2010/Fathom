"""Isolated read-only subagent with its own small budget.

The child inherits the policy, gets no approval callback (everything privileged
is denied) and cannot spawn further subagents. Several children can overlap only
when the backend is a cloud API: one local engine has a single context, so there
parallel work would mean more RAM, not more speed.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any, Dict, List, Optional

from core.agent.loop import AgentLoop
from core.config import (
    Settings,
    effective_context_window,
    effective_output_tokens,
    uses_cloud_api,
)
from core.context.assembler import ContextAssembler
from core.tools.registry import MUTATING_TOOLS, ToolRegistry


class _ReadOnlyRegistry(ToolRegistry):
    """Hard guarantee: a child cannot mutate the workspace or run commands.

    Se bloquea por **nombre canónico** y con el mismo set que el modo plan:
    ``write``/``create_file`` son ``write_file``, ``patch`` es ``apply_patch`` y
    ``shell``/``exec``/``run`` son ``run_command``. Filtrar solo el literal dejaba
    al hijo de solo lectura escribiendo archivos y lanzando PowerShell con un alias,
    y ``apply_patch``, ``create_directory`` y ``set_env_var`` ni estaban en la lista.
    """

    def __init__(self, policy: Any, limits: Any):
        super().__init__(policy, limits)
        self.read_log: list[str] = []

    def _bloqueada(self, tool_name: str) -> str:
        canonical = self.canonical_tool(tool_name)
        return canonical if canonical in MUTATING_TOOLS else ""

    def get_tools_schema(self) -> List[Dict[str, Any]]:
        return [
            schema
            for schema in super().get_tools_schema()
            if schema.get("function", {}).get("name", "") not in MUTATING_TOOLS
        ]

    def execute(self, tool_name: str, arguments: Dict[str, Any], approved: bool = False) -> Dict[str, Any]:
        bloqueada = self._bloqueada(tool_name)
        if bloqueada:
            return {
                "status": "denied",
                "error": f"Subagente de solo lectura: '{bloqueada}' está bloqueada.",
            }
        result = super().execute(tool_name, arguments, approved=approved)
        canon = self.canonical_tool(tool_name)
        if result.get("status") in {"success", "ok"} and canon in {"read_file", "search_text", "list_directory"}:
            target = str((arguments or {}).get("path", "."))
            self.read_log.append(f"{canon}:{target}")
        return result


ROLE_PROMPTS = {
    "explorer": (
        "Rol EXPLORADOR: localiza la información con search_text antes de leer archivos "
        "completos. Cita rutas y líneas concretas."
    ),
    "verifier": (
        "Rol VERIFICADOR: comprueba una afirmación leyendo las fuentes reales. Empieza tu "
        "respuesta con CONFIRMADO, REFUTADO o INCIERTO y justifica con evidencia."
    ),
    "summarizer": (
        "Rol RESUMIDOR: condensa solo lo que leíste. No inventes datos que no aparezcan en "
        "los archivos o resultados de herramientas."
    ),
}


def _confidence(role: str, text: str, evidence: list[str], loop_status: str) -> str:
    if role == "verifier":
        head = text.strip().upper()
        if head.startswith(("CONFIRMADO", "REFUTADO")):
            return "alta"
        if head.startswith("INCIERTO"):
            return "baja"
    if loop_status != "success":
        return "baja"
    if len(evidence) >= 3:
        return "alta"
    if evidence:
        return "media"
    return "baja"


class SubagentRunner:
    def __init__(
        self,
        gateway: Any,
        policy: Any,
        tracer: Any,
        settings: Settings,
        enabled: bool = True,
        max_steps: int = 3,
        agents: Any = None,
        hooks: Any = None,
    ):
        self.gateway = gateway
        self.policy = policy
        self.tracer = tracer
        self.settings = settings
        self.enabled = enabled
        self.max_steps = max(1, int(max_steps or 3))
        self.agents = agents
        self.hooks = hooks

    def run(self, task: str, max_steps: Optional[int] = None, role: str = "explorer") -> Dict[str, Any]:
        if not self.enabled:
            return {
                "status": "denied",
                "error": "Subagentes desactivados para este perfil de hardware. "
                "Actívalos con hardware.subagents: on en config.yaml.",
            }
        if not task or not task.strip():
            return {"status": "error", "error": "Tarea vacía."}
        role_name = (role or "explorer").strip().lower() or "explorer"
        role_prompt = ROLE_PROMPTS.get(role_name, "")
        custom = self.agents.get(role_name) if self.agents is not None else None
        if custom is not None:
            role_prompt = custom.instructions
        if not role_prompt:
            return {"status": "error", "error": self._role_error(role)}

        base = self.settings.limits
        steps = max(1, min(int(max_steps or self.max_steps), self.max_steps))
        limits = replace(
            base,
            max_steps=steps,
            max_tool_calls=min(4, base.max_tool_calls),
            max_wall_seconds=min(60.0, base.max_wall_seconds),
            max_total_tokens=min(2500, base.max_total_tokens),
            repeat_action_limit=1,
            max_observation_chars=min(1500, base.max_observation_chars),
        )
        tools = _ReadOnlyRegistry(self.policy, limits)
        tools.allow_subagents = False
        cloud = uses_cloud_api(self.settings.llm.backend)
        assembler = ContextAssembler(
            context_window=min(
                effective_context_window(self.settings.llm), 4096 if cloud else 2048
            ),
            max_output_tokens=min(
                effective_output_tokens(self.settings.llm), 512 if cloud else 256
            ),
            max_memory_chars=0,
            max_observation_chars=limits.max_observation_chars,
        )
        loop = AgentLoop(
            gateway=self.gateway,
            tools=tools,
            policy=self.policy,
            limits=limits,
            assembler=assembler,
            tracer=self.tracer,
            dynamic_memory=None,
            memory=None,
            approval_callback=self._deny,
        )
        prompt = (
            f"TAREA DELEGADA A UN SUBAGENTE DE SOLO LECTURA ({role_name.upper()}). "
            "No puedes escribir archivos ni ejecutar comandos con efectos. Verifica con "
            "herramientas y responde con <final>.\n"
            f"{role_prompt}\n\n"
            f"TAREA:\n{task.strip()[:2000]}"
        )
        result = loop.start(prompt, session_id="subagent")
        text = (result.text or "").strip()
        evidence = list(dict.fromkeys(tools.read_log))[:8]
        status = "success" if result.status == "success" else "incomplete"
        payload = {
            "status": status,
            "role": role_name,
            "summary": " ".join(text.split())[:600],
            "text": text[:1800],
            "evidence": evidence,
            "confidence": _confidence(role_name, text, evidence, result.status),
            "stop_reason": result.stop_reason,
            "steps": [
                {"tool": step.get("tool"), "status": step.get("status")} for step in result.steps
            ],
            "tokens": result.tokens_in + result.tokens_out,
        }
        hook = self._subagent_hook(role_name, payload["summary"])
        if hook is not None and (hook.denied or hook.asked):
            reason = (hook.reason or "sin motivo indicado")[:300]
            payload["status"] = "blocked"
            payload["error"] = f"Un hook SubagentStop bloqueó este resultado: {reason}"
            self.tracer.emit("subagent_stop_blocked", role=role_name, reason=reason)
        return payload

    MAX_TASKS = 4
    CONFIDENCE_ORDER = {"baja": 0, "media": 1, "alta": 2}

    def _known_roles(self) -> list:
        extra = set(getattr(self.agents, "agents", {}) or {}) if self.agents is not None else set()
        return sorted(set(ROLE_PROMPTS) | extra)

    def _role_error(self, role: str) -> str:
        name = (str(role or "").strip().lower() or "explorer")
        if name in ROLE_PROMPTS:
            return ""
        custom = self.agents.get(name) if self.agents is not None else None
        if custom is not None and str(getattr(custom, "instructions", "") or "").strip():
            return ""
        return f"Rol desconocido: {role}. Usa: {', '.join(self._known_roles())}."

    def parallel_cap(self) -> int:
        """How many children may overlap.

        A single local engine has one context: overlapping there costs RAM and
        buys nothing, so only cloud backends use `agent.max_parallel_subagents`.
        """
        if not uses_cloud_api(self.settings.llm.backend):
            return 1
        configured = int(getattr(self.settings.limits, "max_parallel_subagents", 1) or 1)
        return max(1, min(configured, self.MAX_TASKS))

    def run_many(
        self, tasks: Any, max_steps: Optional[int] = None, role: str = "explorer"
    ) -> Dict[str, Any]:
        """Delegate several independent tasks, overlapping them when the backend allows it."""
        cleaned = [str(item or "").strip() for item in (tasks or []) if str(item or "").strip()]
        if not cleaned:
            return {"status": "error", "error": "Tarea vacía."}
        if not self.enabled:
            return self.run(cleaned[0], max_steps=max_steps, role=role)
        problem = self._role_error(role)
        if problem:
            return {"status": "error", "error": problem}
        chosen = cleaned[: self.MAX_TASKS]
        omitted = len(cleaned) - len(chosen)
        if len(chosen) == 1:
            only = self.run(chosen[0], max_steps=max_steps, role=role)
            if omitted:
                only["omitted"] = omitted
            return only
        workers = min(self.parallel_cap(), len(chosen))
        if workers <= 1:
            results = [self.run(task, max_steps=max_steps, role=role) for task in chosen]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="nova-sub") as pool:
                results = list(pool.map(lambda task: self.run(task, max_steps=max_steps, role=role), chosen))
        return self._aggregate(results, workers=workers, omitted=omitted, role=role)

    def _aggregate(
        self, results: List[Dict[str, Any]], workers: int, omitted: int, role: str
    ) -> Dict[str, Any]:
        """One observation for the parent: status, summary and evidence per child.

        The full child text and its step list stay out: a batch of four would
        overflow the parent's observation budget and the model would read a
        truncated JSON instead of the findings.
        """
        lines: List[str] = []
        evidence: List[str] = []
        children: List[Dict[str, Any]] = []
        for index, item in enumerate(results, start=1):
            status = str(item.get("status") or "error")
            summary = " ".join(str(item.get("summary") or item.get("error") or "").split())[:300]
            lines.append(f"{index}. [{status}] {summary}")
            evidence.extend(str(entry) for entry in (item.get("evidence") or []))
            child = {
                "status": status,
                "role": item.get("role"),
                "confidence": item.get("confidence"),
                "summary": summary,
                "evidence": (item.get("evidence") or [])[:6],
            }
            if item.get("error"):
                child["error"] = str(item["error"])[:300]
            if item.get("stop_reason"):
                child["stop_reason"] = item["stop_reason"]
            children.append(child)
        worst = min(
            (self.CONFIDENCE_ORDER.get(str(item.get("confidence") or "baja"), 0) for item in results),
            default=0,
        )
        confidence = next(
            (name for name, value in self.CONFIDENCE_ORDER.items() if value == worst),
            "baja",
        )
        unique_evidence = list(dict.fromkeys(evidence))[:12]
        # `output` is what the parent's loop shows: protocol._body renders a
        # `results` list as web-search rows, so the batch must not use that key.
        output = "\n".join(lines)
        if unique_evidence:
            output += "\n\nEvidencia leída: " + ", ".join(unique_evidence[:8])
        output += (
            f"\n\nConfianza {confidence} · {len(results)} subagentes"
            + (f" ({workers} en paralelo)" if workers > 1 else " en serie")
        )
        payload: Dict[str, Any] = {
            "status": "success" if all(item.get("status") == "success" for item in results) else "incomplete",
            "role": str(role or "explorer").strip().lower(),
            "subagents": len(results),
            "parallel": workers,
            "output": output[:1500],
            "summary": "\n".join(lines)[:1400],
            "children": children,
            "evidence": unique_evidence,
            "confidence": confidence,
            "tokens": sum(int(item.get("tokens") or 0) for item in results),
        }
        if omitted:
            payload["omitted"] = omitted
            payload["note"] = (
                f"Se lanzaron {len(results)} de {len(results) + omitted} tareas pedidas "
                f"(tope de {self.MAX_TASKS} por llamada)."
            )
            payload["output"] += f" · {omitted} tarea(s) sin lanzar"
        self.tracer.emit(
            "subagent_batch",
            role=payload["role"],
            subagents=len(results),
            parallel=workers,
            status=payload["status"],
        )
        return payload

    def _subagent_hook(self, role: str, summary: str):
        if self.hooks is None or not getattr(self.hooks, "enabled", False):
            return None
        try:
            return self.hooks.subagent_stop(role, summary)
        except Exception as exc:
            self.tracer.emit("hook_error", event="SubagentStop", error=type(exc).__name__)
            return None

    @staticmethod
    def _deny(preview: str, tool: str, args: Dict[str, Any]) -> bool:
        _ = (preview, tool, args)
        return False
