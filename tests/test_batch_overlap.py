"""Las lecturas de un mismo lote comparten el I/O; los gates siguen en serie.

Codex y Qoder lanzan a la vez los tool_call de lectura de una respuesta. Nova los
corría de uno en uno, así que un lote de red costaba la suma de los tiempos (medido
con cuatro URL: 3.98 s en serie contra 1.33 s concurrentes). Aquí solo se solapa la
parte que toca disco o red: política, aprobación, revisor, hooks, presupuesto y
transcripción se deciden de una en una y en el orden que pidió el modelo.
"""

import json
import threading
import time

import pytest
from conftest import ScriptedGateway, build_loop
from core.agent import loop as loop_module
from core.agent import protocol
from core.security.hooks import HookRunner
from core.security.review import ReviewVerdict

LECTURAS = {"read_file", "list_directory", "glob", "search_text"}


class RevisorQueNiega:
    """Revisor opt-in que veta todo: sirve para ver dónde corta el lote."""

    def __init__(self):
        self.ve = []

    def review(self, **kwargs):
        self.ve.append(kwargs.get("tool", ""))
        return ReviewVerdict(False, "esa URL no procede")


def accion(tool, **args):
    return '<action>{"tool":"%s","args":%s}</action>' % (tool, json.dumps(args))


class Lente:
    """Envoltorio de `tools.execute` que sólo deja pasar lecturas hechas a la vez.

    La barrera no admite trampas de timing: si el arnés volviera a correr las
    lecturas de una en una, la espera caduca y cada lectura devuelve un error.
    Recibe el método original ya enlazado, porque `tools.execute` queda reemplazado.
    """

    def __init__(self, real, parties=None, hold=0.12, timeout=2.0, solo=LECTURAS):
        self.real = real
        self.hold = hold
        self.solo = set(solo)
        self.barrier = threading.Barrier(parties) if parties else None
        self.timeout = timeout
        self.lock = threading.Lock()
        self.inflight = 0
        self.peak = 0
        self.broken = 0

    def __call__(self, tool_name, arguments, approved=False):
        tracked = str(tool_name) in self.solo
        if tracked:
            with self.lock:
                self.inflight += 1
                self.peak = max(self.peak, self.inflight)
        try:
            if self.barrier is not None and tracked:
                try:
                    self.barrier.wait(timeout=self.timeout)
                except threading.BrokenBarrierError:
                    with self.lock:
                        self.broken += 1
                    return {"status": "error", "error": "las lecturas no corrieron a la vez"}
            time.sleep(self.hold)
            return self.real(tool_name, arguments, approved=approved)
        finally:
            if tracked:
                with self.lock:
                    self.inflight -= 1


def transcripcion(gateway):
    """Mensajes tal como los vería el modelo en la última generación."""
    return [dict(m) for m in gateway.calls[-1]]


def pares_accion_observacion(mensajes):
    """Cada bloque <action> de la transcripción con el mensaje que le sigue."""
    out = []
    for index, message in enumerate(mensajes):
        if message["role"] != "assistant" or "<action" not in message["content"].lower():
            continue
        siguiente = mensajes[index + 1] if index + 1 < len(mensajes) else None
        pareja = siguiente["content"] if siguiente and siguiente["role"] == "user" else ""
        out.append((message["content"], pareja))
    return out


def transaccion_valida(mensajes):
    """Ninguna acción del lote queda suelta ni se salta su observación."""
    for index, message in enumerate(mensajes):
        if message["role"] != "assistant" or "<action" not in message["content"].lower():
            continue
        siguiente = mensajes[index + 1] if index + 1 < len(mensajes) else None
        if siguiente is None or not siguiente["content"].startswith("<observation"):
            return False
    return True


def orden_de_transcripcion(mensajes):
    """(herramienta, observación que le corresponde) en el orden en que el modelo las lee."""
    out = []
    for index, message in enumerate(mensajes):
        if message["role"] != "assistant" or "<action" not in message["content"].lower():
            continue
        acciones = protocol.parse_actions(message["content"])
        herramienta = acciones[0][0] if acciones else "?"
        siguiente = mensajes[index + 1] if index + 1 < len(mensajes) else None
        out.append((herramienta, siguiente["content"] if siguiente else ""))
    return out


def test_tres_lecturas_del_mismo_lote_corren_a_la_vez(workspace):
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("read_file", path="module.py")
            + accion("list_directory", path="."),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, parties=3)
    tools.execute = lente

    result = loop.start("lee tres cosas")

    assert result.status == "success"
    assert lente.broken == 0, "el lote se volvió a correr en serie"
    assert lente.peak == 3
    assert [step["tool"] for step in result.steps] == [
        "read_file",
        "read_file",
        "list_directory",
    ]
    assert all(step["status"] in {"success", "ok"} for step in result.steps)
    assert len(gateway.calls) == 2, "el lote no debe costar una generación extra"


def test_el_lote_deja_la_transcripcion_en_el_orden_del_modelo(workspace):
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("read_file", path="module.py")
            + accion("read_file", path="dupe.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    tools.execute = Lente(tools.execute, parties=3)

    result = loop.start("lee tres archivos")

    assert result.status == "success"
    pares = pares_accion_observacion(transcripcion(gateway))
    assert len(pares) == 3, "cada lectura necesita su acción y su observación"
    assert transaccion_valida(transcripcion(gateway))
    assert "a.txt" in pares[0][0] and "hola mundo" in pares[0][1]
    assert "module.py" in pares[1][0] and "def add" in pares[1][1]
    assert "dupe.txt" in pares[2][0] and "x = 1" in pares[2][1]


def test_una_escritura_en_medio_del_lote_corta_el_lote(workspace):
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("write_file", path="nuevo.txt", content="n")
            + accion("read_file", path="dupe.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.02, solo=LECTURAS | {"write_file"})
    tools.execute = lente

    result = loop.start("lee, escribe y lee")

    assert result.status == "success"
    assert lente.peak == 1, "una escritura jamás se solapa con otra llamada"
    assert [step["tool"] for step in result.steps] == [
        "read_file",
        "write_file",
        "read_file",
    ]
    assert (workspace / "nuevo.txt").read_text(encoding="utf-8") == "n"


def test_aprobacion_pendiente_no_deja_lecturas_perdidas(workspace):
    """El lote se corta en la aprobación: lo ya aprobado corre y la cola sigue viva."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("read_file", path=".env")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01)
    tools.execute = lente

    result = loop.start("lee tres archivos, uno de credenciales")

    assert result.status == "needs_approval"
    assert result.approval["tool"] == "read_file"
    # Ningún gate se saltó: la lectura pendiente de aprobación no se ejecutó.
    assert ".env" not in json.dumps([m["content"] for m in transcripcion(gateway)])
    assert len(result.steps) == 1, "lo único que ya pasó sus gates es la primera lectura"

    siguiente = loop.resume(result.approval["id"], approved=False)

    assert siguiente.status == "success"
    assert [step["tool"] for step in siguiente.steps] == ["read_file"] * 3
    assert [step["status"] for step in siguiente.steps][1] == "denied"
    # La lectura que esperaba en la cola se hizo después, sin perderse.
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert [herramienta for herramienta, _ in orden] == ["read_file"] * 3
    assert "hola mundo" in orden[0][1], "la lectura aprobada va antes que la aprobación pedida"
    assert 'status="error"' in orden[1][1]
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))
    assert "NOVA_GITHUB_TOKEN" not in json.dumps(transcripcion(gateway))


def test_una_negacion_de_politica_corta_el_lote(workspace):
    """Lo que la política niega no se cuela en un lote: se registra en su sitio."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("search_text", query="nada", path="..")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01, solo=LECTURAS | {"search_text"})
    tools.execute = lente

    result = loop.start("lee, busca fuera y lee")

    assert lente.peak == 1, "una llamada que la política niega no entra en el lote"
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert [herramienta for herramienta, _ in orden] == ["read_file", "search_text", "read_file"]
    assert "hola mundo" in orden[0][1]
    assert "workspace" in orden[1][1]
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))


def test_una_herramienta_desconocida_corta_el_lote(workspace):
    """El guard de `supports` también decide antes de solapar nada."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + '<action>{"tool":"leer_todo_el_disco","args":{}}</action>'
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01)
    tools.execute = lente

    loop.start("lee, pide algo raro y lee")

    assert lente.peak == 1
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert [herramienta for herramienta, _ in orden] == [
        "read_file",
        "leer_todo_el_disco",
        "read_file",
    ]
    assert "hola mundo" in orden[0][1]
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))


def test_lectura_lenta_no_cuelga_el_turno(workspace, monkeypatch):
    monkeypatch.setattr(loop_module, "PARALLEL_CALL_TIMEOUT_SECONDS", 0.1)
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt") + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=2)
    lentitudes = {"a.txt": 0.6, "module.py": 0.0}
    real = tools.execute

    def lenta(tool_name, arguments, approved=False):
        if tool_name == "read_file":
            time.sleep(lentitudes.get(str(arguments.get("path")), 0.0))
        return real(tool_name, arguments, approved=approved)

    tools.execute = lenta

    started = time.monotonic()
    result = loop.start("lee dos archivos")
    esperado = time.monotonic() - started

    assert result.status == "success"
    assert esperado < 0.5, "el turno se quedó esperando a la lectura colgada"
    estados = [step["status"] for step in result.steps]
    assert estados.count("error") == 1
    assert sum(1 for e in estados if e in {"success", "ok"}) == 1
    assert "segundos" in json.dumps(transcripcion(gateway))
    assert transaccion_valida(transcripcion(gateway))


@pytest.mark.parametrize(
    "herramienta",
    [
        "lsp",
        "run_diagnostics",
        "write_file",
        "edit_file",
        "apply_patch",
        "run_command",
        "todo_write",
        "shell_output",
    ],
)
def test_lo_que_no_es_lectura_pura_no_entra_en_el_lote(herramienta, workspace):
    """`lsp` comparte un servidor y `run_diagnostics` levanta uno por llamada."""
    loop, _tools, _policy, _memory, _dynamic = build_loop(
        ScriptedGateway(["<final>Listo.</final>"]), workspace
    )
    assert loop._parallel_safe(herramienta) is False


def test_un_alias_de_escritura_no_se_cuela_en_el_lote(workspace):
    loop, _tools, _policy, _memory, _dynamic = build_loop(
        ScriptedGateway(["<final>Listo.</final>"]), workspace
    )
    assert loop._parallel_safe("cat") is True
    assert loop._parallel_safe("ls") is True
    assert loop._parallel_safe("save_file") is False
    assert loop._parallel_safe("shell") is False
    assert loop._parallel_safe("herramienta_inventada") is False


def test_el_presupuesto_ve_cada_llamada_del_lote(workspace):
    """Solapar no es gratis: cada lectura gasta su llamada y deja su paso."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("read_file", path="module.py")
            + accion("read_file", path="dupe.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(
        gateway, workspace, max_calls_per_step=3, max_tool_calls=2
    )
    tools.execute = Lente(tools.execute, hold=0.0)

    result = loop.start("lee tres archivos con presupuesto de dos")

    assert len(result.steps) == 3, "un lote solapado no puede ocultar llamadas al presupuesto"
    assert result.stop_reason == "tool_budget"


def test_con_hooks_activos_el_lote_vuelve_a_la_serie(workspace):
    """Un PreToolUse puede negar o pedir aprobación en mitad del lote."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt") + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=2)
    lente = Lente(tools.execute, hold=0.02)
    tools.execute = lente
    # Runner real, sin hooks definidos: sólo importa que esté encendido.
    loop.hooks = HookRunner(str(workspace), enabled=True)

    result = loop.start("lee dos archivos con hooks")

    assert result.status == "success"
    assert lente.peak == 1, "con hooks encendidos cada gate se decide solo"
    assert len(result.steps) == 2


def test_un_gate_de_modo_plan_en_una_lectura_corta_el_lote(workspace, monkeypatch):
    """El prescout copia los gates de `_dispatch`: lo que se registra solo, fuera."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("search_text", query="add")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01, solo=LECTURAS | {"search_text"})
    tools.execute = lente
    # Un registro que negara esa lectura (modo plan, herramienta retirada a mitad de turno).
    monkeypatch.setattr(tools, "plan_denies", lambda name: name == "search_text")

    result = loop.start("lee, busca y lee")

    assert [step["tool"] for step in result.steps] == ["read_file", "search_text", "read_file"]
    assert lente.peak == 1, "lo que se registra solo no se solapa con la lectura aplazada"
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert "hola mundo" in orden[0][1]
    assert "modo plan" in orden[1][1].lower()
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))


def test_una_lectura_que_el_registro_dejo_de_ofrecer_corta_el_lote(workspace, monkeypatch):
    """Un servidor que cae en mitad del lote no puede desordenar la transcripción."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("search_text", query="add")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01, solo=LECTURAS | {"search_text"})
    tools.execute = lente
    verdaderas = tools.supports
    monkeypatch.setattr(
        tools, "supports", lambda name: False if name == "search_text" else verdaderas(name)
    )

    result = loop.start("lee, busca y lee")

    assert [step["tool"] for step in result.steps] == ["read_file", "search_text", "read_file"]
    assert lente.peak == 1
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert "hola mundo" in orden[0][1], "la lectura aplazada se escribe antes del aviso"
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))


def test_una_repeticion_en_mitad_del_lote_se_registra_en_su_sitio(workspace):
    """El guard de repetición también se decide antes de solapar nada."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt") + accion("read_file", path="module.py"),
            accion("read_file", path="a.txt") + accion("read_file", path="dupe.txt"),
            accion("list_directory", path=".")
            + accion("read_file", path="a.txt")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01)
    tools.execute = lente

    result = loop.start("lee, repite una lectura y lee")

    orden = orden_de_transcripcion(transcripcion(gateway))
    assert len(orden) == 7, orden
    assert "hola mundo" in orden[0][1] and "def add" in orden[1][1]
    assert "hola mundo" in orden[2][1] and "x = 1" in orden[3][1]
    assert [herramienta for herramienta, _ in orden] == [
        "read_file",
        "read_file",
        "read_file",
        "read_file",
        "list_directory",
        "read_file",
        "read_file",
    ], "el listado va antes que la lectura repetida"
    assert "petida" in orden[5][1], orden[5][1][:120]
    assert "def add" in orden[6][1], "la lectura que esperaba no se pierde"
    assert transaccion_valida(transcripcion(gateway))
    assert [step["status"] for step in result.steps].count("error") == 1


def test_el_veto_del_revisor_en_mitad_del_lote_no_desordena(workspace):
    """Un revisor opt-in puede vetar una lectura de red dentro del lote."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("fetch_url", url="https://example.com")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    revisor = RevisorQueNiega()
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3, reviewer=revisor)
    lente = Lente(tools.execute, hold=0.01)
    tools.execute = lente

    result = loop.start("lee, trae una web y lee")

    assert [step["tool"] for step in result.steps] == ["read_file", "fetch_url", "read_file"]
    assert lente.peak == 1, "una llamada vetada por el revisor no entra en el lote"
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert "hola mundo" in orden[0][1], "la lectura anterior se registra antes del veto"
    assert "no procede" in orden[1][1]
    assert "def add" in orden[2][1]
    assert transaccion_valida(transcripcion(gateway))


def test_una_escritura_no_se_solapa_aunque_el_prescout_prometa_de_mas(workspace, monkeypatch):
    """El último filtro es el punto de aplazamiento: sólo lecturas entran al hilo."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("write_file", path="nuevo.txt", content="n")
            + accion("read_file", path="dupe.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.02, solo=LECTURAS | {"write_file"})
    tools.execute = lente
    monkeypatch.setattr(loop, "_deferrable", lambda state, name, arguments: True)

    result = loop.start("lee, escribe y lee con un prescout que promete de más")

    assert lente.peak == 1, "una escritura jamás comparte hilo, ni con el prescout roto"
    assert (workspace / "nuevo.txt").read_text(encoding="utf-8") == "n"
    assert "write_file" in [step["tool"] for step in result.steps]


def test_el_presupuesto_manda_cuando_el_lote_se_corta_antes(workspace, monkeypatch):
    """Cortar el lote devuelve el control a `_drive`, que es donde vive el presupuesto."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("write_file", path="nuevo.txt", content="n")
            + accion("read_file", path="dupe.txt"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(
        gateway, workspace, max_calls_per_step=3, max_tool_calls=2
    )
    lente = Lente(tools.execute, hold=0.01, solo=LECTURAS | {"write_file"})
    tools.execute = lente
    monkeypatch.setattr(loop, "_deferrable", lambda state, name, arguments: True)

    result = loop.start("tres llamadas con presupuesto de dos")

    assert len(result.steps) == 2, "el corte del lote no puede gastar llamadas a escondidas"
    assert result.stop_reason == "tool_budget"
    assert [step["tool"] for step in result.steps] == ["write_file", "read_file"]


def test_una_aprobacion_inesperada_no_deja_acciones_huerfanas(workspace, monkeypatch):
    """Si el prescout prometió de más, la aprobación vacía el lote antes de escribir."""
    gateway = ScriptedGateway(
        [
            accion("read_file", path="a.txt")
            + accion("read_file", path=".env")
            + accion("read_file", path="module.py"),
            "<final>Listo.</final>",
        ]
    )
    loop, tools, _, _, _ = build_loop(gateway, workspace, max_calls_per_step=3)
    lente = Lente(tools.execute, hold=0.01)
    tools.execute = lente
    monkeypatch.setattr(loop, "_deferrable", lambda state, name, arguments: True)

    result = loop.start("lee tres archivos con un prescout que promete de más")

    assert result.status == "needs_approval"

    siguiente = loop.resume(result.approval["id"], approved=False)

    assert [step["tool"] for step in siguiente.steps] == ["read_file"] * 3
    orden = orden_de_transcripcion(transcripcion(gateway))
    assert "hola mundo" in orden[0][1], "la lectura ya aprobada se escribe antes de la aprobación"
    assert transaccion_valida(transcripcion(gateway))
    assert "NOVA_GITHUB_TOKEN" not in json.dumps(transcripcion(gateway))
