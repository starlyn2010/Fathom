"""El contrato de `--json`: 0 sólo si el resultado fue un éxito.

La promesa está en README.md y en docs/AUDIT_HARNESS.md: quien llame a Nova en
modo JSON decide si reintenta o avisa por el código de salida. Si algún día
`render_json` devolviera 0 siempre —o una bandera nueva olvidara propagarlo—, un
CI dejaría pasar errores como si fueran éxitos.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys

import pytest

import fathom
nova = fathom  # compatibilidad tras el renombrado

BANDERAS = [
    ["--undo"],
    ["--checkpoints"],
    ["--rewind", "abc123"],
    ["--diff", "abc123"],
    ["--shells"],
    ["--matar-shell", "abc123"],
    ["--recordar", "nota de prueba"],
    ["--init"],
    ["--context"],
    ["--compact"],
]


class _OrquestadorFalso:
    """Cualquier consulta que le hagan, la misma respuesta ensayada."""

    def __init__(self, respuesta):
        self.respuesta = respuesta
        self.cerrado = False

    def _responde(self, *_args, **_kwargs):
        return self.respuesta

    undo_last = _responde
    list_checkpoints = _responde
    rewind_checkpoint = _responde
    checkpoint_diff = _responde
    shells_report = _responde
    kill_shell = _responde
    remember_note = _responde
    init_project = _responde
    context_report = _responde
    compact_session = _responde

    def shutdown(self):
        self.cerrado = True


def _correr(monkeypatch, bandera, respuesta):
    falso = _OrquestadorFalso(respuesta)
    monkeypatch.setattr(nova, "Orchestrator", lambda **kwargs: falso)
    monkeypatch.setattr(sys, "argv", ["fathom.py", *bandera, "--json"])
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida):
        codigo = nova.main()
    return codigo, salida.getvalue(), falso


@pytest.mark.parametrize("bandera", BANDERAS)
def test_un_error_devuelve_codigo_distinto_de_cero(monkeypatch, bandera):
    codigo, salida, falso = _correr(monkeypatch, bandera, {"status": "error", "error": "simulado"})

    assert codigo == 1, (bandera, codigo)
    assert json.loads(salida)["status"] == "error"
    assert len(salida.strip().splitlines()) == 1
    assert falso.cerrado


@pytest.mark.parametrize("bandera", BANDERAS)
def test_un_exito_devuelve_cero(monkeypatch, bandera):
    codigo, salida, _falso = _correr(monkeypatch, bandera, {"status": "success", "dato": 1})

    assert codigo == 0, (bandera, codigo)
    assert json.loads(salida)["status"] == "success"


def test_render_json_solo_da_cero_ante_success():
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida):
        assert nova.render_json({"status": "success"}) == 0
        assert nova.render_json({"status": "error", "error": "roto"}) == 1
        assert nova.render_json({"status": "incomplete"}) == 1
        assert nova.render_json({}) == 1
    assert len(salida.getvalue().strip().splitlines()) == 4
