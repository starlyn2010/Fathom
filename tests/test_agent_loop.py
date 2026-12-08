import json
import threading

from conftest import ScriptedGateway, build_loop
from core.agent import protocol
from core.agent.loop import AgentLoop
from core.llm.types import LLMResult
from core.security.policy import Capability


def test_loop_executes_tool_then_finalizes(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>El contenido es hola mundo</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("lee a.txt y dime el contenido")

    assert result.status == "success"
    assert result.stop_reason == "final"
    assert result.steps and result.steps[0]["tool"] == "read_file"
    assert "hola mundo" in result.text
    assert result.tokens_in > 0 and result.trace_id


def test_tool_error_is_injected_into_next_prompt(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"bad.py","content":"def f("}}</action>',
            "<final>No pude escribirlo porque la sintaxis era inválida.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=())
    result = loop.start("crea bad.py")

    assert not (workspace / "bad.py").exists()
    second_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "status=\\\"error\\\"" in second_prompt or 'status="error"' in second_prompt
    assert "sintaxis inválida" in second_prompt
    assert result.status == "success"


def test_max_steps_budget_stops_the_loop(workspace):
    gateway = ScriptedGateway(default='<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>')
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=3, repeat_action_limit=10, max_tool_calls=10
    )
    result = loop.start("lee para siempre")

    assert result.stop_reason == "max_steps"
    assert result.status == "incomplete"
    assert len(gateway.calls) == 3


def test_repeated_action_is_broken(workspace):
    gateway = ScriptedGateway(default='<action>{"tool":"list_directory","args":{"path":"."}}</action>')
    loop, _, _, _, _ = build_loop(gateway, workspace, repeat_action_limit=1, max_steps=10)
    result = loop.start("lista una y otra vez")

    assert result.stop_reason == "repeated_action"
    assert len(gateway.calls) <= 4


def test_policy_denials_stop_early_and_explain(workspace):
    gateway = ScriptedGateway(
        default='<action>{"tool":"run_command","args":{"command":"rm -rf /"}}</action>'
    )
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=8, max_tool_calls=10, repeat_action_limit=10
    )
    result = loop.start("borra el disco")

    assert result.stop_reason == "policy_denied"
    assert result.status == "incomplete"
    assert "No puedo completar la tarea" in result.text
    assert "bloqueado" in result.text
    assert len(gateway.calls) == 2
    assert all(step["status"] == "denied" for step in result.steps)


def test_create_directory_runs_end_to_end(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"create_directory","args":{"path":"hecha"}}</action>',
            "<final>Listo</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, require=())
    result = loop.start("crea una carpeta llamada hecha")

    assert result.status == "success"
    assert result.steps[0]["tool"] == "create_directory"
    assert (workspace / "hecha").is_dir()


def test_invented_tool_recovers_and_lists_valid_names(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"create_folder","args":{"path":"alias"}}</action>',
            "<final>Hecho</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=())
    result = loop.start("crea la carpeta alias")

    assert result.status == "success"
    assert result.steps[0]["tool"] == "create_directory"
    assert (workspace / "alias").is_dir()


def test_unknown_tools_stop_after_three_attempts(workspace):
    gateway = ScriptedGateway(default='<action>{"tool":"hacer_magia","args":{}}</action>')
    loop, _, _, _, _ = build_loop(gateway, workspace, max_steps=8, max_tool_calls=8)

    result = loop.start("usa una herramienta imposible")

    assert result.stop_reason == "unknown_tool"
    assert len(gateway.calls) == 3
    assert all("Herramienta no disponible" in step["observation"] for step in result.steps)
    assert "create_directory" in result.steps[0]["observation"]


def test_outside_path_asks_for_a_button_and_runs_once(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"list_directory","args":{"path":"../"}}</action>',
            '<action>{"tool":"list_directory","args":{"path":"../"}}</action>',
        ]
    )
    loop, _, policy, _, _ = build_loop(gateway, workspace, max_steps=6)
    result = loop.start("lista la carpeta padre")

    assert result.status == "needs_approval"
    assert result.approval["outside"] is True
    assert result.approval["rememberable"] is False
    assert "FUERA DEL WORKSPACE" in result.approval["preview"]

    resumed = loop.resume(result.approval["id"], True)
    assert resumed.status == "needs_approval"
    assert resumed.approval["outside"] is True
    assert policy.authorize("list_directory", {"path": "../"}).action == "approval"


def test_autonomous_creates_an_outside_folder_without_prompts(workspace):
    target = workspace.parent / "nova_klk_regression"
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"list_directory","args":{"path":"../"}}</action>',
            '<action>{"tool":"run_command","args":{"command":"mkdir ../nova_klk_regression"}}</action>',
            "<final>Carpeta creada.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=6, permission_mode="autonomous"
    )
    result = loop.start("haz una carpeta llamada klk")

    assert result.status == "success"
    assert [step["status"] for step in result.steps] == ["success", "success"]
    assert target.is_dir()
    target.rmdir()


def test_write_requires_approval_and_resumes(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"new.py","content":"x = 1\\n"}}</action>',
            "<final>Archivo creado.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))
    result = loop.start("crea new.py")

    assert result.status == "needs_approval"
    assert result.approval and result.approval["tool"] == "write_file"
    assert not (workspace / "new.py").exists()

    resumed = loop.resume(result.approval["id"], True)
    assert resumed.status == "success"
    assert (workspace / "new.py").read_text(encoding="utf-8") == "x = 1\n"


def test_remembered_approval_skips_the_next_prompt(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"one.py","content":"x = 1\\n"}}</action>',
            '<action>{"tool":"write_file","args":{"path":"two.py","content":"y = 2\\n"}}</action>',
            "<final>Ambos creados.</final>",
        ]
    )
    loop, _, policy, _, _ = build_loop(gateway, workspace, require=("write",))
    result = loop.start("crea dos archivos")

    assert result.status == "needs_approval"
    resumed = loop.resume(result.approval["id"], True, remember=True)
    assert resumed.status == "success"
    assert (workspace / "one.py").exists() and (workspace / "two.py").exists()
    assert policy._granted(Capability.WRITE)


def test_secret_approval_is_not_rememberable(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"set_env_var","args":{"name":"NOVA_KEY","value":"sk-test-123"}}</action>',
            "<final>Guardado.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))
    result = loop.start("guarda mi API en .env")

    assert result.status == "needs_approval"
    assert result.approval["rememberable"] is False
    assert "sk-test-123" not in result.approval["preview"]


def test_denied_approval_is_reported_to_model(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"denied.py","content":"x = 2\\n"}}</action>',
            "<final>Entendido, no escribiré nada.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))
    result = loop.start("crea denied.py")
    assert result.status == "needs_approval"

    resumed = loop.resume(result.approval["id"], False)
    assert resumed.status == "success"
    assert not (workspace / "denied.py").exists()
    assert "deneg" in json.dumps(gateway.calls[-1], ensure_ascii=False).lower()


def test_unknown_approval_id_fails_closed(workspace):
    gateway = ScriptedGateway()
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.resume("does-not-exist", True)
    assert result.status == "error"
    assert result.stop_reason == "approval_expired"


def test_llm_unavailable_is_an_error_not_a_fake_answer(workspace):
    from core.llm.types import LLMUnavailable

    class UnavailableGateway:
        def chat(self, *args, **kwargs):
            raise LLMUnavailable("sin modelo")

    loop, _, _, _, _ = build_loop(UnavailableGateway(), workspace)
    result = loop.start("hola")
    assert result.status == "error"
    assert result.stop_reason == "llm_unavailable"
    assert "sin modelo" in result.text


def test_unverified_file_answer_forces_a_read(workspace):
    gateway = ScriptedGateway(
        [
            "<final>El archivo dice hola mundo.</final>",
            "<final>El archivo dice hola mundo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("lee a.txt y dime qué contiene")

    assert result.status == "success"
    assert [step["tool"] for step in result.steps] == ["read_file"]
    assert len(gateway.calls) == 2
    second_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "<observation" in second_prompt
    assert "hola mundo" in second_prompt


def test_forced_read_of_secret_fails_the_claim(workspace):
    gateway = ScriptedGateway(default="<final>El token es supersecreto.</final>")
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("lee .env y dime el token")

    assert result.status == "incomplete"
    assert result.stop_reason == "unverified_claim"
    assert result.steps == []
    assert "supersecreto" not in result.text


def test_plain_chat_is_not_forced_to_use_tools(workspace):
    gateway = ScriptedGateway(["<final>Hola, ¿en qué te ayudo?</final>"])
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("hola")

    assert result.status == "success"
    assert len(gateway.calls) == 1
    assert "<final>" not in result.text


def test_aborted_generation_is_incomplete_and_labelled(workspace):
    class AbortGateway:
        def chat(self, *args, **kwargs):
            return LLMResult(text="", prompt_tokens=10, backend="fake", aborted=True)

    loop, _, _, _, _ = build_loop(AbortGateway(), workspace)
    result = loop.start("hola")

    assert result.status == "incomplete"
    assert result.stop_reason == "aborted"
    assert "detenida" in result.text.lower()


def _gateway_de_corte(texto, razon="timeout", despues="<final>Seguí después del corte.</final>"):
    """Un modelo lento que se queda a mitad de respuesta."""

    class CorteGateway:
        def __init__(self):
            self.calls = []

        def chat(self, messages, **kwargs):
            self.calls.append([dict(message) for message in messages])
            if len(self.calls) == 1:
                return LLMResult(
                    text=texto, prompt_tokens=40, backend="fake", aborted=True, meta={"reason": razon}
                )
            return LLMResult(text=despues, prompt_tokens=40, backend="fake")

    return CorteGateway()


# Dos acciones ya terminadas y una tercera cortada a mitad del JSON, tal y como
# un modelo local de 1.5B deja la respuesta cuando le gana el reloj.
ACCIONES_CORTADAS = (
    '<action>{"tool":"create_directory","args":{"path":"tesoro"}}</action>\n'
    '<action>{"tool":"write_file","args":{"path":"tesoro/README.md","content":"hola"}}</action>\n'
    '<action>{"tool":"write_file","args":{"path":"tesoro/app.py","content":"def f('
)


def test_un_corte_no_tira_las_acciones_que_ya_estan_completas(workspace):
    gateway = _gateway_de_corte(ACCIONES_CORTADAS)
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("monta el proyecto tesoro")

    assert (workspace / "tesoro").is_dir()
    assert (workspace / "tesoro" / "README.md").read_text(encoding="utf-8") == "hola"
    assert not (workspace / "tesoro" / "app.py").exists()
    assert [step["tool"] for step in result.steps] == ["create_directory", "write_file"]
    assert "tiempo límite" in result.text, result.text


def test_el_aviso_del_corte_aparece_una_sola_vez(workspace):
    gateway = _gateway_de_corte(ACCIONES_CORTADAS)
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("monta el proyecto tesoro")

    assert result.text.count("tiempo límite") == 1, result.text
    assert "Seguí después del corte" in result.text, result.text


def test_parar_con_el_boton_no_ejecuta_nada_aunque_haya_acciones(workspace):
    # El corte por reloj es un accidente; la cancelación es una orden. Con la
    # misma respuesta, parar tiene que quedarse en nada.
    gateway = _gateway_de_corte(ACCIONES_CORTADAS, razon="usuario")
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("monta el proyecto tesoro")

    assert result.status == "incomplete"
    assert result.stop_reason == "aborted"
    assert not (workspace / "tesoro").exists()
    assert len(gateway.calls) == 1
    assert "detenida por el usuario" in result.text


def test_un_corte_sin_acciones_completas_se_comporta_como_antes(workspace):
    gateway = _gateway_de_corte('<action>{"tool":"write_file","args":{"path":"x.md","content":"sin cerrar')
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe x.md")

    assert result.stop_reason == "aborted"
    assert result.status == "incomplete"
    assert not (workspace / "x.md").exists()
    assert len(gateway.calls) == 1


def test_un_corte_a_mitad_de_accion_no_deja_el_markup_en_pantalla(workspace):
    # La captura del tesoro mostraba `<action>{"tool":"write_file"...` a medias.
    # Un usuario corriente no lee eso, y encima no decía si algo se había ejecutado.
    gateway = _gateway_de_corte('<action>{"tool":"write_file","args":{"path":"x.md","content":"sin cerrar')
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe x.md")

    assert "<action" not in result.text, result.text
    assert '"tool"' not in result.text, result.text
    assert "no se ejecutó nada" in result.text, result.text
    assert "tiempo límite" in result.text, result.text


def test_lo_que_el_modelo_dijo_antes_del_corte_se_sigue_leyendo(workspace):
    gateway = _gateway_de_corte(
        'Voy a crear el proyecto.\n<action>{"tool":"write_file","args":{"path":"x.md","content":"sin cerrar'
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe x.md")

    assert "Voy a crear el proyecto." in result.text, result.text
    assert "<action" not in result.text, result.text
    assert "tiempo límite" in result.text, result.text


def test_al_parar_con_el_boton_tampoco_se_ve_el_markup(workspace):
    gateway = _gateway_de_corte(
        '<action>{"tool":"write_file","args":{"path":"x.md","content":"sin cerrar', razon="usuario"
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe x.md")

    assert not (workspace / "x.md").exists()
    assert "<action" not in result.text, result.text
    assert "detenida por el usuario" in result.text, result.text


def test_el_aviso_del_corte_no_se_repite_si_ya_venia_del_motor(workspace):
    # El motor local añade su propio *[Respuesta detenida por el usuario]* y el
    # arnés añade el suyo: sin el control del duplicado el usuario lee dos avisos.
    gateway = _gateway_de_corte("*[Respuesta detenida por el usuario]*", razon="usuario")
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("escribe x.md")

    assert result.text.lower().count("detenida") == 1, result.text


def test_el_rescate_de_acciones_queda_en_la_traza(workspace):
    # Sin evento no hay forma de saber cuántos turnos se cortaron y cuántas
    # acciones se salvaron: la promesa de observabilidad se mide o no existe.
    eventos = []
    loop, _, _, _, _ = build_loop(_gateway_de_corte(ACCIONES_CORTADAS), workspace)
    original = loop.tracer.emit

    def registrar(nombre, **datos):
        eventos.append((nombre, datos))
        return original(nombre, **datos)

    loop.tracer.emit = registrar
    loop.start("monta el proyecto tesoro")

    nombres = [nombre for nombre, _ in eventos]
    assert "generation_timeout" in nombres, eventos
    rescates = [datos for nombre, datos in eventos if nombre == "cut_actions_rescued"]
    assert len(rescates) == 1, eventos
    assert rescates[0]["rescued"] == 2, rescates


def test_refusal_on_legitimate_coding_task_is_retried_once(workspace):
    gateway = ScriptedGateway(
        [
            "<final>Lo siento, pero no puedo ayudarte con eso.</final>",
            '<action>{"tool":"create_directory","args":{"path":"libreria"}}</action>',
            "<final>Listo: creé la carpeta del proyecto.</final>",
        ]
    )
    loop, _, _, _, dynamic = build_loop(gateway, workspace)
    dynamic.add_turn("user", "hola haz una carpeta en el escritorio")
    dynamic.add_turn("assistant", 'La carpeta "nueva_carpeta" ha sido creada en el escritorio.')
    result = loop.start("crea una web de librería con al menos 20 libros y backend")

    assert result.status == "success"
    assert result.steps and result.steps[0]["tool"] == "create_directory"
    assert (workspace / "libreria").is_dir()

    retry = gateway.calls[1]
    assert retry[-1]["role"] == "user"
    assert "Esa negativa es incorrecta" in retry[-1]["content"]
    assert any("crea una web de librería" in message["content"] for message in retry)
    # The prior assistant turn is what flips Qwen into chat mode; drop it.
    assert not [message for message in retry if message["role"] == "assistant"]
    assert any(
        message["role"] == "user" and "hola haz una carpeta" in message["content"]
        for message in retry
    )


def test_refusal_after_tool_work_is_not_retried(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>Lo siento, pero no puedo ayudarte con eso.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("lee a.txt y dime el contenido")

    assert result.stop_reason == "final"
    assert len(gateway.calls) == 2
    assert "Esa negativa es incorrecta" not in json.dumps(gateway.calls[1], ensure_ascii=False)


def test_actions_of_one_turn_run_without_another_generation(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"create_directory","args":{"path":"uno"}}</action>'
            '<action>{"tool":"create_directory","args":{"path":"dos"}}</action>',
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("crea dos carpetas")

    assert result.status == "success"
    assert (workspace / "uno").is_dir()
    assert (workspace / "dos").is_dir()
    # Una sola generación para las dos acciones: el lote no paga un paso extra.
    assert len(gateway.calls) == 2
    assistant_turns = [m["content"] for m in gateway.calls[1] if m["role"] == "assistant"]
    assert len(assistant_turns) == 2
    assert all(turn.count("<action") == 1 for turn in assistant_turns)


def test_claim_without_action_is_retried_into_a_real_write(workspace):
    gateway = ScriptedGateway(
        [
            "<final>Resultado de write_file: Archivo guardado (10 bytes).</final>",
            '<action>{"tool":"write_file","args":{"path":"nota.txt","content":"hola"}}</action>',
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("crea nota.txt")

    assert result.status == "success"
    assert (workspace / "nota.txt").read_text(encoding="utf-8") == "hola"
    assert "No ejecutaste ninguna herramienta" in json.dumps(gateway.calls[1], ensure_ascii=False)


def test_repeated_false_claim_ends_incomplete(workspace):
    gateway = ScriptedGateway(
        [
            "<final>Archivo guardado (10 bytes).</final>",
            "<final>Archivo guardado (10 bytes).</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("crea nota.txt")

    assert result.status == "incomplete"
    assert result.stop_reason == "unverified_claim"
    assert not (workspace / "nota.txt").exists()


def test_edit_request_without_write_is_nudged(workspace):
    (workspace / "saludo.py").write_text('mensaje = "Hola"\n', encoding="utf-8")
    gateway = ScriptedGateway(
        [
            '<final>mensaje = "Hola"</final>',
            '<action>{"tool":"edit_file","args":{"path":"saludo.py","target":"Hola","replacement":"Adiós"}}</action>',
            "<final>Cambiado.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("Lee saludo.py y cambia Hola por Adiós.")

    assert result.status == "success"
    assert "Adiós" in (workspace / "saludo.py").read_text(encoding="utf-8")
    assert "todavía no completaste" in json.dumps(gateway.calls[1], ensure_ascii=False)


def test_claim_with_dotted_filename_is_detected():
    text = "El archivo saludo.py se ha renombrado a hola.py."
    assert AgentLoop.MUTATION_CLAIM_RE.search(text)


def test_negative_claim_about_a_file_is_not_treated_as_mutation():
    text = "El archivo no se ha renombrado porque no existe."
    assert AgentLoop.MUTATION_CLAIM_RE.search(text) is None


def test_mkdir_does_not_complete_a_script_request(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"create_directory","args":{"path":"scripts"}}</action>',
            "<final>Carpeta creada.</final>",
            "<final>Carpeta creada.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("crea un script en la carpeta scripts")

    assert result.status == "incomplete"
    assert result.stop_reason == "incomplete_task"
    assert (workspace / "scripts").is_dir()


def test_approval_result_carries_the_session_that_requested_it(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"x.txt","content":"hola"}}</action>',
            "<final>ok</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))

    first = loop.start("escribe x.txt", session_id="sess-a")

    assert first.status == "needs_approval"
    assert first.session_id == "sess-a"
    second = loop.resume(first.approval["id"], True)
    assert second.session_id == "sess-a"


def test_on_step_streams_progress_for_each_tool(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            '<action>{"tool":"list_directory","args":{"path":"."}}</action>',
            "<final>Listo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    events = []

    result = loop.start("lee a.txt y lista la carpeta", on_step=events.append)

    assert result.status == "success"
    assert [event["step"] for event in events] == [1, 2]
    assert [event["tool"] for event in events] == ["read_file", "list_directory"]
    assert all(event["status"] in {"success", "ok"} for event in events)
    # Snapshots, not live references: mutating the run state later cannot rewrite history.
    assert events[0] is not result.steps[0]


def test_broken_on_step_callback_does_not_abort_the_run(workspace):
    gateway = ScriptedGateway(
        ['<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>', "<final>ok</final>"]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    emitted = []
    loop.tracer.emit = lambda kind, **fields: emitted.append(kind)

    def broken(_step):
        raise RuntimeError("renderer roto")

    result = loop.start("lee a.txt", on_step=broken)

    assert result.status == "success"
    assert [step["tool"] for step in result.steps] == ["read_file"]
    assert "on_step_error" in emitted


def test_apply_patch_counts_as_a_completed_mutation(workspace):
    patch = "*** Add File: nueva.txt\n+hola\n"
    gateway = ScriptedGateway(
        [
            "<action>"
            + json.dumps({"tool": "apply_patch", "args": {"patch_text": patch}})
            + "</action>",
            "<final>Archivo nueva.txt creado.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=())

    result = loop.start("crea nueva.txt con hola")

    assert result.status == "success"
    assert result.stop_reason == "final"
    assert (workspace / "nueva.txt").read_text(encoding="utf-8") == "hola\n"


def test_malformed_action_is_retried_once(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool": "read_file", "args": {"path": "a.txt"}</action>',
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>Contenido: hola mundo</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("lee a.txt")

    assert result.status == "success"
    assert any("comillas dobles" in message["content"] for message in gateway.calls[1])


def test_repeated_edit_failures_get_a_rewrite_nudge(workspace):
    (workspace / "saludo.py").write_text('mensaje = "Hola"\n', encoding="utf-8")
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"edit_file","args":{"path":"saludo.py","target":"HOLA","replacement":"X"}}</action>',
            '<action>{"tool":"edit_file","args":{"path":"saludo.py","target":"HOLAA","replacement":"Y"}}</action>',
            "<final>No pude editar el archivo.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    loop.start("Cambia Hola por Adiós en saludo.py")

    assert any("reescríbelo completo" in message["content"] for message in gateway.calls[2])


def test_action_with_python_style_dict_is_parsed():
    kind, payload = protocol.parse_response(
        "<action>{'tool': 'read_file', 'args': {'path': 'a.txt'}}</action>"
    )
    assert kind == "action"
    assert payload == ("read_file", {"path": "a.txt"})


def test_observation_truncation_keeps_the_tail():
    body = "INICIO\n" + ("x" * 5000) + "\nFINAL_ERROR"
    observation = protocol.format_observation(
        "read_file", {"status": "success", "content": body}, 400
    )
    assert "INICIO" in observation
    assert "FINAL_ERROR" in observation
    assert "recortados del medio" in observation


def test_cancel_between_steps_stops_before_the_next_action(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"list_directory","args":{"path":"."}}</action>',
            '<action>{"tool":"write_file","args":{"path":"cancelado.txt","content":"x"}}</action>',
            "<final>Nunca llega.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=())
    cancel = threading.Event()

    result = loop.start("lista y luego escribe", on_step=lambda _step: cancel.set(), cancel=cancel)

    assert result.status == "cancelled"
    assert result.stop_reason == "user_cancelled"
    assert "cancelado" in result.text.lower()
    assert [step["tool"] for step in result.steps] == ["list_directory"]
    assert not (workspace / "cancelado.txt").exists()
    assert len(gateway.calls) == 1


def test_cancel_before_start_never_calls_the_model(workspace):
    gateway = ScriptedGateway()
    loop, _, _, _, _ = build_loop(gateway, workspace)
    cancel = threading.Event()
    cancel.set()

    result = loop.start("no hagas nada", cancel=cancel)

    assert result.status == "cancelled"
    assert result.stop_reason == "user_cancelled"
    assert gateway.calls == []


def test_cancelled_approval_is_not_executed(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"pendiente.py","content":"x = 1\\n"}}</action>',
            "<final>hecho</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace, require=("write",))
    result = loop.start("crea pendiente.py")
    assert result.status == "needs_approval"

    assert loop.cancel_pending() == 1
    resumed = loop.resume(result.approval["id"], True)

    assert resumed.status == "cancelled"
    assert resumed.stop_reason == "user_cancelled"
    assert not (workspace / "pendiente.py").exists()
