import json

from conftest import ScriptedGateway, build_loop


def test_subagent_requires_consent_then_runs_read_only(workspace):
    approvals = []

    def approve(preview, tool, args):
        approvals.append((tool, preview))
        return True

    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"task":"lee a.txt","max_steps":2}}</action>',
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>hola mundo</final>",
            "<final>El subagente confirmó el contenido.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("agent",),
        approval_callback=approve,
        subagents=True,
    )
    result = loop.start("delegada a un subagente la lectura de a.txt")

    assert approvals and approvals[0][0] == "spawn_subagent"
    assert "SUBAGENTE" in approvals[0][1]
    assert result.status == "success"
    assert result.steps[0]["tool"] == "spawn_subagent"
    assert result.steps[0]["status"] == "success"
    assert len(gateway.calls) == 4
    child_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "TAREA DELEGADA" in child_prompt


def test_spawn_always_asks_even_without_agent_in_config(workspace):
    gateway = ScriptedGateway(
        ['<action>{"tool":"spawn_subagent","args":{"task":"lee a.txt"}}</action>']
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=(), subagents=True)
    result = loop.start("delega")

    assert result.status == "needs_approval"
    assert result.approval and result.approval["capability"] == "agent"
    assert len(gateway.calls) == 1


def test_disabled_subagents_fail_closed(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"task":"lee a.txt"}}</action>',
            "<final>No puedo delegar en este perfil.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("agent",),
        approval_callback=lambda *args: True,
        subagents=False,
    )
    result = loop.start("delega")

    assert result.status == "success"
    assert result.steps[0]["tool"] == "spawn_subagent"
    assert result.steps[0]["status"] == "denied"


def test_subagent_role_returns_evidence_and_confidence(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"search_text","args":{"query":"hola","path":"."}}</action>',
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>CONFIRMADO: a.txt dice hola mundo.</final>",
        ]
    )
    _, tools, _, _, _ = build_loop(
        gateway, workspace, require=("agent",), subagents=True, subagent_max_steps=3
    )
    result = tools.subagent_runner("confirma que a.txt dice 'hola mundo'", 3, role="verifier")

    assert result["role"] == "verifier"
    assert result["status"] == "success"
    assert result["confidence"] == "alta"
    assert "read_file:a.txt" in result["evidence"]
    assert result["summary"].startswith("CONFIRMADO")
    child_prompt = json.dumps(gateway.calls[0], ensure_ascii=False)
    assert "VERIFICADOR" in child_prompt
    assert "TAREA DELEGADA" in child_prompt


def test_unknown_subagent_role_fails_closed(workspace):
    gateway = ScriptedGateway()
    _, tools, _, _, _ = build_loop(gateway, workspace, require=("agent",), subagents=True)
    result = tools.subagent_runner("lee a.txt", 2, role="administrador")

    assert result["status"] == "error"
    assert "Rol desconocido" in result["error"]
    assert gateway.calls == []


def test_spawn_passes_role_and_evidence_to_parent(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"task":"resume a.txt","role":"summarizer","max_steps":2}}</action>',
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>a.txt contiene hola mundo.</final>",
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("agent",),
        approval_callback=lambda *args: True,
        subagents=True,
    )
    result = loop.start("resume a.txt con un subagente")

    assert result.status == "success"
    assert result.steps[0]["status"] == "success"
    child_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "RESUMIDOR" in child_prompt
    assert "read_file:a.txt" in result.steps[0]["observation"]


def test_child_cannot_write_files(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"task":"crea x.txt"}}</action>',
            '<action>{"tool":"write_file","args":{"path":"x.txt","content":"pwned"}}</action>',
            "<final>No pude escribir.</final>",
            "<final>Entendido.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("agent",),
        approval_callback=lambda *args: True,
        subagents=True,
    )
    result = loop.start("delega la escritura")

    assert not (workspace / "x.txt").exists()
    assert result.status == "success"
