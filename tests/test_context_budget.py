"""/context: el desglose del prompt se mide, no se estima a ojo."""

from __future__ import annotations

import json
import pathlib
import sys

from conftest import ScriptedGateway, build_loop
from core.context.budget import breakdown, estimate_tokens


def _system() -> str:
    return (
        "Eres Nova, un agente local en Windows.\n\n"
        "<entorno>\nSistema: Windows\nWorkspace: /tmp/p\n</entorno>\n\n"
        "HERRAMIENTAS:\n- read_file(path)\n- write_file(path,content)\n\n"
        "FORMATO OBLIGATORIO.\n"
        "REGLAS:\n1. No inventes.\n\n"
        "<project_rules>\nConvenciones del proyecto aportadas por el usuario.\nusa ruff\n</project_rules>\n\n"
        "<skills>\nHabilidades del proyecto.\n- testing: corre pytest\n</skills>\n\n"
        "<plan_mode>\nMODO PLAN: solo lectura.\n</plan_mode>"
    )


def _messages():
    return [
        {"role": "system", "content": _system()},
        {"role": "user", "content": "[RESUMEN PREVIO]\n- se habló del parser"},
        {"role": "assistant", "content": "respuesta anterior"},
        {"role": "user", "content": "<observation tool=\"read_file\" status=\"ok\">\nhola mundo\n</observation>"},
        {
            "role": "user",
            "content": (
                "<untrusted_memory>\nMEMORIAS RELEVANTES:\n-_UNIT\n</untrusted_memory>\n\n"
                "PETICIÓN DEL USUARIO:\narregla el bug"
            ),
        },
    ]


def _section(report, name):
    return next((item for item in report["secciones"] if item["parte"] == name), None)


def test_the_system_prompt_is_split_on_its_own_markers():
    report = breakdown(_messages(), context_window=4096, reserve_tokens=256)

    for name in (
        "instrucciones base",
        "entorno",
        "catálogo de herramientas",
        "reglas del proyecto",
        "habilidades",
        "modo plan",
    ):
        assert _section(report, name), name

    # El corte es limpio: midiendo solo el system, las secciones suman exactas
    # (ni solapan cabeceras ni pierden texto entre ellas).
    solo = breakdown([{"role": "system", "content": _system()}], context_window=4096)
    assert sum(int(item["caracteres"]) for item in solo["secciones"]) == len(_system())


def test_history_observations_memory_and_request_are_separate_rows():
    report = breakdown(_messages(), context_window=4096, reserve_tokens=256)

    assert _section(report, "resumen de charla")["caracteres"] > 0
    assert _section(report, "observaciones de herramientas")["caracteres"] > 0
    assert _section(report, "memoria y RAG")["caracteres"] > 0
    assert _section(report, "petición actual")["caracteres"] >= len("arregla el bug")
    assert _section(report, "histórico literal") is None
    assert _section(report, "acciones del modelo")["caracteres"] == len("respuesta anterior")


def test_the_sections_explain_the_prompt_without_inventing_room():
    messages = _messages()
    report = breakdown(messages, context_window=4096, reserve_tokens=256)

    content = sum(len(str(message["content"])) for message in messages)
    total = sum(int(item["caracteres"]) for item in report["secciones"])
    # Las envolturas (<untrusted_memory>, el rótulo de la petición) no se
    # duplican: se mide lo que hay, nunca más de lo que ocupa.
    assert total <= content
    assert total >= content * 0.85
    assert report["caracteres"] == total
    assert report["tokens_estimados"] == sum(int(i["tokens_est"]) for i in report["secciones"])


def test_the_budget_math_reports_usage_and_margin():
    report = breakdown(_messages(), context_window=4096, reserve_tokens=1000)

    assert report["presupuesto_entrada"] == 3096
    assert report["uso_ratio"] == round(report["tokens_estimados"] / 3096, 3)
    assert report["sobran"] == 3096 - report["tokens_estimados"]


def test_an_empty_prompt_is_reported_as_such():
    report = breakdown([], context_window=2048, reserve_tokens=0)

    assert report["secciones"] == []
    assert report["caracteres"] == 0
    assert report["uso_ratio"] == 0.0


def test_the_bridge_reports_and_hides_the_failure(monkeypatch, tmp_path):
    import importlib.util
    from types import SimpleNamespace

    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    seen = []
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.session_id = "sesion-del-puente"
    bridge.orchestrator = SimpleNamespace(
        context_report=lambda session_id="": seen.append(session_id) or {"status": "success", "secciones": []}
    )

    assert bridge.get_context_report("")["status"] == "success"
    assert seen == ["sesion-del-puente"]

    def explode(session_id=""):
        raise RuntimeError("boom sk-live")

    bridge.orchestrator = SimpleNamespace(context_report=explode)
    result = bridge.get_context_report("s1")

    assert result == {"status": "error", "error": "No se pudo medir el contexto."}
    assert "sk-live" not in result["error"]


def test_the_context_viewer_is_wired_in_the_ui():
    html = (
        pathlib.Path(__file__).resolve().parent.parent / "ui" / "index.html"
    ).read_text(encoding="utf-8")

    assert 'id="context-btn"' in html
    assert 'addEventListener("click", showContext)' in html
    assert "api().get_context_report(state.sessionId)" in html
    # el bloque reutilizado se llena con textContent: nunca con HTML interpretado
    assert 'box.textContent = contextText(report);' in html
    assert 'contextBtn.disabled = !state.sessionId' in html


def test_estimate_tokens_grows_with_the_text():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hola") == 2
    assert estimate_tokens("x" * 350) > estimate_tokens("x" * 35)


def test_the_loop_measures_the_prompt_it_actually_sends(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>leído</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("lee a.txt")

    assert result.status == "success"
    report = loop.last_prompt
    names = {item["parte"] for item in report["secciones"]}
    assert report["llamada"] in {1, 2}
    assert "catálogo de herramientas" in names
    assert "petición actual" in names
    assert "observaciones de herramientas" in names
    assert report["caracteres"] > 0
    assert report["ventana"] == loop.assembler.context_window
    assert json.dumps(report, ensure_ascii=False)
