import json
import ssl
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.config import MCPServerSettings, MCPSettings, load_settings
from core.mcp import client as cliente_mcp
from core.mcp.client import (
    MAX_MCP_ATTEMPTS,
    MCP_RETRY_BASE_SECONDS,
    MCPError,
    MCPHTTPClient,
    MCPManager,
    MCPTransitorio,
    wire_name,
)


class FakeMCPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        _ = (format, args)

    def _send(self, status, payload=None, headers=None, content_type="application/json"):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                # The client hung up on its declared clock; the request already
                # counted in server.requests is the evidence the test needs.
                pass
        self.close_connection = True

    def _sse(self, events):
        body = "".join(
            f"event: message\ndata: {json.dumps(event)}\n\n" for event in events
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_DELETE(self):  # noqa: N802
        self.server.deleted += 1
        self._send(200, {"ok": True})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        method = str(payload.get("method") or "")
        self.server.requests.append((method, self.headers.get("Mcp-Session-Id")))
        self.server.paths.append(self.path)
        self.server.protocols.append(self.headers.get("MCP-Protocol-Version"))

        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        if self.server.token and self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self._send(401, {"error": "no autorizado"})
            return
        if self.server.fail:
            self._send(500, {"error": "fallo interno"})
            return
        if self.server.flaky_503:
            self.server.flaky_503 -= 1
            if self.server.lento_503:
                time.sleep(self.server.lento_503)
            respeto = self.server.retry_after
            encabezados = {} if not respeto else {"Retry-After": str(respeto)}
            self._send(503, {"error": "mantenimiento"}, headers=encabezados)
            return
        if method != "initialize" and (
            self.server.expire_always
            or (
                self.server.expire_once
                and self.headers.get("Mcp-Session-Id") == "sess-123"
            )
        ):
            self.server.expire_once = False
            self.server.expiraciones += 1
            self._send(404, {"error": "sesión cerrada"})
            return
        if self.server.delay:
            time.sleep(self.server.delay)

        request_id = payload.get("id")
        if request_id is None:
            self._send(202)
            return

        if method == "initialize":
            self.server.sessions_emitidos += 1
            session = "sess-123" if self.server.sessions_emitidos == 1 else "sess-456"
            result = {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "fake-http", "version": "0.2"},
            }
            self._send(
                200,
                {"jsonrpc": "2.0", "id": request_id, "result": result},
                headers={"Mcp-Session-Id": session},
            )
            return

        if self.headers.get("Mcp-Session-Id") != "sess-123":
            self.server.bad_session += 1

        if method == "tools/list":
            tools = [
                {
                    "name": "echo",
                    "description": "Devuelve el texto",
                    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
                {"name": "fail", "description": "Falla siempre"},
            ]
            self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}})
            return

        if method == "resources/list":
            resources = [{"uri": "fake://nota", "name": "nota", "mimeType": "text/plain"}]
            self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": {"resources": resources}})
            return

        if method == "resources/read":
            uri = str((payload.get("params") or {}).get("uri") or "")
            if uri == "fake://nota":
                result = {
                    "contents": [{"uri": uri, "mimeType": "text/plain", "text": "Remoto: nota"}]
                }
                self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": result})
                return
            self._send(
                200,
                {"jsonrpc": "2.0", "id": request_id, "error": {"code": -1, "message": "explotó"}},
            )
            return

        if method == "prompts/list":
            prompts = [
                {
                    "name": "revisar",
                    "description": "Revisión remota",
                    "arguments": [{"name": "objetivo"}],
                }
            ]
            self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": prompts}})
            return

        if method == "prompts/get":
            name = (payload.get("params") or {}).get("name")
            arguments = (payload.get("params") or {}).get("arguments") or {}
            if name == "revisar":
                text = "Remoto revisa: " + str(arguments.get("objetivo", ""))
                result = {
                    "description": "Revisión remota",
                    "messages": [
                        {"role": "user", "content": {"type": "text", "text": text}}
                    ],
                }
                self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": result})
                return
            self._send(
                200,
                {"jsonrpc": "2.0", "id": request_id, "error": {"code": -1, "message": "explotó"}},
            )
            return

        if method == "tools/call":
            name = (payload.get("params") or {}).get("name")
            arguments = (payload.get("params") or {}).get("arguments") or {}
            if name == "boom":
                self._send(
                    200,
                    {"jsonrpc": "2.0", "id": request_id, "error": {"code": -1, "message": "explotó"}},
                )
                return
            if name == "fail":
                result = {"isError": True, "content": [{"type": "text", "text": "fallo controlado"}]}
            else:
                text = f"echo:{arguments.get('text', '')}"
                result = {"content": [{"type": "text", "text": text}]}
            message = {"jsonrpc": "2.0", "id": request_id, "result": result}
            if self.server.sse:
                self._sse([{"jsonrpc": "2.0", "method": "notifications/message"}, message])
            else:
                self._send(200, message)
            return

        self._send(200, {"jsonrpc": "2.0", "id": request_id, "result": {}})


@pytest.fixture
def http_mcp():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeMCPHandler)
    server.daemon_threads = True
    server.token = ""
    server.sse = False
    server.fail = False
    server.delay = 0
    server.redirect = False
    server.redirect_to = ""
    server.deleted = 0
    server.bad_session = 0
    server.flaky_503 = 0
    server.lento_503 = 0
    server.retry_after = 0
    server.expire_once = False
    server.expire_always = False
    server.expiraciones = 0
    server.sessions_emitidos = 0
    server.requests = []
    server.paths = []
    server.protocols = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield server, f"http://{host}:{port}/mcp"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_client_json_transport(http_mcp):
    server, url = http_mcp
    client = MCPHTTPClient("remote", url, timeout=10)
    client.start()
    try:
        assert client.protocol_version == "2024-11-05"
        assert client.server_info["name"] == "fake-http"
        assert client.session_id == "sess-123"
        assert [tool["name"] for tool in client.list_tools()] == ["echo", "fail"]

        result = client.call_tool("echo", {"text": "hola"})
        assert result["status"] == "success"
        assert result["content"] == "echo:hola"

        failed = client.call_tool("fail")
        assert failed["status"] == "error"
        assert "fallo controlado" in failed["error"]

        with pytest.raises(MCPError) as info:
            client.call_tool("boom")
        assert "explotó" in str(info.value)
        assert server.bad_session == 0
        assert "2024-11-05" in server.protocols
    finally:
        client.close()
    assert server.deleted == 1


def test_http_client_reads_sse_responses(http_mcp):
    server, url = http_mcp
    server.sse = True
    client = MCPHTTPClient("sse", url, timeout=10)
    client.start()
    try:
        result = client.call_tool("echo", {"text": "evento"})
        assert result["status"] == "success"
        assert result["content"] == "echo:evento"
    finally:
        client.close()


def test_http_client_bearer_token_from_env(http_mcp):
    server, url = http_mcp
    server.token = "supersecret-token"
    client = MCPHTTPClient(
        "auth",
        url,
        timeout=10,
        auth_env="NOVA_MCP_TEST_TOKEN",
        env={"NOVA_MCP_TEST_TOKEN": "supersecret-token"},
    )
    client.start()
    try:
        assert client.call_tool("echo", {"text": "ok"})["content"] == "echo:ok"
    finally:
        client.close()


def test_http_client_reads_token_from_project_env_file(http_mcp, tmp_path):
    server, url = http_mcp
    server.token = "filetoken-123"
    (tmp_path / ".env").write_text("NOVA_MCP_FILE_TOKEN=filetoken-123\n", encoding="utf-8")
    client = MCPHTTPClient(
        "file",
        url,
        timeout=10,
        auth_env="NOVA_MCP_FILE_TOKEN",
        project_root=str(tmp_path),
        env={},
    )
    client.start()
    try:
        assert client.call_tool("echo", {"text": "x"})["content"] == "echo:x"
    finally:
        client.close()


def test_http_client_reports_missing_or_bad_token(http_mcp):
    _server, url = http_mcp
    missing = MCPHTTPClient("auth", url, timeout=5, auth_env="NOVA_MCP_TEST_TOKEN", env={})
    with pytest.raises(MCPError) as info:
        missing.start()
    assert "NOVA_MCP_TEST_TOKEN" in str(info.value)

    weak = MCPHTTPClient(
        "auth", url, timeout=5, auth_env="NOVA_MCP_TEST_TOKEN", env={"NOVA_MCP_TEST_TOKEN": "abc"}
    )
    with pytest.raises(MCPError) as info:
        weak.start()
    assert "abc" not in str(info.value)


def test_http_client_rejects_server_error_without_body(http_mcp):
    server, url = http_mcp
    server.fail = True
    client = MCPHTTPClient("boom", url, timeout=5)
    with pytest.raises(MCPError) as info:
        client.start()
    message = str(info.value)
    assert "HTTP 500" in message
    assert "fallo interno" not in message


def test_http_client_timeout(http_mcp):
    server, url = http_mcp
    server.delay = 1.5
    client = MCPHTTPClient("slow", url, timeout=0.5)
    started = time.monotonic()
    with pytest.raises(MCPError) as info:
        client.start()
    assert time.monotonic() - started < 1.4
    assert "timeout" in str(info.value).lower()


def test_http_client_refuses_redirects(http_mcp):
    server, url = http_mcp
    server.redirect = True
    server.redirect_to = url.replace("/mcp", "/steal")
    client = MCPHTTPClient(
        "redir",
        url,
        timeout=5,
        auth_env="NOVA_MCP_TEST_TOKEN",
        env={"NOVA_MCP_TEST_TOKEN": "supersecret-token"},
    )
    with pytest.raises(MCPError) as info:
        client.start()
    assert "302" in str(info.value)
    assert "/steal" not in server.paths


def test_http_client_validates_url():
    with pytest.raises(MCPError):
        MCPHTTPClient("x", "ftp://example.com/mcp")
    with pytest.raises(MCPError):
        MCPHTTPClient("x", "http://example.com/mcp")


def test_manager_registers_http_server(http_mcp):
    _server, url = http_mcp
    manager = MCPManager(
        MCPSettings(
            enabled=True,
            servers=(MCPServerSettings(name="remote", transport="http", url=url, timeout_sec=10),),
        )
    )
    assert manager.start() is True
    try:
        wire = wire_name("remote", "echo")
        assert wire in [spec["function"]["name"] for spec in manager.tool_specs()]
        result = manager.call(wire, {"text": "m"})
        assert result["content"] == "echo:m"
        status = manager.status()
        assert status["servers"][0]["transport"] == "http"
        assert status["servers"][0]["url"].startswith("http://127.0.0.1")
        assert "token" not in json.dumps(status).lower()
    finally:
        manager.close()


def test_manager_registers_http_prompts(http_mcp):
    _server, url = http_mcp
    manager = MCPManager(
        MCPSettings(
            enabled=True,
            servers=(MCPServerSettings(name="remote", transport="http", url=url, timeout_sec=10),),
        )
    )
    assert manager.start() is True
    try:
        wire = wire_name("remote", "revisar")
        assert [item["name"] for item in manager.prompt_specs()] == [wire]
        result = manager.expand_prompt(wire, "los tests")
        assert result["status"] == "success"
        assert result["text"] == "Remoto revisa: los tests"
        assert manager.status()["servers"][0]["prompts"] == ["revisar"]
    finally:
        manager.close()


def test_manager_reads_http_resources(http_mcp):
    _server, url = http_mcp
    manager = MCPManager(
        MCPSettings(
            enabled=True,
            servers=(MCPServerSettings(name="remote", transport="http", url=url, timeout_sec=10),),
        )
    )
    assert manager.start() is True
    try:
        wire = wire_name("remote", "read_resource")
        assert wire in [spec["function"]["name"] for spec in manager.tool_specs()]
        assert manager.call(wire, {"uri": "fake://nota"})["content"] == "Remoto: nota"
        assert manager.status()["servers"][0]["resources"] == ["fake://nota"]
    finally:
        manager.close()


def test_manager_reports_invalid_http_server():
    manager = MCPManager(
        MCPSettings(
            enabled=True,
            servers=(MCPServerSettings(name="bad", transport="http", url="http://example.com/mcp"),),
        )
    )
    assert manager.start() is False
    assert "loopback" in manager.errors["bad"]


def test_config_parses_http_servers_and_drops_credentials(tmp_path):
    (tmp_path / "config.yaml").write_text(
        """
mcp:
  enabled: true
  servers:
    - name: remote
      url: https://mcp.example.com/mcp
      auth_env: NOVA_REMOTE_TOKEN
      headers:
        X-Client: nova
        Authorization: "Bearer leak"
    - name: alias
      transport: sse
      url: http://localhost:9999/mcp
      headers:
        X-Api-Key: leak
    - name: no-command
      transport: stdio
    - name: bad-url
      transport: http
      url: ftp://example.com/mcp
""",
        encoding="utf-8",
    )
    settings = load_settings(str(tmp_path))
    servers = {server.name: server for server in settings.mcp.servers}
    assert set(servers) == {"remote", "alias"}
    remote = servers["remote"]
    assert remote.transport == "http"
    assert remote.command == ""
    assert remote.auth_env == "NOVA_REMOTE_TOKEN"
    assert remote.headers == (("X-Client", "nova"),)
    assert servers["alias"].transport == "http"
    assert servers["alias"].headers == ()


def _veces(method, server):
    return sum(1 for nombre, _ in server.requests if nombre == method)


def test_un_corte_del_servidor_no_tira_la_lectura(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 1
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    try:
        assert client.session_id == "sess-123"
        assert [tool["name"] for tool in client.list_tools()] == ["echo", "fail"]
        assert _veces("initialize", server) == 2
    finally:
        client.close()


def test_una_orden_no_se_repite_aunque_el_servidor_se_corte(http_mcp):
    server, url = http_mcp
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    try:
        server.flaky_503 = 99
        with pytest.raises(MCPError) as info:
            client.call_tool("echo", {"text": "hola"})
        assert "HTTP 503" in str(info.value)
        # Repeating it could run the same remote command a second time.
        assert _veces("tools/call", server) == 1
    finally:
        client.close()


def test_el_servidor_que_cerro_la_sesion_se_vuelve_a_presentar(http_mcp):
    server, url = http_mcp
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    try:
        assert client.session_id == "sess-123"
        server.expire_once = True
        resultado = client.call_tool("echo", {"text": "otra vez"})
        assert resultado["status"] == "success"
        assert resultado["content"] == "echo:otra vez"
        assert client.session_id == "sess-456"
        assert server.expiraciones == 1
        assert _veces("initialize", server) == 2
        assert _veces("tools/call", server) == 2
    finally:
        client.close()


def test_los_reintentos_tienen_tope(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 99
    client = MCPHTTPClient("remoto", url, timeout=5)
    with pytest.raises(MCPError) as info:
        client.start()
    assert "HTTP 503" in str(info.value)
    assert _veces("initialize", server) == MAX_MCP_ATTEMPTS


def test_los_reintentos_no_rompen_el_reloj_declarado(http_mcp):
    server, url = http_mcp
    server.delay = 1.4
    client = MCPHTTPClient("remoto", url, timeout=1.0)
    iniciado = time.monotonic()
    with pytest.raises(MCPError) as info:
        client.start()
    duracion = time.monotonic() - iniciado
    assert "timeout" in str(info.value).lower()
    # Tres intentos de un segundo cada uno pagarían 3 s de reloj que el usuario
    # no pidió; el presupuesto se comparte entre los reintentos.
    assert duracion < 2.2
    assert _veces("initialize", server) == 1


def test_el_reintento_solo_gasta_lo_que_queda_del_reloj(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 1
    server.lento_503 = 1.0
    server.delay = 2.5
    client = MCPHTTPClient("remoto", url, timeout=3.0)
    iniciado = time.monotonic()
    with pytest.raises(MCPError) as info:
        client.start()
    duracion = time.monotonic() - iniciado
    # El primer intento dejó ~2 s de presupuesto y el servidor tarda 2,5. Darle
    # al segundo los 3 s enteros declarados sería cumplir 5,5 s de un reloj de 3
    # s, y encima daría éxito a una petición que el usuario ya dio por perdida.
    assert "timeout" in str(info.value).lower()
    assert duracion < 4.5


def test_los_reintentos_esperan_un_poco_entre_si(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 2
    iniciado = time.monotonic()
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    duracion = time.monotonic() - iniciado
    try:
        assert _veces("initialize", server) == 3
    finally:
        client.close()
    # Un servidor caído no se martillea: 0,2 s + 0,4 s de espera, sin pasarse.
    assert duracion >= 3 * MCP_RETRY_BASE_SECONDS - 0.1
    assert duracion < 3.0


def test_representarse_infinitas_veces_tiene_tope(http_mcp):
    server, url = http_mcp
    client = MCPHTTPClient("remoto", url, timeout=3)
    client.start()
    try:
        server.expire_always = True
        with pytest.raises(MCPError) as info:
            client.call_tool("echo", {"text": "hola"})
        assert "404" in str(info.value)
        # Sin tope, un servidor que borra todas las sesiones no volvería nunca.
        assert _veces("tools/call", server) == MAX_MCP_ATTEMPTS
        assert _veces("initialize", server) == MAX_MCP_ATTEMPTS
    finally:
        client.close()


def test_un_servidor_que_pide_esperar_se_respeta(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 1
    server.retry_after = 0.6
    iniciado = time.monotonic()
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    duracion = time.monotonic() - iniciado
    try:
        assert _veces("initialize", server) == 2
    finally:
        client.close()
    # El 0,6 s es del servidor, no de Nova: su propio backoff sería 0,2 s.
    assert duracion >= 0.6


def test_una_espera_absurda_no_duerme_el_turno(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 99
    server.retry_after = 3600
    client = MCPHTTPClient("remoto", url, timeout=2)
    iniciado = time.monotonic()
    with pytest.raises(MCPError) as info:
        client.start()
    duracion = time.monotonic() - iniciado
    # Una hora de descanso no se le puede pedir al usuario: se para y se dice.
    assert "pidió esperar 3600 s" in str(info.value)
    assert duracion < 3.0
    assert _veces("initialize", server) == 1


def test_un_retry_after_inentendible_no_rompe_nada(http_mcp):
    server, url = http_mcp
    server.flaky_503 = 1
    server.retry_after = "el martes que viene"
    iniciado = time.monotonic()
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    duracion = time.monotonic() - iniciado
    try:
        # Una fecha HTTP necesita el reloj del servidor; Nova usa su backoff.
        assert _veces("initialize", server) == 2
        assert client.session_id == "sess-123"
        assert duracion >= MCP_RETRY_BASE_SECONDS - 0.05
    finally:
        client.close()


@pytest.mark.parametrize("cabecera", ["-5", "abc", ""])
def test_un_retry_after_imposible_no_atropella_el_reintento(http_mcp, cabecera):
    server, url = http_mcp
    server.flaky_503 = 1
    server.retry_after = cabecera
    iniciado = time.monotonic()
    client = MCPHTTPClient("remoto", url, timeout=10)
    client.start()
    duracion = time.monotonic() - iniciado
    try:
        # Un número negativo o ilegible no es una orden de dormir cero: se usa
        # el backoff propio, que es lo que hace que el servidor levantase.
        assert _veces("initialize", server) == 2
        assert duracion >= MCP_RETRY_BASE_SECONDS - 0.05
    finally:
        client.close()


def test_un_500_del_servidor_tambien_es_reintentable(http_mcp):
    server, url = http_mcp
    server.fail = True
    client = MCPHTTPClient("remoto", url, timeout=10)
    with pytest.raises(MCPError) as info:
        client.start()
    # La lista de códigos es lo único que decide si un 500 se vuelve a llamar;
    # sin él, un servidor que se recupera en dos segundos tira el turno.
    assert "HTTP 500" in str(info.value)
    assert _veces("initialize", server) == MAX_MCP_ATTEMPTS


def test_un_timeout_se_clasifica_como_transitorio(http_mcp):
    server, url = http_mcp
    server.delay = 1.4
    client = MCPHTTPClient("remoto", url, timeout=1.0)
    with pytest.raises(MCPTransitorio) as info:
        client.start()
    assert "timeout" in str(info.value).lower()
    # Transitorio quiere decir «se puede volver a llamar»: lo que corta aquí es
    # el reloj compartido del presupuesto, no el tipo de error.
    assert _veces("initialize", server) == 1


class _CanalSinServidor:
    """Opener que nunca llega al servidor: se queda en el transporte."""

    def __init__(self, error):
        self.error = error
        self.llamadas = []

    def open(self, request, timeout=None):
        self.llamadas.append(timeout)
        raise self.error


def test_un_corte_de_conexion_se_reintenta_hasta_el_tope(http_mcp, monkeypatch):
    server, url = http_mcp
    stub = _CanalSinServidor(urllib.error.URLError("nombre de host no resuelto"))
    monkeypatch.setattr(cliente_mcp, "_opener", lambda context: stub)
    client = MCPHTTPClient("remoto", url, timeout=10)
    with pytest.raises(MCPTransitorio) as info:
        client.start()
    assert "no se pudo conectar" in str(info.value)
    assert len(stub.llamadas) == MAX_MCP_ATTEMPTS
    assert not server.requests


def test_un_certificado_roto_se_explica_y_no_se_reintenta(http_mcp, monkeypatch):
    server, url = http_mcp
    motivo = ssl.SSLCertVerificationError(18, "certificate verify failed")
    stub = _CanalSinServidor(urllib.error.URLError(motivo))
    monkeypatch.setattr(cliente_mcp, "_opener", lambda context: stub)
    client = MCPHTTPClient("remoto", url, timeout=10)
    with pytest.raises(MCPError) as info:
        client.start()
    # Reintentar un certificado roto gastaría el turno en el mismo fallo y, de
    # paso, borraría la pista de qué hay que arreglar en la máquina.
    assert "cifrar" in str(info.value)
    assert not isinstance(info.value, MCPTransitorio)
    assert len(stub.llamadas) == 1
    assert not server.requests
