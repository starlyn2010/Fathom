"""La promesa «no reescribas el archivo sin haberlo leído», ahora medida (tarea #151).

Claude Code y Codex se niegan a escribir un archivo existente que el modelo no leyó
en la conversación. Nova lo sobrescribía a ciegas aunque su propio aviso de lectura
cortada ya se lo pidiera al modelo en texto.
"""

from core.config import AgentLimits
from core.security.policy import PolicyEngine, PolicySettings
from core.tools.registry import ToolRegistry


def _herramientas(workspace, sesion=""):
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), permission_mode="autonomous")
    )
    tools = ToolRegistry(policy, AgentLimits())
    if sesion:
        tools.set_session(sesion)
    return tools


def _escribe(tools, path, contenido):
    return tools.execute("write_file", {"path": path, "content": contenido}, approved=True)


def test_lo_que_no_se_leyo_no_se_sobrescribe(workspace):
    tools = _herramientas(workspace)
    resultado = _escribe(tools, "a.txt", "borrado")
    assert resultado["status"] == "error"
    assert "read_file" in resultado["error"]
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "hola mundo"


def test_tras_leerlo_si_se_puede_reescribir(workspace):
    tools = _herramientas(workspace)
    assert tools.execute("read_file", {"path": "a.txt"}, approved=True)["status"] == "success"
    resultado = _escribe(tools, "a.txt", "nuevo")
    assert resultado["status"] == "success", resultado
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "nuevo"


def test_un_archivo_nuevo_no_necesita_lectura(workspace):
    tools = _herramientas(workspace)
    assert _escribe(tools, "nuevo.txt", "x")["status"] == "success"


def test_un_archivo_vacio_no_es_nada_que_perder(workspace):
    (workspace / "vacio.txt").write_text("", encoding="utf-8")
    tools = _herramientas(workspace)
    assert _escribe(tools, "vacio.txt", "lleno")["status"] == "success"


def test_lo_que_nova_escribio_no_vuelve_a_pedirse(workspace):
    tools = _herramientas(workspace)
    assert _escribe(tools, "notas.txt", "primera")["status"] == "success"
    segundo = _escribe(tools, "notas.txt", "segunda")
    assert segundo["status"] == "success", segundo
    assert (workspace / "notas.txt").read_text(encoding="utf-8") == "segunda"


def test_una_lectura_a_medias_no_autoriza_sobrescribir(workspace):
    (workspace / "largo.txt").write_text(
        "\n".join(f"linea {i}" for i in range(8)) + "\n", encoding="utf-8"
    )
    tools = _herramientas(workspace)
    primero = tools.execute("read_file", {"path": "largo.txt", "max_lines": 2}, approved=True)
    assert primero["truncated"] is True
    assert _escribe(tools, "largo.txt", "tachan")["status"] == "error"

    tools.execute("read_file", {"path": "largo.txt", "offset": 0, "max_lines": 8}, approved=True)
    assert _escribe(tools, "largo.txt", "tachan")["status"] == "success"


def test_solo_el_trozo_final_tambien_deja_el_hueco(workspace):
    (workspace / "largo.txt").write_text(
        "\n".join(f"linea {i}" for i in range(8)) + "\n", encoding="utf-8"
    )
    tools = _herramientas(workspace)
    tools.execute("read_file", {"path": "largo.txt", "offset": 6, "max_lines": 2}, approved=True)
    assert _escribe(tools, "largo.txt", "tachan")["status"] == "error"


def test_editar_el_archivo_vale_como_haberlo_leido(workspace):
    tools = _herramientas(workspace)
    edicion = tools.execute(
        "edit_file", {"path": "a.txt", "target": "hola", "replacement": "adiós"}, approved=True
    )
    assert edicion["status"] == "success", edicion
    assert _escribe(tools, "a.txt", "final")["status"] == "success"


def test_el_env_leido_enmascarado_no_autoriza_sobrescribirlo(workspace):
    tools = _herramientas(workspace)
    lectura = tools.execute("read_file", {"path": ".env"}, approved=True)
    assert lectura["status"] == "success" and lectura["masked"] is True
    resultado = _escribe(tools, ".env", "NOVA_GITHUB_TOKEN=otra")
    assert resultado["status"] == "error"
    assert "set_env_var" in resultado["error"]
    assert "secret" in (workspace / ".env").read_text(encoding="utf-8")


def test_cada_conversacion_conoce_sus_lecturas(workspace):
    tools = _herramientas(workspace, sesion="s1")
    tools.execute("read_file", {"path": "a.txt"}, approved=True)
    assert _escribe(tools, "a.txt", "uno")["status"] == "success"
    tools.set_session("s2")
    assert _escribe(tools, "a.txt", "dos")["status"] == "error"


def test_el_rebobinado_pide_olvidar_al_registro(workspace):
    from orchestrator import Orchestrator

    pedidos = []

    class Registro:
        def forget_reads(self, session_id):
            pedidos.append(session_id)
            return 2

    class Puntos:
        def rewind(self, session_id, run_id):
            return {"status": "success", "restored": ["a.txt"], "history_len": 2}

    class Traza:
        def emit(self, *args, **kwargs):
            pass

    orch = Orchestrator.__new__(Orchestrator)
    orch.tools = Registro()
    orch.checkpoints = Puntos()
    orch.tracer = Traza()
    resultado = orch.rewind_checkpoint("s1", "run_1", "code")
    assert pedidos == ["s1"]
    assert resultado["reads_forgotten"] == 2


def test_el_rebobinado_vuelve_a_bloquear_lo_que_ya_no_esta(workspace):
    tools = _herramientas(workspace, sesion="s1")
    tools.execute("read_file", {"path": "a.txt"}, approved=True)
    assert _escribe(tools, "a.txt", "nuevo")["status"] == "success"
    assert tools.forget_reads("s1") == 1
    assert _escribe(tools, "a.txt", "otro")["status"] == "error"
