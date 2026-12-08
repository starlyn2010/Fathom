"""Deterministic MCP stdio server used by tests."""

import json
import sys

PROMPTS = [
    {
        "name": "revisar",
        "description": "Revision guiada de un objetivo.",
        "arguments": [{"name": "objetivo", "required": True}],
    },
    {
        "name": "explicar",
        "description": "Explica un archivo con un enfoque.",
        "arguments": [{"name": "archivo"}, {"name": "enfoque"}],
    },
    {
        "name": "fija",
        "description": "Plantilla sin argumentos.",
    },
]

RESOURCES = [
    {
        "uri": "fake://nota",
        "name": "nota",
        "description": "Nota de texto",
        "mimeType": "text/plain",
    },
    {
        "uri": "fake://imagen",
        "name": "imagen",
        "description": "Binario de prueba",
        "mimeType": "image/png",
    },
]

TOOLS = [
    {
        "name": "echo",
        "description": "Devuelve el texto recibido.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "fail",
        "description": "Falla de forma controlada.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake", "version": "1.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
        elif method == "resources/list":
            send({"jsonrpc": "2.0", "id": request_id, "result": {"resources": RESOURCES}})
        elif method == "resources/read":
            uri = str((message.get("params") or {}).get("uri") or "")
            if uri == "fake://nota":
                result = {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "text/plain",
                            "text": "Contenido de la nota.",
                        }
                    ]
                }
                send({"jsonrpc": "2.0", "id": request_id, "result": result})
            elif uri == "fake://imagen":
                result = {
                    "contents": [
                        {"uri": uri, "mimeType": "image/png", "blob": "aGVsbG8="}
                    ]
                }
                send({"jsonrpc": "2.0", "id": request_id, "result": result})
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32602, "message": f"recurso desconocido: {uri}"},
                    }
                )
        elif method == "prompts/list":
            send({"jsonrpc": "2.0", "id": request_id, "result": {"prompts": PROMPTS}})
        elif method == "prompts/get":
            params = message.get("params") or {}
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name == "revisar":
                text = "Revisa con cuidado: " + str(arguments.get("objetivo", ""))
            elif name == "explicar":
                text = (
                    "Explica " + str(arguments.get("archivo", ""))
                    + " enfocado en " + str(arguments.get("enfoque", ""))
                )
            elif name == "fija":
                text = "Plantilla fija del servidor."
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32602, "message": f"prompt desconocido: {name}"},
                    }
                )
                continue
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "description": f"prompt {name}",
                        "messages": [
                            {
                                "role": "user",
                                "content": {"type": "text", "text": text},
                            }
                        ],
                    },
                }
            )
        elif method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name == "echo":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "content": [{"type": "text", "text": "echo:" + str(arguments.get("text", ""))}]
                        },
                    }
                )
            elif name == "fail":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": "fallo simulado"}],
                        },
                    }
                )
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32602, "message": f"tool desconocida: {name}"},
                    }
                )
        elif request_id is not None:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"método desconocido: {method}"},
                }
            )


if __name__ == "__main__":
    main()
