"""Lote de subagentes: se solapan con API de nube y siguen en serie en local."""

from __future__ import annotations

import threading

import pytest

from core.agent.subagent import SubagentRunner
from core.config import AgentLimits, LLMSettings, PolicySettings, Settings
from core.llm.types import LLMResult
from core.observability.trace import Tracer
from core.security.policy import PolicyEngine
from core.tools.registry import ToolRegistry


class MeetingGateway:
    """Cada hijo espera a los demás dentro de la llamada: solo pasa si hay solape."""

    def __init__(self, parties=2, timeout=2.0):
        self.barrier = threading.Barrier(parties, timeout=timeout)
        self.met = True
        self.calls = 0
        self._lock = threading.Lock()

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
        with self._lock:
            self.calls += 1
        try:
            self.barrier.wait()
        except threading.BrokenBarrierError:
            self.met = False
        return LLMResult(
            text="<final>listo</final>",
            prompt_tokens=20,
            completion_tokens=5,
            duration=0.01,
            backend="fake",
        )


def _policy(tmp_path):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="groq"),
        limits=AgentLimits(max_parallel_subagents=2),
        policy=PolicySettings(workspace_root=str(tmp_path), require_approval=("agent",)),
    )
    return PolicyEngine(settings.policy)


def _runner(tmp_path, backend="groq", parallel=2, gateway=None, enabled=True, hooks=None):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend=backend, context_window=2048, max_tokens=200),
        limits=AgentLimits(max_steps=3, max_tool_calls=4, max_parallel_subagents=parallel),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )
    policy = PolicyEngine(settings.policy)
    tracer = Tracer(str(tmp_path / "t.jsonl"), str(tmp_path / "a.jsonl"), enabled=False)
    return SubagentRunner(
        gateway=gateway or MeetingGateway(),
        policy=policy,
        tracer=tracer,
        settings=settings,
        enabled=enabled,
        max_steps=2,
        hooks=hooks,
    )


def test_cloud_backend_allows_overlapping_children(tmp_path):
    runner = _runner(tmp_path, backend="groq", parallel=3)

    assert runner.parallel_cap() == 3


def test_a_local_engine_keeps_the_cap_at_one(tmp_path):
    """Un solo contexto: solapar aquí sería más RAM y menos velocidad."""
    for backend in ("llama_cpp", "local", "ollama"):
        assert _runner(tmp_path, backend=backend, parallel=4).parallel_cap() == 1


def test_the_children_genuinely_meet_inside_the_model_call(tmp_path):
    gateway = MeetingGateway(parties=2)
    runner = _runner(tmp_path, backend="groq", parallel=2, gateway=gateway)

    batch = runner.run_many(["lee a.txt", "lee b.txt"])

    assert gateway.met is True
    assert batch["status"] == "success"
    assert batch["subagents"] == 2
    assert batch["parallel"] == 2
    assert len(batch["children"]) == 2
    assert batch["summary"].startswith("1. [success]")
    assert batch["tokens"] > 0


def test_in_series_on_a_local_backend_the_batch_still_completes(tmp_path):
    gateway = MeetingGateway(parties=2, timeout=0.4)
    runner = _runner(tmp_path, backend="llama_cpp", parallel=4, gateway=gateway)

    batch = runner.run_many(["lee a.txt", "lee b.txt"])

    assert gateway.met is False
    assert batch["parallel"] == 1
    assert len(batch["children"]) == 2


def test_one_task_behaves_exactly_like_run(tmp_path):
    runner = _runner(tmp_path, gateway=MeetingGateway(parties=1, timeout=0.5))

    batch = runner.run_many(["lee a.txt", "  "])
    single = runner.run("lee a.txt")

    assert batch == single


def test_the_task_cap_is_reported_rather_than_quietly_dropped(tmp_path):
    runner = _runner(tmp_path, gateway=MeetingGateway(parties=4, timeout=3.0), parallel=4)

    batch = runner.run_many([f"lee {index}.txt" for index in range(7)])

    assert batch["subagents"] == runner.MAX_TASKS
    assert batch["omitted"] == 3
    assert "tope" in batch["note"]


def test_an_unknown_role_stops_the_batch_before_calling_the_model(tmp_path):
    gateway = MeetingGateway()
    runner = _runner(tmp_path, gateway=gateway)

    result = runner.run_many(["a", "b"], role="administrador")

    assert result["status"] == "error" and "Rol desconocido" in result["error"]
    assert gateway.calls == 0


def test_an_empty_batch_is_an_error(tmp_path):
    runner = _runner(tmp_path)

    assert runner.run_many([])["status"] == "error"
    assert runner.run_many(["  ", ""])["status"] == "error"


def test_a_disabled_runner_denies_once(tmp_path):
    gateway = MeetingGateway()
    runner = _runner(tmp_path, gateway=gateway, enabled=False)

    result = runner.run_many(["a", "b"])

    assert result["status"] == "denied"
    assert gateway.calls == 0


def test_a_blocked_child_keeps_the_batch_honest(tmp_path):
    hooks = type(
        "Hooks",
        (),
        {
            "enabled": True,
            "subagent_stop": lambda self, role, summary: type(
                "R", (), {"denied": True, "asked": False, "reason": "el hook lo impide"}
            )(),
        },
    )()
    runner = _runner(tmp_path, gateway=MeetingGateway(parties=2, timeout=2.0), hooks=hooks)

    batch = runner.run_many(["lee a.txt", "lee b.txt"])

    assert batch["status"] == "incomplete"
    assert "[blocked]" in batch["summary"]
    assert all(item["status"] == "blocked" for item in batch["children"])
    assert batch["confidence"] == "baja"


@pytest.fixture
def registry(tmp_path):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="groq", context_window=2048, max_tokens=200),
        limits=AgentLimits(max_steps=3, max_parallel_subagents=2),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )
    tools = ToolRegistry(PolicyEngine(settings.policy), settings.limits)
    tools.allow_subagents = True
    seen = []

    def one(task, steps, role="explorer"):
        seen.append(("one", task, steps, role))
        return {"status": "success", "role": role, "summary": task}

    def many(tasks, steps, role="explorer"):
        seen.append(("many", tuple(tasks), steps, role))
        return {"status": "success", "subagents": len(tasks), "parallel": 2}

    tools.subagent_runner = one
    tools.subagent_many = many
    return tools, seen


def test_the_batch_goes_through_the_many_runner(registry):
    tools, seen = registry

    result = tools.execute(
        "spawn_subagent",
        {"task": "primera", "tasks": ["segunda", "primera", "  ", "tercera"], "role": "verifier"},
        approved=True,
    )

    assert result["subagents"] == 3
    assert seen == [("many", ("primera", "segunda", "tercera"), 3, "verifier")]


def test_a_single_task_uses_the_plain_runner(registry):
    tools, seen = registry

    result = tools.execute("spawn_subagent", {"task": "solo esta"}, approved=True)

    assert result["summary"] == "solo esta"
    assert seen == [("one", "solo esta", 3, "explorer")]


def test_a_string_in_tasks_is_not_split_character_by_character(registry):
    tools, seen = registry

    tools.execute("spawn_subagent", {"task": "primera", "tasks": "segunda"}, approved=True)

    assert seen[0][1] == ("primera", "segunda")


def test_without_a_batch_runner_the_first_task_survives_and_says_so(registry):
    tools, seen = registry
    tools.subagent_many = None

    result = tools.execute("spawn_subagent", {"task": "a", "tasks": ["b", "c"]}, approved=True)

    assert result["omitted"] == 2
    assert "no lanza lotes" in result["note"]
    assert seen == [("one", "a", 3, "explorer")]


def test_the_batch_fits_the_parents_observation_budget(tmp_path):
    """Cuatro niños caben en la observación: sin sus textos crudos ni sus pasos."""
    import json

    runner = _runner(tmp_path, gateway=MeetingGateway(parties=4, timeout=3.0), parallel=4)

    batch = runner.run_many([f"revisa la tarea numero {index}" for index in range(4)])

    assert batch["subagents"] == 4
    assert "text" not in batch["children"][0]
    assert "steps" not in batch["children"][0]
    assert len(batch["output"]) <= 1500


def test_the_loop_delegates_a_batch_after_one_consent(workspace):
    """El bucle real: un consentimiento cubre el lote y la observación llega legible."""
    import json

    from conftest import ScriptedGateway, build_loop

    approvals = []

    def approve(preview, tool, args):
        approvals.append((tool, preview))
        return True

    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"tasks":'
            '["lee a.txt","mira qué hay en el raíz"],"max_steps":2}}</action>',
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>primero: hola mundo</final>",
            '<action>{"tool":"list_directory","args":{"path":"."}}</action>',
            "<final>segundo: está a.txt</final>",
            "<final>ya tengo ambos</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("agent",),
        approval_callback=approve,
        subagents=True,
        subagent_max_steps=2,
    )

    result = loop.start("delega dos lecturas a la vez")

    assert result.status == "success"
    assert len(approvals) == 1
    assert "DELEGAR 2 SUBAGENTES" in approvals[0][1]
    assert "1. lee a.txt" in approvals[0][1]
    assert "2. mira qué hay en el raíz" in approvals[0][1]
    assert result.steps[0]["tool"] == "spawn_subagent"
    assert result.steps[0]["status"] == "success"
    # cada niño usa 2 llamadas y el padre 2: 6 en total
    assert len(gateway.calls) == 6
    observation = gateway.calls[-1][-1]["content"]
    assert "1. [success] primero: hola mundo" in observation
    assert "2. [success] segundo: está a.txt" in observation
    assert "read_file:a.txt" in observation
    assert "2 subagentes" in observation


def test_the_batch_observation_does_not_render_as_web_rows(workspace):
    """`results` era el formato de search_web: el lote no puede reutilizarlo."""
    import json

    from conftest import ScriptedGateway, build_loop
    from core.agent import protocol

    gateway = ScriptedGateway(["<final>hola</final>", "<final>adios</final>"])
    loop, tools, _, _, _ = build_loop(gateway, workspace, subagents=True, subagent_max_steps=2)

    batch = tools.subagent_many(["una", "dos"], 2)
    rendered = protocol.format_observation("spawn_subagent", batch, 1500)

    assert "results" not in batch
    assert "output" in batch
    assert "1. [success]" in rendered
    assert "|  |" not in rendered
    assert json.dumps(batch, ensure_ascii=False).count("children") == 1


def test_the_consent_lists_every_task_of_the_batch(tmp_path):
    policy = _policy(tmp_path)

    decision = policy.authorize(
        "spawn_subagent",
        {"task": "buscar el bug", "tasks": ["revisar los tests", "mirar el log"], "max_steps": 2},
    )

    assert decision.action == "approval"
    assert "DELEGAR 3 SUBAGENTES" in decision.preview
    assert "1. buscar el bug" in decision.preview
    assert "3. mirar el log" in decision.preview
    assert "2 pasos por subagente" in decision.preview


def test_the_consent_keeps_the_single_shape_for_one_task(tmp_path):
    policy = _policy(tmp_path)

    decision = policy.authorize(
        "spawn_subagent", {"task": "buscar el bug", "tasks": ["buscar el bug"]}
    )

    assert "DELEGAR A UN SUBAGENTE" in decision.preview
    assert "Tarea: buscar el bug" in decision.preview
    assert "3 pasos por subagente" in decision.preview
    assert "1. " not in decision.preview


def test_tasks_are_whispered_in_the_tool_schema(registry):
    tools, _ = registry

    schema = next(
        item for item in tools.get_tools_schema() if item["function"]["name"] == "spawn_subagent"
    )

    assert "tasks" in schema["function"]["parameters"]["properties"]
    assert "4 investigaciones" in schema["function"]["description"]
