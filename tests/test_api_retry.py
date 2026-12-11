"""Los fallos transitorios de la nube se reintentan; los de configuración, nunca.

Nova solo reintentaba HTTP 429 y una única vez. En una laptop de dos núcleos con plan
gratuito, un `502` de Cloudflare o un corte de conexión a mitad de turno eran el final del
turno: el proveedor estaba bien tres segundos después y Nova ya había tirado todo el trabajo.
Codex y Claude Code reintentan lo transitorio con backoff antes de rendirse. Aquí se fija ese
comportamiento y, sobre todo, su límite: 400/401/404 y un certificado roto son errores de
configuración, y darles un segundo intento solo multiplica la espera antes del mismo mensaje.

Cada test mira el número de peticiones reales y los segundos dormidos, no el texto suelto.
"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.llm import api_client
from core.llm.api_client import (
    GroqClient,
    LLMUnavailable,
    TransientTransport,
    _backoff_seconds,
    _post_with_retry,
)

FAKE_KEY = "test-key-123456"


class _Respuesta:
    def __init__(self, status_code=200, payload=None, text="", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("sin json")
        return self._payload


def _ok(texto="hola"):
    return _Respuesta(
        payload={
            "choices": [{"message": {"content": texto}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }
    )


class _HttpFalso:
    """Consume la secuencia; si se acaba, repite la última (los tests solo cuentan peticiones)."""

    def __init__(self, respuestas, exception=None):
        self.respuestas = list(respuestas)
        self.exception = exception
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}, "timeout": timeout})
        if self.exception is not None:
            raise self.exception
        if len(self.respuestas) > 1:
            return self.respuestas.pop(0)
        return self.respuestas[0]


@pytest.fixture
def http(monkeypatch):
    """Quita el jitter y duerme en sueños: así las esperas se pueden afirmar como números."""
    monkeypatch.setattr(api_client, "_jitter", lambda: 0.0)
    sueno = []
    monkeypatch.setattr(api_client.time, "sleep", lambda segundos: sueno.append(segundos))

    def instalar(respuestas, exception=None):
        fake = _HttpFalso(respuestas, exception)
        monkeypatch.setattr(api_client, "_requests", lambda: fake)
        return fake, sueno

    return instalar


def _groq():
    return GroqClient(FAKE_KEY, model="llama-x", min_interval=0)


def _petición(client, timeout=None):
    return client.chat([{"role": "user", "content": "prueba"}], timeout=timeout)


def _throttle():
    return api_client._Throttle(0)


def _llamar(throttle=None):
    return _post_with_retry(
        "https://api.groq.com/openai/v1/chat/completions",
        {"model": "llama-x"},
        {"Authorization": "Bearer x"},
        30.0,
        "Groq",
        throttle or _throttle(),
        1234,
    )


def _error_de(nombre, mensaje=""):
    """Una excepción con el nombre exacto que `requests` usa, sin importarla."""

    class _Error(Exception):
        pass

    _Error.__name__ = nombre
    return _Error(mensaje)


# ── Lo transitorio merece otro intento ──────────────────────────────
def test_un_503_se_reintenta_y_a_la_tercera_llega_la_respuesta(http):
    fake, sueno = http([_Respuesta(503, text="bad gateway"), _Respuesta(503, text="bad gateway"), _ok("listo")])

    resultado = _petición(_groq())

    assert resultado.text == "listo"
    assert len(fake.calls) == 3
    assert sueno == [2.0, 4.0]


def test_tres_503_se_guidan_pero_el_mensaje_cuenta_los_intentos(http):
    fake, sueno = http([_Respuesta(503, text="caído")])

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq())

    mensaje = str(excinfo.value)
    assert "HTTP 503" in mensaje
    assert "4 intentos" in mensaje
    assert len(fake.calls) == api_client.MAX_ATTEMPTS
    assert sueno == [2.0, 4.0, 8.0]


def test_un_corte_de_conexion_tambien_se_reintenta(http):
    """Un reset de la conexión es transitorio, pero el detalle del proveedor se conserva."""
    fake, _ = http([_ok()], exception=_error_de("ConnectionError", "[Errno 104] Connection reset by peer"))

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq())

    mensaje = str(excinfo.value)
    assert "No se pudo conectar con Groq" in mensaje
    assert "104" in mensaje
    assert "Tras 4 intentos" in mensaje
    assert len(fake.calls) == api_client.MAX_ATTEMPTS


def test_un_timeout_reintenta(http):
    fake, _ = http([_ok()], exception=_error_de("Timeout"))

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq(), timeout=7)

    assert "no respondió en 7s" in str(excinfo.value)
    assert "Tras 4 intentos" in str(excinfo.value)
    assert len(fake.calls) == api_client.MAX_ATTEMPTS


def test_sin_reintentos_el_mensaje_del_timeout_es_exactamente_el_de_antes(http, monkeypatch):
    """El recuento solo se añade cuando de verdad se gastó más de un intento."""
    monkeypatch.setattr(api_client, "MAX_ATTEMPTS", 1)
    http([_ok()], exception=_error_de("Timeout"))

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq(), timeout=7)

    assert str(excinfo.value) == "Groq no respondió en 7s."


# ── Lo de configuración no se reintenta ni una vez ──────────────────
@pytest.mark.parametrize("estado", [400, 401, 403, 404])
def test_los_errores_de_configuracion_se_reportan_a_la_primera(http, estado):
    fake, sueno = http([_Respuesta(estado, payload={"error": {"message": "mal"}})])

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq())

    assert len(fake.calls) == 1
    assert sueno == []
    # Un 4xx no gastó intentos: hablar de reintentos haría creer que la clave estaba bien.
    assert "intentos" not in str(excinfo.value)


def test_un_certificado_roto_no_reintenta_ni_perde_su_aviso(http):
    fake, sueno = http(
        [_ok()],
        exception=_error_de("SSLError", "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate"),
    )

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq())

    assert len(fake.calls) == 1
    assert sueno == []
    assert "certificado" in str(excinfo.value).lower()


def test_una_url_imposible_es_fatal_no_transitoria(http):
    fake, sueno = http([_ok()], exception=_error_de("InvalidURL", "no host given"))

    with pytest.raises(LLMUnavailable):
        _petición(_groq())

    assert len(fake.calls) == 1
    assert sueno == []


# ── El que manda la espera es el proveedor, no Nova ─────────────────
def test_retry_after_manda_sobre_el_backoff(http):
    fake, sueno = http([_Respuesta(429, payload={"error": {"message": "quota"}}, headers={"Retry-After": "4"}), _ok("ya")])

    resultado = _petición(_groq())

    assert resultado.text == "ya"
    assert sueno == [5.0]
    assert len(fake.calls) == 2


def test_retry_after_en_5xx_evita_el_backoff(http):
    fake, sueno = http([_Respuesta(503, headers={"Retry-After": "3"}), _ok("ya")])

    _petición(_groq())

    assert sueno == [3.0]
    assert len(fake.calls) == 2


def test_un_retry_after_desmesurado_no_cuelga_el_turno(http):
    fake, sueno = http([_Respuesta(429, payload={"error": {"message": "quota"}}, headers={"Retry-After": "600"})])

    with pytest.raises(LLMUnavailable) as excinfo:
        _petición(_groq())

    assert "plan gratuito" in str(excinfo.value)
    # Se gastó UN intento: hablar de reintentos aquí sería mentir sobre lo que hizo Nova.
    assert "intentos" not in str(excinfo.value)
    assert len(fake.calls) == 1
    assert sueno == []


def test_el_backoff_crece_y_tiene_tope(http):
    assert _backoff_seconds(1) == 2.0
    assert _backoff_seconds(2) == 4.0
    assert _backoff_seconds(3) == 8.0
    assert _backoff_seconds(40) == api_client.BACKOFF_CAP


def test_el_presupuesto_de_reintento_corta_antes_que_el_tope_de_intentos(http, monkeypatch):
    """Con seis intentos permitidos, son los 60 s de presupuesto los que dicen basta."""
    monkeypatch.setattr(api_client, "MAX_ATTEMPTS", 6)
    monkeypatch.setattr(api_client, "BACKOFF_BASE", 40.0)
    monkeypatch.setattr(api_client, "BACKOFF_CAP", 40.0)
    fake, sueno = http([_Respuesta(503, text="caído")])

    with pytest.raises(LLMUnavailable):
        _petición(_groq())

    assert sueno == [40.0, 40.0]
    assert len(fake.calls) == 3
    assert 3 < 6


# ── Los reintentos no se saltan el presupuesto de tokens ────────────
def test_cada_intento_vuelve_a_pasar_por_el_throttle(http, monkeypatch):
    fake, _ = http([_Respuesta(503, text="caído"), _Respuesta(503, text="caído"), _ok("ya")])
    esperas = []
    throttle = _throttle()
    monkeypatch.setattr(throttle, "wait", lambda estimado=0: esperas.append(estimado) or 0.0)

    _llamar(throttle=throttle)

    assert len(fake.calls) == 3
    assert esperas == [1234, 1234, 1234]


def test_una_respuesta_limpia_no_cuenta_ni_duerme(http):
    fake, sueno = http([_ok("directo")])

    respuesta, _ = _llamar()

    assert len(fake.calls) == 1
    assert sueno == []
    assert getattr(respuesta, "_nova_intentos", 1) == 1


def test_el_recuento_no_se_filtra_entre_peticiones(http):
    """El contador viaja pegado a la respuesta, no en una variable de módulo."""
    marcado = _Respuesta(503, text="caído")
    http([marcado])
    with pytest.raises(LLMUnavailable):
        _petición(_groq())
    assert getattr(marcado, "_nova_intentos", 1) == api_client.MAX_ATTEMPTS

    limpio = _ok("nuevo")
    http([limpio])

    respuesta, _ = _llamar()

    assert respuesta is limpio
    assert getattr(respuesta, "_nova_intentos", 1) == 1


def test_transient_transport_sigue_siendo_un_error_del_backend():
    """El bucle del orquestador captura LLMUnavailable; el tipo nuevo no puede quedarse fuera."""
    assert issubclass(TransientTransport, LLMUnavailable)
