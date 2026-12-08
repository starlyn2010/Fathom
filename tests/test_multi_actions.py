"""El lote de acciones de un mismo turno: todas corren, ninguna se inventa.

Codex y Claude Code ejecutan cada tool_call que devuelve una respuesta. Nova antes
tomaba el primero y borraba el resto de la transcripción, aunque el propio prompt
invitaba al modelo a emitir varios bloques `<action>`.
"""

import json

import pytest
from conftest import ScriptedGateway, build_loop
from core.agent import protocol
from core.llm.types import LLMResult


class NativeGateway:
    """Provider that answers with native function calls instead of text."""

    def __init__(self, batches, final_text="<final>ok</final>"):
        self.batches = list(batches)
        self.final_text = final_text
        self.calls = []

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None, **kwargs):
        self.calls.append([dict(message) for message in messages])
        if self.batches:
            return LLMResult(
                text="",
                prompt_tokens=80,
                completion_tokens=20,
                duration=0.01,
                backend="fake",
                tool_calls=self.batches.pop(0),
            )
        return LLMResult(
            text=self.final_text,
            prompt_tokens=80,
            completion_tokens=20,
            duration=0.01,
            backend="fake",
        )


def accion(tool, **args):
    return '<action>{"tool":"%s","args":%s}</action>' % (tool, json.dumps(args))


def assistant_actions(messages):
    return [m["content"] for m in messages if m["role"] == "assistant"]


def test_dos_acciones_del_mismo_turno_corren_con_una_sola_generacion(workspace):
    gateway = ScriptedGateway(
        [
            accion("write_file", path="uno.txt", content="a")
            + accion("write_file", path="dos.txt", content="b"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("crea dos archivos")

    assert result.status == "success"
    assert (workspace / "uno.txt").read_text(encoding="utf-8") == "a"
    assert (workspace / "dos.txt").read_text(encoding="utf-8") == "b"
    assert len(gateway.calls) == 2
    assert [step["tool"] for step in result.steps] == ["write_file", "write_file"]


def test_tres_acciones_se_ejecutan_en_el_orden_del_modelo(workspace):
    gateway = ScriptedGateway(
        [
            accion("create_directory", path="x")
            + accion("write_file", path="x/a.txt", content="dentro")
            + accion("list_directory", path="x"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("carpeta con archivo")

    assert result.status == "success"
    assert (workspace / "x" / "a.txt").is_file()
    assert [step["tool"] for step in result.steps] == [
        "create_directory",
        "write_file",
        "list_directory",
    ]
    assert len(gateway.calls) == 2


def test_el_tope_de_lote_deja_fuera_lo_que_no_cabe(workspace):
    batch = "".join(accion("write_file", path="f%d.txt" % i, content=str(i)) for i in range(5))
    gateway = ScriptedGateway([batch, "<final>Listo.</final>"])
    loop, _, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    result = loop.start("cinco archivos")

    assert result.status == "success"
    assert len(result.steps) == 3
    assert (workspace / "f0.txt").is_file()
    assert (workspace / "f2.txt").is_file()
    assert not (workspace / "f3.txt").exists()
    # Cada bloque <action> de la transcripción corresponde a una llamada ejecutada.
    turnos = assistant_actions(gateway.calls[1])
    assert len(turnos) == 3
    assert sum(turn.count("<action>") for turn in turnos) == 3


def test_tope_1_vuelve_a_una_sola_accion_por_turno(workspace):
    gateway = ScriptedGateway(
        [
            accion("write_file", path="uno.txt", content="a")
            + accion("write_file", path="dos.txt", content="b"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=1)
    result = loop.start("crea dos archivos")

    assert (workspace / "uno.txt").is_file()
    assert not (workspace / "dos.txt").exists()
    assert len(result.steps) == 1
    assert len(gateway.calls) == 2


def test_el_presupuesto_de_herramientas_recorta_el_lote(workspace):
    batch = "".join(accion("write_file", path="f%d.txt" % i, content=str(i)) for i in range(4))
    gateway = ScriptedGateway([batch])
    loop, _, _, _, _ = build_loop(gateway, workspace, max_tool_calls=2, max_calls_per_step=4)
    result = loop.start("cuatro archivos con presupuesto de dos")

    assert result.stop_reason == "tool_budget"
    assert len(result.steps) == 2
    assert not (workspace / "f2.txt").exists()


def test_llamadas_nativas_multiples_corren_todas(workspace):
    gateway = NativeGateway(
        [[{"name": "write_file", "arguments": {"path": "n1.txt", "content": "1"}},
          {"name": "write_file", "arguments": {"path": "n2.txt", "content": "2"}}]]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("dos llamadas nativas")

    assert (workspace / "n1.txt").is_file() and (workspace / "n2.txt").is_file()
    assert len(gateway.calls) == 2
    assert [step["tool"] for step in result.steps] == ["write_file", "write_file"]
    # La transcripción canonical no deja bloques sin ejecutar para el proveedor.
    assert all(turn.count("<action>") == 1 for turn in assistant_actions(gateway.calls[1]))


def test_dos_llamadas_nativas_iguales_corre_una_vez(workspace):
    call = {"name": "create_directory", "arguments": {"path": "doble"}}
    gateway = NativeGateway([[dict(call), dict(call)]])
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("crea la carpeta dos veces")

    assert (workspace / "doble").is_dir()
    assert len(result.steps) == 1


def test_llamada_nativa_sin_nombre_no_se_inventa(workspace):
    gateway = NativeGateway([[{"name": "", "arguments": {}}]], final_text="<final>ok</final>")
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("llamada vacía")

    assert result.status == "success"
    assert result.steps == []


def test_duplicado_exacto_del_mismo_turno_corre_una_vez(workspace):
    gateway = ScriptedGateway(
        [
            accion("create_directory", path="única") + accion("create_directory", path="única"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("la misma carpeta dos veces")

    assert (workspace / "única").is_dir()
    assert len(result.steps) == 1
    assert result.stop_reason == "final"


def test_bloque_roto_no_tapa_la_accion_valida(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file", args:"roto"</action>'
            + accion("write_file", path="rescatada.txt", content="ok"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe a pesar del bloque roto")

    assert (workspace / "rescatada.txt").is_file()
    assert result.stop_reason == "final"
    transcript = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "args:\"roto" not in transcript or "rescatada" in transcript


def test_denegacion_de_politica_en_el_lote_no_deja_huerfanas_las_siguientes(workspace):
    gateway = ScriptedGateway(
        [
            accion("write_file", path="ok.txt", content="a")
            + '<action>{"tool":"run_command","args":{"command":"rm -rf /"}}</action>'
            + '<action>{"tool":"run_command","args":{"command":"rm -rf ~"}}</action>',
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    result = loop.start("escribe y borra")

    assert result.stop_reason == "policy_denied"
    assert (workspace / "ok.txt").is_file()
    assert len([step for step in result.steps if step["status"] == "denied"]) == 2


def test_aprobacion_pendiente_con_lote_reanuda_y_drena_el_resto(workspace):
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("write_file", path="pendiente.txt", content="hola")
            + accion("read_file", path="a.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))
    first = loop.start("lee, escribe y vuelve a leer")

    assert first.status == "needs_approval"
    assert first.approval["tool"] == "write_file"
    assert not (workspace / "pendiente.txt").exists()

    resumed = loop.resume(first.approval["id"], True)

    assert (workspace / "pendiente.txt").is_file()
    assert resumed.status == "success"
    assert len(gateway.calls) == 2  # una sola generación para las tres llamadas


def test_modo_plan_bloquea_la_escritura_encolada(workspace):
    gateway = ScriptedGateway(
        [
            accion("list_directory", path=".")
            + accion("write_file", path="prohibido.txt", content="no"),
            "<final>Plan listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace)
    tools.plan_mode = True
    result = loop.start("planifica sin tocar nada")

    assert not (workspace / "prohibido.txt").exists()
    assert [step["status"] for step in result.steps] == ["success", "denied"]


def test_observaciones_de_ambas_acciones_llegan_al_modelo(workspace):
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt") + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    loop.start("lee los dos archivos")

    prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "hola mundo" in prompt and "def add" in prompt
    assert len(assistant_actions(gateway.calls[1])) == 2


def test_bucle_detras_del_lote_sin_cambios_de_presupuesto_extra(workspace):
    # Un paso con dos llamadas no consume dos `state.step`: max_steps sigue
    # contando generaciones, como antes.
    gateway = ScriptedGateway(
        default=accion("list_directory", path=".") + accion("read_file", path="a.txt")
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, max_steps=2, max_tool_calls=20)
    result = loop.start("lista siempre")

    assert result.stop_reason == "max_steps"
    assert len(gateway.calls) == 2


# ── protocolo ────────────────────────────────────────────────────────


def test_parse_actions_devuelve_el_orden_y_sin_duplicados():
    text = (
        accion("glob", pattern="*.py")
        + "comentario suelto"
        + accion("read_file", path="a.py")
        + accion("glob", pattern="*.py")
    )
    assert protocol.parse_actions(text) == [("glob", {"pattern": "*.py"}), ("read_file", {"path": "a.py"})]


def test_parse_actions_ignora_bloques_deformes():
    assert protocol.parse_actions('<action>no es json</action>' + accion("glob", pattern="*")) == [
        ("glob", {"pattern": "*"})
    ]
    assert protocol.parse_actions("<final>nada</final>") == []


def test_parse_actions_tolera_diccionarios_de_python():
    text = "<action>{'tool': 'create_directory', 'path': 'nota'}</action>"
    assert protocol.parse_actions(text) == [("create_directory", {"path": "nota"})]


@pytest.mark.parametrize(
    "compact,frase",
    [
        (False, "hasta 3 bloques <action> seguidos"),
        (True, "(hasta 3 seguidas si son independientes)"),
    ],
)
def test_el_prompt_promete_exactamente_el_lote_que_el_arnes_cumple(compact, frase):
    prompt = protocol.system_prompt("CAT", compact=compact, max_calls=3)
    assert frase in prompt
    assert "una acción por turno" not in prompt


@pytest.mark.parametrize(
    "compact,frase",
    [
        (False, "hasta 5 bloques <action> seguidos"),
        (True, "(hasta 5 seguidas si son independientes)"),
    ],
)
def test_el_prompt_refleja_el_tope_que_toque_el_usuario(compact, frase):
    assert frase in protocol.system_prompt("CAT", compact=compact, max_calls=5)


@pytest.mark.parametrize("compact", [False, True])
def test_con_tope_1_el_prompt_no_invita_a_lotear(compact):
    prompt = protocol.system_prompt("CAT", compact=compact, max_calls=1)
    assert "seguid" not in prompt


@pytest.mark.parametrize("crudo,esperado", [(None, 3), (1, 1), (2, 2), (9, 4), (0, 1), (-3, 1)])
def test_el_tope_del_lote_se_lee_del_ajuste_y_se_acota(tmp_path, crudo, esperado):
    from core.config import load_settings

    body = """agent:
  max_steps: 6
"""
    if crudo is not None:
        body += "  max_calls_per_step: " + str(crudo) + chr(10)
    config = tmp_path / "config.yaml"
    config.write_text(body, encoding="utf-8")

    assert load_settings(str(tmp_path), str(config)).limits.max_calls_per_step == esperado


def test_el_loop_rebuilt_el_prompt_con_su_tope(workspace):
    gateway = ScriptedGateway(["<final>ok</final>"])
    loop, _, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=4)
    assert "4 bloques" in loop.system or "4 seguidas" in loop.system


@pytest.mark.parametrize(
    "crudo,esperado",
    [
        ('Voy a crearlo.\n<action>{"tool":"x","args":{', "Voy a crearlo."),
        ('<action>{"tool":"x","args":{"path":"a"}}</action>listo', "listo"),
        ("sin markup ninguno", "sin markup ninguno"),
        ("<final> todavía sin cerrar", "todavía sin cerrar"),
        ('<ACTION>{"tool":"x","args":{', ""),
        ('<action>{"tool":"a","args":{}}</action>\n<action>{"tool":"b"', ""),
        ('<action>{"tool":"a","args":{}}</action>ya esta.\n<action>{"tool":"b"', "ya esta."),
    ],
)
def test_clean_cut_solo_deja_la_prosa_que_alcanzo_a_salir(crudo, esperado):
    # El corte por reloj pilla al modelo dentro del JSON de una orden: desde la
    # primera `<action>` sin cerrar eso ya no es un mensaje, es protocolo roto.
    assert protocol.clean_cut(crudo) == esperado
