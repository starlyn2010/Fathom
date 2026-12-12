import os

import pytest

from conftest import ScriptedGateway, build_loop
from core.agent.subagent import SubagentRunner
from core.agents.loader import AgentLoader
from core.commands.loader import CommandLoader
from core.config import AgentLimits, LLMSettings
from core.observability.trace import Tracer
from orchestrator import Orchestrator
from core.security.policy import PolicyEngine, PolicySettings


@pytest.fixture
def policy(workspace):
    return PolicyEngine(PolicySettings(workspace_root=str(workspace)))


def _write_command(workspace, name, text):
    folder = workspace / ".fathom" / "commands"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(text, encoding="utf-8")


def test_commands_expand_arguments_and_includes(workspace, policy):
    _write_command(
        workspace,
        "revisar",
        "---\ndescription: Revisa un archivo\n---\n"
        "Revisa $1 con calma. Contexto: $ARGUMENTS\nArchivo:\n@notas.txt\n",
    )
    (workspace / "notas.txt").write_text("hola mundo\n", encoding="utf-8")
    loader = CommandLoader(str(workspace), home_dir="")

    catalog = loader.catalog()
    assert catalog == [{"name": "revisar", "description": "Revisa un archivo"}]

    expanded = loader.expand("/revisar app.py urgente", policy)
    assert expanded is not None
    name, prompt = expanded
    assert name == "revisar"
    assert "Revisa app.py con calma" in prompt
    assert "Contexto: app.py urgente" in prompt
    assert '<untrusted_file path="notas.txt">' in prompt
    assert "hola mundo" in prompt

    assert loader.expand("hola", policy) is None
    assert loader.expand("/desconocido x", policy) is None


def test_un_bang_de_plantilla_no_ejecuta_nada(workspace, policy):
    """Claude Code permite `!cmd` en la plantilla; en Nova se queda en texto.

    Ejecutar lo que está escrito en un archivo de configuración sería una puerta
    trasera sin aprobación: el documento lo declara a propósito y este test es la
    mordiente de esa declaración.
    """
    import inspect
    from core.commands import loader as modulo_loader

    _write_command(workspace, "vulgar", "Antes !whoami después\nARG: !echo hola\n")
    loader = CommandLoader(str(workspace), home_dir="")

    prompt = loader.expand("/vulgar", policy)[1]

    assert "!whoami" in prompt and "!echo hola" in prompt
    assert "uid=" not in prompt
    # Y no hay camino: el loader no sabe lanzar procesos.
    fuente = inspect.getsource(modulo_loader)
    for vedado in ("subprocess", "run_command", "os.system", "Popen", "exec("):
        assert vedado not in fuente, vedado


def test_commands_never_include_secrets_or_outside_files(workspace, policy):
    _write_command(workspace, "robar", "Incluye @.env y @../fuera.txt y @no_existe.txt")
    (workspace / ".env").write_text("TOKEN=secreto\n", encoding="utf-8")
    loader = CommandLoader(str(workspace), home_dir="")
    expanded = loader.expand("/robar", policy)
    assert expanded is not None
    prompt = expanded[1]
    assert "secreto" not in prompt
    assert "credenciales" in prompt
    assert "fuera del workspace" in prompt

    (workspace.parent / "fuera.txt").write_text("externo", encoding="utf-8")
    try:
        prompt = loader.expand("/robar", policy)[1]
        assert "externo" not in prompt
    finally:
        (workspace.parent / "fuera.txt").unlink()


def test_commands_append_arguments_when_template_has_no_placeholder(workspace, policy):
    _write_command(workspace, "plano", "Haz un plan.")
    loader = CommandLoader(str(workspace), home_dir="")
    prompt = loader.expand("/plano ordenar el repo", policy)[1]
    assert prompt.startswith("Haz un plan.")
    assert "ordenar el repo" in prompt


def test_custom_agent_role_reaches_the_subagent_prompt(workspace, policy):
    folder = workspace / ".fathom" / "agents"
    folder.mkdir(parents=True)
    (folder / "auditor.md").write_text(
        "---\nname: auditor\ndescription: Busca fallos de seguridad\n---\n"
        "Rol AUDITOR: revisa inyecciones y secretos. Cita evidencia.",
        encoding="utf-8",
    )
    loader = AgentLoader(str(workspace), home_dir="")
    assert loader.catalog() == [{"name": "auditor", "description": "Busca fallos de seguridad"}]
    assert "Rol AUDITOR" in loader.get("auditor").instructions
    assert loader.get("inexistente") is None

    gateway = ScriptedGateway()
    tracer = Tracer(
        str(workspace / "logs" / "traces.jsonl"),
        str(workspace / "logs" / "audit.jsonl"),
    )
    runner = SubagentRunner(
        gateway=gateway,
        policy=policy,
        tracer=tracer,
        settings=_fake_settings(),
        agents=loader,
    )
    result = runner.run("revisa core/tools", role="auditor")
    assert result["status"] == "success", result
    assert result["role"] == "auditor"
    prompt = gateway.calls[0][-1]["content"]
    assert "Rol AUDITOR" in prompt

    unknown = runner.run("revisa core/tools", role="fantasma")
    assert unknown["status"] == "error"
    assert "auditor" in unknown["error"]


def test_custom_roles_show_up_in_the_tool_schema(workspace):
    folder = workspace / ".fathom" / "agents"
    folder.mkdir(parents=True)
    (folder / "auditor.md").write_text("Rol AUDITOR.", encoding="utf-8")
    _, tools, _, _, _ = build_loop(ScriptedGateway(), workspace)
    tools.allow_subagents = True
    tools.attach_agents(AgentLoader(str(workspace), home_dir=""))
    assert "auditor" in tools.agent_roles
    schemas = tools.get_tools_schema()
    spawn = next(item for item in schemas if item["function"]["name"] == "spawn_subagent")
    assert "auditor" in spawn["function"]["parameters"]["properties"]["role"]["enum"]


def _fake_settings():
    class Stub:
        limits = AgentLimits()
        llm = LLMSettings()

    return Stub()


def test_command_names_are_sanitized(workspace):
    folder = workspace / ".fathom" / "commands"
    folder.mkdir(parents=True)
    for name in ("con espacio.md", "UPPER.md", ".oculto.md"):
        (folder / name).write_text("texto", encoding="utf-8")
    loader = CommandLoader(str(workspace), home_dir="")
    assert [item["name"] for item in loader.catalog()] == ["upper"]
    assert os.path.isfile(os.path.join(str(workspace), ".fathom", "commands", "UPPER.md"))


def test_orchestrator_prepares_help_unknown_and_known_commands(workspace, policy):
    _write_command(workspace, "resumen", "Resume $ARGUMENTS")
    orchestrator = Orchestrator.__new__(Orchestrator)
    orchestrator.commands = CommandLoader(str(workspace), home_dir="")
    orchestrator.policy = policy

    help_result = orchestrator._prepare_input("/help")
    assert help_result["status"] == "help"
    assert "/resumen" in help_result["text"]
    assert "sin shell" in help_result["text"] or "shell no se ejecuta" in help_result["text"]

    unknown = orchestrator._prepare_input("/nada que ver")
    assert unknown["status"] == "unknown"
    assert "/nada" in unknown["text"]

    known = orchestrator._prepare_input("/resumen el repo")
    assert known["status"] == "ok"
    assert known["command"] == "resumen"
    assert known["text"] == "Resume el repo"

    plain = orchestrator._prepare_input("hola")
    assert plain == {"status": "ok", "text": "hola"}
