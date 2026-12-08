import json
import os
import sys
import time

import pytest

from conftest import ScriptedGateway, build_loop
from core.config import AgentLimits, PolicySettings
from core.security.policy import PolicyEngine
from core.tools import lsp
from core.tools.registry import ToolRegistry

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_lsp_server.py")


@pytest.fixture(autouse=True)
def clean_clients():
    lsp.close_all()
    yield
    lsp.close_all()


def _client(workspace):
    return lsp.LSPClient(str(workspace), [sys.executable, FAKE])


def test_find_server_supports_go_rust_and_c(monkeypatch):
    def fake_which(name):
        wanted = {"gopls", "rust-analyzer", "clangd"}
        return f"/tools/{name}" if name in wanted else None

    monkeypatch.setattr(lsp.shutil, "which", fake_which)
    assert lsp.find_server("main.go") == ["/tools/gopls"]
    assert lsp.find_server("lib.rs") == ["/tools/rust-analyzer"]
    assert lsp.find_server("main.c") == ["/tools/clangd"]
    assert lsp.find_server("lib.hpp") == ["/tools/clangd"]


def test_find_server_returns_none_for_missing_or_unknown(monkeypatch):
    monkeypatch.setattr(lsp.shutil, "which", lambda name: None)
    assert lsp.find_server("main.go") is None
    assert lsp.find_server("lib.rs") is None
    assert lsp.find_server("main.cpp") is None
    assert lsp.find_server("script.rb") is None
    assert lsp.find_server("README.md") is None


def test_lsp_client_answers_hover_definition_and_symbols(workspace):
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = _client(workspace)
    try:
        hover = client.query("hover", path=str(workspace / "mod.py"), line=1, column=5)
        assert hover["text"] == "**hola** devuelve 1"

        definition = client.query("definition", path=str(workspace / "mod.py"), line=2, column=1)
        assert definition["locations"] == ["mod.py:2:5"]

        references = client.query("references", path=str(workspace / "mod.py"), line=1, column=1)
        assert references["count"] == 2

        symbols = client.query("document_symbols", path=str(workspace / "mod.py"))
        assert any("hola" in line for line in symbols["items"])
        assert any("doble" in line for line in symbols["items"])

        workspace_symbols = client.query("workspace_symbols", query="doble")
        assert workspace_symbols["count"] == 2
    finally:
        client.close()
    assert client.proc is None


def test_lsp_client_reports_missing_position(workspace):
    client = _client(workspace)
    try:
        with pytest.raises(lsp.LSPError):
            client.query("definition", path="", line=1, column=1)
    finally:
        client.close()


def test_lsp_client_reports_diagnostics_from_push_servers(workspace):
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = _client(workspace)
    try:
        report = client.query("diagnostics", path=str(workspace / "mod.py"))
        assert report["count"] == 1, report
        assert "variable sin usar" in report["items"][0]
        assert "[aviso]" in report["items"][0]
    finally:
        client.close()


def test_lsp_client_reports_diagnostics_from_pull_servers(workspace):
    (workspace / "mod.py").write_text("def roto(:\n    pass\n", encoding="utf-8")
    client = lsp.LSPClient(str(workspace), [sys.executable, FAKE, "pull"])
    try:
        report = client.query("diagnostics", path=str(workspace / "mod.py"))
        assert report["count"] == 1, report
        assert "sintaxis rota" in report["items"][0]
        assert "[error]" in report["items"][0]
    finally:
        client.close()


def test_lsp_tool_reports_diagnostics_and_aliases(workspace, monkeypatch):
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), lsp_enabled=True, require_approval=())
    )
    tools = ToolRegistry(policy, AgentLimits())
    monkeypatch.setattr(lsp, "find_server", lambda path: [sys.executable, FAKE])

    report = tools.execute("lsp", {"operation": "diagnostics", "path": "mod.py"})
    assert report["status"] == "success", report
    assert report["count"] == 1
    assert "variable sin usar" in report["items"][0]

    alias = tools.execute("lsp", {"operation": "errores", "path": "mod.py"})
    assert alias["status"] == "success", alias
    assert alias["count"] == 1

    blocked = tools.execute("lsp", {"operation": "diagnostics", "path": "../fuera.py"})
    assert blocked["status"] in {"denied", "error"}


def test_lsp_tool_is_hidden_until_enabled(workspace):
    _, tools, _, _, _ = build_loop(ScriptedGateway(), workspace)
    assert "lsp" not in tools.tool_names()
    denied = tools.execute("lsp", {"operation": "hover", "path": "x.py"})
    assert denied["status"] == "error"
    assert "deshabilitado" in denied["error"]


def test_lsp_tool_uses_the_local_server_when_enabled(workspace, monkeypatch):
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), lsp_enabled=True, require_approval=())
    )
    tools = ToolRegistry(policy, AgentLimits())
    assert "lsp" in tools.tool_names()

    monkeypatch.setattr(lsp, "find_server", lambda path: None)
    missing = tools.execute("lsp", {"operation": "hover", "path": "mod.py", "line": 1, "column": 2})
    assert missing["status"] == "error"
    assert "servidor LSP" in missing["error"]

    monkeypatch.setattr(lsp, "find_server", lambda path: [sys.executable, FAKE])
    good = tools.execute("lsp", {"operation": "hover", "path": "mod.py", "line": 1, "column": 2})
    assert good["status"] == "success", good
    assert good["text"] == "**hola** devuelve 1"

    secret = tools.execute(
        "lsp", {"operation": "hover", "path": "../fuera.py", "line": 1, "column": 1}
    )
    assert secret["status"] in {"denied", "error"}

    bad = tools.execute("lsp", {"operation": "teleport", "path": "mod.py"})
    assert bad["status"] == "error"


class _TuberiaATroszos:
    """Tubería que entrega el cuerpo de a pedazos, igual que un FileIO crudo."""

    def __init__(self, headers, trozos):
        self._headers = list(headers)
        self._trozos = list(trozos)

    def readline(self):
        if self._headers:
            return self._headers.pop(0)
        return b""

    def read(self, size=-1):
        if not self._trozos:
            return b""
        return self._trozos.pop(0)[:size]


def test_read_message_reensambla_un_cuerpo_que_llega_a_troszos():
    mensaje = {"jsonrpc": "2.0", "id": 7, "result": {"text": "hola" * 40}}
    cuerpo = json.dumps(mensaje).encode("utf-8")
    mitad = len(cuerpo) // 2
    stream = _TuberiaATroszos(
        [b"Content-Length: %d\r\n" % len(cuerpo), b"\r\n"],
        [cuerpo[:mitad], cuerpo[mitad:]],
    )
    assert lsp.read_message(stream) == mensaje


def test_read_message_avisa_cuando_la_tuberia_se_cierra_a_medias():
    cuerpo = b'{"jsonrpc": "2.0", "id": 1, "result": {}}'
    stream = _TuberiaATroszos(
        [b"Content-Length: %d\r\n" % len(cuerpo), b"\r\n"],
        [cuerpo[:5]],
    )
    assert lsp.read_message(stream) is None


def test_un_cuerpo_trocado_no_deja_al_cliente_ciego(workspace):
    """El servidor real manda cuerpos grandes de a ratos; el cliente debe seguir vivo."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = lsp.LSPClient(str(workspace), [sys.executable, FAKE, "chunked"])
    try:
        hover = client.query("hover", path=str(workspace / "mod.py"), line=1, column=5)
        assert hover["text"] == "**hola** devuelve 1"
        symbols = client.query("document_symbols", path=str(workspace / "mod.py"))
        assert any("doble" in linea for linea in symbols["items"])
    finally:
        client.close()


def test_la_muerte_del_servidor_se_detecta_sin_esperar_el_timeout(workspace):
    """Si el servidor se cae, el turno lo sabe ya: no aguantamos 25 s escribiendo al vacío."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = lsp.LSPClient(
        str(workspace), [sys.executable, FAKE], init_timeout=8.0, request_timeout=8.0
    )
    try:
        client.start()
        proc = client.proc
        proc.kill()
        proc.wait(timeout=10)
        deadline = time.monotonic() + 5.0
        while not client._dead and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client._dead, "el lector no avisó de que el servidor se murió"
        started = time.monotonic()
        with pytest.raises(lsp.LSPError):
            client.request("textDocument/hover", {})
        assert time.monotonic() - started < 2.0
    finally:
        client.close()


def test_un_servidor_vivo_que_suelta_basura_no_deja_escribir_al_vacio(workspace):
    """El lector murió con un cuerpo ilegible: el aviso tiene que cortar el siguiente envío."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = lsp.LSPClient(
        str(workspace), [sys.executable, FAKE, "basura"], init_timeout=8.0, request_timeout=6.0
    )
    try:
        aviso = None
        try:
            client.start()
        except lsp.LSPError as exc:
            # El lector murió durante el propio apretón de manos: el aviso llega antes.
            aviso = exc
        if aviso is None:
            deadline = time.monotonic() + 20.0
            while not client._dead and time.monotonic() < deadline:
                time.sleep(0.05)
            assert client._dead, "el lector no avisó de que el servidor dejó de contestar"
            started = time.monotonic()
            with pytest.raises(lsp.LSPError) as fallo:
                client.request("textDocument/hover", {"textDocument": {"uri": "file:///x"}})
            espera = time.monotonic() - started
            assert espera < 2.0, espera
            aviso = fallo.value
        assert "leyendo" in str(aviso), aviso
    finally:
        client.close()


def test_un_servidor_mudo_se_descarta_en_vez_de_arrastrar_el_turno(workspace, monkeypatch):
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = lsp.LSPClient(
        str(workspace), [sys.executable, FAKE, "mute"], init_timeout=8.0, request_timeout=2.0
    )
    arranques = []
    popen_real = lsp.subprocess.Popen

    def popen_medido(*args, **kwargs):
        inicio = time.monotonic()
        proc = popen_real(*args, **kwargs)
        arranques.append(time.monotonic() - inicio)
        return proc

    monkeypatch.setattr(lsp.subprocess, "Popen", popen_medido)
    started = time.monotonic()
    try:
        with pytest.raises(lsp.LSPError) as fallo:
            client.query("hover", path=str(workspace / "mod.py"), line=1, column=5)
        espera = time.monotonic() - started
        assert "en 2 s" in str(fallo.value), fallo.value
        # Con un servidor que calla, el turno no puede quedarse a merced: como
        # mucho, los relojes que el cliente declara más lo que tarde Windows.
        assert espera < 8.0 + sum(arranques), espera
        assert client.proc is None
        assert client._dead
    finally:
        client.close()


def test_los_relojes_declarados_del_cliente_mandan_en_cada_peticion(workspace, monkeypatch):
    """`request_timeout` no puede ser un adorno: una petición se corta cuando él dice."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")

    class SoloApretónManos(lsp.LSPClient):
        def start(self):
            self.proc = "apretón de manos hecho"
            self._capabilities = {}

        def _send(self, payload):
            pass

    client = SoloApretónManos(
        str(workspace), [sys.executable, FAKE, "mute"], init_timeout=8.0, request_timeout=1.0
    )
    started = time.monotonic()
    with pytest.raises(lsp.LSPError) as fallo:
        client.request("textDocument/hover", {"textDocument": {"uri": "file:///x"}})
    espera = time.monotonic() - started
    assert espera < 3.0, espera
    assert "hover" in str(fallo.value), fallo.value


def test_un_apreton_de_manos_que_nadie_devuelve_se_corta_por_su_reloj(workspace, monkeypatch):
    """Un servidor que calla desde el principio no puede tener el turno secuestrado."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    client = lsp.LSPClient(
        str(workspace), [sys.executable, FAKE, "mudo_ini"], init_timeout=2.0, request_timeout=9.0
    )
    arranques = []
    popen_real = lsp.subprocess.Popen

    def popen_medido(*args, **kwargs):
        inicio = time.monotonic()
        proc = popen_real(*args, **kwargs)
        arranques.append(time.monotonic() - inicio)
        return proc

    monkeypatch.setattr(lsp.subprocess, "Popen", popen_medido)
    started = time.monotonic()
    try:
        with pytest.raises(lsp.LSPError) as fallo:
            client.start()
        espera = time.monotonic() - started
        # El reloj que manda es el de inicio (2 s), no el de petición (9 s) ni el
        # del módulo (25 s), y el cliente se descarta solo.
        assert "initialize" in str(fallo.value), fallo.value
        assert espera < 8.0 + sum(arranques), espera
        assert client.proc is None
        assert client._dead
    finally:
        client.close()


def test_un_servidor_que_deja_de_tragar_no_tapa_el_siguiente_envio(workspace):
    """El pipe lleno no puede convertir un envío en una espera sin reloj."""
    (workspace / "mod.py").write_text("def hola():\n    return 1\n", encoding="utf-8")
    grande = workspace / "grande.py"
    grande.write_text("# " + "x" * 300_000 + "\n", encoding="utf-8")
    client = lsp.LSPClient(
        str(workspace), [sys.executable, FAKE, "pozo"], init_timeout=8.0, write_timeout=1.0
    )
    try:
        client.start()
        started = time.monotonic()
        with pytest.raises(lsp.LSPError) as fallo:
            client.open_document(str(grande))
        espera = time.monotonic() - started
        assert espera < 4.0, espera
        assert "dejó de aceptar" in str(fallo.value), fallo.value
        assert client._dead
    finally:
        client.close()
