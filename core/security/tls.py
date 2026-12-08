"""Diagnóstico de certificados TLS: dónde mira Nova y qué decir cuando algo falla.

Dos promesas sujetas a prueba:

* Nova nunca desactiva la comprobación del certificado. Este módulo no construye
  contextos ni devuelve banderas para relajarlos: sólo informa y traduce errores.
  ``check_hostname`` y ``verify_mode`` siguen encendidos en cada llamada de red.
* Un fallo de verificación no puede llegar al usuario como texto de OpenSSL. Aquí
  se convierte en una acción concreta en español.
"""

from __future__ import annotations

import ssl
from typing import Any, Dict, Optional

#: Marcadores que OpenSSL deja en el mensaje. De más específico a más general:
#: el primero que aparece decide el aviso.
_MARCAS = (
    ("certificate has expired", "caducado"),
    ("unable to get local issuer certificate", "emisor"),
    ("unable to get issuer certificate", "emisor"),
    ("self signed certificate", "emisor"),
    ("self-signed certificate", "emisor"),
    ("unable to verify the first certificate", "emisor"),
    ("hostname mismatch", "nombre"),
    ("certificate verify failed", "emisor"),
    ("certificate_verify_failed", "emisor"),
)

_ACCION_EMISOR_CABECERA = (
    "ninguna autoridad que este Nova conoce firma ese certificado. Suele ser un "
    "router, un firewall de empresa o un antivirus que revisa el tráfico cifrado. "
)
_PISTA_FIRMANTE = (
    "Para averiguar quién lo firmó sin tocar código: abre esa misma dirección en tu "
    "navegador, toca el candado y mira el campo «Emitido por». Si ahí aparece tu "
    "router, tu firewall o tu antivirus, ésa es la causa. "
)
_PISTA_PEM = (
    "Descarga después ese certificado raíz en formato .pem y apunta la variable de "
    "entorno SSL_CERT_FILE a su archivo, o añádelo a los certificados del sistema. "
)
_ACCION_CIERRE = (
    "Nova no desactiva la comprobación de certificados porque eso dejaría la "
    "conversación al descubierto."
)
_ACCION_CADUCADO = (
    "el certificado del servidor caducó. Revisa la hora y la fecha de tu equipo "
    "(un reloj descolocado rompe HTTPS) y vuelve a intentarlo más tarde."
)
_ACCION_NOMBRE = (
    "el certificado no corresponde al dominio al que Nova se conecta. Puede haber "
    "otra máquina en medio o una dirección mal escrita en la configuración."
)
_ACCION_ALMACEN = (
    "este Python no tiene ni un solo certificado de autoridad, así que Nova no "
    "puede comprobar ninguna conexión cifrada. Usa el entorno de Nova "
    "(venv\\Scripts\\python.exe), que trae certifi, o instala certifi con "
    "python -m pip install certifi."
)
_ACCION_MANO = (
    "el intercambio de certificados falló antes de poder hablar. Suele ser un proxy "
    "o un antivirus que intercepta HTTPS; revisa esa configuración. Nova no "
    "desactiva la comprobación de certificados."
)


def _cadena_de_textos(exc: BaseException) -> str:
    """Texto del error y de todo lo que lo encadenó, en minúsculas."""
    trozos = []
    visto = set()
    pila = [exc]
    while pila:
        actual = pila.pop()
        if actual is None or id(actual) in visto:
            continue
        visto.add(id(actual))
        trozos.append(f"{type(actual).__name__} {actual}")
        pila.append(getattr(actual, "__cause__", None))
        pila.append(getattr(actual, "__context__", None))
        for arg in getattr(actual, "args", ()):
            if isinstance(arg, BaseException):
                pila.append(arg)
    return " ".join(str(t) for t in trozos).lower()


def trust_store() -> Dict[str, Any]:
    """Qué ve realmente el Python que ejecuta Nova, sin tocar la red."""
    tienda = len(ssl.create_default_context().get_ca_certs())
    informe: Dict[str, Any] = {
        "tienda": tienda,
        "certifi": "",
        "bundle": 0,
        "fuente": "almacén del sistema" if tienda else "ninguno",
    }
    try:
        import certifi
    except ImportError:
        return informe
    informe["certifi"] = certifi.where()
    contexto = ssl.create_default_context()
    try:
        contexto.load_verify_locations(cafile=informe["certifi"])
    except (OSError, ssl.SSLError):
        return informe
    informe["bundle"] = len(contexto.get_ca_certs())
    informe["fuente"] = "almacén del sistema + certifi"
    return informe


def certificate_problem(exc: BaseException, destino: str = "") -> Optional[str]:
    """Aviso en español si el error es de certificados; ``None`` si no lo es.

    ``destino`` es el nombre con el que el usuario conoce el servicio (Groq, la
    web que se pidió) y sólo se usa para redactar.
    """
    texto = _cadena_de_textos(exc)
    motivo = next((clase for marca, clase in _MARCAS if marca in texto), "")
    if not motivo:
        if not isinstance(exc, ssl.SSLError) and "sslerror" not in texto and "ssl:" not in texto:
            return None
        motivo = "mano"
    acento = f" ({destino})" if destino else ""
    informe = trust_store()
    if informe["tienda"] == 0:
        return f"Nova no pudo cifrar la conexión{acento}: {_ACCION_ALMACEN}"
    if motivo == "caducado":
        return f"Nova no pudo cifrar la conexión{acento}: {_ACCION_CADUCADO}"
    if motivo == "nombre":
        return f"Nova no pudo cifrar la conexión{acento}: {_ACCION_NOMBRE}"
    if motivo == "mano":
        return f"Nova no pudo establecer el canal cifrado{acento}: {_ACCION_MANO}"
    return (
        f"Nova no pudo cifrar la conexión{acento}: {_ACCION_EMISOR_CABECERA}"
        f"{_PISTA_FIRMANTE}{_palabras_almacen(informe)}{_PISTA_PEM}{_ACCION_CIERRE}"
    )


def _palabras_almacen(informe: Dict[str, Any]) -> str:
    """Qué decir del almacén según lo que este Nova tiene cargado de verdad.

    Decir «instala certifi» cuando ya carga cien autoridades manda al usuario a
    reinstalar algo que no es el problema; la cuenta sale de `trust_store()`.
    """
    if informe["bundle"]:
        return (
            f"Nova ya conoce {informe['tienda']} autoridades del sistema y "
            f"{informe['bundle']} de certifi, así que reinstalar certifi no es la "
            "solución: falta la del equipo que está firmando. "
        )
    return (
        f"Nova sólo trae {informe['tienda']} autoridades del sistema y ningún paquete "
        "certifi; instala certifi en el entorno de Nova "
        "(venv\\Scripts\\python -m pip install certifi) por si con eso basta. "
    )


def doctor_detalle() -> str:
    """Una línea para ``--doctor``: de dónde saca Nova las autoridades."""
    informe = trust_store()
    if not informe["tienda"] and not informe["bundle"]:
        return "sin ninguna autoridad de certificación disponible"
    base = f"{informe['tienda']} certificados del almacén del sistema"
    if informe["bundle"]:
        base += f"; {informe['bundle']} cargando el paquete certifi ({informe['certifi']})"
    return base
