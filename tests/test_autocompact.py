"""Auto-compact: a full prompt is folded into a summary, not silently gutted.

Claude Code compacts when the window fills. Nova's `fit()` used to answer an
overflow by deleting the oldest action/observation pairs, so a long turn lost
the work it had already done and the model started re-reading files or, worse,
answered a different question. These tests pin the fold and its switches.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from conftest import ScriptedGateway, build_loop
from core.context import budget
from core.llm.types import LLMResult
from core.security.hooks import HookRunner

STEPS = 8


def _seed_files(root):
    for index in range(1, STEPS + 1):
        (root / f"f{index}.txt").write_text(
            f"MARCA{index}\n" + ("contenido de relleno " * 120), encoding="utf-8"
        )


def _reader(count: int) -> str:
    if count > STEPS:
        return "<final>listo</final>"
    return '<action>{"tool":"read_file","args":{"path":"f%d.txt"}}</action>' % count


def _run(workspace, **kwargs):
    _seed_files(workspace)
    gateway = ScriptedGateway(default=_reader)
    options = {"max_steps": STEPS + 2, "max_tool_calls": STEPS + 2, "repeat_action_limit": 20}
    options.update(kwargs)
    loop, _, _, _, _ = build_loop(gateway, workspace, **options)
    result = loop.start("lee todos los archivos uno por uno")
    return loop, gateway, result


def test_long_turn_folds_instead_of_dropping_its_first_steps(workspace):
    loop, gateway, result = _run(workspace, input_budget=1200)

    assert result.autocompacts >= 1
    last_prompt = "\n".join(message["content"] for message in gateway.calls[-1])
    assert "[RESUMEN PREVIO]" in last_prompt
    # The pair the old code deleted is still in front of the model.
    assert "f1.txt" in last_prompt
    assert "MARCA1" in last_prompt
    # ...and the fold bought room instead of spending more window.
    assert loop.assembler.tokens(gateway.calls[-1]) <= loop.assembler.input_budget
    # The extractive default costs no extra generation: one call per step.
    assert len(gateway.calls) == STEPS + 1


def test_request_survives_the_fold_verbatim(workspace):
    loop, gateway, result = _run(workspace, input_budget=1200)

    assert result.stop_reason == "final"
    last_prompt = "\n".join(message["content"] for message in gateway.calls[-1])
    assert "lee todos los archivos uno por uno" in last_prompt


def test_fold_is_capped_per_turn(workspace):
    _, _, one = _run(workspace, input_budget=1200, autocompact_folds=1)
    _, _, two = _run(workspace, input_budget=1200, autocompact_folds=2)

    assert one.autocompacts == 1
    assert two.autocompacts == 2


def test_cero_pliegues_apaga_el_auto_compact_sin_romper_el_turno(workspace):
    """0 es «apagado», no «un pliegue»: el turno tiene que terminar igual.

    El documento promete 0-4 y `0` es la manera de apagarlo sin tocar el
    interruptor `autocompact`; si 0 se comportara como 1 el usuario no podría
    apagar los pliegues desde el número.
    """
    _sin_pliegues = _run(workspace, input_budget=1200, autocompact_folds=0)
    _, gateway, result = _sin_pliegues

    assert result.autocompacts == 0
    assert result.stop_reason == "final"
    # Sin pliegue, el ajustador tira de los pares viejos: el resumen no aparece.
    assert "[RESUMEN PREVIO]" not in "\n".join(m["content"] for m in gateway.calls[-1])



def test_autocompact_off_restores_the_old_truncation(workspace):
    loop, gateway, result = _run(workspace, input_budget=1200, autocompact=False)

    assert result.autocompacts == 0
    prompts = ["\n".join(message["content"] for message in call) for call in gateway.calls]
    assert all("[RESUMEN PREVIO]" not in prompt for prompt in prompts)
    # Without the fold the oldest pair really is gone: that is the hole being closed.
    assert "f1.txt" not in prompts[-1]


def test_context_breakdown_labels_the_fold(workspace):
    loop, gateway, _ = _run(workspace, input_budget=1200)

    parts = {
        section["parte"]
        for section in budget.breakdown(
            gateway.calls[-1], context_window=loop.assembler.context_window
        )["secciones"]
    }
    assert "resumen de charla" in parts


def test_precompact_hook_can_veto_the_auto_fold(workspace, tmp_path):
    script = tmp_path / "hook.py"
    script.write_text(
        "import json, sys\n"
        "json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'deny', 'reason': 'prohibido compactar'}))\n",
        encoding="utf-8",
    )
    (tmp_path / ".fathom").mkdir(exist_ok=True)
    (tmp_path / ".fathom" / "hooks.json").write_text(
        json.dumps(
            {"hooks": {"PreCompact": [{"matcher": "auto", "command": [sys.executable, str(script)]}]}}
        ),
        encoding="utf-8",
    )
    _seed_files(workspace)
    gateway = ScriptedGateway(default=_reader)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=STEPS + 2, max_tool_calls=STEPS + 2,
        repeat_action_limit=20, input_budget=1200,
    )
    loop.hooks = HookRunner(str(tmp_path), enabled=True)

    result = loop.start("lee todos los archivos uno por uno")

    assert result.autocompacts == 0
    assert result.stop_reason == "final"
    prompts = ["\n".join(message["content"] for message in call) for call in gateway.calls]
    assert all("[RESUMEN PREVIO]" not in prompt for prompt in prompts)


class _SummarisingGateway(ScriptedGateway):
    """Answers the fold's summariser call distinctly, and can fail on demand."""

    def __init__(self, default, summary="VIÑETA_MODELO: ya leídos los primeros archivos", fails=False):
        super().__init__(default=default)
        self.summary = summary
        self.fails = fails
        self.summariser_calls = 0

    def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
        is_summariser = "Resumes el trabajo" in str(messages[0].get("content", ""))
        if is_summariser:
            self.summariser_calls += 1
            if self.fails:
                raise RuntimeError("el modelo se cayó")
            text = self.summary
        else:
            text = self.default(len(self.calls))
        self.calls.append([dict(message) for message in messages])
        return LLMResult(
            text=text, prompt_tokens=80, completion_tokens=20, duration=0.01, backend="fake"
        )


def test_the_fold_never_eats_the_request(workspace):
    """The summary may quote old steps, but the request has to stay its own message.

    If the harness mistakes the summary for the request, the next fold folds the
    user's actual question into a bullet and the agent answers something else.
    """
    loop, gateway, result = _run(workspace, input_budget=1200)
    request = "lee todos los archivos uno por uno"

    last = gateway.calls[-1]
    summaries = [m for m in last if m["content"].lstrip().startswith("[RESUMEN PREVIO]")]
    assert summaries, "the turn was supposed to fold"
    assert not any(request in m["content"] for m in summaries)
    assert any(
        request in m["content"] and not m["content"].lstrip().startswith("[RESUMEN PREVIO]")
        for m in last
    )
    # The prompt the model sees still ends where a live turn ends: on data, not
    # on a summary, so the request keeps its place as what has to be answered.
    assert last[-1]["content"].lstrip().startswith("<observation")


def test_model_fold_is_opt_in_and_uses_the_answer(workspace):
    _seed_files(workspace)
    gateway = _SummarisingGateway(default=_reader)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=STEPS + 2, max_tool_calls=STEPS + 2,
        repeat_action_limit=20, input_budget=1200, autocompact_model=True,
        max_wall_seconds=120,
    )

    result = loop.start("lee todos los archivos uno por uno")

    assert result.autocompacts >= 1
    assert gateway.summariser_calls >= 1
    assert "VIÑETA_MODELO" in "\n".join(m["content"] for m in gateway.calls[-1])


def test_model_fold_falls_back_to_extraction_when_the_model_fails(workspace):
    _seed_files(workspace)
    gateway = _SummarisingGateway(default=_reader, fails=True)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, max_steps=STEPS + 2, max_tool_calls=STEPS + 2,
        repeat_action_limit=20, input_budget=1200, autocompact_model=True,
        max_wall_seconds=120,
    )

    result = loop.start("lee todos los archivos uno por uno")

    assert result.autocompacts >= 1
    assert gateway.summariser_calls >= 1
    last = "\n".join(m["content"] for m in gateway.calls[-1])
    assert "VIÑETA_MODELO" not in last
    assert "f1.txt" in last


def test_no_fold_when_the_prompt_fits(workspace):
    _seed_files(workspace)
    gateway = ScriptedGateway(default=lambda count: _reader(count))
    loop, _, _, _, _ = build_loop(gateway, workspace, max_steps=2, max_tool_calls=2)

    result = loop.start("lee todos los archivos uno por uno")

    assert result.autocompacts == 0
    assert not any("[RESUMEN PREVIO]" in m["content"] for call in gateway.calls for m in call)


def test_cli_footer_reports_the_folds_that_happened(workspace, capsys):
    """A silent compaction is a surprise: the turn line has to say it folded."""
    import fathom

    _, _, result = _run(workspace, input_budget=1200)
    payload = result.to_dict()
    assert payload["autocompacts"] == result.autocompacts >= 1

    fathom.render(payload, show_steps=False)
    footer = capsys.readouterr().out
    assert f"{result.autocompacts} compactado(s) del contexto" in footer

    fathom.render({**payload, "autocompacts": 0}, show_steps=False)
    assert "compactado" not in capsys.readouterr().out


def test_the_switches_are_configurable_and_capped(tmp_path):
    from core.config import load_settings

    config = tmp_path / "config.yaml"
    config.write_text(
        "agent:\n  autocompact: false\n  autocompact_folds: 99\n  autocompact_model: true\n",
        encoding="utf-8",
    )
    limits = load_settings(str(tmp_path), str(config)).limits

    assert limits.autocompact is False
    # A typo of 99 folds per turn is a runaway model bill, not a feature.
    assert limits.autocompact_folds == 4
    assert limits.autocompact_model is True

    shipped = load_settings(os.getcwd(), "config.yaml").limits
    assert shipped.autocompact is True and shipped.autocompact_model is False
    assert shipped.autocompact_folds == 2
    # The switches only exist for a user if the shipped config names them.
    with open("config.yaml", encoding="utf-8") as handle:
        text = handle.read()
    for key in ("autocompact:", "autocompact_folds:", "autocompact_model:"):
        assert key in text, key

    # 0 apaga los pliegues y los negativos no cuelan: el rango publicado es 0-4.
    for escrito, esperado in (("0", 0), ("-3", 0), ("4", 4), ("no-es-un-número", 2)):
        config.write_text("agent:\n  autocompact_folds: %s\n" % escrito, encoding="utf-8")
        assert load_settings(str(tmp_path), str(config)).limits.autocompact_folds == esperado
