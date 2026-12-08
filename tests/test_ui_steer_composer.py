"""La consola de la GUI tiene que dejar escribir durante el turno, no solo detenerlo.

Estas pruebas leen `ui/index.html` porque el puente pywebview no se puede ejercitar
sin ventana: lo que se afirma es el contrato del compositor, que es lo que el
usuario prueba con el teclado.
"""

from __future__ import annotations

from pathlib import Path

UI_HTML = Path(__file__).resolve().parent.parent / "ui" / "index.html"


def _html() -> str:
    return UI_HTML.read_text(encoding="utf-8")


def _cuerpo(html: str, nombre: str) -> str:
    """Cuerpo de una función declarada como `function nombre(...) {` con sus llaves."""
    firma = f"function {nombre}("
    inicio = html.index(firma)
    abierto = html.index("{", inicio)
    saldo = 0
    for posicion in range(abierto, len(html)):
        if html[posicion] == "{":
            saldo += 1
        elif html[posicion] == "}":
            saldo -= 1
            if saldo == 0:
                return html[abierto + 1 : posicion]
    raise AssertionError(f"{nombre} no cierra su llave")


def test_dirigir_el_turno_esta_atado_al_compositor():
    html = _html()
    cuerpo = _cuerpo(html, "sendMessage")

    assert "await steerTurn(text);" in cuerpo
    assert 'typeof api().steer_response !== "function"' in _cuerpo(html, "steerTurn")


def test_el_bloqueo_por_aprobacion_solo_ata_a_otra_conversacion():
    """Con la aprobación pendiente *aquí* se puede dirigir; el aviso es de otra pestaña."""
    cuerpo = _cuerpo(_html(), "sendMessage")
    inicio = cuerpo.index("state.activeRun.pendingApproval")
    condicion = cuerpo[inicio - 60 : inicio + 260]

    assert "!== state.sessionId" in condicion, condicion
    assert "Hay una aprobación pendiente en otra conversación" in condicion, condicion


def test_el_mensaje_dirigido_se_muestra_por_encima_del_trabajando():
    """Si la burbuja cae debajo del 'Trabajando…', parece llegó después de la respuesta."""
    html = _cuerpo(_html(), "steerTurn")

    escrito = html.index("appendUser(text);")
    pill = html.index('querySelector(".msg.pending")')
    añadido = html.index('$("#stream").appendChild(pill)', pill)

    assert escrito < pill < añadido


def test_escape_solo_detiene_cuando_no_se_esta_escribiendo():
    assert 'if (state.thinking && !$("#prompt").value.trim()) abortResponse();' in _html()


def test_las_imagenes_no_dirigen_el_turno_en_marcha():
    """Un adjunto abre un turno nuevo: el bucle en vuelo no tiene cómo recibir bytes."""
    cuerpo = _cuerpo(_html(), "sendMessage")
    ocupada = cuerpo.index("if (state.thinking) {")
    rama = cuerpo[ocupada : ocupada + 400]

    assert "attachments.length" in rama
    assert "turno nuevo" in rama
