"""Minimal MCP (Model Context Protocol) stdio client.

MCP and ACP are different protocols: MCP exposes tools/resources to a model,
ACP connects an editor or client to an agent. Nova speaks MCP over
newline-delimited JSON-RPC 2.0 and keeps every call behind the human approval
gate, because an MCP server is an arbitrary external program.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from core.security.env_loader import read_nova_env
from core.security.redact import redact_secrets
from core.security.tls import certificate_problem

logger = logging.getLogger("NovaMCP")

MAX_TOOLS_PER_SERVER = 32
MAX_PROMPTS_PER_SERVER = 20
MAX_PROMPT_CHARS = 8000
MAX_PROMPT_ARGS = 10
MAX_RESOURCES_PER_SERVER = 32
MAX_RESOURCE_CHARS = 12000
MAX_SCHEMA_BYTES = 8192
MAX_SERVER_NAME = 24
MAX_TOOL_NAME = 32
MAX_HTTP_RESPONSE = 1_000_000
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

MAX_MCP_ATTEMPTS = 3
MCP_RETRY_BASE_SECONDS = 0.2
# Repeating a read costs nothing; repeating tools/call could run the same
# remote command twice. Only these methods are safe to send again.
METODOS_REPETIBLES = frozenset(
    {
        "initialize",
        "tools/list",
        "prompts/list",
        "prompts/get",
        "resources/list",
        "resources/read",
    }
)
# Codes where the server said "try later" or its own plumbing broke: the
# request never reached the tool, so a retry is not a second execution.
_CODIGOS_REINTENTABLES = frozenset({429, 500, 502, 503, 504})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the bearer token to another host; refuse it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(context: Optional[ssl.SSLContext] = None) -> urllib.request.OpenerDirector:
    handlers: List[Any] = [_NoRedirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def _https_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

KEEP_ENV = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMDATA",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "OS",
}
SECRET_ENV_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
    "SESSION",
    "PRIVATE",
    "CERT",
)


class MCPError(Exception):
    pass


class MCPTransitorio(MCPError):
    """The server never ran the request, so the caller may send it again."""

    def __init__(self, mensaje: str, espera: Optional[float] = None) -> None:
        super().__init__(mensaje)
        # Seconds the server asked for with Retry-After, when it said any.
        self.espera = espera


def _espera_sugerida(headers: Any) -> Optional[float]:
    """Retry-After in seconds; None when the header is missing or unreadable."""
    try:
        texto = str((headers or {}).get("Retry-After") or "").strip()
    except AttributeError:
        return None
    if not texto:
        return None
    try:
        valor = float(texto)
    except ValueError:
        return None  # an HTTP-date would need the server clock to interpret
    return valor if valor >= 0 else None


class MCPSesionCaducada(MCPError):
    """The server dropped our session id; the client must introduce itself again."""


def _safe_name(value: str, limit: int = 40) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "")).strip("_")
    return cleaned[:limit] or "mcp"


def wire_name(server: str, tool: str) -> str:
    return f"mcp__{_safe_name(server, MAX_SERVER_NAME)}__{_safe_name(tool, MAX_TOOL_NAME)}"


def _prompt_text(result: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten a ``prompts/get`` result into redacted text."""
    messages = result.get("messages") or []
    parts: List[str] = []
    for message in messages[:20]:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, dict) and content.get("type") == "text":
            parts.append(str(content.get("text") or ""))
        elif isinstance(content, str):
            parts.append(content)
    text = "\n\n".join(part for part in parts if part.strip()).strip()
    if not text:
        return {"status": "error", "error": "El prompt MCP no devolvió texto."}
    return {
        "status": "success",
        "text": redact_secrets(text[:MAX_PROMPT_CHARS]),
        "description": str(result.get("description") or "")[:300],
    }


def _resource_text(result: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten ``resources/read`` contents into redacted text (blobs excluded)."""
    parts: List[str] = []
    binary = 0
    for item in (result.get("contents") or [])[:20]:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if isinstance(text, str):
            parts.append(text)
        elif item.get("blob"):
            binary += 1
    joined = "\n\n".join(part for part in parts if part.strip()).strip()
    if not joined:
        if binary:
            return {
                "status": "error",
                "error": "El recurso MCP es binario; Nova solo muestra recursos de texto.",
            }
        return {"status": "error", "error": "El recurso MCP no devolvió texto."}
    return {"status": "success", "content": redact_secrets(joined[:MAX_RESOURCE_CHARS])}


def _scrubbed_env() -> Dict[str, str]:
    """Never leak the host's credentials to an arbitrary external MCP server."""
    env = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper not in KEEP_ENV:
            continue
        if any(marker in upper for marker in SECRET_ENV_MARKERS):
            continue
        env[key] = value
    return env


def _command_argv(command: str, args: Iterable[str]) -> List[str]:
    resolved = shutil.which(command) or command
    if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/s", "/c", resolved, *[str(arg) for arg in args]]
    return [resolved, *[str(arg) for arg in args]]


class MCPClient:
    def __init__(
        self,
        name: str,
        command: str,
        args: Iterable[str] = (),
        timeout: float = 30.0,
        env: Optional[Dict[str, str]] = None,
    ):
        self.name = str(name)
        self.command = str(command)
        self.args = [str(arg) for arg in args]
        self.timeout = float(timeout or 30.0)
        self.env = dict(env or {})
        self.proc: Optional[subprocess.Popen] = None
        self.tools: List[Dict[str, Any]] = []
        self.prompts: List[Dict[str, Any]] = []
        self.resources: List[Dict[str, Any]] = []
        self.protocol_version = ""
        self.server_info: Dict[str, Any] = {}
        self._inbox: "queue.Queue[Any]" = queue.Queue()
        self._stderr: Deque[str] = deque(maxlen=20)
        self._next_id = 0
        self._write_lock = threading.Lock()

    def start(self) -> "MCPClient":
        if self.proc is not None:
            return self
        argv = _command_argv(self.command, self.args)
        env = _scrubbed_env()
        env.update(self.env)
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            self.proc = None
            raise MCPError(f"No se pudo iniciar '{self.name}': {exc}") from exc

        threading.Thread(target=self._read_stdout, name=f"mcp-{self.name}-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name=f"mcp-{self.name}-err", daemon=True).start()

        try:
            result = self._request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "nova", "version": "3.2.0"},
                },
                timeout=min(self.timeout, 15.0),
            )
        except Exception:
            self.close()
            raise
        self.protocol_version = str(result.get("protocolVersion") or "")
        self.server_info = dict(result.get("serverInfo") or {})
        self._notify("notifications/initialized", {})
        tools = self._request("tools/list", {}, timeout=self.timeout)
        self.tools = list(tools.get("tools") or [])
        self.prompts = self._fetch_prompts()
        self.resources = self._fetch_resources()
        return self

    def _fetch_prompts(self) -> List[Dict[str, Any]]:
        try:
            result = self._request("prompts/list", {}, timeout=self.timeout)
        except Exception:
            return []  # prompts are optional in MCP
        return [
            prompt
            for prompt in (result.get("prompts") or [])
            if isinstance(prompt, dict)
        ][:MAX_PROMPTS_PER_SERVER]

    def _fetch_resources(self) -> List[Dict[str, Any]]:
        try:
            result = self._request("resources/list", {}, timeout=self.timeout)
        except Exception:
            return []  # resources are optional in MCP
        return [
            resource
            for resource in (result.get("resources") or [])
            if isinstance(resource, dict)
        ][:MAX_RESOURCES_PER_SERVER]

    def list_tools(self) -> List[Dict[str, Any]]:
        return list(self.tools)

    def list_prompts(self) -> List[Dict[str, Any]]:
        return list(self.prompts)

    def list_resources(self) -> List[Dict[str, Any]]:
        return list(self.resources)

    def read_resource(self, uri: str) -> Dict[str, Any]:
        result = self._request(
            "resources/read", {"uri": str(uri)}, timeout=self.timeout
        )
        return _resource_text(result)

    def get_prompt(
        self, name: str, arguments: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        result = self._request(
            "prompts/get",
            {"name": str(name), "arguments": dict(arguments or {})},
            timeout=self.timeout,
        )
        return _prompt_text(result)

    def call_tool(
        self, name: str, arguments: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        result = self._request(
            "tools/call",
            {"name": str(name), "arguments": dict(arguments or {})},
            timeout=timeout or self.timeout,
        )
        content = result.get("content") or []
        text = "\n".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
        if result.get("isError"):
            return {"status": "error", "error": redact_secrets(text or "El servidor MCP devolvió un error.")}
        return {"status": "success", "content": redact_secrets(text[:8000]), "content_items": content[:10]}

    def _request(self, method: str, params: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise MCPError("Cliente MCP no iniciado.")
        with self._write_lock:
            self._next_id += 1
            request_id = self._next_id
            payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:
                raise MCPError(f"Escritura MCP falló en '{self.name}': {exc}") from exc

        deadline = time.monotonic() + max(0.5, float(timeout or self.timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise MCPError(f"'{self.name}': timeout esperando {method}.")
            try:
                message = self._inbox.get(timeout=remaining)
            except queue.Empty:
                self.close()
                raise MCPError(f"'{self.name}': timeout esperando {method}.")
            if message is None:
                raise MCPError(
                    f"'{self.name}' terminó inesperadamente. {self.stderr_tail()}".strip()
                )
            if not isinstance(message, dict):
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error") or {}
                raise MCPError(redact_secrets(str(error.get("message") or error)))
            return dict(message.get("result") or {})

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            return
        with self._write_lock:
            try:
                proc.stdin.write(
                    json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n"
                )
                proc.stdin.flush()
            except Exception:
                pass

    def _read_stdout(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            self._inbox.put(None)
            return
        try:
            for line in proc.stdout:
                text = line.strip()
                if not text:
                    continue
                try:
                    self._inbox.put(json.loads(text))
                except json.JSONDecodeError:
                    continue
        finally:
            self._inbox.put(None)

    def _read_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = line.strip()
                if text:
                    self._stderr.append(text[:300])
        except Exception:
            pass

    def stderr_tail(self) -> str:
        return redact_secrets(" | ".join(self._stderr))

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


class MCPHTTPClient:
    """MCP Streamable HTTP client: JSON-RPC over POST, JSON or SSE responses.

    A single endpoint handles every message; the server may answer with
    ``application/json`` or with a ``text/event-stream`` body, and may pin a
    session with ``Mcp-Session-Id``. Plain ``http`` is accepted only towards
    loopback so a bearer token never travels in clear text.
    """

    def __init__(
        self,
        name: str,
        url: str,
        timeout: float = 30.0,
        auth_env: str = "",
        headers: Optional[Iterable[Tuple[str, str]]] = None,
        project_root: str = "",
        env: Optional[Dict[str, str]] = None,
    ):
        self.name = str(name)
        self.url = str(url or "").strip()
        parsed = urlparse(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise MCPError(f"URL MCP inválida para '{self.name}': se esperaba http(s).")
        if parsed.username or parsed.password:
            raise MCPError(
                f"'{self.name}': no pongas credenciales en la URL; usa auth_env y .env."
            )
        if parsed.scheme == "http" and parsed.hostname.lower() not in LOOPBACK_HOSTS:
            raise MCPError(
                f"'{self.name}': http sin TLS solo se permite en loopback; usa https."
            )
        if auth_env and not re.fullmatch(r"NOVA_[A-Za-z0-9_]{1,96}", str(auth_env)):
            raise MCPError(f"'{self.name}': auth_env debe ser una clave NOVA_*.")
        self.auth_env = str(auth_env or "")
        self.timeout = float(timeout or 30.0)
        self.project_root = str(project_root or "")
        self._env = env
        self._headers = tuple(headers or ())
        self.tools: List[Dict[str, Any]] = []
        self.prompts: List[Dict[str, Any]] = []
        self.resources: List[Dict[str, Any]] = []
        self.protocol_version = ""
        self.server_info: Dict[str, Any] = {}
        self.session_id = ""
        self._next_id = 0
        self._auth_value: Optional[str] = None
        self._lock = threading.Lock()

    # ── helpers ──────────────────────────────────────────────────────
    def _authorization(self) -> Dict[str, str]:
        if not self.auth_env:
            return {}
        if self._auth_value is None:
            sources = []
            if self.project_root:
                sources.append(read_nova_env(self.project_root))
            sources.append(os.environ if self._env is None else self._env)
            for source in sources:
                value = str((source or {}).get(self.auth_env) or "").strip()
                if not value:
                    continue
                if len(value) < 8 or any(char.isspace() for char in value):
                    raise MCPError(
                        f"'{self.name}': {self.auth_env} no tiene un formato válido (no se muestra)."
                    )
                self._auth_value = value
                break
            if self._auth_value is None:
                raise MCPError(
                    f"'{self.name}': falta {self.auth_env} en .env (nunca en config.yaml)."
                )
        return {"Authorization": f"Bearer {self._auth_value}"}

    def _post(
        self,
        payload: Dict[str, Any],
        timeout: float,
        expect_response: bool,
    ) -> Optional[Dict[str, Any]]:
        request_id = payload.get("id")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "Nova/3.2",
        }
        for key, value in self._headers:
            headers[key] = value
        headers.update(self._authorization())
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version

        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        context = _https_context() if self.url.lower().startswith("https://") else None
        timeout = max(0.5, float(timeout or self.timeout))
        deadline = time.monotonic() + timeout
        try:
            with _opener(context).open(request, timeout=timeout) as response:
                session = str(response.headers.get("Mcp-Session-Id") or "").strip()
                if session:
                    self.session_id = session
                content_type = str(response.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in content_type:
                    return self._read_sse(response, request_id, deadline, expect_response)
                raw = response.read(MAX_HTTP_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            # Never echo the response body: it could reflect our credentials.
            if exc.code == 404 and self.session_id:
                raise MCPSesionCaducada(
                    f"'{self.name}': el servidor MCP cerró la sesión (HTTP 404)."
                ) from exc
            if exc.code in _CODIGOS_REINTENTABLES:
                raise MCPTransitorio(
                    f"'{self.name}': HTTP {exc.code} en {payload.get('method')}.",
                    espera=_espera_sugerida(getattr(exc, "headers", None)),
                ) from exc
            raise MCPError(f"'{self.name}': HTTP {exc.code} en {payload.get('method')}.")
        except (socket.timeout, TimeoutError) as exc:
            raise MCPTransitorio(
                f"'{self.name}': timeout HTTP en {payload.get('method')}."
            ) from exc
        except urllib.error.URLError as exc:
            aviso = certificate_problem(exc, self.name)
            if aviso:
                raise MCPError(aviso) from exc
            raise MCPTransitorio(
                f"'{self.name}': no se pudo conectar con el servidor MCP ({exc.reason})."
            ) from exc
        except OSError as exc:
            raise MCPTransitorio(
                f"'{self.name}': transporte HTTP falló ({type(exc).__name__})."
            ) from exc

        if len(raw) > MAX_HTTP_RESPONSE:
            raise MCPError(f"'{self.name}': respuesta HTTP demasiado grande.")
        if not raw.strip():
            if expect_response:
                raise MCPError(f"'{self.name}': respuesta HTTP vacía.")
            return None
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MCPError(f"'{self.name}': respuesta HTTP no es JSON.") from exc
        return self._match(message, request_id, expect_response)

    def _read_sse(
        self,
        response: Any,
        request_id: Any,
        deadline: float,
        expect_response: bool,
    ) -> Optional[Dict[str, Any]]:
        data_lines: List[str] = []
        total = 0
        while True:
            if time.monotonic() > deadline:
                raise MCPError(f"'{self.name}': timeout esperando el evento SSE.")
            line = response.readline(MAX_HTTP_RESPONSE + 1)
            if not line:
                break
            if len(line) > MAX_HTTP_RESPONSE:
                raise MCPError(f"'{self.name}': línea SSE demasiado grande.")
            total += len(line)
            if total > MAX_HTTP_RESPONSE:
                raise MCPError(f"'{self.name}': stream SSE demasiado grande.")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                if data_lines:
                    message = self._parse_sse_message(data_lines)
                    data_lines = []
                    if message is not None:
                        matched = self._match(message, request_id, expect_response)
                        if matched is not None:
                            return matched
                continue
            if text.startswith(":"):
                continue
            if text.startswith("data:"):
                data_lines.append(text[5:].lstrip())
        if data_lines:
            message = self._parse_sse_message(data_lines)
            if message is not None:
                return self._match(message, request_id, expect_response)
        if expect_response:
            raise MCPError(f"'{self.name}': el stream SSE terminó sin respuesta.")
        return None

    def _parse_sse_message(self, data_lines: List[str]) -> Optional[Dict[str, Any]]:
        try:
            message = json.loads("\n".join(data_lines))
        except ValueError:
            return None
        return message if isinstance(message, dict) else None

    def _match(
        self,
        message: Any,
        request_id: Any,
        expect_response: bool,
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict):
            return None
        if message.get("id") != request_id:
            return None
        if "error" in message:
            error = message.get("error") or {}
            raise MCPError(redact_secrets(str(error.get("message") or error)))
        if not expect_response:
            return None
        if "result" not in message:
            raise MCPError(f"'{self.name}': respuesta JSON-RPC sin 'result'.")
        return dict(message.get("result") or {})

    # ── protocol ─────────────────────────────────────────────────────
    def _handshake_params(self) -> Dict[str, Any]:
        return {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "nova", "version": "3.2.0"},
        }

    def _send(self, method: str, params: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        with self._lock:
            self._next_id += 1
            payload = {
                "jsonrpc": "2.0",
                "id": self._next_id,
                "method": method,
                "params": params,
            }
            result = self._post(payload, timeout, expect_response=True)
        return dict(result or {})

    def _request(
        self, method: str, params: Dict[str, Any], timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        """Send one request, repeating only what repeating cannot duplicate."""
        presupuesto = max(0.5, float(timeout or self.timeout))
        vence = time.monotonic() + presupuesto
        intentos = MAX_MCP_ATTEMPTS if method in METODOS_REPETIBLES else 1
        intento = 0
        ultimo_error: Optional[MCPError] = None
        while True:
            intento += 1
            restante = vence - time.monotonic()
            if intento > 1 and restante < 0.5:
                break
            try:
                return self._send(method, params, restante)
            except MCPSesionCaducada as exc:
                # A 404 says the server threw our session away before running
                # anything, so re-introducing and replaying is safe even for
                # tools/call. One extra try only, or a dead server would loop.
                ultimo_error = exc
                self.session_id = ""
                if intento >= MAX_MCP_ATTEMPTS or not self._reinitialize(restante):
                    break
            except MCPTransitorio as exc:
                ultimo_error = exc
                if intento >= intentos:
                    break
                disponible = vence - time.monotonic() - 0.5
                pedida = exc.espera
                if pedida is None:
                    pedida = MCP_RETRY_BASE_SECONDS * (2 ** (intento - 1))
                elif pedida > disponible:
                    # El servidor pide más descanso del que el reloj de Nova
                    # permite; dormirlo sería gastarse el turno en silencio.
                    ultimo_error = MCPError(
                        f"{exc} El servidor pidió esperar {pedida:g} s y el tiempo"
                        f" límite de Nova sólo permitía {max(0.0, disponible):.1f} s."
                    )
                    break
                if pedida > 0 and disponible > 0:
                    time.sleep(min(pedida, disponible))
        if ultimo_error is None:
            raise MCPError(f"'{self.name}': no se pudo completar {method}.")
        raise ultimo_error

    def _reinitialize(self, restante: float) -> bool:
        """Introduce ourselves again after the server dropped the session."""
        self.protocol_version = ""
        try:
            resultado = self._send("initialize", self._handshake_params(), max(0.5, restante))
        except MCPError as exc:
            logger.warning("MCP '%s': no se pudo abrir sesión de nuevo (%s)", self.name, exc)
            return False
        self.protocol_version = str(resultado.get("protocolVersion") or "")
        self.server_info = dict(resultado.get("serverInfo") or {})
        self._notify("notifications/initialized", {})
        return True

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            with self._lock:
                self._post(payload, min(self.timeout, 10.0), expect_response=False)
        except MCPError:
            logger.warning("MCP '%s': notificación %s falló", self.name, method)

    def start(self) -> "MCPHTTPClient":
        try:
            result = self._request(
                "initialize",
                self._handshake_params(),
                timeout=min(self.timeout, 15.0),
            )
        except Exception:
            self.close()
            raise
        self.protocol_version = str(result.get("protocolVersion") or "")
        self.server_info = dict(result.get("serverInfo") or {})
        self._notify("notifications/initialized", {})
        tools = self._request("tools/list", {})
        self.tools = list(tools.get("tools") or [])
        self.prompts = self._fetch_prompts()
        self.resources = self._fetch_resources()
        return self

    def _fetch_prompts(self) -> List[Dict[str, Any]]:
        try:
            result = self._request("prompts/list", {})
        except Exception:
            return []  # prompts are optional in MCP
        return [
            prompt
            for prompt in (result.get("prompts") or [])
            if isinstance(prompt, dict)
        ][:MAX_PROMPTS_PER_SERVER]

    def _fetch_resources(self) -> List[Dict[str, Any]]:
        try:
            result = self._request("resources/list", {})
        except Exception:
            return []  # resources are optional in MCP
        return [
            resource
            for resource in (result.get("resources") or [])
            if isinstance(resource, dict)
        ][:MAX_RESOURCES_PER_SERVER]

    def list_tools(self) -> List[Dict[str, Any]]:
        return list(self.tools)

    def list_prompts(self) -> List[Dict[str, Any]]:
        return list(self.prompts)

    def list_resources(self) -> List[Dict[str, Any]]:
        return list(self.resources)

    def read_resource(self, uri: str) -> Dict[str, Any]:
        result = self._request("resources/read", {"uri": str(uri)})
        return _resource_text(result)

    def get_prompt(
        self, name: str, arguments: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        result = self._request(
            "prompts/get",
            {"name": str(name), "arguments": dict(arguments or {})},
        )
        return _prompt_text(result)

    def call_tool(
        self, name: str, arguments: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        result = self._request(
            "tools/call",
            {"name": str(name), "arguments": dict(arguments or {})},
            timeout=timeout or self.timeout,
        )
        content = result.get("content") or []
        text = "\n".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
        if result.get("isError"):
            return {"status": "error", "error": redact_secrets(text or "El servidor MCP devolvió un error.")}
        return {"status": "success", "content": redact_secrets(text[:8000]), "content_items": content[:10]}

    def stderr_tail(self) -> str:
        return ""

    def safe_url(self) -> str:
        parsed = urlparse(self.url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    def close(self) -> None:
        session = self.session_id
        self.session_id = ""
        if not session:
            return
        headers = {"Mcp-Session-Id": session, "User-Agent": "Nova/3.2"}
        try:
            headers.update(self._authorization())
            request = urllib.request.Request(self.url, headers=headers, method="DELETE")
            context = _https_context() if self.url.lower().startswith("https://") else None
            with _opener(context).open(request, timeout=2):
                pass
        except Exception:
            pass


class MCPManager:
    """Starts configured servers and exposes their tools as a flat catalog."""

    def __init__(self, settings: Any, project_root: str = ""):
        self.settings = settings
        self.project_root = str(project_root or "")
        self.clients: Dict[str, Any] = {}
        self.errors: Dict[str, str] = {}
        self._index: Dict[str, Dict[str, Any]] = {}
        self._prompts: Dict[str, Dict[str, Any]] = {}
        self._resource_tools: Dict[str, Dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "enabled", False))

    def start(self) -> bool:
        if not self.enabled:
            return False
        for server in getattr(self.settings, "servers", ()) or ():
            if not getattr(server, "enabled", True):
                continue
            transport = str(getattr(server, "transport", "stdio") or "stdio")
            try:
                if transport == "http":
                    client = MCPHTTPClient(
                        name=server.name,
                        url=server.url,
                        timeout=getattr(server, "timeout_sec", 30),
                        auth_env=getattr(server, "auth_env", ""),
                        headers=getattr(server, "headers", ()),
                        project_root=self.project_root,
                    )
                else:
                    client = MCPClient(
                        name=server.name,
                        command=server.command,
                        args=server.args,
                        timeout=getattr(server, "timeout_sec", 30),
                    )
            except Exception as exc:
                self.errors[server.name] = redact_secrets(str(exc))
                logger.warning("MCP server '%s' inválido: %s", server.name, redact_secrets(str(exc)))
                continue
            try:
                client.start()
                self.clients[server.name] = client
                logger.info("MCP server '%s' listo (%s tools)", server.name, len(client.list_tools()))
            except Exception as exc:
                self.errors[server.name] = redact_secrets(str(exc))
                client.close()
                logger.warning("MCP server '%s' no arrancó: %s", server.name, redact_secrets(str(exc)))
        self._refresh_index()
        self._refresh_prompts()
        self._refresh_resources()
        return bool(self.clients)

    def _refresh_index(self) -> None:
        """Build the wire-name → server/tool map once, with bounded schemas."""
        index: Dict[str, Dict[str, Any]] = {}
        for server_name, client in self.clients.items():
            tools = client.list_tools()
            if len(tools) > MAX_TOOLS_PER_SERVER:
                logger.warning(
                    "MCP '%s' expone %s herramientas; solo se registran %s.",
                    server_name,
                    len(tools),
                    MAX_TOOLS_PER_SERVER,
                )
            for tool in tools[:MAX_TOOLS_PER_SERVER]:
                tool_name = str(tool.get("name") or "").strip()
                if not tool_name:
                    continue
                schema = tool.get("inputSchema")
                if not isinstance(schema, dict) or schema.get("type") != "object":
                    schema = {"type": "object", "properties": {}}
                try:
                    if len(json.dumps(schema).encode("utf-8")) > MAX_SCHEMA_BYTES:
                        schema = {"type": "object", "properties": {}}
                except (TypeError, ValueError):
                    schema = {"type": "object", "properties": {}}
                wire = wire_name(server_name, tool_name)
                if wire in index:
                    digest = hashlib.sha1(f"{server_name}:{tool_name}".encode("utf-8")).hexdigest()[:8]
                    wire = f"{wire[:55]}_{digest}"
                index[wire] = {
                    "server": server_name,
                    "tool": tool_name,
                    "schema": schema,
                    "description": str(tool.get("description") or "")[:300],
                }
        self._index = index

    def tool_specs(self) -> List[Dict[str, Any]]:
        specs = [
            {
                "type": "function",
                "function": {
                    "name": wire,
                    "description": f"[MCP:{entry['server']}] {entry['description']}"[:300],
                    "parameters": entry["schema"],
                },
            }
            for wire, entry in self._index.items()
        ]
        specs.extend(self.resource_tool_specs())
        return specs

    def _refresh_prompts(self) -> None:
        """Index MCP prompts as ``/mcp__server__prompt`` commands."""
        index: Dict[str, Dict[str, Any]] = {}
        for server_name, client in self.clients.items():
            try:
                prompts = client.list_prompts()
            except Exception:
                prompts = []
            for prompt in prompts[:MAX_PROMPTS_PER_SERVER]:
                name = str(prompt.get("name") or "").strip()
                if not name:
                    continue
                wire = wire_name(server_name, name)
                if wire in index:
                    digest = hashlib.sha1(f"{server_name}:{name}".encode("utf-8")).hexdigest()[:8]
                    wire = f"{wire[:55]}_{digest}"
                arguments: List[str] = []
                for arg in prompt.get("arguments") or []:
                    if isinstance(arg, dict) and str(arg.get("name") or "").strip():
                        arguments.append(str(arg["name"]).strip())
                index[wire] = {
                    "server": server_name,
                    "prompt": name,
                    "description": str(prompt.get("description") or "")[:200],
                    "arguments": arguments[:MAX_PROMPT_ARGS],
                }
        self._prompts = index

    def _refresh_resources(self) -> None:
        """Expose each server's resources through one read-only tool."""
        tools: Dict[str, Dict[str, Any]] = {}
        for server_name, client in self.clients.items():
            try:
                resources = client.list_resources()
            except Exception:
                resources = []
            entries: Dict[str, Dict[str, Any]] = {}
            for resource in resources[:MAX_RESOURCES_PER_SERVER]:
                uri = str(resource.get("uri") or "").strip()
                if not uri or uri in entries:
                    continue
                entries[uri] = {
                    "name": str(resource.get("name") or "")[:120],
                    "description": str(resource.get("description") or "")[:200],
                    "mimeType": str(resource.get("mimeType") or "")[:80],
                }
            if not entries:
                continue
            wire = wire_name(server_name, "read_resource")
            if wire in self._index:
                continue  # a real tool already owns that name
            tools[wire] = {"server": server_name, "resources": entries}
        self._resource_tools = tools

    def resource_tool_specs(self) -> List[Dict[str, Any]]:
        specs = []
        for wire, entry in self._resource_tools.items():
            uris = list(entry["resources"])
            names = ", ".join(
                entry["resources"][uri]["name"] or uri for uri in uris[:8]
            )
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": wire,
                        "description": (
                            f"[MCP:{entry['server']}] Lee un recurso MCP por URI. "
                            f"Disponibles: {names}"
                        )[:300],
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "uri": {
                                    "type": "string",
                                    "enum": uris,
                                    "description": "URI exacta del recurso.",
                                }
                            },
                            "required": ["uri"],
                        },
                    },
                }
            )
        return specs

    def prompt_specs(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": wire,
                "server": entry["server"],
                "prompt": entry["prompt"],
                "description": entry["description"],
                "arguments": list(entry["arguments"]),
            }
            for wire, entry in self._prompts.items()
        ]

    def expand_prompt(
        self, wire: str, args_text: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Fetch a prompt from its server; ``None`` means "not a prompt"."""
        entry = self._prompts.get(str(wire))
        if entry is None:
            return None
        client = self.clients.get(entry["server"])
        if client is None:
            return {"status": "error", "error": f"Servidor MCP no conectado: {entry['server']}"}
        raw = str(args_text or "").strip()
        arguments: Dict[str, str] = {}
        names = entry["arguments"]
        if names and raw:
            if len(names) == 1:
                arguments[names[0]] = raw
            else:
                try:
                    values = shlex.split(raw)
                except ValueError:
                    values = raw.split()
                for name, value in zip(names, values):
                    arguments[name] = value
        try:
            return client.get_prompt(entry["prompt"], arguments)
        except MCPError as exc:
            return {"status": "error", "error": redact_secrets(str(exc))}

    def call(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        resource_tool = self._resource_tools.get(tool_name)
        if resource_tool is not None:
            return self._read_resource(resource_tool, arguments or {})
        entry = self._index.get(tool_name)
        if entry is None:
            return {"status": "error", "error": f"Herramienta MCP desconocida: {tool_name}"}
        client = self.clients.get(entry["server"])
        if client is None:
            return {"status": "error", "error": f"Servidor MCP no conectado: {entry['server']}"}
        try:
            return client.call_tool(entry["tool"], arguments)
        except MCPError as exc:
            return {"status": "error", "error": redact_secrets(str(exc))}

    def _read_resource(
        self, tool: Dict[str, Any], arguments: Dict[str, Any]
    ) -> Dict[str, Any]:
        client = self.clients.get(tool["server"])
        if client is None:
            return {"status": "error", "error": f"Servidor MCP no conectado: {tool['server']}"}
        uri = str(arguments.get("uri") or "").strip()
        if uri not in tool["resources"]:
            return {"status": "error", "error": f"Recurso MCP desconocido: {uri}"}
        try:
            return client.read_resource(uri)
        except MCPError as exc:
            return {"status": "error", "error": redact_secrets(str(exc))}

    def status(self) -> Dict[str, Any]:
        servers = []
        for name, client in self.clients.items():
            info = client.server_info or {}
            entry = {
                "name": name,
                "ok": True,
                "server": str(info.get("name") or ""),
                "version": str(info.get("version") or ""),
                "protocol": client.protocol_version,
                "tools": [str(tool.get("name") or "") for tool in client.list_tools()[:MAX_TOOLS_PER_SERVER]],
                "prompts": [
                    str(prompt.get("name") or "")
                    for prompt in client.list_prompts()[:MAX_PROMPTS_PER_SERVER]
                ],
                "resources": [
                    str(resource.get("uri") or "")
                    for resource in client.list_resources()[:MAX_RESOURCES_PER_SERVER]
                ],
                "transport": "http" if isinstance(client, MCPHTTPClient) else "stdio",
            }
            if isinstance(client, MCPHTTPClient):
                entry["url"] = client.safe_url()
            servers.append(entry)
        return {
            "enabled": self.enabled,
            "servers": servers,
            "errors": dict(self.errors),
        }

    def close(self) -> None:
        for client in list(self.clients.values()):
            client.close()
        self.clients.clear()
