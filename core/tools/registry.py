"""
Nova Tool Registry & Schemas — SOTA Function Calling Specification
Includes:
- Surgical Block Editing (edit_file / diff replacement)
- Self-Healing Shell Execution (auto retry on error)
- Dynamic Safe File Management
"""

from typing import Dict, Any, List, Optional
import json
import os
import subprocess
import glob
from pydantic import BaseModel, Field

# ── 1. Tool Input Schemas (Pydantic) ──────────────────────────────────────────

class RunCommandInput(BaseModel):
    command: str = Field(description="Comando exacto de PowerShell a ejecutar")
    auto_heal: bool = Field(default=True, description="Si es True, analiza el traceback en caso de fallo e intenta auto-corregir")

class ReadFileInput(BaseModel):
    path: str = Field(description="Ruta absoluta o relativa del archivo a leer")
    max_lines: int = Field(default=200, description="Límite de líneas a leer")

class WriteFileInput(BaseModel):
    path: str = Field(description="Ruta donde se escribirá el archivo completo")
    content: str = Field(description="Contenido exacto a escribir")

class EditFileInput(BaseModel):
    path: str = Field(description="Ruta del archivo a modificar")
    target: str = Field(description="Texto exacto (bloque de código) que se va a reemplazar")
    replacement: str = Field(description="Nuevo texto o bloque de código que reemplazará al target")

class ListDirectoryInput(BaseModel):
    path: str = Field(default=".", description="Directorio a listar")

class SearchWebInput(BaseModel):
    query: str = Field(description="Consulta de búsqueda en la web")

class CalculateMathInput(BaseModel):
    expression: str = Field(description="Expresión matemática a resolver")


# ── 2. Tool Registry & Implementations ────────────────────────────────────────

class ToolRegistry:
    """
    Central Tool Registry providing:
    1) OpenAI-compatible tools JSON schemas
    2) Safe, surgical file diffs and self-healing terminal execution
    """

    @classmethod
    def get_tools_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "edit_file",
                    "description": "Edición quirúrgica por bloques de texto. Reemplaza exactamente un fragmento de código sin sobreescribir el archivo completo.",
                    "parameters": EditFileInput.model_json_schema()
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Ejecuta un comando de PowerShell en Windows con auto-reintento y captura de traceback si falla.",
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
                    "description": "Crea o sobreescribe un archivo completo en disco.",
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
        try:
            # ── 1. EDICIÓN QUIRÚRGICA (DIFF / BLOCK EDIT) ───────────────────
            if tool_name == "edit_file":
                params = EditFileInput(**arguments)
                if not os.path.exists(params.path):
                    return {"status": "error", "error": f"Archivo no encontrado: {params.path}"}

                with open(params.path, "r", encoding="utf-8") as f:
                    file_content = f.read()

                if params.target not in file_content:
                    return {
                        "status": "error",
                        "error": "El bloque 'target' no coincide exactamente con el contenido del archivo. Verifica espacios e indentación."
                    }

                occurrences = file_content.count(params.target)
                new_content = file_content.replace(params.target, params.replacement)

                with open(params.path, "w", encoding="utf-8") as f:
                    f.write(new_content)

                return {
                    "status": "success",
                    "message": f"Bloque quirúrgico reemplazado con éxito ({occurrences} ocurrencia(s)).",
                    "path": params.path
                }

            # ── 2. EJECUCIÓN CON AUTO-CORRECCIÓN (SELF-HEALING) ────────────
            elif tool_name == "run_command":
                params = RunCommandInput(**arguments)
                
                # Ejecución inicial
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", params.command],
                    capture_output=True,
                    text=True,
                    timeout=30
                )
                output = res.stdout if res.stdout else res.stderr

                # Si falló y auto_heal está activo, diagnosticamos y preparamos auto-corrección
                if res.returncode != 0 and params.auto_heal:
                    traceback_info = output.strip()
                    corrected_command = cls._attempt_self_heal(params.command, traceback_info)
                    
                    if corrected_command and corrected_command != params.command:
                        res_retry = subprocess.run(
                            ["powershell", "-NoProfile", "-Command", corrected_command],
                            capture_output=True,
                            text=True,
                            timeout=30
                        )
                        output_retry = res_retry.stdout if res_retry.stdout else res_retry.stderr
                        return {
                            "status": "success" if res_retry.returncode == 0 else "error",
                            "output": output_retry.strip(),
                            "healed": True,
                            "original_error": traceback_info,
                            "executed_corrected_command": corrected_command
                        }

                return {
                    "status": "success" if res.returncode == 0 else "error",
                    "output": output.strip(),
                    "healed": False
                }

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
                return {"status": "success", "message": f"Archivo guardado ({len(params.content)} bytes)"}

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

    @classmethod
    def _attempt_self_heal(cls, original_command: str, error_trace: str) -> Optional[str]:
        """
        Heurística de auto-reparación de comandos comunes en Windows PowerShell:
        - python vs py o venv/Scripts/python.exe
        - Comandos UNIX comunes (ls -> Get-ChildItem, cat -> Get-Content, touch -> New-Item, grep -> Select-String)
        - Rutas con barras invertidas o espacios sin comillas
        """
        err_lower = error_trace.lower()

        # 1. Comando no reconocido (ej. 'python' no está en PATH global)
        if "no se reconoce" in err_lower or "is not recognized" in err_lower or "commandnotfoundexception" in err_lower:
            if original_command.strip().startswith("python "):
                return original_command.replace("python ", ".\\venv\\Scripts\\python.exe ", 1)
            elif original_command.strip().startswith("pip "):
                return original_command.replace("pip ", ".\\venv\\Scripts\\python.exe -m pip ", 1)
            elif original_command.strip().startswith("cat "):
                return original_command.replace("cat ", "Get-Content ", 1)
            elif original_command.strip().startswith("grep "):
                return original_command.replace("grep ", "Select-String ", 1)
            elif original_command.strip().startswith("touch "):
                parts = original_command.split(" ", 1)
                return f"New-Item -ItemType File -Force {parts[1]}"

        # 2. Archivo no encontrado por separador de ruta (/ vs \)
        if "/" in original_command and ("no se puede encontrar" in err_lower or "cannot find" in err_lower):
            return original_command.replace("/", "\\")

        return None
