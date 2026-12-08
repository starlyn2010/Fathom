"""Política y ejecutor tienen que leer EL MISMO parche.

Reproducido: ``*** Add File: src/a.py\r*** Add File: secreto.py`` dentro de un
parche CRLF válido. El ejecutor normalizaba ``\r`` sueltos y abría dos secciones;
la política, que solo normalizaba ``\r\n``, veía una sola ruta con el segundo
encabezado pegado. Resultado: un ``allow apply_patch:src/*`` autorizaba sin
preguntar un parche que además escribía ``secreto.py``, y un
``deny apply_patch:secreto.py`` no disparaba porque la ruta negada estaba
enterrada dentro de otra cadena. En Windows lo tapaba un muro colateral (el ``:``
del encabezado activa el bloqueo de ADS); en POSIX no, y el contrato de "archivo
por archivo" se rompía igual.

Ahora un único punto de verdad: ``patch_lines``/``patch_header`` en
``core/security/policy.py``, que usa también ``core/tools/registry.py``.
"""

import pytest

from core.config import AgentLimits, PermissionRule, PolicySettings
from core.security.policy import PolicyEngine, parse_patch_summary
from core.tools.registry import ToolRegistry, _parse_patch


def _firmes(parche: str) -> str:
    return "\r\n".join(parche.split("\n"))


CORPUS = {
    "dos secciones": "*** Begin Patch\n*** Add File: src/a.py\n+x\n"
    "*** Delete File: notas.md\n*** End Patch\n",
    "fin de línea windows": _firmes("*** Begin Patch\n*** Add File: src/a.py\n+x\n"
                                     "*** End Patch\n"),
    "smuggling con \\r suelto": "*** Begin Patch\r*** Add File: src/a.py\r"
    "*** Add File: secreto.py\r+x\r*** End Patch",
    "smuggling dentro de CRLF": "*** Begin Patch\r\n*** Add File: src/a.py\r"
    "*** Add File: secreto.py\r\n+x\r\n*** End Patch\r\n",
    "basura tras End Patch": "*** Add File: src/a.py\n+x\n*** End Patch\n"
    "*** Add File: secreto.py\n+y\n",
    "sin marcadores": "*** Update File: src/a.py\n@@\n-x\n+y\n",
    "ruta entre comillas": '*** Add File: "src/a.py"\n+x\n*** End Patch\n',
    "ruta con espacios": "*** Add File: src/mi archivo.py\n+x\n*** End Patch\n",
    "parche vacío": "",
    "archivo en minúsculas": "*** add file: secreto.py\n+x\n*** End Patch\n",
    "doble espacio": "*** Add  File: secreto.py\n+x\n*** End Patch\n",
    "sin ruta": "*** Add File:\n+x\n*** End Patch\n",
}

# Cuantos casos tienen que ser legible-por-ambos de verdad, para que el test
# diferencial no pase por accidente si un día todos terminan en PatchError.
APLICABLES = {
    "dos secciones",
    "fin de línea windows",
    "smuggling con \\r suelto",
    "smuggling dentro de CRLF",
    "basura tras End Patch",
    "sin marcadores",
    "ruta entre comillas",
    "ruta con espacios",
}


def _policy(workspace: str, rules, mode: str = "balanced") -> PolicyEngine:
    return PolicyEngine(
        PolicySettings(
            workspace_root=workspace,
            permission_mode=mode,
            auto_approve_readonly=True,
            require_approval=("exec", "write", "network"),
            rules=rules,
        )
    )


@pytest.mark.parametrize("nombre", sorted(CORPUS))
def test_el_ejecutor_no_escribe_ningun_archivo_que_la_politica_no_name(nombre):
    """Todo archivo que ``_parse_patch`` prepara aparece en ``parse_patch_summary``."""
    parche = CORPUS[nombre]
    if nombre in APLICABLES:
        operaciones = _parse_patch(parche)
    else:
        with pytest.raises(Exception):
            operaciones = _parse_patch(parche)
        return
    aplicado = [f"{o['action']}:{o['path']}" for o in operaciones]
    nombrado = [f"{a}:{p}" for a, p in parse_patch_summary(parche)]
    assert aplicado == nombrado, f"{nombre}: aplica {aplicado}, la política ve {nombrado}"


def test_el_cr_suelto_deja_de_regalar_un_archivo_fuera_de_la_regla(tmp_path):
    """Un allow de ``src/*`` ya no autoriza el parche que también crea ``secreto.py``."""
    decision = _policy(str(tmp_path), [PermissionRule(tool="apply_patch", pattern="src/*", action="allow")]).authorize(
        "apply_patch", {"patch_text": CORPUS["smuggling dentro de CRLF"]}
    )
    assert decision.action == "approval"
    assert "secreto.py" in decision.reason


def test_la_ruta_negada_dentro_de_otra_linea_sigue_negada(tmp_path):
    rules = [
        PermissionRule(tool="apply_patch", pattern="src/*", action="allow"),
        PermissionRule(tool="apply_patch", pattern="secreto.py", action="deny"),
    ]
    decision = _policy(str(tmp_path), rules).authorize(
        "apply_patch", {"patch_text": CORPUS["smuggling dentro de CRLF"]}
    )
    assert decision.action == "deny"


def test_lo_que_cuelga_de_end_patch_no_pide_permiso(tmp_path):
    """El ejecutor no aplica nada tras ``*** End Patch``: la política tampoco pregunta."""
    decision = _policy(str(tmp_path), [PermissionRule(tool="apply_patch", pattern="src/*", action="allow")]).authorize(
        "apply_patch", {"patch_text": CORPUS["basura tras End Patch"]}
    )
    assert decision.action == "allow", decision.reason


def test_el_parche_ilegible_no_se_autoriza_por_tener_rutas(tmp_path):
    """"Archivo en minúsculas" no lo aplica nadie, así que no puede salir allow limpio."""
    for nombre in ("archivo en minúsculas", "doble espacio", "sin ruta"):
        decision = _policy(
            str(tmp_path), [PermissionRule(tool="apply_patch", pattern="*", action="allow")]
        ).authorize("apply_patch", {"patch_text": CORPUS[nombre]})
        assert decision.action != "allow", f"{nombre}: {decision.reason}"
