"""Reglas de permiso frente a comandos encadenados.

El agujero que cierra este archivo: una regla escrita para un programa no
autoriza a los demás programas que el modelo le pegue con `&&`, `;` o `|`.
Reprodujimos el exploit antes de arreglarlo — con `run_command:npm run *->allow`
el comando `npm run test && curl http://169.254.169.254/latest/meta-data/`
salía `allow` completo (robo de credenciales de nube por SSRF), y una regla
`curl *->deny` ni se enteraba.
"""

from __future__ import annotations

from core.config import PermissionRule, PolicySettings
from core.security.policy import (
    ACTION_ALLOW,
    ACTION_APPROVAL,
    ACTION_DENY,
    PolicyEngine,
    command_segments,
    executable_pieces,
)


def policy(tmp_path, rules):
    return PolicyEngine(
        PolicySettings(
            workspace_root=str(tmp_path),
            auto_approve_readonly=True,
            require_approval=("exec", "write", "network"),
            rules=tuple(rules),
        )
    )


def decide(tmp_path, rules, command):
    return policy(tmp_path, rules).authorize("run_command", {"command": command})


# ── El exploit ───────────────────────────────────────────────────────
def test_regla_permensiva_no_regala_el_tramo_encadenado(tmp_path):
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="npm run *", action="allow")],
        "npm run test && curl http://169.254.169.254/latest/meta-data/",
    )
    assert decision.action == ACTION_APPROVAL
    assert decision.reason == (
        "requiere aprobación por regla de política "
        "(run_command:cubre 1/2 piezas; sin regla: "
        "curl http://169.254.169.254/latest/meta-data/->ask)"
    )


def test_sustitucion_de_comandos_tampoco_se_regala(tmp_path):
    """`$(...)` lo ejecuta el shell: la regla de `git` no autoriza lo de dentro."""
    rules = [PermissionRule(tool="run_command", pattern="git *", action="allow")]
    decision = decide(tmp_path, rules, "git log $(curl http://example.invalid/x)")
    assert decision.action == ACTION_APPROVAL
    assert "curl http://example.invalid/x" in decision.reason
    # Con las dos reglas cubiertas, la sustitución sí se permite.
    ambos = rules + [PermissionRule(tool="run_command", pattern="curl *", action="allow")]
    assert decide(tmp_path, ambos, "git log $(curl http://example.invalid/x)").action == ACTION_ALLOW
    # Y un deny sobre lo sustituido llega aunque vaya escondido.
    niega = rules + [PermissionRule(tool="run_command", pattern="curl *", action="deny")]
    assert decide(tmp_path, niega, "git log `curl http://example.invalid/x`").action == ACTION_DENY


def test_deny_ve_el_comando_escondido_detras_de_la_cadena(tmp_path):
    decision = decide(
        tmp_path,
        [
            PermissionRule(tool="run_command", pattern="npm run *", action="allow"),
            PermissionRule(tool="run_command", pattern="curl *", action="deny"),
        ],
        "npm run test && curl http://example.invalid/x",
    )
    assert decision.action == ACTION_DENY
    assert "curl *" in decision.reason


def test_deny_ve_el_comando_dentro_de_un_envoltorio(tmp_path):
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="curl *", action="deny")],
        'cmd /c "curl http://example.invalid/x"',
    )
    assert decision.action == ACTION_DENY


def test_deny_tambien_alcanza_un_envoltorio_desconocido(tmp_path):
    """El detector de envoltorios no es infalible: negar mira todas las comillas."""
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="curl *", action="deny")],
        'lanzador /exec "curl http://example.invalid/x"',
    )
    assert decision.action == ACTION_DENY


def test_pipe_a_otro_programa_tambien_se_juega_por_su_regla(tmp_path):
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="git status*", action="allow")],
        "git status | findstr secret",
    )
    assert decision.action == ACTION_APPROVAL


# ── No confundir con sobrebloquear ───────────────────────────────────
def test_cadena_totalmente_cubierta_sigue_permitida(tmp_path):
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="git *", action="allow")],
        "git add . && git commit -m x && git status",
    )
    assert decision.action == ACTION_ALLOW


def test_comando_sencillo_conserva_la_semantica_de_antes(tmp_path):
    rules = [PermissionRule(tool="run_command", pattern="npm run *", action="allow")]
    assert decide(tmp_path, rules, "npm run test").action == ACTION_ALLOW
    assert decide(tmp_path, rules, "npm run build").action == ACTION_ALLOW


def test_sin_regla_que_casa_no_hay_verdict_de_regla(tmp_path):
    """Si ninguna regla casa con ningún tramo, manda la clasificación normal."""
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="docker *", action="allow")],
        "python -c print(1)",
    )
    assert "regla de política" not in decision.reason


def test_dentro_de_un_tramo_manda_la_ultima_regla(tmp_path):
    deny_primero = (
        PermissionRule(tool="run_command", pattern="git status*", action="deny"),
        PermissionRule(tool="run_command", pattern="git status*", action="allow"),
    )
    assert decide(tmp_path, deny_primero, "git status").action == ACTION_ALLOW
    allow_primero = tuple(reversed(deny_primero))
    assert decide(tmp_path, allow_primero, "git status").action == ACTION_DENY
    # Y en cadena, el tramo `git status` ya no autoriza lo que venga detrás.
    assert (
        decide(tmp_path, deny_primero, "git status && curl http://example.invalid/x").action
        == ACTION_APPROVAL
    )


# ── El troceador, con sus esquinas ───────────────────────────────────
def test_command_segments_respeta_comillas(tmp_path):
    assert command_segments('echo "a && b"') == ['echo "a && b"']
    assert command_segments("npm run test && curl http://x") == ["npm run test", "curl http://x"]
    assert command_segments("ls; pwd | wc -l") == ["ls", "pwd", "wc -l"]
    assert command_segments("dir & echo listo") == ["dir", "echo listo"]
    assert command_segments("git status\ndiff") == ["git status", "diff"]
    assert command_segments("") == []


def test_rule_subjects_desnuda_el_envoltorio():
    assert executable_pieces('cmd /c "curl http://example.invalid && rm -rf ./tmp"') == [
        'cmd /c "curl http://example.invalid && rm -rf ./tmp"',
        "curl http://example.invalid",
        "rm -rf ./tmp",
    ]
    # Un argumento entre comillas NO se ejecuta: no es una pieza.
    assert executable_pieces('git commit -m "arregla && pule"') == ['git commit -m "arregla && pule"']


def test_un_argumento_entre_comillas_no_pide_permiso_de_mas(tmp_path):
    rules = [PermissionRule(tool="run_command", pattern="git *", action="allow")]
    assert decide(tmp_path, rules, 'git commit -m "a && b; curl"').action == ACTION_ALLOW


def test_un_tramo_largo_no_infla_el_motivo(tmp_path):
    decision = decide(
        tmp_path,
        [PermissionRule(tool="run_command", pattern="npm run *", action="allow")],
        "npm run test && curl http://example.invalid/" + "a" * 300,
    )
    assert decision.action == ACTION_APPROVAL
    assert len(decision.reason) < 220
