"""La interfaz documentada y la interfaz implementada no pueden separarse.

Todo lo que el usuario puede invocar --flags de la CLI, órdenes de la REPL, rutas
del servidor local-- tiene que aparecer en el README, y todo lo que el README
anuncia tiene que existir. Un comando nuevo sin documentar (o una línea documentada que ya no
existe en el código) rompe este test, no la confianza del usuario a mitad de sesión.
"""

from __future__ import annotations

import io
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _text(name):
    with io.open(name, encoding="utf-8") as handle:
        return handle.read()


@pytest.fixture(scope="module")
def sources():
    return {
        "readme": _text(os.path.join(ROOT, "README.md")),
        "nova": _text(os.path.join(ROOT, "fathom.py")),
        "server": _text(os.path.join(ROOT, "core", "server", "local.py")),
    }


def repl_commands(nova_source: str) -> set:
    body = nova_source[nova_source.index("while True:"):]
    return set(re.findall(r'"(/[a-záéíóúñ-]+)', body))


def cli_flags(nova_source: str) -> set:
    return set(re.findall(r'add_argument\(\s*\n?\s*"(--[a-z0-9-]+)"', nova_source))


def server_paths(server_source: str) -> set:
    exact = set(re.findall(r'self\.path == "(/[a-z/_-]+)"', server_source))
    query = set(re.findall(r'self\.path\.split\("\?", 1\)\[0\] == "(/[a-z/_-]+)"', server_source))
    allowed = set()
    for literal in re.findall(r"self\.path not in \{([^}]+)\}", server_source):
        allowed |= set(re.findall(r'"(/[a-z/_-]+)"', literal))
    suffix = {
        "/sessions/<id>" + name for name in re.findall(r'self\.endswith\("(/[a-z]+)"\)', server_source)
    }
    return exact | query | allowed | suffix


def test_every_repl_command_is_documented(sources):
    commands = repl_commands(sources["nova"])
    assert len(commands) >= 20, "el extractor no encuentra los comandos"
    missing = sorted(command for command in commands if command not in sources["readme"])
    assert not missing, "comandos de la REPL sin documentar: " + ", ".join(missing)


def test_every_cli_flag_is_documented(sources):
    flags = cli_flags(sources["nova"])
    assert len(flags) >= 20
    missing = sorted(flag for flag in flags if flag not in sources["readme"])
    assert not missing, "flags de la CLI sin documentar: " + ", ".join(missing)


def test_every_server_route_is_documented(sources):
    paths = server_paths(sources["server"])
    assert {"/chat", "/approve", "/undo", "/shells", "/memory"} <= paths
    missing = sorted(path for path in paths if path not in sources["readme"])
    assert not missing, "rutas del servidor sin documentar: " + ", ".join(missing)


def test_the_readme_does_not_advertise_commands_that_do_not_exist(sources):
    after = sources["readme"][sources["readme"].index("### Comandos de la REPL"):]
    table = re.split(r"\n#{2,3} ", after)[0]
    implemented = repl_commands(sources["nova"])
    cited = set(re.findall(r"`(/[a-záéíóúñ-]+)", table))
    invented = sorted(command for command in cited if command not in implemented)
    assert not invented, "el README promete órdenes que la REPL no maneja: " + ", ".join(invented)


def test_the_new_surfaces_are_wired_end_to_end(sources):
    """Cada superficie de esta tanda existe en puente, servidor y README."""
    bridge = _text(os.path.join(ROOT, "ui", "app_modern.py"))
    methods = set(re.findall(r"\n    def ([a-z_]+)\(self", bridge))
    for name in ("get_shells", "kill_shell", "edit_message", "get_context_report", "remember_note"):
        assert name in methods, name
        assert name in _text(os.path.join(ROOT, "ui", "index.html")), name
    for route in ("/shells", "/shells/kill", "/memory", "/context"):
        assert route in sources["server"], route
        assert route in sources["readme"], route
