"""Certificados TLS: el fallo tiene que llegar como acción en español y la
comprobación nunca se relaja.

Cubre los tres caminos de red del arnés (herramientas web, backend de nube y
MCP sobre HTTP), el aviso que `--doctor` da sobre de dónde saca Nova las
autoridades de certificación y la promesa de que ningún mensaje sugiere quitar
la comprobación del certificado.
"""

import pathlib
import ssl
import sys
import types
import urllib.error

import pytest

from core.health import check_tls, run_checks
from core.llm import api_client
from core.llm.types import LLMUnavailable
from core.mcp import client as mcp_client
from core.security import tls
from core.tools import web

# Textos tal y como los suelta OpenSSL en Windows: la traducción tiene que
# reconocerlos sin reescribirlos.
EMISOR = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1002)"
CADUCADO = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired (_ssl.c:1002)"
NOMBRE = "[SSL: HOSTNAME_MISMATCH] hostname mismatch, certificate verify failed (_ssl.c:1002)"
AUTOFIRMA = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate (_ssl.c:1002)"


def _verificacion(texto):
    return ssl.SSLCertVerificationError(1, texto)


def _url_error(texto):
    return urllib.error.URLError(_verificacion(texto))


# ── traducción en los caminos de red ─────────────────────────────────


def test_una_web_con_certificado_dudoso_no_devuelve_texto_de_openssl(monkeypatch):
    def romperse(url, timeout):
        raise _url_error(EMISOR)

    monkeypatch.setattr(web, "validate_url", lambda raw: raw)
    monkeypatch.setattr(web, "_open", romperse)
    with pytest.raises(web.WebError) as fallo:
        web.fetch_url("https://ejemplo.gob.es/nota")
    mensaje = str(fallo.value)
    assert "Nova no pudo cifrar" in mensaje, mensaje
    assert "_ssl.c" not in mensaje, mensaje
    assert "ejemplo.gob.es" in mensaje, mensaje
    assert "certifi" in mensaje, mensaje


def test_una_busqueda_rota_tambien_se_cuenta_en_cristiano(monkeypatch):
    def romperse(url, timeout):
        raise _url_error(CADUCADO)

    monkeypatch.setattr(web, "_open", romperse)
    with pytest.raises(web.WebError) as fallo:
        web.search_web("estado del arnés")
    mensaje = str(fallo.value)
    assert "caducó" in mensaje, mensaje
    assert "_ssl.c" not in mensaje, mensaje


def test_el_backend_de_nube_traduce_el_error_de_requests(monkeypatch):
    class modulo_requests:
        @staticmethod
        def post(url, json, headers, timeout):
            error = ConnectionError("HTTPSConnectionPool(host='api.groq.com', port=443)")
            error.__cause__ = ssl.SSLError(1, EMISOR)
            raise error

    monkeypatch.setattr(api_client, "_requests", lambda: modulo_requests)
    with pytest.raises(LLMUnavailable) as fallo:
        api_client._http_post("https://api.groq.com/openai/v1/chat", {}, {}, 5.0, "Groq")
    mensaje = str(fallo.value)
    assert "Nova no pudo cifrar la conexión (Groq)" in mensaje, mensaje
    assert "SSL: CERTIFICATE_VERIFY_FAILED" not in mensaje, mensaje


def test_un_fallo_de_red_corriente_no_se_disfraza_de_certificado(monkeypatch):
    class modulo_requests:
        @staticmethod
        def post(url, json, headers, timeout):
            raise ConnectionError("No route to host")

    monkeypatch.setattr(api_client, "_requests", lambda: modulo_requests)
    with pytest.raises(LLMUnavailable) as fallo:
        api_client._http_post("https://api.groq.com/openai/v1/chat", {}, {}, 5.0, "Groq")
    assert "No se pudo conectar con Groq" in str(fallo.value), fallo.value
    assert "cifrar" not in str(fallo.value)


def test_el_servidor_mcp_con_certificados_se_explica_como_persona(monkeypatch):
    class OpenerQueExplota:
        def open(self, request, timeout):
            raise _url_error(AUTOFIRMA)

    monkeypatch.setattr(mcp_client, "_opener", lambda context=None: OpenerQueExplota())
    client = mcp_client.MCPHTTPClient("remoto", "https://mcp.ejemplo.org/mcp", timeout=2.0)
    with pytest.raises(mcp_client.MCPError) as fallo:
        client._post({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, 2.0, True)
    mensaje = str(fallo.value)
    assert "Nova no pudo cifrar" in mensaje, mensaje
    assert "(_ssl.c" not in mensaje, mensaje


# ── el traductor en sí ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "texto,esperado",
    [
        (CADUCADO, "caducó"),
        (EMISOR, "ninguna autoridad"),
        (AUTOFIRMA, "ninguna autoridad"),
        (NOMBRE, "no corresponde al dominio"),
    ],
)
def test_cada_marca_real_de_openssl_tiene_su_aviso(texto, esperado):
    aviso = tls.certificate_problem(_url_error(texto), "servicio")
    assert aviso and esperado in aviso, aviso


def test_un_ssl_error_sin_marcas_reconocibles_tambien_se_explica():
    aviso = tls.certificate_problem(ssl.SSLError(1, "[SSL: UNSUPPORTED_PROTOCOL] unsupported protocol"), "ollama")
    assert aviso and "canal cifrado" in aviso, aviso


@pytest.mark.parametrize(
    "frase, esperado",
    [
        ("certificate has expired", "caducó"),
        ("unable to get local issuer certificate", "ninguna autoridad"),
        ("unable to get issuer certificate", "ninguna autoridad"),
        ("self signed certificate", "ninguna autoridad"),
        ("self-signed certificate", "ninguna autoridad"),
        ("unable to verify the first certificate", "ninguna autoridad"),
        ("hostname mismatch", "no corresponde al dominio"),
    ],
)
def test_cada_frase_de_open_ssl_vale_por_si_sola(frase, esperado):
    # Ninguna de estas frases lleva la genérica "certificate verify failed", así que
    # si una marca se pierde el aviso se convierte en un "no pudo establecer el
    # canal" genérico: cada línea de la tabla tiene que ganar su sitio.
    aviso = tls.certificate_problem(ssl.SSLError(1, f"[SSL: VERIFY] {frase}"), "servicio")
    assert aviso and esperado in aviso, aviso


def test_una_frase_que_no_habla_de_certificados_no_se_inventa():
    aviso = tls.certificate_problem(ssl.SSLError(1, "[SSL: VERIFY] connection reset"), "servicio")
    assert aviso and "canal cifrado" in aviso, aviso


def test_lo_que_no_es_ssl_no_se_traduce():
    assert tls.certificate_problem(TimeoutError("sin respuesta"), "groq") is None
    assert tls.certificate_problem(urllib.error.URLError("Name or service not known"), "groq") is None


def test_una_causa_que_se_muerde_la_cola_no_congela_el_traductor():
    primera = ssl.SSLError(1, EMISOR)
    segunda = ConnectionError("envoltorio")
    primera.__cause__ = segunda
    segunda.__cause__ = primera
    aviso = tls.certificate_problem(primera, "groq")
    assert aviso and "cifrar" in aviso, aviso


def test_el_aviso_del_emisor_nombra_la_palanca_que_el_usuario_puede_tocar():
    # Un proxy de empresa o un antivirus que intercepta HTTPS se arregla desde
    # fuera: si el aviso no dice dónde meter el certificado, el usuario no tiene
    # nada que teclear.
    aviso = tls.certificate_problem(_url_error(EMISOR), "groq") or ""
    assert "SSL_CERT_FILE" in aviso, aviso
    assert "certifi" in aviso, aviso
    assert ".pem" in aviso, aviso


def test_el_aviso_del_emisor_dice_como_ver_al_firmante_sin_tocar_codigo():
    # "Ninguna autoridad conoce ese certificado" no dice quién lo firmó. El usuario
    # sí puede verlo: el navegador construye la cadena que OpenSSL aquí no arma.
    aviso = tls.certificate_problem(_url_error(EMISOR), "la descarga de llama.cpp") or ""
    assert "Emitido por" in aviso, aviso
    assert "candado" in aviso, aviso
    assert "router" in aviso and "antivirus" in aviso, aviso


def test_con_certifi_cargado_no_se_manda_reinstalar_certifi(monkeypatch):
    # En la máquina real Nova carga 136 autoridades de certifi y aun así GitHub
    # falla: decir "instala certifi" ahí es mandar a alguien a arreglar lo que ya
    # está arreglado.
    monkeypatch.setattr(
        tls, "trust_store", lambda: {"tienda": 33, "certifi": "/ruta/cacert.pem", "bundle": 136, "fuente": "x"}
    )
    aviso = tls.certificate_problem(_url_error(EMISOR), "github") or ""
    assert "reinstalar certifi no es la solución" in aviso, aviso
    assert "pip install certifi" not in aviso, aviso


def test_sin_certifi_el_aviso_si_sugiere_instalarlo(monkeypatch):
    monkeypatch.setattr(
        tls, "trust_store", lambda: {"tienda": 41, "certifi": "", "bundle": 0, "fuente": "sistema"}
    )
    aviso = tls.certificate_problem(_url_error(EMISOR), "github") or ""
    assert "ningún paquete certifi" in aviso, aviso
    assert "pip install certifi" in aviso, aviso
    assert "reinstalar certifi no es la solución" not in aviso, aviso


def test_la_cuenta_de_autoridades_del_aviso_es_la_cargada(monkeypatch):
    # Los números del aviso tienen que salir del almacén real, no de un texto fijo.
    monkeypatch.setattr(
        tls, "trust_store", lambda: {"tienda": 7, "certifi": "/ruta", "bundle": 99, "fuente": "x"}
    )
    aviso = tls.certificate_problem(_url_error(EMISOR), "github") or ""
    assert "7 autoridades del sistema" in aviso, aviso
    assert "99 de certifi" in aviso, aviso


def test_un_almacen_vacio_se_anuncia_como_almacen_vacio(monkeypatch):
    # Sin ninguna autoridad, ningún certificado verifica: el problema es el
    # almacén, no el servidor, y el aviso tiene que decir exactamente eso.
    monkeypatch.setattr(
        tls, "trust_store", lambda: {"tienda": 0, "certifi": "", "bundle": 0, "fuente": "ninguno"}
    )
    aviso = tls.certificate_problem(_url_error(EMISOR), "groq") or ""
    assert "ni un solo certificado" in aviso, aviso
    assert "venv" in aviso, aviso
    assert "Emitido por" not in aviso, aviso


def test_un_almacen_vacio_gana_a_la_otras_causas(monkeypatch):
    # Aunque OpenSSL culpe al certificado caducado, con el almacén vacío Nova no
    # puede comprobar nada: esa rama va primero, siempre.
    monkeypatch.setattr(
        tls, "trust_store", lambda: {"tienda": 0, "certifi": "", "bundle": 0, "fuente": "ninguno"}
    )
    aviso = tls.certificate_problem(_url_error(CADUCADO), "groq") or ""
    assert "ni un solo certificado" in aviso, aviso
    assert "caducó" not in aviso, aviso


@pytest.mark.parametrize(
    "informe",
    [
        {"tienda": 33, "certifi": "/ruta", "bundle": 136, "fuente": "x"},
        {"tienda": 41, "certifi": "", "bundle": 0, "fuente": "sistema"},
    ],
)
def test_el_aviso_medido_tampoco_sugiere_bajar_la_guarda(informe, monkeypatch):
    monkeypatch.setattr(tls, "trust_store", lambda: informe)
    aviso = tls.certificate_problem(_url_error(EMISOR), "github") or ""
    for prohibido in ("CERT_NONE", "verify_mode", "check_hostname", "insecure", "--no-verify"):
        assert prohibido not in aviso, (prohibido, aviso)
    assert "desactivar" not in aviso.replace("no desactiva", ""), aviso


@pytest.mark.parametrize(
    "texto",
    [CADUCADO, EMISOR, AUTOFIRMA, NOMBRE, "[SSL: UNSUPPORTED_PROTOCOL] nada"],
)
def test_ningun_aviso_sugiere_bajar_la_guarda(texto):
    exc = ssl.SSLError(1, texto) if "UNSUPPORTED" in texto else _verificacion(texto)
    aviso = tls.certificate_problem(exc, "servicio") or ""
    for prohibido in ("CERT_NONE", "verify_mode", "check_hostname", "insecure", "--no-verify"):
        assert prohibido not in aviso, (prohibido, aviso)
    assert "desactivar" not in aviso.replace("no desactiva", ""), aviso


# ── la comprobación sigue encendida ──────────────────────────────────


def test_los_tres_caminos_de_red_piden_certificado_valido():
    for contexto in (web._ssl_context(), mcp_client._https_context()):
        assert contexto.check_hostname is True
        assert contexto.verify_mode == ssl.CERT_REQUIRED


def test_ningun_modulo_de_red_desactiva_la_verificacion():
    for modulo in (web, mcp_client, api_client, tls):
        fuente = open(modulo.__file__, encoding="utf-8").read()
        assert "CERT_NONE" not in fuente, modulo.__name__
        assert "check_hostname = False" not in fuente, modulo.__name__


# ── lo que ve `--doctor` ─────────────────────────────────────────────


def test_el_doctor_dice_de_donde_salen_las_autoridades():
    check = check_tls({"tienda": 33, "certifi": "/ruta/cacert.pem", "bundle": 136, "fuente": "x"})
    assert check.status == "ok"
    assert "33" in check.detail and "136" in check.detail and "/ruta/cacert.pem" in check.detail


def test_sin_certifi_el_doctor_avisa_con_la_cuenta_real():
    check = check_tls({"tienda": 12, "certifi": "", "bundle": 0, "fuente": "sistema"})
    assert check.status == "warn"
    assert "12 certificados" in check.detail
    assert "certifi" in check.hint


def test_sin_ninguna_autoridad_es_un_fallo():
    check = check_tls({"tienda": 0, "certifi": "", "bundle": 0, "fuente": "ninguno"})
    assert check.status == "fail"
    assert "venv" in check.hint


def test_certifi_presente_pero_inlegible_se_avisa_por_su_nombre():
    check = check_tls({"tienda": 40, "certifi": "/rota/cacert.pem", "bundle": 0, "fuente": "x"})
    assert check.status == "warn"
    assert "no cargó" in check.detail


def test_el_informe_real_no_inventa_un_almacen():
    # La cuenta tiene que ser la medida, no un número que el módulo declare.
    real = len(ssl.create_default_context().get_ca_certs())
    informe = tls.trust_store()
    assert informe["tienda"] == real, (informe["tienda"], real)
    assert isinstance(informe["bundle"], int)
    if not informe["certifi"]:
        assert informe["bundle"] == 0
    assert check_tls(informe).status in {"ok", "warn", "fail"}


def _certifi_de_postiza(donde):
    modulo = types.ModuleType("certifi")
    modulo.where = lambda: str(donde)
    return modulo


CA_DE_PRUEBA = pathlib.Path(__file__).parent / "fixtures" / "ca_de_prueba.crt"


def test_el_bundle_de_certifi_se_cuenta_de_verdad(monkeypatch):
    # Un certificado de autoridad de juguete, recién hecho para la prueba: si el
    # informe no lo ve, el médico está anunciando un almacén que no carga.
    monkeypatch.setitem(sys.modules, "certifi", _certifi_de_postiza(CA_DE_PRUEBA))
    informe = tls.trust_store()
    assert informe["certifi"] == str(CA_DE_PRUEBA)
    assert informe["bundle"] == informe["tienda"] + 1, informe
    assert "certifi" in informe["fuente"]


def test_un_certifi_roto_se_notifica_como_roto(tmp_path, monkeypatch):
    roto = tmp_path / "cacert.pem"
    roto.write_text("esto no es un certificado\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "certifi", _certifi_de_postiza(roto))
    informe = tls.trust_store()
    assert informe["certifi"] == str(roto)
    assert informe["bundle"] == 0, informe
    assert "certifi" not in informe["fuente"], informe
    assert check_tls(informe).status == "warn"


def test_run_checks_lleva_la_linea_de_tls():
    from core.config import load_settings

    claves = [check.key for check in run_checks(load_settings(), project_root=".", env={})]
    assert "tls" in claves
