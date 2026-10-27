"""
Nova Tool Registry & Schemas — SOTA Function Calling Specification
Compatible with OpenAI / Ollama / llama-cpp-python JSON Schema standard.
"""

from typing import Dict, Any, List, Optional
import json
import os
import subprocess
import glob
from pydantic import BaseModel, Field

# ── 1. Tool Input Schemas (Pydantic) ──────────────────────────────────────────

class RunCommandInput(BaseModel):
    command: str = Field(description="Comando exacto de PowerShell / Shell a ejecutar")

class ReadFileInput(BaseModel):
    path: str = Field(description="Ruta absoluta o relativa del archivo a leer")
    max_lines: int = Field(default=200, description="Límite de líneas a leer para no saturar contexto")

class WriteFileInput(BaseModel):
    path: str = Field(description="Ruta donde se escribirá el archivo")
    content: str = Field(description="Contenido exacto a escribir en el archivo")

class ListDirectoryInput(BaseModel):
    path: str = Field(default=".", description="Directorio a listar")

class SearchWebInput(BaseModel):
    query: str = Field(description="Consulta de búsqueda en la web")

class CalculateMathInput(BaseModel):
    expression: str = Field(description="Expresión matemática a resolver (ej. 25 * 4 + 10)")


# ── 2. Tool Registry & Implementations ────────────────────────────────────────

class ToolRegistry:
    """
    Central Tool Registry providing:
    1) OpenAI-compatible tools JSON schemas
    2) Safe and fast local execution functions
    """

    @classmethod
    def get_tools_schema(cls) -> List[Dict[str, Any]]:
        """Returns schemas for LLM tool calling (OpenAI / Ollama / llama-cpp format)."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Ejecuta un comando en el sistema operativo local (PowerShell en Windows).",
                    "parameters": RunCommandInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Lee el contenido de un archivo de texto en disco.",
                    "parameters": ReadFileInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Crea o sobreescribe un archivo en disco con el contenido proporcionado.",
                    "parameters": WriteFileInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "list_directory",
                    "description": "Lista los archivos y carpetas dentro de un directorio.",
                    "parameters": ListDirectoryInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "search_web",
                    "description": "Busca información actualizada en internet usando DuckDuckGo.",
                    "parameters": SearchWebInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "calculate_math",
                    "description": "Evalúa expresiones matemáticas simbólicas o numéricas de forma exacta.",
                    "parameters": CalculateMathInput.model_json_schema()
                }
            }
        ]

    @classmethod
    def execute(cls, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatches and safely executes the requested tool."""
        try:
            if tool_name == "run_command":
                params = RunCommandInput(**arguments)
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", params.command],
                    capture_output=True,
                    text=True,
                    timeout=30
                )
                output = res.stdout if res.stdout else res.stderr
                return {"status": "success" if res.returncode == 0 else "error", "output": output.strip()}

            elif tool_name == "read_file":
                params = ReadFileInput(**arguments)
                if not os.path.exists(params.path):
                    return {"status": "error", "error": f"Archivo no encontrado: {params.path}"}
                with open(params.path, "r", encoding="utf-8", errors="replace") as f:
                    lines = [f.readline() for _ in range(params.max_lines)]
                return {"status": "success", "content": "".join(lines)}

            elif tool_name == "write_file":
                params = WriteFileInput(**arguments)
                os.makedirs(os.path.dirname(os.path.abspath(params.path)), exist_ok=True)
                with open(params.path, "w", encoding="utf-8") as f:
                    f.write(params.content)
                return {"status": "success", "message": f"Archivo guardado exitosamente ({len(params.content)} bytes)"}

            elif tool_name == "list_directory":
                params = ListDirectoryInput(**arguments)
                target = params.path if os.path.exists(params.path) else "."
                items = os.listdir(target)
                return {"status": "success", "directory": target, "items": items[:100]}

            elif tool_name == "search_web":
                params = SearchWebInput(**arguments)
                from duckduckgo_search import DDGS
                results = []
                with DDGS() as ddgs:
                    for r in ddgs.text(params.query, max_results=3):
                        results.append({"title": r.get("title"), "body": r.get("body"), "url": r.get("href")})
                return {"status": "success", "results": results}

            elif tool_name == "calculate_math":
                params = CalculateMathInput(**arguments)
                from engines.mathematics.math_engine import MathEngine
                engine = MathEngine()
                return engine.process(params.expression)

            else:
                return {"status": "error", "error": f"Herramienta '{tool_name}' desconocida."}

        except Exception as e:
            return {"status": "error", "error": f"Excepción ejecutando '{tool_name}': {str(e)}"}
