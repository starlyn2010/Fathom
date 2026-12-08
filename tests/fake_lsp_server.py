"""Minimal stdio LSP server used by tests/test_lsp.py."""

import json
import sys
import time


def read_message():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        text = line.decode("ascii", "replace").strip()
        if not text:
            break
        if ":" in text:
            key, value = text.split(":", 1)
            headers[key.lower()] = value.strip()
    length = int(headers.get("content-length", "0"))
    if length <= 0:
        return None
    return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))


def send(payload):
    body = json.dumps(payload).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body))
    if CHUNKED:
        # El cuerpo llega en dos trozos con pausa: así se ve si el cliente
        # reensambla o si tira la primera mitad y se queda ciego.
        mitad = len(body) // 2
        sys.stdout.buffer.write(body[:mitad])
        sys.stdout.buffer.flush()
        time.sleep(0.15)
        sys.stdout.buffer.write(body[mitad:])
    else:
        sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()


def point(line, character=0):
    return {"line": line, "character": character}


def span(line, start, end):
    return {"start": point(line, start), "end": point(line, end)}


documents = {}
PULL = "pull" in sys.argv[1:]
CHUNKED = "chunked" in sys.argv[1:]
MUTE = "mute" in sys.argv[1:]
BASURA = "basura" in sys.argv[1:]
MUDO_INI = "mudo_ini" in sys.argv[1:]
POZO = "pozo" in sys.argv[1:]


def diagnostics_for(text):
    if "def roto(" in text:
        return [
            {
                "range": span(0, 0, 5),
                "severity": 1,
                "source": "fake",
                "code": "syntax",
                "message": "sintaxis rota",
            }
        ]
    return [
        {
            "range": span(0, 0, 3),
            "severity": 2,
            "source": "fake",
            "code": "unused",
            "message": "variable sin usar",
        }
    ]


while True:
    message = read_message()
    if message is None:
        break
    method = message.get("method")
    params = message.get("params") or {}
    request_id = message.get("id")

    if method == "initialize":
        capabilities = {"hoverProvider": True}
        if PULL:
            capabilities["diagnosticProvider"] = {
                "interFileDependencies": False,
                "workspaceDiagnostics": False,
            }
        if MUDO_INI:
            # Ni siquiera contesta al apretón de manos: el reloj de inicio es lo
            # único que puede sacar al cliente de aquí.
            continue
        send({"jsonrpc": "2.0", "id": request_id, "result": {"capabilities": capabilities}})
        if POZO:
            # Traga el apretón de manos y deja de leer la entrada: la siguiente
            # escritura grande del cliente se estrella contra un pipe lleno.
            time.sleep(600)
        if MUTE or BASURA:
            if BASURA:
                # Vivo pero hablando en cristiano: un cuerpo que no es JSON. Cerrar
                # el stdout propio no sirve para esto, porque en Windows el padre
                # conserva su copia del asa y nunca vería el EOF.
                sys.stdout.buffer.write(b"Content-Length: 4\r\n\r\nroto")
                sys.stdout.buffer.flush()
                while True:
                    siguiente = read_message()
                    if siguiente is None or siguiente.get("method") == "shutdown":
                        break
            continue
        send(
            {
                "jsonrpc": "2.0",
                "id": 9999,
                "method": "workspace/configuration",
                "params": {"items": [{}]},
            }
        )
    elif MUTE and method != "shutdown":
        continue
    elif method == "initialized":
        continue
    elif method == "textDocument/didOpen":
        document = params.get("textDocument") or {}
        uri = document.get("uri", "")
        documents[uri] = document.get("text", "")
        if not PULL:
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": diagnostics_for(documents[uri])},
                }
            )
    elif method == "textDocument/didChange":
        document = params.get("textDocument") or {}
        changes = params.get("contentChanges") or [{}]
        uri = document.get("uri", "")
        documents[uri] = changes[-1].get("text", "")
        if not PULL:
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": diagnostics_for(documents[uri])},
                }
            )
    elif method == "textDocument/diagnostic":
        uri = (params.get("textDocument") or {}).get("uri", "")
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"kind": "full", "items": diagnostics_for(documents.get(uri, ""))},
            }
        )
    elif method == "textDocument/hover":
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"contents": {"kind": "markdown", "value": "**hola** devuelve 1"}},
            }
        )
    elif method == "textDocument/definition":
        uri = (params.get("textDocument") or {}).get("uri", "")
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": [{"uri": uri, "range": span(1, 4, 8)}],
            }
        )
    elif method == "textDocument/references":
        uri = (params.get("textDocument") or {}).get("uri", "")
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": [
                    {"uri": uri, "range": span(0, 0, 3)},
                    {"uri": uri, "range": span(4, 2, 5)},
                ],
            }
        )
    elif method == "textDocument/documentSymbol":
        send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": [
                    {
                        "name": "hola",
                        "kind": 12,
                        "detail": "() -> int",
                        "selectionRange": span(0, 4, 8),
                        "children": [{"name": "doble", "kind": 12, "selectionRange": span(2, 8, 13)}],
                    }
                ],
            }
        )
    elif method == "workspace/symbol":
        query = params.get("query", "")
        symbols = [
            {"name": "hola", "kind": 12, "location": {"uri": "file:///nada.py", "range": span(0, 0, 1)}},
            {"name": query or "doble", "kind": 12},
        ]
        send({"jsonrpc": "2.0", "id": request_id, "result": symbols})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": request_id, "result": None})
        break
    elif "id" in message:
        continue
