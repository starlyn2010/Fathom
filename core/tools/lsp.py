"""Lazy LSP client for semantic code navigation.

A language server costs 100-300 MB of RAM, which is a lot on a 4 GB laptop.
The tool is therefore opt-in (`policy.lsp_enabled`), starts the server only on
the first semantic query, and stops it after an idle period. Only the
read-only operations the model needs are exposed: hover, definition,
references, document symbols, workspace symbols and diagnostics.
"""

from __future__ import annotations

import atexit
import importlib.util
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from core.security.runner import _kill_tree, _scrubbed_env

IDLE_SECONDS = 180.0
INIT_TIMEOUT = 40.0
REQUEST_TIMEOUT = 25.0
DIAG_TIMEOUT = 12.0
PUSH_TIMEOUT = 6.0
WRITE_TIMEOUT = 3.0
MAX_RESULTS = 40
MAX_TEXT = 2500

LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".jsx": "javascriptreact",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
}


class LSPError(Exception):
    """Server cannot start, initializes badly or does not answer in time."""


def _read_exact(stream, length: int) -> Optional[bytes]:
    """Return exactly ``length`` bytes, or None if the pipe closed first.

    ``Popen(..., bufsize=0)`` hands back a raw ``FileIO`` whose ``read(n)`` is
    free to return a short chunk, and a half-read JSON body used to kill the
    reader thread in silence.
    """
    chunks: List[bytes] = []
    remaining = length
    while remaining > 0:
        piece = stream.read(remaining)
        if not piece:
            return None
        chunks.append(piece)
        remaining -= len(piece)
    return b"".join(chunks)


def read_message(stream) -> Optional[Dict[str, Any]]:
    """Parse the next LSP frame from ``stream``; None means the server closed."""
    while True:
        length = 0
        while True:
            header = stream.readline()
            if not header:
                return None
            line = header.decode("ascii", "replace").strip()
            if not line:
                break
            if line.lower().startswith("content-length:"):
                try:
                    length = int(line.split(":", 1)[1].strip())
                except ValueError:
                    return None
        if length <= 0:
            continue
        body = _read_exact(stream, length)
        if body is None:
            return None
        return json.loads(body.decode("utf-8", "replace"))


def find_server(path: str) -> Optional[List[str]]:
    """Pick the first local language server able to handle ``path``."""
    suffix = os.path.splitext(path)[1].lower()
    language = LANGUAGE_BY_SUFFIX.get(suffix)
    if language == "python":
        found = shutil.which("pyright-langserver") or shutil.which("pyright-langserver.cmd")
        if found:
            return [found, "--stdio"]
        found = shutil.which("pylsp") or shutil.which("pylsp.exe")
        if found:
            return [found]
        try:
            if importlib.util.find_spec("pylsp") is not None:
                return [sys.executable, "-m", "pylsp"]
        except (ImportError, ValueError):
            return None
    if language in {"typescript", "typescriptreact", "javascript", "javascriptreact"}:
        found = shutil.which("typescript-language-server") or shutil.which(
            "typescript-language-server.cmd"
        )
        if found:
            return [found, "--stdio"]
    if language == "go":
        found = shutil.which("gopls") or shutil.which("gopls.exe")
        if found:
            return [found]
    if language == "rust":
        found = shutil.which("rust-analyzer") or shutil.which("rust-analyzer.exe")
        if found:
            return [found]
    if language in {"c", "cpp"}:
        found = shutil.which("clangd") or shutil.which("clangd.exe") or shutil.which("clangd.cmd")
        if found:
            return [found]
    return None


def _relpath(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path


def _file_uri(path: str) -> str:
    from urllib.request import pathname2url

    return "file:///" + pathname2url(os.path.abspath(path)).lstrip("/")


def _position(payload: Any) -> Optional[Dict[str, int]]:
    if not isinstance(payload, dict):
        return None
    line = payload.get("line")
    char = payload.get("character")
    if not isinstance(line, int) or not isinstance(char, int):
        return None
    return {"line": line, "character": char}


def _location(item: Any, root: str) -> Optional[str]:
    if not isinstance(item, dict):
        return None
    uri = str(item.get("uri") or item.get("targetUri") or "")
    position = _position((item.get("range") or {}).get("start") or item.get("targetSelectionRange", {}).get("start"))
    if not uri.startswith("file:"):
        return None
    path = uri[len("file://") :].lstrip("/")
    path = os.path.normpath(os.path.abspath(path))
    if not os.path.isfile(path):
        return None
    line = (position or {}).get("line", 0) + 1
    column = (position or {}).get("character", 0) + 1
    return f"{_relpath(path, root)}:{line}:{column}"


def _hover_text(contents: Any) -> str:
    if isinstance(contents, str):
        return contents
    if isinstance(contents, dict):
        return str(contents.get("value") or contents.get("contents") or "")
    if isinstance(contents, list):
        return "\n".join(_hover_text(item) for item in contents)
    return ""


def _symbol_name(item: Dict[str, Any]) -> str:
    text = str(item.get("name") or "")
    detail = str(item.get("detail") or "").strip()
    return f"{text} ({detail})" if detail else text


def _walk_symbols(items: Any, depth: int = 0) -> List[str]:
    lines: List[str] = []
    if not isinstance(items, list) or depth > 3:
        return lines
    for item in items[:MAX_RESULTS]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        label = _symbol_name(item)
        position = _position(item.get("selectionRange", {}).get("start") or item.get("location", {}).get("range", {}).get("start"))
        suffix = f" [línea {position['line'] + 1}]" if position else ""
        lines.append(f"{'  ' * depth}- {label} (kind {kind}){suffix}")
        children = item.get("children")
        if isinstance(children, list):
            lines.extend(_walk_symbols(children, depth + 1))
    return lines


_SEVERITY = {1: "error", 2: "aviso", 3: "info", 4: "pista"}


def _diagnostic_line(entry: Any) -> str:
    if not isinstance(entry, dict):
        return ""
    message = " ".join(str(entry.get("message") or "").split())
    if not message:
        return ""
    start = (entry.get("range") or {}).get("start") or {}
    line = int(start.get("line", 0)) + 1
    column = int(start.get("character", 0)) + 1
    severity = _SEVERITY.get(entry.get("severity"), "aviso")
    source = str(entry.get("source") or "").strip()
    code = str(entry.get("code") or "").strip()
    rule = f" ({source}:{code})" if source and code else f" ({source})" if source else ""
    return f"- línea {line}:{column} [{severity}] {message[:400]}{rule}"


class LSPClient:
    """Minimal synchronous JSON-RPC client over a server's stdio."""

    def __init__(
        self,
        root: str,
        command: List[str],
        init_timeout: float = INIT_TIMEOUT,
        request_timeout: float = REQUEST_TIMEOUT,
        write_timeout: float = WRITE_TIMEOUT,
    ):
        self.root = os.path.realpath(root)
        self.command = list(command)
        self.proc: Optional[subprocess.Popen] = None
        self.last_used = time.time()
        self._messages: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._next_id = 0
        self._lock = threading.Lock()
        self._open: Dict[str, Dict[str, Any]] = {}
        self._dead = False
        self._init_timeout = init_timeout
        self._request_timeout = request_timeout
        self._write_timeout = write_timeout
        self._capabilities: Dict[str, Any] = {}
        self._diagnostics: Dict[str, List[Dict[str, Any]]] = {}
        self._diag_lock = threading.Lock()

    # ── lifecycle ────────────────────────────────────────────────────
    def start(self) -> None:
        if self.proc is not None:
            return
        try:
            self.proc = subprocess.Popen(
                self.command,
                cwd=self.root,
                env=_scrubbed_env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            raise LSPError(f"No se pudo iniciar el servidor LSP: {exc}") from exc
        self._dead = False
        self._reader = threading.Thread(
            target=self._read_loop, args=(self.proc,), name="nova-lsp", daemon=True
        )
        self._reader.start()
        try:
            result = self.request(
                "initialize",
                {
                    "processId": os.getpid(),
                    "rootUri": _file_uri(self.root),
                    "capabilities": {"textDocument": {"hover": {"contentFormat": ["markdown", "plaintext"]}}},
                    "workspaceFolders": [{"uri": _file_uri(self.root), "name": os.path.basename(self.root)}],
                },
                timeout=self._init_timeout,
            )
        except LSPError:
            self.close()
            raise
        self._capabilities = (result or {}).get("capabilities") if isinstance(result, dict) else {}
        if not isinstance(self._capabilities, dict):
            self._capabilities = {}
        self.notify("initialized", {})

    def _write_bounded(self, handle, data: bytes) -> None:
        """Write to the server's stdin with a deadline.

        A server that stopped draining its own stdout eventually stops reading
        stdin, and then the pipe write blocks with no clock on it: the whole
        agent turn would wait for a process that is never coming back.
        """
        problems: List[BaseException] = []

        def _push() -> None:
            try:
                handle.write(data)
                handle.flush()
            except BaseException as exc:  # noqa: BLE001 - se reenvía como LSPError
                problems.append(exc)

        worker = threading.Thread(target=_push, name="nova-lsp-write", daemon=True)
        worker.start()
        worker.join(self._write_timeout)
        if worker.is_alive():
            raise LSPError("El servidor LSP dejó de aceptar datos.")
        if problems:
            raise LSPError(f"El servidor LSP cerró la conexión: {problems[0]}")

    def _send(self, payload: Dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise LSPError("El servidor LSP no está en marcha.")
        if self._dead:
            raise LSPError("El servidor LSP ya no está leyendo.")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            with self._lock:
                self._write_bounded(self.proc.stdin, b"Content-Length: %d\r\n\r\n" % len(body) + body)
        except OSError as exc:
            self._dead = True
            raise LSPError(f"El servidor LSP cerró la conexión: {exc}") from exc
        except LSPError:
            self._dead = True
            raise

    def _read_loop(self, proc: subprocess.Popen) -> None:
        raw = proc.stdout
        if raw is None:
            self._note_reader_closed(proc)
            return
        stream = raw if isinstance(raw, io.BufferedIOBase) else io.BufferedReader(raw)
        try:
            while True:
                try:
                    message = read_message(stream)
                except (OSError, ValueError):
                    break
                if message is None:
                    break
                if message:
                    self._messages.put(message)
        finally:
            self._note_reader_closed(proc)

    def _note_reader_closed(self, proc: subprocess.Popen) -> None:
        # Sólo el lector de la sesión en marcha puede declarar muerto al cliente:
        # el hilo de un servidor ya cerrado seguiría vivo un instante más.
        if self.proc is proc:
            self._dead = True

    def _handle_server_request(self, message: Dict[str, Any]) -> None:
        method = str(message.get("method") or "")
        request_id = message.get("id")
        if request_id is None:
            return
        result: Any = None
        if method == "workspace/configuration":
            result = [None for _ in (message.get("params") or {}).get("items", [])]
        elif method in {"client/registerCapability", "client/unregisterCapability"}:
            result = None
        elif method in {"window/workDoneProgress/create", "window/showMessageRequest"}:
            result = None
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "result": result})
        except LSPError:
            pass

    def _handle_notification(self, message: Dict[str, Any]) -> None:
        if str(message.get("method") or "") != "textDocument/publishDiagnostics":
            return
        params = message.get("params") or {}
        uri = str(params.get("uri") or "")
        if not uri:
            return
        items = params.get("diagnostics")
        with self._diag_lock:
            self._diagnostics[uri] = list(items) if isinstance(items, list) else []

    def _dispatch(self, message: Dict[str, Any]) -> None:
        if "method" not in message:
            return
        if "id" in message:
            self._handle_server_request(message)
        else:
            self._handle_notification(message)

    def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        if timeout is None:
            timeout = self._request_timeout
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                # Un servidor mudo ya no tiene nada que devolver en este turno: se
                # cierra aquí para que el siguiente no espere otros 25 segundos.
                self.close()
                raise LSPError(f"El servidor LSP no respondió a {method} en {int(timeout)} s.")
            try:
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                continue
            if message.get("id") == request_id and ("result" in message or "error" in message):
                if "error" in message:
                    raise LSPError(str((message.get("error") or {}).get("message") or "error LSP"))
                return message.get("result")
            self._dispatch(message)

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        self._dead = True
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                self._next_id += 1
                body = json.dumps({"jsonrpc": "2.0", "id": self._next_id, "method": "shutdown", "params": None}).encode()
                self._write_bounded(proc.stdin, b"Content-Length: %d\r\n\r\n" % len(body) + body)
                proc.wait(timeout=3)
        except Exception:
            pass
        try:
            if proc.poll() is None:
                _kill_tree(proc)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # ── documents ────────────────────────────────────────────────────
    def open_document(self, path: str) -> None:
        path = os.path.realpath(path)
        if not os.path.isfile(path):
            raise LSPError(f"Archivo no encontrado: {path}")
        size = os.path.getsize(path)
        if size > 400_000:
            raise LSPError("Archivo demasiado grande para el servidor LSP.")
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        uri = _file_uri(path)
        known = self._open.get(uri)
        if known is None:
            self._open[uri] = {"version": 1, "text": text}
            self._clear_diagnostics(uri)
            self.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": LANGUAGE_BY_SUFFIX.get(os.path.splitext(path)[1].lower(), "plaintext"),
                        "version": 1,
                        "text": text,
                    }
                },
            )
        elif known["text"] != text:
            known["version"] += 1
            known["text"] = text
            self._clear_diagnostics(uri)
            self.notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": known["version"]},
                    "contentChanges": [{"text": text}],
                },
            )

    def _clear_diagnostics(self, uri: str) -> None:
        with self._diag_lock:
            self._diagnostics.pop(uri, None)

    def document_diagnostics(self, path: str) -> Dict[str, Any]:
        self.last_used = time.time()
        self.start()
        self.open_document(path)
        uri = _file_uri(os.path.realpath(path))
        items: List[Dict[str, Any]] = []
        pulled = False
        if self._capabilities.get("diagnosticProvider"):
            try:
                result = self.request(
                    "textDocument/diagnostic",
                    {"textDocument": {"uri": uri}},
                    timeout=DIAG_TIMEOUT,
                )
            except LSPError:
                result = None
            if isinstance(result, dict):
                pulled = True
                items = [item for item in result.get("items") or [] if isinstance(item, dict)]
        if not pulled:
            items = self._wait_for_push(uri)
        lines = [line for line in (_diagnostic_line(item) for item in items) if line]
        return {"operation": "diagnostics", "count": len(lines), "items": lines[:MAX_RESULTS]}

    def _wait_for_push(self, uri: str) -> List[Dict[str, Any]]:
        deadline = time.time() + PUSH_TIMEOUT
        while True:
            with self._diag_lock:
                if uri in self._diagnostics:
                    return list(self._diagnostics[uri])
            remaining = deadline - time.time()
            if remaining <= 0:
                return []
            try:
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                return []
            self._dispatch(message)

    # ── queries ──────────────────────────────────────────────────────
    def query(
        self,
        operation: str,
        path: Optional[str] = None,
        line: int = 0,
        column: int = 0,
        query: str = "",
    ) -> Dict[str, Any]:
        self.last_used = time.time()
        self.start()
        if operation in {"workspace_symbols", "workspace_symbol"}:
            result = self.request("workspace/symbol", {"query": query})
            items = result if isinstance(result, list) else []
            lines = []
            for item in items[:MAX_RESULTS]:
                if not isinstance(item, dict):
                    continue
                location = _location(item, self.root)
                label = _symbol_name(item)
                lines.append(f"- {label}" + (f" ({location})" if location else ""))
            return {"operation": "workspace_symbols", "count": len(items), "items": lines}
        if not path:
            raise LSPError(f"{operation} necesita una ruta de archivo.")
        if operation == "diagnostics":
            return self.document_diagnostics(path)
        self.open_document(path)
        position = {"line": max(0, int(line) - 1), "character": max(0, int(column) - 1)}
        params = {"textDocument": {"uri": _file_uri(path)}, "position": position}
        if operation == "hover":
            result = self.request("textDocument/hover", params)
            text = _hover_text((result or {}).get("contents")) if isinstance(result, dict) else ""
            return {"operation": "hover", "text": text[:MAX_TEXT] or "(sin información)"}
        if operation == "definition":
            result = self.request("textDocument/definition", params)
            items = result if isinstance(result, list) else [result] if result else []
            locations = [item for item in (_location(entry, self.root) for entry in items) if item]
            return {"operation": "definition", "locations": locations[:MAX_RESULTS]}
        if operation == "references":
            result = self.request(
                "textDocument/references",
                {**params, "context": {"includeDeclaration": True}},
            )
            items = result if isinstance(result, list) else []
            locations = [item for item in (_location(entry, self.root) for entry in items) if item]
            return {"operation": "references", "count": len(locations), "locations": locations[:MAX_RESULTS]}
        if operation in {"document_symbols", "document_symbol"}:
            result = self.request("textDocument/documentSymbol", {"textDocument": {"uri": _file_uri(path)}})
            lines = _walk_symbols(result)
            return {"operation": "document_symbols", "count": len(lines), "items": lines[:MAX_RESULTS * 2]}
        raise LSPError(f"Operación LSP no soportada: {operation}")


_CLIENTS: Dict[str, LSPClient] = {}
_CLIENTS_LOCK = threading.Lock()
_REAPER: Optional[threading.Thread] = None


def _reap_idle() -> None:
    while True:
        time.sleep(60)
        now = time.time()
        with _CLIENTS_LOCK:
            stale = {
                key: client
                for key, client in _CLIENTS.items()
                if now - client.last_used > IDLE_SECONDS
            }
            for key in stale:
                _CLIENTS.pop(key, None)
        for client in stale.values():
            try:
                client.close()
            except Exception:
                pass


def get_client(root: str, command: List[str]) -> LSPClient:
    global _REAPER
    key = os.path.normcase(os.path.realpath(root)) + "|" + " ".join(command)
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(key)
        if client is not None:
            return client
        client = LSPClient(root, command)
        _CLIENTS[key] = client
        if _REAPER is None or not _REAPER.is_alive():
            _REAPER = threading.Thread(target=_reap_idle, name="nova-lsp-reaper", daemon=True)
            _REAPER.start()
    return client


def close_all() -> None:
    with _CLIENTS_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for client in clients:
        try:
            client.close()
        except Exception:
            pass


atexit.register(close_all)
