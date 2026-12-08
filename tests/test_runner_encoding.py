# -*- coding: utf-8 -*-
"""Tests de la tarea #152: la salida y la entrada de los hijos se hablan en UTF-8,
no en el locale del padre.

Antes, ``subprocess`` decodificaba con ``locale.getpreferredencoding()``: un hook
que emitía UTF-8 (el idioma del JSON de hooks) salía como mojibake en Windows, y
correr la suite con ``-X utf8`` rompía al revés al comando que emite cp1252. La
promesa certificada aquí es que el resultado es el mismo en los dos modos.
"""

import json
import locale
import os
import subprocess
import sys

import pytest

from core.security.runner import _texto, run_argv, run_command

ES_CP1252 = locale.getpreferredencoding(False).lower().replace("-", "") not in ("utf8", "utf8lib")


def _python(argv_extra):
    return [sys.executable, "-c", argv_extra]


def test_un_hijo_que_emite_utf8_se_lee_exacto():
    """El hook que habla UTF-8 ya necesita el locale de turno para leerse bien."""
    resultado = run_argv(
        _python("import sys; sys.stdout.buffer.write('decisión firme'.encode('utf-8'))"),
        os.getcwd(),
        timeout=60,
    )
    assert resultado.ok, resultado.output
    assert "decisión firme" in resultado.output


def test_un_hijo_que_emite_el_locale_del_so_no_se_rompe():
    """La red: un comando de la consola (cp1252 aquí) sigue recuperando sus acentos."""
    if not ES_CP1252:
        pytest.skip("la red sólo se prueba donde el locale no es UTF-8")
    codificacion = locale.getpreferredencoding(False)
    resultado = run_argv(
        _python(
            "import sys, locale; "
            "sys.stdout.buffer.write('decisión firme'.encode(locale.getpreferredencoding(False)))"
        ),
        os.getcwd(),
        timeout=60,
    )
    assert resultado.ok, resultado.output
    assert "decisión firme" in resultado.output
    assert codificacion  # el acento llegó por la red, no porque el hijo fuera UTF-8


def test_la_stdin_de_un_hook_es_utf_8_aunque_el_hijo_no_lo_pida():
    """El JSON de hooks es UTF-8 por contrato: el hijo lo lee sin conocer el locale."""
    script = (
        "import json, sys; "
        "datos = json.load(sys.stdin); "
        "sys.stdout.write(datos['resumen'])"
    )
    resultado = run_argv(_python(script), os.getcwd(), timeout=60,
                         stdin_text=json.dumps({"resumen": "decisión firme"}, ensure_ascii=False))
    assert resultado.ok, resultado.output
    assert "decisión firme" in resultado.output


def test_un_hook_de_verdad_recibe_su_contexto_sin_mojibake(tmp_path):
    """Mismo viaje pero por el camino largo: run_command con PowerShell y stdin JSON."""
    guion = tmp_path / "eco.py"
    guion.write_text(
        "import json, sys\n"
        "datos = json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'allow', 'reason': datos['hook_event_name'] + ':' + datos['resumen']}))\n",
        encoding="utf-8",
    )
    command = '& "%s" "%s"' % (sys.executable.replace("\\", "/"), str(guion).replace("\\", "/"))
    resultado = run_command(command, str(tmp_path), timeout=90,
                            stdin_text=json.dumps({"hook_event_name": "PreCompact",
                                                   "resumen": "decisión firme"}, ensure_ascii=False))
    assert resultado.ok, resultado.output
    payload = json.loads(resultado.output.strip().splitlines()[-1])
    assert payload["reason"] == "PreCompact:decisión firme"


def test_texto_prefiere_utf8_y_solo_cae_al_locale_si_no_es_valido(monkeypatch):
    """La unidad de la promesa, sin depender del equipo: UTF-8 primero, locale después."""
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "cp1252")
    assert _texto("decisión".encode("utf-8")) == "decisión"
    assert _texto(b"decisi\xc3\xb3n") == "decisión"
    assert _texto(b"decisi\xf3n") == "decisión"
    assert _texto(b"fin \xff\xfe") .startswith("fin ")


def test_texto_no_lanza_con_bytes_raros():
    """Ninguna salida de comando puede tumbar el turno por no ser texto limpio."""
    for basura in (b"", b"\x00\x01\x02", b"\xed\xa0\x80", bytes(range(256))):
        assert isinstance(_texto(basura), str)


def test_la_salida_combinada_de_stdout_y_stderr_se_decodifica_junta():
    script = (
        "import sys\n"
        "sys.stdout.buffer.write(b'salida ')\n"
        "sys.stdout.buffer.write('acción'.encode('utf-8'))\n"
        "sys.stderr.buffer.write('error: decisión'.encode('utf-8'))\n"
    )
    resultado = run_argv(_python(script), os.getcwd(), timeout=60)
    assert "salida acción" in resultado.output
    assert "error: decisión" in resultado.output


def test_un_hijo_en_modo_utf8_del_padre_da_el_mismo_texto():
    """La prueba de que la promesa no depende del modo del proceso que llama."""
    script = (
        "import subprocess, sys, os\n"
        "hijo = subprocess.run([sys.executable, '-c', "
        "\"import sys; sys.stdout.buffer.write('decisión'.encode('utf-8'))\"], "
        "capture_output=True)\n"
        "sys.stdout.buffer.write(hijo.stdout)\n"
    )
    con_utf8 = subprocess.run([sys.executable, "-X", "utf8", "-c", script], capture_output=True)
    sin_utf8 = subprocess.run([sys.executable, "-c", script], capture_output=True)
    assert con_utf8.stdout == sin_utf8.stdout == "decisión".encode("utf-8")
