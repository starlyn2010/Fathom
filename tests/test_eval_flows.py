"""Los flujos de evals son datos: se validan antes de confiar en su veredicto."""

from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.agent import protocol  # noqa: E402
from evals import run_evals  # noqa: E402

ACTIONS = {
    "turn",
    "checkpoints",
    "diff",
    "rewind",
    "compact",
    "subagents",
    "context",
    "remember",
    "shells",
    "permission",
    "proyecto",
    "init",
    "steer",
}
EXPECT_KEYS = {
    "status",
    "tools",
    "files",
    "files_absent",
    "messages",
    "count",
    "row",
    "parallel",
    "removed",
    "mode",
    "medido",
    "count_min",
    "count_max",
    "autocompacts_min",
    "calls",
    "contains",
    "absent",
    "diff_contains",
    "keys_absent",
}


def _flows():
    return run_evals._load("flows.jsonl")


@pytest.fixture(autouse=True)
def _restore_session_dir(monkeypatch):
    """`_run_flow` repoints DATA_DIR; that must not leak into other tests."""
    import core.memory.session_manager as session_module

    monkeypatch.setattr(session_module, "DATA_DIR", session_module.DATA_DIR)


def test_the_suite_loads_and_has_unique_ids():
    flows = _flows()
    assert len(flows) >= 4
    ids = [flow["id"] for flow in flows]
    assert len(ids) == len(set(ids))


def test_every_flow_uses_known_actions_and_expectations():
    for flow in _flows():
        steps = flow.get("steps") or []
        assert steps, f"{flow['id']} no tiene pasos"
        for step in steps:
            assert step.get("action") in ACTIONS, f"{flow['id']}: acción {step.get('action')!r}"
            for key in (step.get("expect") or {}):
                assert key in EXPECT_KEYS, f"{flow['id']}: expect {key!r} no existe"
            for key in (flow.get("expect") or {}):
                assert key in EXPECT_KEYS, f"{flow['id']}: expect global {key!r} no existe"


def test_scripted_actions_are_really_parsable():
    """Un guion mal escapido hace que el flujo pase por otro motivo: no lo permitimos."""
    for flow in _flows():
        for entry in flow.get("script") or []:
            if "<action>" not in entry:
                continue
            kind, payload = protocol.parse_response(entry)
            assert kind == "action", f"{flow['id']}: acción no parseable {entry[:80]!r}"
            assert payload[0], f"{flow['id']}: herramienta vacía en {entry[:80]!r}"


def test_the_flow_harness_keeps_the_repo_outside_its_workspace(tmp_path, monkeypatch):
    """Ningún flujo puede dejar una sola entrada en el repo: se compara el listado completo."""
    checkpoint_root = os.path.join(ROOT, "data", "checkpoints")
    sessions_root = os.path.join(ROOT, "data", "sessions")
    before = (_listing(checkpoint_root), _listing(sessions_root))
    flow = {
        "id": "aisla",
        "session": "aisla-flujo",
        "setup": {"nota.txt": "ORIGINAL\n"},
        "script": [
            '<action>{"tool":"read_file","args":{"path":"nota.txt"}}</action>',
            '<action>{"tool":"write_file","args":{"path":"nota.txt","content":"X\\n"}}</action>',
            "<final>listo</final>",
        ],
        "steps": [{"action": "turn", "goal": "escribe X en nota.txt", "expect": {"status": "success"}}],
    }

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    assert not os.path.exists(os.path.join(ROOT, "nota.txt"))
    assert (_listing(checkpoint_root), _listing(sessions_root)) == before, (
        "un flujo escribió en el repo: "
        f"{_listing(checkpoint_root)} vs {before[0]} / {_listing(sessions_root)} vs {before[1]}"
    )


def _listing(path):
    return sorted(os.listdir(path)) if os.path.isdir(path) else []


def _estado_repo():
    """Hash de todo lo que Nova escribe en el repo al funcionar: memoria, logs y ajustes."""
    firmas = {}
    for base in ("data", "logs", ".fathom"):
        raiz = os.path.join(ROOT, base)
        for dirpath, dirnames, filenames in os.walk(raiz):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                path = os.path.join(dirpath, name)
                try:
                    with open(path, "rb") as handle:
                        firmas[path] = hashlib.sha256(handle.read()).hexdigest()
                except OSError:
                    firmas[path] = "ilegible"
    return firmas


def test_toda_la_bateria_de_evals_deja_el_repo_intacto():
    """El paso bloqueante de CI no puede escribir en la memoria ni los logs reales.

    `run_evals` promete en su docstring que un eval no pisa el `data/` del repo. No se
    cumplía: el `Tracer` y la `MemoryEngine` se abren en `Orchestrator.__init__` con las
    rutas del repo y el bucle conserva sus propias referencias, así que reasignarlos
    después no cortaba nada. Un `python evals/run_evals.py` añadía ~15 KB de trazas y
    ~1.3 KB de auditoría (con eventos falsos de `write_file success`) a los logs del
    usuario y reescribía su memoria de largo plazo. Se compara el hash de cada archivo,
    no el listado: un append en un log existente no cambia ningún nombre.
    """
    flows = _flows()
    before = _estado_repo()

    report = run_evals.evaluate([], [], flows)

    after = _estado_repo()
    assert report["flows"]["total"] == len(flows), "la batería no corrió todos los flujos"
    suspendidos = {item["id"]: item["failures"] for item in report["results"] if not item["passed"]}
    assert not suspendidos, suspendidos
    assert after == before, "el run de evals tocó el estado real del repo: " + ", ".join(
        sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    )


def test_the_compact_flow_passes_end_to_end():
    flow = next(item for item in _flows() if item["id"] == "compact_mantiene_contexto")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    assert result["kind"] == "flow"


def test_the_autocompact_flow_passes_end_to_end():
    """Un turno que desborda se pliega solo, por el Orchestrator real y su config."""
    flow = next(item for item in _flows() if item["id"] == "auto_compact_dobla_un_turno_lleno")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    # Control positivo: sin la ventana prestada no hay desbordamiento, y sin
    # `autocompacts_min` el flujo pasaría aunque el arnés no plegara nada.
    assert int(flow.get("input_budget") or 0) > 0
    pasos = [step for step in flow["steps"] if step.get("action") == "turn"]
    assert any("autocompacts_min" in (step.get("expect") or {}) for step in pasos)


@pytest.mark.parametrize("flow_id", ["lote_de_subagentes_en_paralelo", "subagentes_en_serie_con_motor_local"])
def test_the_subagent_batch_flows_pass(flow_id):
    flow = next(item for item in _flows() if item["id"] == flow_id)

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]


def test_the_permission_rule_flow_passes():
    """El flujo que se salta el camino real: YAML del config -> reglas -> política."""
    flow = next(item for item in _flows() if item["id"] == "reglas_de_permiso_por_pieza")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    assert flow.get("rules"), "el flujo debe llevar sus reglas por config.yaml, no por código"


def test_the_multi_target_rule_flow_passes():
    """apply_patch, subagentes, URL y glob: la regla se mide en el objetivo real."""
    flow = next(item for item in _flows() if item["id"] == "reglas_de_permiso_por_objetivo")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    assert flow.get("rules"), "el flujo debe llevar sus reglas por config.yaml, no por código"
    # Control positivo: si el parche cubierto no se escribiera de verdad, los
    # pasos "files_absent" pasarían sin hacer nada y el flujo sería decorativo.
    controles = [step for step in flow["steps"] if (step.get("expect") or {}).get("files")]
    assert controles, "el flujo necesita un paso que compruebe que el parche permitido se aplicó"


def test_the_patch_rewind_flow_passes():
    """Un turno de `apply_patch` se rebobina: el archivo borrado vuelve y el creado se va."""
    flow = next(item for item in _flows() if item["id"] == "el_parche_multiarchivo_se_rebobina")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    # Sin control positivo el flujo sería decorativo: los "files_absent" del final
    # pasarían igual si el parche nunca hubiera escrito nada.
    assert any((step.get("expect") or {}).get("files") for step in flow["steps"][:1])


def test_the_project_folder_flow_passes():
    """Cambiar de proyecto desde dentro: la cárcel se muda y lo ajeno no se rebobina."""
    flow = next(item for item in _flows() if item["id"] == "proyecto_nueva_carpeta")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]
    steps = {step["action"]: step for step in flow["steps"]}
    assert "proyecto" in steps and "rewind" in steps, "el cuento necesita el salto y su rebobinado"


def test_the_project_folder_flow_catches_a_stuck_jail(monkeypatch):
    """Si `set_workspace` no moviera la cárcel, el flujo tiene que romperse."""
    from core.security.policy import PolicyEngine

    monkeypatch.setattr(PolicyEngine, "set_root", lambda self, path: self.root)
    flow = next(item for item in _flows() if item["id"] == "proyecto_nueva_carpeta")

    result = run_evals._run_flow(flow)

    assert result["passed"] is False
    assert any("nueva/tercero.txt" in failure for failure in result["failures"]), result["failures"]


def test_the_project_folder_flow_catches_a_blind_rewind_guard(monkeypatch):
    """Si el rebobinado no mirara en qué carpeta se escribió, el flujo tiene que romperse."""
    from core.security.checkpoints import CheckpointStore

    monkeypatch.setattr(CheckpointStore, "_foreign_root", lambda self, manifest: "")
    flow = next(item for item in _flows() if item["id"] == "proyecto_nueva_carpeta")

    result = run_evals._run_flow(flow)

    assert result["passed"] is False
    assert any("#4:rewind" in failure for failure in result["failures"]), result["failures"]


def test_the_init_flow_passes():
    """`/init` mide el disco, escribe AGENTS.md y el turno siguiente lo lleva en el prompt."""
    flow = next(item for item in _flows() if item["id"] == "el_init_mide_el_proyecto_y_el_modelo_lo_lee")

    result = run_evals._run_flow(flow)

    assert result["passed"] is True, result["failures"]


def test_the_init_flow_catches_rules_that_never_reach_the_prompt(monkeypatch):
    """Escribir el archivo no basta: si las reglas no entran en el prompt, el flujo se rompe."""
    from core.context import project_rules

    monkeypatch.setattr(project_rules, "load", lambda *args, **kwargs: "")
    flow = next(item for item in _flows() if item["id"] == "el_init_mide_el_proyecto_y_el_modelo_lo_lee")

    result = run_evals._run_flow(flow)

    assert result["passed"] is False
    assert any("#2:turn" in failure for failure in result["failures"]), result["failures"]


def test_the_init_flow_catches_an_unmeasured_file(monkeypatch):
    """Si el escáner no sacara los comandos del repo, el archivo no valdría nada y se nota."""
    from core.context import bootstrap

    monkeypatch.setattr(bootstrap, "_commands", lambda root: [])
    flow = next(item for item in _flows() if item["id"] == "el_init_mide_el_proyecto_y_el_modelo_lo_lee")

    result = run_evals._run_flow(flow)

    assert result["passed"] is False
    assert any("#1:init" in failure for failure in result["failures"]), result["failures"]


def test_un_numero_inflado_tambien_rompe_el_flow():
    """Un conteo solo se cree si puede fallar por pasarse, no solo por faltar."""
    inflado = []
    run_evals._flow_expect(inflado, "#1:init", {"count_min": 1, "count_max": 6}, {"count": 99})
    assert any("#1:init" in fallo and "99" in fallo for fallo in inflado), inflado

    correcto = []
    run_evals._flow_expect(correcto, "#1:init", {"count_min": 1, "count_max": 6}, {"count": 2})
    assert correcto == []
