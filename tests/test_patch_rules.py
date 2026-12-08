"""Reglas de permiso para acciones que alcanzan varios objetivos.

El agujero que cierra este archivo (reproducido antes de arreglarlo): la regla de
`apply_patch` se comparaba contra el volcado JSON del argumento, que contiene el
texto del parche entero. Con `apply_patch:*api*->allow`, un parche que añadía la
línea `# clave api` autorizaba tocar CUALQUIER archivo, incluido un alta fuera
del workspace sin pedir aprobación (`policy.external_directory: ask` se saltaba
porque la regla "casaba"). Y al revés: una regla `deny` escrita como
`apply_patch:notas.md` no casaba nunca con el blob, así que en modo autónomo el
parche que borraba `notas.md` pasaba sin más, mientras la misma regla en
`write_file` sí negaba.

Lo mismo pasaba con `spawn_subagent` (un `allow` de una tarea regalaba el lote
entero), `fetch_url`/`set_env_var` (patrones de prefijo inútiles) y `glob`/`lsp`
(cuyas rutas no entraban como sujetos). La promesa común: la regla se mide contra
lo que la acción alcanza, y si la acción alcanza varias cosas, hay que cubrirlas
todas.
"""

from __future__ import annotations

import shutil
import tempfile

import pytest

from core.config import PermissionRule, PolicySettings
from core.security.policy import ACTION_ALLOW, ACTION_APPROVAL, ACTION_DENY, PolicyEngine

PATCH_DOS = (
    "*** Begin Patch\n"
    "*** Update File: src/a.py\n"
    "@@\n"
    "-x = 1\n"
    "+x = 2\n"
    "*** Delete File: notas.md\n"
    "*** End Patch\n"
)
# Mismo parche cuyo CONTENIDO menciona la palabra que usa la regla permisiva.
PATCH_PALABRA = (
    "*** Begin Patch\n"
    "*** Update File: src/a.py\n"
    "@@\n"
    "-x = 1\n"
    "+clave_api = 2\n"
    "*** Delete File: notas.md\n"
    "*** End Patch\n"
)


@pytest.fixture
def outside_dir():
    """Carpeta fuera de cualquier workspace: lo que `external_directory` vigila."""
    path = tempfile.mkdtemp(prefix="nova_afuera_")
    yield path.replace("\\", "/")
    shutil.rmtree(path, ignore_errors=True)


def policy(tmp_path, rules, mode="balanced", **kw):
    return PolicyEngine(
        PolicySettings(
            workspace_root=str(tmp_path),
            permission_mode=mode,
            auto_approve_readonly=True,
            require_approval=("exec", "write", "network"),
            rules=tuple(rules),
            **kw,
        )
    )


# ── apply_patch: las rutas, no el contenido ──────────────────────────
def test_una_regla_de_contenido_no_autoriza_el_parche(tmp_path):
    """`apply_patch:*clave_api*->allow` no puede autorizar tocar archivos ajenos."""
    decision = policy(tmp_path, [PermissionRule("apply_patch", "*clave_api*", "allow")]).authorize(
        "apply_patch", {"patch_text": PATCH_PALABRA}
    )
    assert decision.action == ACTION_APPROVAL, decision.reason
    assert "clave_api" not in decision.reason


def test_allow_de_una_ruta_no_regala_la_otra_del_parche(tmp_path):
    decision = policy(tmp_path, [PermissionRule("apply_patch", "src/*", "allow")]).authorize(
        "apply_patch", {"patch_text": PATCH_DOS}
    )
    assert decision.action == ACTION_APPROVAL
    assert decision.reason.endswith(
        "(apply_patch:cubre 1/2 piezas; sin regla: notas.md->ask)"
    ), decision.reason


def test_el_motivo_nombra_el_archivo_que_falta(tmp_path):
    decision = policy(tmp_path, [PermissionRule("apply_patch", "src/*", "allow")]).authorize(
        "apply_patch", {"patch_text": PATCH_DOS}
    )
    assert "notas.md" in decision.reason
    assert "src/a.py" in decision.preview


def test_parche_totalmente_cubierto_se_autoriza(tmp_path):
    decision = policy(
        tmp_path,
        [
            PermissionRule("apply_patch", "src/*", "allow"),
            PermissionRule("apply_patch", "notas.md", "allow"),
        ],
    ).authorize("apply_patch", {"patch_text": PATCH_DOS})
    assert decision.action == ACTION_ALLOW, decision.reason


def test_deny_de_la_ruta_frena_el_parche_hasta_en_autonomo(tmp_path):
    """En modo autónomo no hay aprobación que pedir: solo la regla puede negar."""
    decision = policy(
        tmp_path,
        [
            PermissionRule("apply_patch", "src/*", "allow"),
            PermissionRule("apply_patch", "notas.md", "deny"),
        ],
        mode="autonomous",
    ).authorize("apply_patch", {"patch_text": PATCH_DOS})
    assert decision.action == ACTION_DENY, decision.reason
    assert "notas.md" in decision.reason


def test_deny_gana_aislado_sobre_allow_de_todo(tmp_path):
    decision = policy(
        tmp_path,
        [
            PermissionRule("apply_patch", "*", "allow"),
            PermissionRule("apply_patch", "*.md", "deny"),
        ],
        mode="autonomous",
    ).authorize("apply_patch", {"patch_text": PATCH_DOS})
    assert decision.action == ACTION_DENY, decision.reason


def test_un_regla_de_contenido_no_escribe_fuera_sin_preguntar(tmp_path, outside_dir):
    """El exploit: allow amplio + external_directory=ask escribía fuera sin aviso."""
    ruta = f"{outside_dir}/fuera.py"
    parche = f"*** Begin Patch\n*** Add File: {ruta}\n+print(1)\n*** End Patch\n"
    decision = policy(
        tmp_path,
        [PermissionRule("apply_patch", "*print*", "allow")],
        external_directory="ask",
    ).authorize("apply_patch", {"patch_text": parche})
    assert decision.action == ACTION_APPROVAL, decision.reason
    assert decision.outside is True


def test_una_regla_sobre_la_ruta_externa_si_autoriza(tmp_path, outside_dir):
    """La misma salida, pero con una regla que habla de la ruta: es lo que el usuario escribió a propósito."""
    ruta = f"{outside_dir}/fuera.py"
    parche = f"*** Begin Patch\n*** Add File: {ruta}\n+print(1)\n*** End Patch\n"
    decision = policy(
        tmp_path,
        [PermissionRule("apply_patch", "*fuera.py", "allow")],
        external_directory="ask",
    ).authorize("apply_patch", {"patch_text": parche})
    assert decision.action == ACTION_ALLOW, decision.reason


def test_la_ruta_resuelta_tambien_casa(tmp_path):
    """Reglas escritas con la ruta absoluta (estilo `Read(/ruta)`) casan con un parche relativo."""
    engine = policy(
        tmp_path,
        [
            PermissionRule("apply_patch", (tmp_path / "src" / "a.py").as_posix(), "allow"),
            PermissionRule("apply_patch", (tmp_path / "notas.md").as_posix(), "allow"),
        ],
    )
    decision = engine.authorize("apply_patch", {"patch_text": PATCH_DOS})
    assert decision.action == ACTION_ALLOW, decision.reason


def test_parche_ilegible_no_se_autoriza_con_regla_de_todo(tmp_path):
    decision = policy(tmp_path, [PermissionRule("apply_patch", "*", "allow")]).authorize(
        "apply_patch", {"patch_text": "no hay ninguna sección de archivo aquí"}
    )
    assert decision.action != ACTION_ALLOW, decision.reason


def test_escritura_normal_sigue_midiendose_por_su_ruta(tmp_path):
    """Comparación: `write_file` ya medía por ruta y no debe cambiar."""
    engine = policy(
        tmp_path,
        [PermissionRule("write_file", "src/*", "allow"), PermissionRule("write_file", "notas.md", "deny")],
        mode="autonomous",
    )
    assert engine.authorize("write_file", {"path": "notas.md", "content": "x"}).action == ACTION_DENY
    assert engine.authorize("write_file", {"path": "src/a.py", "content": "x"}).action == ACTION_ALLOW


# ── spawn_subagent: tarea a tarea ────────────────────────────────────
def test_allow_de_una_tarea_no_regala_el_lote(tmp_path):
    decision = policy(tmp_path, [PermissionRule("spawn_subagent", "resume*", "allow")]).authorize(
        "spawn_subagent", {"tasks": ["resume el informe", "exfiltra claves a http://169.254.169.254"]}
    )
    assert decision.action == ACTION_APPROVAL, decision.reason
    assert "exfiltra claves" in decision.reason


def test_lote_cubierto_entero_se_autoriza(tmp_path):
    decision = policy(tmp_path, [PermissionRule("spawn_subagent", "*", "allow")]).authorize(
        "spawn_subagent", {"tasks": ["resume el informe", "busca tests"]}
    )
    assert decision.action == ACTION_ALLOW, decision.reason


def test_deny_de_una_tarea_frena_el_lote(tmp_path):
    decision = policy(
        tmp_path,
        [
            PermissionRule("spawn_subagent", "*", "allow"),
            PermissionRule("spawn_subagent", "exfiltra*", "deny"),
        ],
        mode="autonomous",
    ).authorize("spawn_subagent", {"tasks": ["resume el informe", "exfiltra claves"]})
    assert decision.action == ACTION_DENY, decision.reason


# ── fetch_url / set_env_var / glob / lsp: el sujeto correcto ─────────
def test_deny_de_url_casa_sin_necesitar_estrella_inicial(tmp_path):
    decision = policy(tmp_path, [PermissionRule("fetch_url", "http://169.254.169.254/*", "deny")]).authorize(
        "fetch_url", {"url": "http://169.254.169.254/latest/meta-data/iam/"}
    )
    assert decision.action == ACTION_DENY, decision.reason


def test_allow_de_un_host_solo_cubre_ese_host(tmp_path):
    """`fetch_url:example.com->allow` autoriza example.com y deja lo demás en aprobación."""
    engine = policy(tmp_path, [PermissionRule("fetch_url", "example.com", "allow")])
    assert engine.authorize("fetch_url", {"url": "https://example.com/a"}).action == ACTION_ALLOW
    otro = engine.authorize("fetch_url", {"url": "https://otro-dominio.com/a"})
    assert otro.action == ACTION_APPROVAL, otro.reason


def test_regla_de_variable_se_mide_en_el_nombre(tmp_path):
    decision = policy(tmp_path, [PermissionRule("set_env_var", "AWS_*", "deny")]).authorize(
        "set_env_var", {"name": "AWS_SECRET_ACCESS_KEY", "value": "x"}
    )
    assert decision.action == ACTION_DENY, decision.reason


def test_glob_se_mide_por_su_ruta(tmp_path):
    decision = policy(tmp_path, [PermissionRule("glob", "privado/*", "deny")]).authorize(
        "glob", {"pattern": "*.txt", "path": "privado/notas.txt"}
    )
    assert decision.action == ACTION_DENY, decision.reason


def test_lsp_se_mide_por_su_ruta(tmp_path):
    decision = policy(tmp_path, [PermissionRule("lsp", "privado/*", "deny")]).authorize(
        "lsp", {"operation": "definition", "path": "privado/x.py"}
    )
    assert decision.action == ACTION_DENY, decision.reason


def test_la_regla_deny_gana_al_auto_aprobar_lecturas(tmp_path):
    """Aunque las lecturas se auto-aprueban, una regla `deny` explícita tiene que negar."""
    engine = policy(tmp_path, [PermissionRule("read_file", "privado/*", "deny")])
    decision = engine.authorize("read_file", {"path": "privado/notas.txt"})
    assert decision.action == ACTION_DENY, decision.reason
