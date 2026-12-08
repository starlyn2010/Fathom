"""El subagente «de solo lectura» no puede escribir ni ejecutar, ni por alias.

Reproducido con `_ReadOnlyRegistry` en modo `autonomous` (el modo en que el muro
de aprobaciones no ayuda):

- ``apply_patch``, ``create_directory`` y ``set_env_var`` **no estaban** en la lista
  bloqueada, que solo tenía ``write_file``/``edit_file``/``run_command``/... El hijo
  creaba archivos con un parche y dejaba ``.env`` escrito.
- El filtro comparaba el nombre crudo y ``ToolRegistry.execute`` canonicaliza después,
  así que ``write``/``create_file``/``save_file`` (→ ``write_file``), ``patch``
  (→ ``apply_patch``) y ``shell``/``exec``/``run`` (→ ``run_command``) pasaban: el hijo
  lanzaba PowerShell.
- Las herramientas bloqueadas seguían apareciendo en el catálogo que se le manda al
  modelo, que entonces las pedía igual.

`test_child_cannot_write_files` no lo cogía porque usaba el nombre canónico y el modo
por defecto, donde lo que negaba era el callback de aprobación del hijo, no el muro.
"""

import os

import pytest

from conftest import ScriptedGateway, build_loop

from core.agent.subagent import _ReadOnlyRegistry
from core.config import AgentLimits, PolicySettings
from core.security.policy import PolicyEngine
from core.tools.registry import MUTATING_TOOLS, TOOL_ALIASES, ToolRegistry

# Lista literal a propósito: si el set de producción pierde una herramienta, el
# test correspondiente deja de pasar (parametrizar sobre MUTATING_TOOLS hacía que
# quitarla borrara el caso y la mutación sobreviviera).
EFECTOS_ESPERADOS = {
    "write_file",
    "edit_file",
    "apply_patch",
    "create_directory",
    "run_command",
    "set_env_var",
    "spawn_subagent",
    "shell_output",
    "shell_kill",
}

ALIAS_DE_EFECTOS = sorted(alias for alias, target in TOOL_ALIASES.items() if target in EFECTOS_ESPERADOS)

ARGUMENTOS = {
    "write_file": {"path": "hijo.txt", "content": "escrito por el hijo"},
    "edit_file": {"path": "hijo.txt", "edits": [{"old_text": "a", "new_text": "b"}]},
    "apply_patch": {
        "patch_text": "*** Begin Patch\n*** Add File: hijo_parche.py\n+x\n*** End Patch"
    },
    "create_directory": {"path": "carpeta_del_hijo"},
    "run_command": {"command": "Set-Content -Path hijo_shell.txt -Value hola"},
    "set_env_var": {"name": "NOVA_HIJO_PRUEBA", "value": "1"},
    "spawn_subagent": {"task": "nieta"},
    "shell_output": {"id": "1"},
    "shell_kill": {"id": "1"},
}


def registry(workspace, mode="autonomous"):
    policy = PolicyEngine(PolicySettings(workspace_root=str(workspace), permission_mode=mode))
    return _ReadOnlyRegistry(policy, AgentLimits())


@pytest.mark.parametrize("herramienta", sorted(EFECTOS_ESPERADOS))
def test_el_hijo_no_puede_usar_ninguna_herramienta_de_efecto(herramienta, workspace):
    tools = registry(workspace)
    antes = {p.name for p in workspace.iterdir()}
    result = tools.execute(herramienta, ARGUMENTOS[herramienta])
    assert result["status"] == "denied", result
    assert "solo lectura" in result["error"]
    assert {p.name for p in workspace.iterdir()} == antes
    assert os.environ.get("NOVA_HIJO_PRUEBA") is None


def test_el_set_compartido_es_el_que_se_espera():
    """El muro del hijo y el del modo plan usan el mismo set, y ese set está completo."""
    assert MUTATING_TOOLS == EFECTOS_ESPERADOS
    assert ToolRegistry.PLAN_BLOCKED == MUTATING_TOOLS


@pytest.mark.parametrize("alias", ALIAS_DE_EFECTOS)
def test_un_alias_no_reabre_la_puerta(alias, workspace):
    assert TOOL_ALIASES[alias] in EFECTOS_ESPERADOS
    tools = registry(workspace)
    antes = {p.name for p in workspace.iterdir()}
    result = tools.execute(alias, ARGUMENTOS[TOOL_ALIASES[alias]])
    assert result["status"] == "denied", result
    assert TOOL_ALIASES[alias] in result["error"]
    assert {p.name for p in workspace.iterdir()} == antes
    assert os.environ.get("NOVA_HIJO_PRUEBA") is None


def test_el_muro_es_del_subagente_y_no_del_entorno(workspace):
    """Control positivo: el registro normal sí escribe con ese mismo alias y modo."""
    normal = ToolRegistry(
        PolicyEngine(PolicySettings(workspace_root=str(workspace), permission_mode="autonomous")),
        AgentLimits(),
    )
    result = normal.execute("write", {"path": "padre.txt", "content": "x"})
    assert result["status"] == "success", result
    assert (workspace / "padre.txt").exists()


def test_el_catalogo_del_hijo_no_ofrece_lo_bloqueado(workspace):
    tools = registry(workspace)
    nombres = set(tools.tool_names())
    assert not (nombres & EFECTOS_ESPERADOS), sorted(nombres & EFECTOS_ESPERADOS)
    assert {"read_file", "search_text", "list_directory"} <= nombres


def test_el_hijo_no_escribe_en_autonomous_aunque_el_padre_apruebe(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"spawn_subagent","args":{"task":"crea x.txt"}}</action>',
            '<action>{"tool":"write","args":{"path":"x.txt","content":"pwned"}}</action>',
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
        permission_mode="autonomous",
    )
    result = loop.start("delega la escritura en modo autónomo")
    assert result.status == "success"
    assert not (workspace / "x.txt").exists()
    assert "solo lectura" in str(result.steps)


def test_el_hijo_sigue_pudiendo_leer(workspace):
    (workspace / "a.txt").write_text("contenido", encoding="utf-8")
    tools = registry(workspace)
    result = tools.execute("read_file", {"path": "a.txt"})
    assert result["status"] == "success", result
    assert tools.read_log == ["read_file:a.txt"]


def test_leer_por_alias_tambien_queda_registrado(workspace):
    (workspace / "a.txt").write_text("contenido", encoding="utf-8")
    tools = registry(workspace)
    assert tools.execute("cat", {"path": "a.txt"})["status"] == "success"
    assert tools.read_log == ["read_file:a.txt"]
