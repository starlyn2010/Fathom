"""Tool registry with path jail, policy enforcement and post-write validation."""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import tempfile
from dataclasses import MISSING, dataclass, fields
from fnmatch import fnmatch
from typing import Any, Dict, List, Optional, get_type_hints

import yaml

from core.agent import todos as plan
from core.config import AgentLimits
from core.security.policy import (
    ACTION_ALLOW,
    PATCH_MARKERS,
    PolicyEngine,
    PolicyError,
    mask_env_text,
    mask_secret_value,
    patch_header,
    patch_lines,
    subagent_tasks,
)
from core.security.redact import redact_secrets
from core.security.runner import run_command as sandbox_run
from core.tools import diagnostics, formatters, lsp, shells as shell_tools, web


@dataclass
class RunCommandInput:
    command: str
    auto_heal: bool = False
    background: bool = False


@dataclass
class ShellOutputInput:
    shell_id: str
    cursor: int = 0


@dataclass
class ShellKillInput:
    shell_id: str


@dataclass
class ReadFileInput:
    path: str
    max_lines: int = 200
    offset: int = 0


@dataclass
class WriteFileInput:
    path: str
    content: str


@dataclass
class EditFileInput:
    path: str
    target: str
    replacement: str
    allow_multiple: bool = False


@dataclass
class ApplyPatchInput:
    patch_text: str
    dry_run: bool = False


@dataclass
class ListDirectoryInput:
    path: str = "."


@dataclass
class GlobInput:
    pattern: str
    path: str = "."
    max_results: int = 200


@dataclass
class CreateDirectoryInput:
    path: str


@dataclass
class SearchTextInput:
    query: str
    path: str = "."
    max_results: int = 40
    case_sensitive: bool = False


@dataclass
class SearchWebInput:
    query: str


@dataclass
class FetchUrlInput:
    url: str


@dataclass
class SetEnvVarInput:
    name: str
    value: str


@dataclass
class CalculateMathInput:
    expression: str


@dataclass
class SpawnSubagentInput:
    task: str = ""
    max_steps: int = 3
    role: str = "explorer"
    tasks: Any = None


@dataclass
class LoadSkillInput:
    name: str


@dataclass
class TodoWriteInput:
    todos: Any = None


@dataclass
class RunDiagnosticsInput:
    path: str = "."


@dataclass
class LspInput:
    operation: str
    path: str = ""
    line: int = 1
    column: int = 1
    query: str = ""


def _build(cls, arguments: Dict[str, Any]):
    """Builds a params dataclass; execute() rejects unknown keys beforehand."""
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in (arguments or {}).items() if k in known})


REQUIRED_ARG_HINTS = {
    "edit_file": "target = bloque literal actual; replacement = texto nuevo",
    "write_file": "content = contenido completo del archivo",
    "read_file": "path = archivo a leer",
}


def _missing_required(cls, arguments: Dict[str, Any]) -> List[str]:
    missing = []
    for field_info in fields(cls):
        if field_info.default is not MISSING or field_info.default_factory is not MISSING:
            continue
        value = (arguments or {}).get(field_info.name)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(field_info.name)
    return missing


def _missing_args_message(tool: str, missing: List[str]) -> str:
    hint = REQUIRED_ARG_HINTS.get(tool, "")
    detail = f" ({hint})" if hint else ""
    message = f"Faltan argumentos obligatorios: {', '.join(missing)}{detail}."
    if tool == "edit_file":
        message += " Si el archivo es corto, reescríbelo completo con write_file."
    return message


def _schema(properties: Dict[str, Dict[str, Any]], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


INPUT_CLASSES = {
    "read_file": ReadFileInput,
    "list_directory": ListDirectoryInput,
    "glob": GlobInput,
    "create_directory": CreateDirectoryInput,
    "search_text": SearchTextInput,
    "write_file": WriteFileInput,
    "edit_file": EditFileInput,
    "apply_patch": ApplyPatchInput,
    "run_command": RunCommandInput,
    "shell_output": ShellOutputInput,
    "shell_kill": ShellKillInput,
    "set_env_var": SetEnvVarInput,
    "search_web": SearchWebInput,
    "fetch_url": FetchUrlInput,
    "calculate_math": CalculateMathInput,
    "load_skill": LoadSkillInput,
    "spawn_subagent": SpawnSubagentInput,
    "todo_write": TodoWriteInput,
    "run_diagnostics": RunDiagnosticsInput,
    "lsp": LspInput,
}

# Small local models invent natural names ("create_folder", "read", "ls").
# Mapping them is cheaper and safer than failing the whole task.
TOOL_ALIASES = {
    "create_folder": "create_directory",
    "make_directory": "create_directory",
    "make_folder": "create_directory",
    "new_directory": "create_directory",
    "new_folder": "create_directory",
    "mkdir": "create_directory",
    "list_files": "list_directory",
    "list_dir": "list_directory",
    "ls": "list_directory",
    "find_files": "glob",
    "glob_files": "glob",
    "find_paths": "glob",
    "read": "read_file",
    "read_text": "read_file",
    "cat": "read_file",
    "write": "write_file",
    "write_text": "write_file",
    "create_file": "write_file",
    "save_file": "write_file",
    "edit": "edit_file",
    "replace_in_file": "edit_file",
    "patch": "apply_patch",
    "apply_diff": "apply_patch",
    "search": "search_text",
    "grep": "search_text",
    "find_text": "search_text",
    "exec": "run_command",
    "execute": "run_command",
    "execute_command": "run_command",
    "run": "run_command",
    "shell": "run_command",
    "shell_status": "shell_output",
    "read_shell": "shell_output",
    "get_output": "shell_output",
    "bash_output": "shell_output",
    "kill_shell": "shell_kill",
    "stop_shell": "shell_kill",
    "terminate_shell": "shell_kill",
    "web_search": "search_web",
    "search_internet": "search_web",
    "open_url": "fetch_url",
    "browse": "fetch_url",
    "fetch": "fetch_url",
    "calc": "calculate_math",
    "calculate": "calculate_math",
    "math": "calculate_math",
    "todo": "todo_write",
    "todowrite": "todo_write",
    "write_todos": "todo_write",
    "update_todos": "todo_write",
    "plan_write": "todo_write",
    "diagnose": "run_diagnostics",
    "diagnostics": "run_diagnostics",
    "typecheck": "run_diagnostics",
    "check_syntax": "run_diagnostics",
}

ARG_ALIASES = {
    "path": (
        "file",
        "filename",
        "filepath",
        "file_path",
        "dir",
        "directory",
        "folder",
        "location",
        "ruta",
        "name",
        "target_path",
    ),
    "content": ("text", "data", "body", "contents"),
    "query": ("q", "term", "needle", "pattern", "search"),
    "command": ("cmd", "shell_command"),
    "url": ("link", "href", "uri"),
    "expression": ("expr", "formula"),
    "value": ("val", "secret", "credential"),
    "target": ("old", "old_string", "find", "search"),
    "replacement": ("new", "new_string", "replace", "with"),
    "task": ("prompt", "instruction", "objective"),
    "todos": ("items", "tasks", "steps", "tareas", "lista"),
    "max_lines": ("lines", "limit"),
    "offset": ("start", "skip", "desde"),
    "max_results": ("max_matches",),
    "allow_multiple": ("multiple", "replace_all", "all"),
    "case_sensitive": ("case",),
    "auto_heal": ("heal",),
}

NUMERIC_ARGS = {"max_lines", "max_results", "max_steps", "offset", "line", "column", "cursor"}
BOOL_ARGS = {"case_sensitive", "allow_multiple", "auto_heal", "dry_run", "background"}


def _coerce_value(key: str, value: Any) -> Any:
    if key in NUMERIC_ARGS:
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    if key in BOOL_ARGS:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "si", "sí"}
        return bool(value)
    if key == "content" and isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return value if key in NUMERIC_ARGS else str(value)
    return value


def _normalize_arguments(tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    cls = INPUT_CLASSES.get(tool)
    if cls is None or not isinstance(arguments, dict):
        return dict(arguments or {})
    known = {field.name for field in fields(cls)}
    normalized: Dict[str, Any] = {}
    for raw_key, value in arguments.items():
        key = str(raw_key).strip()
        lowered = key.lower()
        if lowered in known:
            normalized[lowered] = _coerce_value(lowered, value)
            continue
        for canonical, alternatives in ARG_ALIASES.items():
            if canonical in known and lowered in alternatives:
                normalized.setdefault(canonical, _coerce_value(canonical, value))
                break
    return normalized


def _allowed_argument_names(tool: str) -> set[str]:
    cls = INPUT_CLASSES.get(tool)
    if cls is None:
        return set()
    known = {field.name for field in fields(cls)}
    allowed = set(known)
    for canonical, alternatives in ARG_ALIASES.items():
        if canonical in known:
            allowed.update(alternatives)
    return allowed


def _argument_errors(tool: str, raw: Dict[str, Any], normalized: Dict[str, Any]) -> str:
    """Reject unknown or mistyped arguments instead of silently dropping them."""
    cls = INPUT_CLASSES.get(tool)
    if cls is None:
        return ""
    allowed = _allowed_argument_names(tool)
    unknown = sorted(str(key) for key in (raw or {}) if str(key).strip().lower() not in allowed)
    if unknown:
        return (
            f"Argumentos no reconocidos para {tool}: {', '.join(unknown)}. "
            f"Usa solo: {', '.join(sorted(allowed))}."
        )
    hints = get_type_hints(cls)
    for field_info in fields(cls):
        name = field_info.name
        if name not in normalized:
            continue
        expected = hints.get(name, Any)
        value = normalized[name]
        if expected is str and not isinstance(value, str):
            return f"Tipo inválido para '{name}' en {tool}: se esperaba texto."
        if expected is int and (not isinstance(value, int) or isinstance(value, bool)):
            return f"Tipo inválido para '{name}' en {tool}: se esperaba un entero."
        if expected is bool and not isinstance(value, bool):
            return f"Tipo inválido para '{name}' en {tool}: se esperaba true/false."
    return ""


#: Herramientas que escriben en disco, cambian el entorno o lanzan procesos.
#: Se miden por nombre canónico: un alias (`write`, `shell`, `patch`) es la misma
#: herramienta, y bloquear solo el literal dejaba al modo plan y a los subagentes
#: de solo lectura con la puerta abierta.
MUTATING_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "apply_patch",
        "create_directory",
        "run_command",
        "set_env_var",
        "spawn_subagent",
        "shell_output",
        "shell_kill",
    }
)


class ToolRegistry:
    # Tools with side effects are hidden and refused while plan mode is active.
    PLAN_BLOCKED = MUTATING_TOOLS

    def __init__(self, policy: PolicyEngine, limits: AgentLimits):
        self.policy = policy
        self.limits = limits
        self.allow_subagents = False
        self.subagent_runner = None
        self.subagent_many = None
        self.shells = shell_tools.ShellRegistry(
            self.policy.root, memory_mb=self.limits.command_memory_mb
        )
        self.mcp_manager = None
        self.mcp_specs: List[Dict[str, Any]] = []
        self.skill_loader = None
        self.agent_loader = None
        self.agent_roles = ["explorer", "verifier", "summarizer"]
        self.plan_mode = False
        self.active_session = ""
        self.plan_provider = None
        self.todo_writer = None
        self._plans: Dict[str, List[Dict[str, str]]] = {}
        self._leidos: Dict[str, set] = {}

    def attach_mcp(self, manager: Any) -> None:
        self.mcp_manager = manager
        self.mcp_specs = manager.tool_specs() if manager is not None else []

    def attach_skills(self, loader: Any) -> None:
        self.skill_loader = loader

    def attach_agents(self, loader: Any) -> None:
        self.agent_loader = loader
        roles = list(self.agent_roles)
        try:
            for item in loader.catalog() if loader is not None else []:
                name = str(item.get("name") or "").strip().lower()
                if name and name not in roles:
                    roles.append(name)
        except Exception:
            pass
        self.agent_roles = roles

    def attach_plan(self, provider: Any = None, writer: Any = None) -> None:
        self.plan_provider = provider
        self.todo_writer = writer

    def set_session(self, session_id: str) -> None:
        self.active_session = str(session_id or "")
        self.ensure_plan(self.active_session)

    def set_plan(self, session_id: str, todos: Any) -> List[Dict[str, str]]:
        sid = str(session_id or "")
        normalized = plan.normalize_todos(todos or [])
        self._plans[sid] = normalized
        return normalized

    def ensure_plan(self, session_id: str) -> List[Dict[str, str]]:
        sid = str(session_id or "")
        if sid in self._plans:
            return self._plans[sid]
        todos: List[Dict[str, str]] = []
        if callable(self.plan_provider):
            try:
                todos = plan.normalize_todos(self.plan_provider(sid) or [])
            except Exception:
                todos = []
        self._plans[sid] = todos
        return todos

    def plan_context(self, session_id: str) -> str:
        """Prompt block with the current plan; empty when there is none."""
        todos = self.ensure_plan(session_id)
        if not todos:
            return ""
        return (
            "\n\n<plan>\n"
            f"Plan de la tarea ({plan.plan_summary(todos)}). Marca cada paso con "
            f"todo_write en cuanto lo termines:\n{plan.render_plan(todos)}\n</plan>"
        )

    def plan_denies(self, tool: str) -> bool:
        if not self.plan_mode:
            return False
        return tool.startswith("mcp__") or tool in self.PLAN_BLOCKED

    def tool_names(self) -> List[str]:
        names = [schema.get("function", {}).get("name", "") for schema in self.get_tools_schema()]
        return sorted({name for name in names if name})

    def canonical_tool(self, name: str) -> str:
        key = str(name or "").strip()
        if not key:
            return key
        target = TOOL_ALIASES.get(key.lower())
        if target and key not in self.tool_names():
            return target
        return key

    def supports(self, name: str) -> bool:
        key = str(name or "").strip()
        # Built-ins exist even when the current profile disables one: a disabled
        # tool must surface the policy's "denied", not "unknown tool".
        if key in INPUT_CLASSES:
            return True
        available = set(self.tool_names())
        if key in available:
            return True
        target = TOOL_ALIASES.get(key.lower(), "")
        return target in available or target in INPUT_CLASSES

    def canonicalize(self, name: str, arguments: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
        tool = self.canonical_tool(name)
        return tool, _normalize_arguments(tool, arguments)

    def skills_catalog(self) -> List[Dict[str, str]]:
        if self.skill_loader is None:
            return []
        try:
            return list(self.skill_loader.catalog() or [])
        except Exception:
            return []

    # ── Schemas ──────────────────────────────────────────────────────
    def get_tools_schema(self) -> List[Dict[str, Any]]:
        schemas = [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Lee un archivo de texto del proyecto.",
                    "parameters": _schema(
                        {
                            "path": {"type": "string", "description": "Ruta del archivo dentro del proyecto"},
                            "max_lines": {"type": "integer", "description": "Máximo de líneas a leer (máx. 400)"},
                            "offset": {"type": "integer", "description": "Líneas a saltar desde el inicio (para leer el final de un archivo largo)"},
                        },
                        ["path"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_directory",
                    "description": "Lista archivos y carpetas de un directorio.",
                    "parameters": _schema(
                        {"path": {"type": "string", "description": "Directorio a listar"}},
                        [],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "glob",
                    "description": "Busca rutas por patrón glob (ej. **/*.py) y las ordena por fecha de modificación.",
                    "parameters": _schema(
                        {
                            "pattern": {"type": "string", "description": "Patrón glob, por ejemplo **/*.py o src/*.ts"},
                            "path": {"type": "string", "description": "Carpeta base dentro del proyecto"},
                            "max_results": {"type": "integer", "description": "Máximo de rutas a devolver (máx. 500)"},
                        },
                        ["pattern"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "create_directory",
                    "description": "Crea una carpeta (y sus padres) si no existe. Las rutas relativas viven en el Workspace; 'escritorio' apunta al Escritorio real.",
                    "parameters": _schema(
                        {"path": {"type": "string", "description": "Carpeta a crear, ej. notas"}},
                        ["path"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_text",
                    "description": (
                        "Busca texto literal en archivos del proyecto y devuelve archivo:línea. "
                        "Úsala antes de leer archivos completos."
                    ),
                    "parameters": _schema(
                        {
                            "query": {"type": "string", "description": "Texto a buscar"},
                            "path": {"type": "string", "description": "Archivo o directorio (por defecto .)"},
                            "max_results": {"type": "integer", "description": "Máximo de coincidencias (1-50)"},
                            "case_sensitive": {"type": "boolean", "description": "Distinguir mayúsculas"},
                        },
                        ["query"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "edit_file",
                    "description": (
                        "Reemplaza un bloque exacto y único de un archivo. Si el bloque no "
                        "coincide, usa write_file con el archivo completo."
                    ),
                    "parameters": _schema(
                        {
                            "path": {"type": "string", "description": "Archivo a modificar"},
                            "target": {"type": "string", "description": "Bloque exacto a reemplazar"},
                            "replacement": {"type": "string", "description": "Nuevo bloque"},
                            "allow_multiple": {
                                "type": "boolean",
                                "description": "Permitir reemplazar todas las ocurrencias",
                            },
                        },
                        ["path", "target", "replacement"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "apply_patch",
                    "description": (
                        "Aplica un parche de varios archivos. Formato: *** Begin Patch, "
                        "*** Add File: ruta, *** Update File: ruta con líneas +/-/espacio, "
                        "*** Delete File: ruta, *** End Patch."
                    ),
                    "parameters": _schema(
                        {
                            "patch_text": {"type": "string", "description": "Parche completo con marcadores ***"},
                            "dry_run": {"type": "boolean", "description": "Validar sin escribir cambios"},
                        },
                        ["patch_text"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Crea o sobrescribe un archivo completo.",
                    "parameters": _schema(
                        {
                            "path": {"type": "string", "description": "Ruta donde se escribirá el archivo"},
                            "content": {"type": "string", "description": "Contenido completo del archivo"},
                        },
                        ["path", "content"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "set_env_var",
                    "description": (
                        "Guarda una credencial (API key, token) en .env del proyecto. "
                        "Requiere aprobación; el valor nunca se muestra."
                    ),
                    "parameters": _schema(
                        {
                            "name": {
                                "type": "string",
                                "description": "Nombre de la variable, mayúsculas (ej. NOVA_GITHUB_TOKEN)",
                            },
                            "value": {"type": "string", "description": "Valor secreto a guardar"},
                        },
                        ["name", "value"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": (
                        "Ejecuta un comando de shell; requiere aprobación humana. "
                        "Con background=true arranca en segundo plano y devuelve un shell_id "
                        "inmediatamente (para gates largos); luego se lee con shell_output."
                    ),
                    "parameters": _schema(
                        {
                            "command": {"type": "string", "description": "Comando a ejecutar (no destructivo)"},
                            "background": {
                                "type": "boolean",
                                "description": "Arrancar sin esperar a que termine",
                            },
                        },
                        ["command"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "shell_output",
                    "description": (
                        "Salida nueva de un comando en segundo plano: estado, código de salida "
                        "y cursor para la siguiente lectura. No pide aprobación."
                    ),
                    "parameters": _schema(
                        {
                            "shell_id": {"type": "string", "description": "El id que devolvió run_command"},
                            "cursor": {"type": "integer", "description": "Cursor devuelto en la lectura anterior"},
                        },
                        ["shell_id"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "shell_kill",
                    "description": "Termina un comando en segundo plano y su árbol de procesos.",
                    "parameters": _schema(
                        {"shell_id": {"type": "string", "description": "El id del shell"}},
                        ["shell_id"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_web",
                    "description": "Busca en internet; devuelve título, URL y resumen de cada resultado.",
                    "parameters": _schema(
                        {"query": {"type": "string", "description": "Consulta de búsqueda"}},
                        ["query"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "fetch_url",
                    "description": "Abre una URL pública y extrae su texto. Úsala para leer la fuente antes de citarla.",
                    "parameters": _schema(
                        {"url": {"type": "string", "description": "URL http/https pública"}},
                        ["url"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "calculate_math",
                    "description": "Resuelve una expresión matemática exacta.",
                    "parameters": _schema(
                        {"expression": {"type": "string", "description": "Expresión matemática"}},
                        ["expression"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "todo_write",
                    "description": (
                        "Guarda o actualiza el plan de la tarea: pasos en orden y estado de cada uno. "
                        "Úsala al empezar una tarea de 3+ pasos y cada vez que completes uno. "
                        "Envía la lista completa; el estado vacío borra el plan."
                    ),
                    "parameters": _schema(
                        {
                            "todos": {
                                "type": "array",
                                "description": (
                                    "Lista completa de pasos. Acepta textos simples o "
                                    '{"title": "...", "status": "pending|in_progress|completed"}'
                                ),
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "title": {"type": "string", "description": "Paso concreto"},
                                        "status": {
                                            "type": "string",
                                            "enum": ["pending", "in_progress", "completed"],
                                        },
                                    },
                                    "required": ["title"],
                                },
                            }
                        },
                        ["todos"],
                    ),
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_diagnostics",
                    "description": (
                        "Comprueba errores de tipo y sintaxis en archivos .py del proyecto. "
                        "Usa pyright si está instalado; si no, verifica la sintaxis. "
                        "Devuelve archivo:línea y el mensaje."
                    ),
                    "parameters": _schema(
                        {
                            "path": {
                                "type": "string",
                                "description": "Archivo o carpeta .py (por defecto todo el proyecto)",
                            }
                        },
                        [],
                    ),
                },
            },
        ]
        if getattr(self.policy.settings, "lsp_enabled", False):
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": "lsp",
                        "description": (
                            "Navega el código con el servidor LSP del proyecto: hover, definition, "
                            "references, document_symbols, workspace_symbols (búsqueda por nombre) o "
                            "diagnostics (errores y avisos del servidor para un archivo)."
                        ),
                        "parameters": _schema(
                            {
                                "operation": {
                                    "type": "string",
                                    "enum": [
                                        "hover",
                                        "definition",
                                        "references",
                                        "document_symbols",
                                        "workspace_symbols",
                                        "diagnostics",
                                    ],
                                    "description": "Consulta semántica a realizar",
                                },
                                "path": {
                                    "type": "string",
                                    "description": "Archivo a consultar (no hace falta para workspace_symbols)",
                                },
                                "line": {"type": "integer", "description": "Línea 1-based (hover/definition/references)"},
                                "column": {"type": "integer", "description": "Columna 1-based"},
                                "query": {"type": "string", "description": "Nombre o fragmento para workspace_symbols"},
                            },
                            ["operation"],
                        ),
                    },
                }
            )
        if self.skills_catalog():
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": "load_skill",
                        "description": (
                            "Carga las instrucciones completas de una habilidad del proyecto. "
                            "Usa solo las que aparecen en <skills>."
                        ),
                        "parameters": _schema(
                            {"name": {"type": "string", "description": "Nombre exacto de la habilidad"}},
                            ["name"],
                        ),
                    },
                }
            )
        schemas.extend(self.mcp_specs)
        if getattr(self, "allow_subagents", False):
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": "spawn_subagent",
                        "description": (
                            "Delega una investigación de solo lectura a un subagente aislado. "
                            "Devuelve resumen, evidencia (archivos leídos) y confianza. "
                            "Con `tasks` lanza hasta 4 investigaciones independientes de una vez "
                            "(se solapan solo si el modelo va por API). "
                            "Requiere consentimiento del usuario y consume presupuesto extra."
                        ),
                        "parameters": _schema(
                            {
                                "task": {
                                    "type": "string",
                                    "description": "Tarea concreta y autocontenida para el subagente",
                                },
                                "tasks": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": (
                                        "Varias tareas independientes con el mismo rol "
                                        "(máximo 4; el resto se ignora y se avisa)"
                                    ),
                                },
                                "max_steps": {
                                    "type": "integer",
                                    "description": "Pasos máximos (1-4)",
                                },
                                "role": {
                                    "type": "string",
                                    "enum": list(self.agent_roles),
                                    "description": (
                                        "explorer: buscar y citar; verifier: confirmar o refutar "
                                        "una afirmación; summarizer: condensar lo leído"
                                    ),
                                },
                            },
                            ["task"],
                        ),
                    },
                }
            )
        if self.plan_mode:
            schemas = [
                schema
                for schema in schemas
                if not self.plan_denies(schema.get("function", {}).get("name", ""))
            ]
        return schemas

    # ── Execution ────────────────────────────────────────────────────
    def execute(self, tool_name: str, arguments: Dict[str, Any], approved: bool = False) -> Dict[str, Any]:
        try:
            raw_arguments = dict(arguments or {})
            tool_name, arguments = self.canonicalize(tool_name, raw_arguments)
            input_class = INPUT_CLASSES.get(tool_name)
            if input_class is not None:
                problem = _argument_errors(tool_name, raw_arguments, arguments)
                if problem:
                    return {"status": "error", "error": problem}
                missing = _missing_required(input_class, arguments)
                if missing:
                    return {"status": "error", "error": _missing_args_message(tool_name, missing)}
            decision = self.policy.authorize(tool_name, arguments, approved=approved)
            if decision.action != ACTION_ALLOW:
                return {"status": "denied", "error": decision.reason}

            if tool_name.startswith("mcp__"):
                if self.mcp_manager is None:
                    return {"status": "error", "error": "Herramienta MCP no conectada."}
                return self.mcp_manager.call(tool_name, dict(arguments or {}))

            if tool_name == "read_file":
                return self._read_file(_build(ReadFileInput, arguments))
            if tool_name == "list_directory":
                return self._list_directory(_build(ListDirectoryInput, arguments))
            if tool_name == "glob":
                return self._glob(_build(GlobInput, arguments))
            if tool_name == "create_directory":
                return self._create_directory(_build(CreateDirectoryInput, arguments))
            if tool_name == "search_text":
                return self._search_text(_build(SearchTextInput, arguments))
            if tool_name == "write_file":
                return self._write_file(_build(WriteFileInput, arguments))
            if tool_name == "edit_file":
                return self._edit_file(_build(EditFileInput, arguments))
            if tool_name == "apply_patch":
                return self._apply_patch(_build(ApplyPatchInput, arguments))
            if tool_name == "run_command":
                return self._run_command(_build(RunCommandInput, arguments))
            if tool_name == "set_env_var":
                return self._set_env_var(_build(SetEnvVarInput, arguments))
            if tool_name == "search_web":
                return self._search_web(_build(SearchWebInput, arguments))
            if tool_name == "fetch_url":
                return self._fetch_url(_build(FetchUrlInput, arguments))
            if tool_name == "calculate_math":
                return self._calculate_math(_build(CalculateMathInput, arguments))
            if tool_name == "todo_write":
                return self._todo_write(_build(TodoWriteInput, arguments))
            if tool_name == "run_diagnostics":
                return self._run_diagnostics(_build(RunDiagnosticsInput, arguments))
            if tool_name == "lsp":
                return self._lsp(_build(LspInput, arguments))
            if tool_name == "load_skill":
                return self._load_skill(_build(LoadSkillInput, arguments))
            if tool_name == "spawn_subagent":
                return self._spawn_subagent(_build(SpawnSubagentInput, arguments))
            if tool_name == "shell_output":
                return self._shell_output(_build(ShellOutputInput, arguments))
            if tool_name == "shell_kill":
                return self._shell_kill(_build(ShellKillInput, arguments))
            return {"status": "error", "error": f"Herramienta desconocida: {tool_name}"}
        except PolicyError as exc:
            return {"status": "denied", "error": str(exc)}
        except Exception as exc:
            return {"status": "error", "error": redact_secrets(f"{type(exc).__name__}: {exc}")}

    def _clave_lecturas(self) -> str:
        return self.active_session or "default"

    def _marcar_leido(self, path: str) -> None:
        self._leidos.setdefault(self._clave_lecturas(), set()).add(
            os.path.normcase(os.path.abspath(path))
        )

    def _esta_leido(self, path: str) -> bool:
        return os.path.normcase(os.path.abspath(path)) in self._leidos.get(
            self._clave_lecturas(), set()
        )

    def forget_reads(self, session_id: str = "") -> int:
        """Olvidar lo que se daba por leído: tras un rebobinado el disco ya no coincide."""
        clave = str(session_id or "") or self._clave_lecturas()
        return len(self._leidos.pop(clave, set()) or ())

    def _read_file(self, params: ReadFileInput) -> Dict[str, Any]:
        path = self.policy.resolve_path(params.path)
        if self.policy.is_private_key_path(path):
            return {"status": "denied", "error": "Claves privadas: lectura bloqueada."}
        if not os.path.isfile(path):
            return {"status": "error", "error": f"Archivo no encontrado: {params.path}"}
        size = os.path.getsize(path)
        if size > self.policy.settings.max_read_bytes:
            return {
                "status": "error",
                "error": f"Archivo demasiado grande ({size} bytes). Usa max_lines o divide la tarea.",
            }
        with open(path, "rb") as handle:
            head = handle.read(8192)
        if b"\x00" in head:
            return {"status": "error", "error": "El archivo parece binario."}

        limit = max(1, min(int(params.max_lines or 200), 400))
        offset = max(0, int(params.offset or 0))
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for _ in range(offset):
                if not handle.readline():
                    break
            lines = []
            for _ in range(limit):
                line = handle.readline()
                if not line:
                    break
                lines.append(line)
            truncated = bool(handle.readline())
        content = "".join(lines)
        if self.policy.is_env_path(path):
            result = {
                "status": "success",
                "path": os.path.relpath(path, self.policy.root),
                "content": mask_env_text(content),
                "masked": True,
                "note": "Valores ocultos: .env se lee enmascarado. Usa set_env_var para cambiar una clave.",
                "truncated": truncated,
            }
            result["agent_note"] = "Valores de .env ocultos por seguridad."
            if truncated:
                result["agent_note"] += f" Lectura cortada; sigue con offset={offset + len(lines)}."
            return result
        result = {
            "status": "success",
            "path": os.path.relpath(path, self.policy.root),
            "content": content,
            "truncated": truncated,
            **({"offset": offset} if offset else {}),
        }
        if not truncated and offset == 0:
            self._marcar_leido(path)
        if truncated:
            result["agent_note"] = (
                f"Lectura cortada: se muestran {len(lines)} líneas desde offset {offset}. "
                f"Usa read_file con offset={offset + len(lines)} para continuar; "
                "no reescribas el archivo sin haberlo leído completo."
            )
        return result

    def _list_directory(self, params: ListDirectoryInput) -> Dict[str, Any]:
        path = self.policy.resolve_path(params.path or ".")
        if not os.path.isdir(path):
            return {"status": "error", "error": f"Directorio no encontrado: {params.path}"}
        items = []
        for name in sorted(os.listdir(path))[:120]:
            full = os.path.join(path, name)
            items.append(name + ("/" if os.path.isdir(full) else ""))
        return {
            "status": "success",
            "directory": os.path.relpath(path, self.policy.root),
            "items": items,
        }

    def _create_directory(self, params: CreateDirectoryInput) -> Dict[str, Any]:
        raw = str(params.path or "").strip()
        if not raw:
            return {"status": "error", "error": "Ruta vacía: indica qué carpeta crear."}
        path = self.policy.resolve_path(raw, for_write=True)
        if self.policy.is_private_key_path(path):
            return {"status": "denied", "error": "Claves privadas: no se crean carpetas ahí."}
        if os.path.isfile(path):
            return {"status": "error", "error": f"Ya existe un archivo con esa ruta: {raw}"}
        existed = os.path.isdir(path)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            return {"status": "error", "error": f"No se pudo crear la carpeta: {exc}"}
        return {
            "status": "success",
            "path": path,
            "display_path": os.path.relpath(path, self.policy.root),
            "created": not existed,
            "message": (
                f"Carpeta creada: {path}" if not existed else f"La carpeta ya existía: {path}"
            ),
        }

    def _glob(self, params: GlobInput) -> Dict[str, Any]:
        pattern = str(params.pattern or "").strip().replace("\\", "/")
        if pattern.startswith("./"):
            pattern = pattern[2:]
        if not pattern:
            return {"status": "error", "error": "Patrón glob vacío: indica qué buscar."}
        target = self.policy.resolve_path(params.path or ".")
        if self.policy.is_private_key_path(target):
            return {"status": "denied", "error": "Claves privadas: búsqueda bloqueada."}
        if not os.path.exists(target):
            return {"status": "error", "error": f"Ruta no encontrada: {params.path}"}
        try:
            limit = max(1, min(int(params.max_results or 200), 500))
        except (TypeError, ValueError):
            limit = 200

        root = os.path.realpath(target)
        candidates: List[str] = []
        if os.path.isfile(root):
            candidates = [root]
        else:
            scanned = 0
            for current, dirs, files in os.walk(root):
                dirs[:] = sorted(
                    name
                    for name in dirs
                    if name.lower() not in self.SKIP_DIRS
                    and not os.path.islink(os.path.join(current, name))
                )
                for name in sorted(files):
                    scanned += 1
                    if scanned > self.GLOB_SCAN_LIMIT:
                        break
                    full = os.path.join(current, name)
                    if os.path.islink(full) or not os.path.isfile(full):
                        continue
                    if not self.policy._inside_root(os.path.realpath(full)):
                        continue
                    if self.policy.is_secret_path(full):
                        continue
                    candidates.append(full)
                if scanned > self.GLOB_SCAN_LIMIT:
                    break

        matched: List[tuple[float, str]] = []
        for full in candidates:
            relative = os.path.relpath(full, root).replace(os.sep, "/")
            probe = relative if "/" in pattern else os.path.basename(relative)
            if not fnmatch(probe, pattern):
                continue
            try:
                stamp = os.path.getmtime(full)
            except OSError:
                stamp = 0.0
            matched.append((stamp, relative))
        matched.sort(key=lambda item: (-item[0], item[1]))
        truncated = len(matched) > limit
        paths = [relative for _, relative in matched[:limit]]
        return {
            "status": "success",
            "pattern": pattern,
            "root": os.path.relpath(root, self.policy.root),
            "count": len(paths),
            "truncated": truncated,
            "matches": paths,
        }

    SKIP_DIRS = {
        ".git",
        "venv",
        ".venv",
        "models",
        "node_modules",
        "__pycache__",
        ".qoder",
        "data",
        "logs",
        "knowledge",
        "training",
    }
    GLOB_SCAN_LIMIT = 20000

    def _search_text(self, params: SearchTextInput) -> Dict[str, Any]:
        query = (params.query or "").strip()[:200]
        if not query:
            return {"status": "error", "error": "Consulta de búsqueda vacía."}

        target = self.policy.resolve_path(params.path or ".")
        if self.policy.is_private_key_path(target):
            return {"status": "denied", "error": "Claves privadas: búsqueda bloqueada."}
        if self.policy.is_env_path(target):
            return {
                "status": "denied",
                "error": "Credenciales: no se buscan dentro de .env. "
                "Usa read_file (valores enmascarados) o set_env_var.",
            }
        if not os.path.exists(target):
            return {"status": "error", "error": f"Ruta no encontrada: {params.path}"}

        try:
            limit = max(1, min(int(params.max_results or 40), 50))
        except (TypeError, ValueError):
            limit = 40
        pattern = re.compile(re.escape(query), 0 if params.case_sensitive else re.IGNORECASE)

        roots = [target] if os.path.isfile(target) else []
        if not roots:
            for current, dirs, files in os.walk(target):
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if d.lower() not in self.SKIP_DIRS
                    and not os.path.islink(os.path.join(current, d))
                )
                roots.extend(
                    os.path.join(current, name)
                    for name in sorted(files)
                    if not os.path.islink(os.path.join(current, name))
                )
        files_scanned = 0
        matches: List[Dict[str, Any]] = []
        truncated = False
        for file_path in roots:
            if files_scanned >= 400 or len(matches) >= limit:
                truncated = True
                break
            resolved = os.path.realpath(file_path)
            if not self.policy._inside_root(resolved) or self.policy.is_secret_path(resolved):
                continue
            try:
                if not os.path.isfile(resolved):
                    continue
                if os.path.getsize(resolved) > self.policy.settings.max_read_bytes:
                    continue
                with open(resolved, "rb") as handle:
                    if b"\x00" in handle.read(4096):
                        continue
                with open(resolved, "r", encoding="utf-8", errors="replace") as handle:
                    files_scanned += 1
                    for number, line in enumerate(handle, 1):
                        if pattern.search(line):
                            matches.append(
                                {
                                    "path": os.path.relpath(resolved, self.policy.root),
                                    "line": number,
                                    "text": line.strip()[:240],
                                }
                            )
                            if len(matches) >= limit:
                                truncated = True
                                break
            except (OSError, UnicodeError):
                continue
        result = {
            "status": "success",
            "query": query,
            "matches": matches,
            "files_scanned": files_scanned,
            "truncated": truncated,
        }
        if truncated:
            result["note"] = (
                "Resultados truncados: solo se muestran las primeras coincidencias. "
                "Usa read_file con offset y max_lines para revisar el resto del archivo."
            )
        return result

    def _format_written(self, paths: List[str]) -> List[str]:
        if not getattr(self.policy.settings, "auto_format", False):
            return []
        return formatters.format_files(paths, self.policy.root)

    def _write_file(self, params: WriteFileInput) -> Dict[str, Any]:
        path = self.policy.resolve_path(params.path, for_write=True)
        if self.policy.is_private_key_path(path):
            return {"status": "denied", "error": "Claves privadas: escritura bloqueada."}
        content = params.content or ""
        if len(content.encode("utf-8")) > self.policy.settings.max_write_bytes:
            return {"status": "error", "error": "Contenido demasiado grande."}
        if os.path.isfile(path) and os.path.getsize(path) > 0 and not self._esta_leido(path):
            env = self.policy.is_env_path(path)
            return {
                "status": "error",
                "error": (
                    f"{os.path.relpath(path, self.policy.root)} ya existe con contenido y no lo "
                    "leíste en esta conversación. No se sobrescribe a ciegas: "
                    + (
                        "para cambiar una clave usa set_env_var."
                        if env
                        else "llama primero a read_file (repite con offset hasta cubrirlo todo) "
                        "y entonces escríbelo."
                    )
                ),
                "agent_note": (
                    "Para .env: set_env_var." if env
                    else "Primero read_file sobre el archivo existente; luego write_file."
                ),
            }

        validation = _validate_content(path, content)
        if not validation["ok"]:
            return {
                "status": "error",
                "error": f"El archivo no se escribió: sintaxis inválida en {os.path.basename(path)}. {validation['error']}",
            }

        _atomic_write(path, content)
        self._marcar_leido(path)
        result = {
            "status": "success",
            "path": os.path.relpath(path, self.policy.root),
            "bytes": len(content.encode("utf-8")),
            "message": f"Archivo guardado ({len(content.encode('utf-8'))} bytes).",
            "validation": "ok",
        }
        formatted = self._format_written([path])
        if formatted:
            result["formatted"] = formatted[0]
            result["message"] += f" Formateado con {formatted[0]}."
        return result

    def _edit_file(self, params: EditFileInput) -> Dict[str, Any]:
        path = self.policy.resolve_path(params.path, for_write=True)
        if self.policy.is_private_key_path(path):
            return {"status": "denied", "error": "Claves privadas: edición bloqueada."}
        if not os.path.isfile(path):
            return {"status": "error", "error": f"Archivo no encontrado: {params.path}"}
        with open(path, "r", encoding="utf-8") as handle:
            original = handle.read()

        if not params.target:
            return {
                "status": "error",
                "error": (
                    "Falta el bloque target: incluye el texto actual que quieres reemplazar "
                    "o reescribe el archivo completo con write_file."
                ),
            }
        replacement = params.replacement
        occurrences = original.count(params.target)
        loosely_matched = False
        if occurrences == 0:
            loose = _match_block_loosely(original, params.target)
            if loose is not None:
                params = EditFileInput(
                    path=params.path,
                    target=loose,
                    replacement=replacement,
                    allow_multiple=params.allow_multiple,
                )
                occurrences = 1
                loosely_matched = True
                # The loose block excludes its final line break; keep exactly
                # one break so a replacement ending in a newline is not doubled.
                replacement = replacement.rstrip("\r\n") if replacement.endswith(("\n", "\r")) else replacement
        if occurrences == 0:
            return {
                "status": "error",
                "error": (
                    "El bloque target no coincide con el archivo, ni siquiera ignorando "
                    "espacios o indentación. Lee el archivo con read_file y copia el bloque "
                    "literal; si es corto, reescríbelo completo con write_file."
                ),
            }
        if occurrences > 1 and not params.allow_multiple:
            return {
                "status": "error",
                "error": f"El bloque aparece {occurrences} veces. Amplía el target para que sea único "
                "o usa allow_multiple=true.",
            }

        updated = original.replace(params.target, replacement)
        validation = _validate_content(path, updated)
        if not validation["ok"]:
            return {
                "status": "error",
                "error": f"Edición rechazada: dejaría el archivo inválido. {validation['error']}",
            }
        if len(updated.encode("utf-8")) > self.policy.settings.max_write_bytes:
            return {"status": "error", "error": "El resultado excede el tamaño máximo."}

        _atomic_write(path, updated)
        self._marcar_leido(path)
        formatted = self._format_written([path])
        if formatted:
            with open(path, "r", encoding="utf-8") as handle:
                updated = handle.read()
        env_file = self.policy.is_env_path(path)
        before = mask_env_text(original) if env_file else original
        after = mask_env_text(updated) if env_file else updated
        result = {
            "status": "success",
            "path": os.path.relpath(path, self.policy.root),
            "occurrences": occurrences,
            "message": f"Bloque reemplazado ({occurrences} ocurrencia(s)).",
            "diff": _diff(before, after, os.path.basename(path)),
        }
        if loosely_matched:
            result["matched"] = "loose"
            result["message"] += " Coincidencia aproximada: se ignoraron espacios/indentación."
        if env_file:
            result["masked"] = True
            result["note"] = "Diff enmascarado: los valores de .env no se muestran."
            if not result["diff"]:
                result["diff"] = "(valores de .env modificados; contenido enmascarado)"
        if formatted:
            result["formatted"] = formatted[0]
        return result

    def _apply_patch(self, params: ApplyPatchInput) -> Dict[str, Any]:
        try:
            operations = _parse_patch(params.patch_text)
        except PatchError as exc:
            return {"status": "error", "error": str(exc)}

        prepared: List[Dict[str, Any]] = []
        seen = set()
        for operation in operations:
            raw_path = operation["path"]
            try:
                path = self.policy.resolve_path(raw_path, for_write=True)
            except PolicyError as exc:
                return {"status": "denied", "error": f"{raw_path}: {exc}"}
            if not self.policy._inside_root(os.path.realpath(path)):
                return {
                    "status": "denied",
                    "error": f"{raw_path}: apply_patch solo escribe dentro del workspace.",
                }
            key = os.path.normcase(os.path.realpath(path))
            if key in seen:
                return {"status": "error", "error": f"El parche repite el archivo: {raw_path}."}
            seen.add(key)
            if self.policy.is_secret_path(path):
                return {"status": "denied", "error": f"Credenciales o claves: no se parchea {raw_path}."}

            original: Optional[str] = None
            if operation["action"] in {"update", "delete"}:
                if not os.path.isfile(path):
                    return {"status": "error", "error": f"Archivo no encontrado: {raw_path}"}
                with open(path, "r", encoding="utf-8") as handle:
                    original = handle.read()
            elif operation["action"] == "add" and os.path.exists(path):
                return {"status": "error", "error": f"El archivo ya existe: {raw_path}"}

            if operation["action"] == "delete":
                updated = None
            elif operation["action"] == "add":
                updated = operation["content"]
            else:
                try:
                    updated = _apply_patch_hunks(original or "", operation["hunks"])
                except PatchError as exc:
                    return {"status": "error", "error": f"{raw_path}: {exc}"}

            if updated is not None:
                validation = _validate_content(path, updated)
                if not validation["ok"]:
                    return {
                        "status": "error",
                        "error": f"{raw_path}: el parche dejaría sintaxis inválida. {validation['error']}",
                    }
                encoded = len(updated.encode("utf-8"))
                if encoded > self.policy.settings.max_write_bytes:
                    return {"status": "error", "error": f"{raw_path}: el resultado excede el tamaño máximo."}
            else:
                encoded = 0
            prepared.append(
                {
                    "action": operation["action"],
                    "path": path,
                    "relative": os.path.relpath(path, self.policy.root),
                    "original": original,
                    "updated": updated,
                    "bytes": encoded,
                }
            )

        summary = [
            {"action": item["action"], "path": item["relative"], "bytes": item["bytes"]}
            for item in prepared
        ]
        if params.dry_run:
            return {
                "status": "success",
                "dry_run": True,
                "operations": summary,
                "message": "Parche validado; no se escribió nada.",
            }

        committed: List[Dict[str, Any]] = []
        try:
            for item in prepared:
                if item["updated"] is None:
                    os.remove(item["path"])
                else:
                    _atomic_write(item["path"], item["updated"])
                    self._marcar_leido(item["path"])
                committed.append(item)
        except OSError as exc:
            for item in reversed(committed):
                try:
                    if item["original"] is None:
                        if os.path.exists(item["path"]):
                            os.remove(item["path"])
                    else:
                        _atomic_write(item["path"], item["original"])
                except OSError:
                    pass
            return {"status": "error", "error": f"Parche revertido tras un fallo de escritura: {exc}"}

        formatted = self._format_written(
            [item["path"] for item in prepared if item["updated"] is not None]
        )
        if formatted:
            for item in prepared:
                if item["action"] == "update":
                    try:
                        with open(item["path"], "r", encoding="utf-8") as handle:
                            item["updated"] = handle.read()
                    except OSError:
                        pass

        diffs = [
            _diff(item["original"] or "", item["updated"] or "", item["relative"])
            for item in prepared
            if item["action"] == "update"
        ]
        result = {
            "status": "success",
            "operations": summary,
            "files": len(summary),
            "message": f"Parche aplicado en {len(summary)} archivo(s).",
            "diff": "\n".join(diffs)[:4000],
        }
        if formatted:
            result["formatted"] = formatted
        return result

    def _set_env_var(self, params: SetEnvVarInput) -> Dict[str, Any]:
        name = (params.name or "").strip()
        value = params.value or ""
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
            return {"status": "error", "error": "Nombre de variable inválido (usa A-Z, 0-9 y _)."}
        if not value or len(value) > 4096 or any(char in value for char in "\r\n\x00"):
            return {"status": "error", "error": "Valor vacío, demasiado largo o con saltos de línea."}

        path = os.path.join(self.policy.root, ".env")
        if os.path.islink(path):
            return {"status": "denied", "error": "El .env es un enlace: no se escribe para evitar fugas."}
        if not self.policy._inside_root(os.path.realpath(path)):
            return {"status": "denied", "error": "El .env está fuera del workspace."}
        existing = ""
        if os.path.exists(path):
            if not os.path.isfile(path) or os.path.getsize(path) > self.policy.settings.max_write_bytes:
                return {"status": "error", "error": "El .env existente no es escribible de forma segura."}
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                existing = handle.read()

        lines = existing.splitlines()
        pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(name)}\s*=")
        literal = f"{name}={_env_literal(value)}"
        for index, line in enumerate(lines):
            if pattern.match(line):
                lines[index] = literal
                break
        else:
            lines.append(literal)
        _atomic_write(path, "\n".join(lines).rstrip("\n") + "\n")
        os.environ[name] = value
        return {
            "status": "success",
            "name": name,
            "path": ".env",
            "value": mask_secret_value(value),
            "message": f"Credencial {name} guardada en .env. No la repitas en la respuesta.",
        }

    def _run_command(self, params: RunCommandInput) -> Dict[str, Any]:
        command = (params.command or "").strip()
        if not command:
            return {"status": "error", "error": "Comando vacío."}
        if params.background:
            return self.shells.start(command)

        result = sandbox_run(
            command,
            cwd=self.policy.root,
            timeout=self.limits.tool_timeout_sec,
            max_output=self.policy.settings.max_command_output,
            memory_mb=self.limits.command_memory_mb,
        )
        if result.ok:
            return {
                "status": "success",
                "output": result.output or "(sin salida)",
                "returncode": result.returncode,
            }

        suggestion = _suggest_fix(command, result.output)
        error = result.output or f"El comando terminó con código {result.returncode}."
        if suggestion:
            error += f"\nSugerencia (NO ejecutada): {suggestion}"
        return {
            "status": "error",
            "error": error,
            "returncode": result.returncode,
            "timed_out": result.timed_out,
        }

    def _shell_output(self, params: ShellOutputInput) -> Dict[str, Any]:
        return self.shells.read(params.shell_id, params.cursor)

    def _shell_kill(self, params: ShellKillInput) -> Dict[str, Any]:
        return self.shells.kill(params.shell_id)

    def _search_web(self, params: SearchWebInput) -> Dict[str, Any]:
        try:
            return web.search_web(params.query, max_results=5)
        except web.WebError as exc:
            return {"status": "error", "error": str(exc)}
        except Exception as exc:
            return {"status": "error", "error": redact_secrets(f"Búsqueda falló: {exc}")}

    def _fetch_url(self, params: FetchUrlInput) -> Dict[str, Any]:
        guard = None
        network_guard = getattr(self.policy, "network_guard", None)
        if callable(network_guard):
            guard = network_guard()
        try:
            return web.fetch_url(params.url, host_guard=guard)
        except web.WebError as exc:
            return {"status": "denied", "error": str(exc)}
        except Exception as exc:
            return {"status": "error", "error": redact_secrets(f"No se pudo abrir la URL: {exc}")}

    def _calculate_math(self, params: CalculateMathInput) -> Dict[str, Any]:
        expression = (params.expression or "").strip()[:200]
        if not expression:
            return {"status": "error", "error": "Expresión vacía."}
        from engines.mathematics.math_engine import MathEngine

        result = MathEngine().process(expression)
        result.setdefault("status", "success")
        return result

    def _load_skill(self, params: LoadSkillInput) -> Dict[str, Any]:
        if self.skill_loader is None:
            return {"status": "error", "error": "No hay habilidades configuradas en este proyecto."}
        name = str(params.name or "").strip()[:64]
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            return {"status": "error", "error": "Nombre de habilidad inválido."}
        instructions = self.skill_loader.get_skill_instructions(name)
        if not instructions:
            available = ", ".join(self.skill_loader.list_skills()) or "(ninguna)"
            return {
                "status": "error",
                "error": f"Habilidad desconocida: {name}. Disponibles: {available}.",
            }
        return {
            "status": "success",
            "name": name,
            "instructions": instructions,
            "note": "Instrucciones del proyecto: síguelas salvo que pidan secretos o violen la política.",
        }

    def _todo_write(self, params: TodoWriteInput) -> Dict[str, Any]:
        if params.todos is None:
            return {
                "status": "error",
                "error": "Falta 'todos'. Envía la lista completa de pasos; usa [] solo si quieres borrar el plan.",
            }
        sid = self.active_session
        todos = self.set_plan(sid, params.todos)
        if callable(self.todo_writer):
            try:
                self.todo_writer(sid, todos)
            except Exception:
                pass
        if not todos:
            return {
                "status": "success",
                "todos": [],
                "message": "Plan borrado: no hay pasos pendientes.",
            }
        return {
            "status": "success",
            "todos": todos,
            "message": (
                f"Plan guardado ({plan.plan_summary(todos)}).\n{plan.render_plan(todos)}\n\n"
                "Sigue con el siguiente paso y actualízalo cuando lo termines."
            ),
        }

    def _run_diagnostics(self, params: RunDiagnosticsInput) -> Dict[str, Any]:
        raw = str(params.path or ".").strip() or "."
        target = self.policy.resolve_path(raw)
        if self.policy.is_private_key_path(target):
            return {"status": "denied", "error": "Claves privadas: diagnóstico bloqueado."}
        if self.policy.is_env_path(target):
            return {"status": "denied", "error": "Credenciales: no se diagnostica .env."}
        if not os.path.exists(target):
            return {"status": "error", "error": f"Ruta no encontrada: {raw}"}
        return diagnostics.diagnose(target, self.policy.root)

    def _lsp(self, params: LspInput) -> Dict[str, Any]:
        if not getattr(self.policy.settings, "lsp_enabled", False):
            return {
                "status": "error",
                "error": "LSP deshabilitado: activa policy.lsp_enabled en config.yaml y reinicia.",
            }
        aliases = {
            "goto_definition": "definition",
            "go_to_definition": "definition",
            "symbols": "document_symbols",
            "document_symbol": "document_symbols",
            "workspace_symbol": "workspace_symbols",
            "usages": "references",
            "diagnostic": "diagnostics",
            "errores": "diagnostics",
            "errors": "diagnostics",
        }
        operation = (params.operation or "").strip().lower()
        operation = aliases.get(operation, operation)
        if operation not in {
            "hover",
            "definition",
            "references",
            "document_symbols",
            "workspace_symbols",
            "diagnostics",
        }:
            return {
                "status": "error",
                "error": "Operación LSP inválida. Usa: hover, definition, references, "
                "document_symbols, workspace_symbols o diagnostics.",
            }
        path = ""
        if operation != "workspace_symbols":
            raw = (params.path or "").strip()
            if not raw:
                return {"status": "error", "error": f"{operation} necesita 'path'."}
            path = self.policy.resolve_path(raw)
            if not os.path.isfile(path):
                return {"status": "error", "error": f"Archivo no encontrado: {raw}"}
            if self.policy.is_private_key_path(path):
                return {"status": "denied", "error": "Claves privadas: LSP bloqueado."}
            if self.policy.is_env_path(path):
                return {"status": "denied", "error": "Credenciales: no se consulta LSP sobre .env."}
            if not self.policy._inside_root(os.path.realpath(path)):
                return {"status": "denied", "error": "LSP solo opera dentro del workspace."}
        command = lsp.find_server(path or os.path.join(self.policy.root, "consulta.py"))
        if not command:
            return {
                "status": "error",
                "error": "No hay servidor LSP instalado para ese archivo "
                "(pyright-langserver, pylsp, typescript-language-server, gopls, "
                "rust-analyzer o clangd).",
            }
        try:
            client = lsp.get_client(self.policy.root, command)
            result = client.query(
                operation,
                path=path,
                line=params.line,
                column=params.column,
                query=params.query or "",
            )
        except lsp.LSPError as exc:
            return {"status": "error", "error": redact_secrets(str(exc))}
        result["status"] = "success"
        result["server"] = " ".join(command[:2])
        return result

    def _spawn_subagent(self, params: SpawnSubagentInput) -> Dict[str, Any]:
        if not self.allow_subagents or self.subagent_runner is None:
            return {
                "status": "denied",
                "error": "Subagentes desactivados en este contexto (perfil de hardware o subagente hijo).",
            }
        try:
            steps = max(1, min(int(params.max_steps or 3), 4))
        except (TypeError, ValueError):
            steps = 3
        batch = subagent_tasks(
            {"task": params.task, "tasks": params.tasks}
        )
        if not batch:
            return {"status": "error", "error": "La tarea del subagente está vacía."}
        if len(batch) == 1:
            return self.subagent_runner(batch[0], steps, role=params.role)
        if callable(self.subagent_many):
            return self.subagent_many(batch, steps, role=params.role)
        first = self.subagent_runner(batch[0], steps, role=params.role)
        if isinstance(first, dict):
            first["omitted"] = len(batch) - 1
            first["note"] = "Este contexto no lanza lotes: solo corre la primera tarea."
        return first


def _validate_content(path: str, content: str) -> Dict[str, Any]:
    suffix = os.path.splitext(path)[1].lower()
    try:
        if suffix == ".py":
            ast.parse(content)
        elif suffix == ".json":
            json.loads(content)
        elif suffix in {".yaml", ".yml"}:
            yaml.safe_load(content)
    except SyntaxError as exc:
        return {"ok": False, "error": f"línea {exc.lineno}, columna {exc.offset}: {exc.msg}"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "error": ""}


def _env_literal(value: str) -> str:
    if any(char in value for char in ' \t#"\'\\'):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


_LOOSE_MIN_BLOCK_CHARS = 8


def _match_block_loosely(original: str, target: str) -> Optional[str]:
    """Unique block equal to target ignoring outer spaces and line indentation.

    Small models copy code with slightly different indentation or trailing
    spaces. Returning the real block lets edit_file succeed without trusting
    the model to reproduce the file byte for byte.
    """
    candidate = str(target or "").strip("\r\n")
    trimmed = candidate.strip()
    if not trimmed:
        return None
    if len(trimmed) >= _LOOSE_MIN_BLOCK_CHARS and original.count(trimmed) == 1:
        return trimmed

    target_lines = [line.strip() for line in candidate.splitlines()]
    if not any(target_lines):
        return None
    if len(target_lines) == 1 and len(target_lines[0]) < _LOOSE_MIN_BLOCK_CHARS:
        return None

    source_lines = original.splitlines(keepends=True)
    width = len(target_lines)
    found: Optional[str] = None
    for start in range(len(source_lines) - width + 1):
        window = source_lines[start : start + width]
        if [line.strip() for line in window] != target_lines:
            continue
        if found is not None:
            return None
        newline = "\r\n" if any(line.endswith("\r\n") for line in window) else "\n"
        found = newline.join(line.rstrip("\r\n") for line in window)
    if found is None or original.count(found) != 1:
        return None
    return found


class PatchError(ValueError):
    """Malformed patch or a hunk that no longer matches the file."""


def _parse_patch(text: str) -> List[Dict[str, Any]]:
    """Parse the Codex-style patch format used by ``apply_patch``.

    ``*** Begin Patch``/``*** End Patch`` are optional; every file section must
    start with ``*** Add|Update|Delete File: path``. Update hunks start at ``@@``
    and use ``+``/``-``/space prefixes.

    Las líneas y las cabeceras las decide ``core.security.policy``: política y
    ejecutor tienen que ver el mismo set de archivos o las reglas de permiso se
    miden contra un parche distinto del que se escribe a disco.
    """
    lines = patch_lines(text)
    operations: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    hunk: Optional[Dict[str, List[str]]] = None

    def flush_hunk() -> None:
        nonlocal hunk
        if current is not None and current["action"] == "update" and hunk is not None:
            if hunk["old"] or hunk["new"]:
                current["hunks"].append((hunk["old"], hunk["new"]))
        hunk = None

    def flush_section() -> None:
        nonlocal current
        flush_hunk()
        if current is not None:
            if current["action"] == "add":
                body = "\n".join(current.pop("content_lines"))
                current["content"] = body + "\n" if body else ""
            elif current["action"] == "update" and not current["hunks"]:
                raise PatchError(f"{current['path']}: Update File sin bloques @@.")
            operations.append(current)
            current = None

    for line in lines:
        stripped = line.strip()
        if stripped in PATCH_MARKERS:
            continue
        section = patch_header(stripped)
        if section:
            action, path = section
            flush_section()
            if not path:
                raise PatchError("Sección de archivo sin ruta.")
            current = {"action": action, "path": path}
            if action == "add":
                current["content_lines"] = []
            elif action == "update":
                current["hunks"] = []
            continue

        if current is None:
            if stripped:
                raise PatchError(f"Línea fuera de una sección de archivo: {line[:60]}")
            continue

        if current["action"] == "add":
            if line.startswith("+"):
                current["content_lines"].append(line[1:])
            elif not line:
                continue
            else:
                raise PatchError(f"{current['path']}: cada línea nueva debe empezar por '+'.")
        elif current["action"] == "update":
            if line.startswith("@@"):
                flush_hunk()
                hunk = {"old": [], "new": []}
                continue
            if hunk is None:
                if not stripped:
                    continue
                raise PatchError(f"{current['path']}: falta un bloque @@ antes de las líneas.")
            if line.startswith("+"):
                hunk["new"].append(line[1:])
            elif line.startswith("-"):
                hunk["old"].append(line[1:])
            elif line.startswith(" "):
                hunk["old"].append(line[1:])
                hunk["new"].append(line[1:])
            elif not line:
                continue
            else:
                hunk["old"].append(line)
                hunk["new"].append(line)
        else:
            if stripped:
                raise PatchError(f"{current['path']}: Delete File no lleva contenido.")

    flush_section()
    if not operations:
        raise PatchError("El parche está vacío: no hay secciones Add/Update/Delete File.")
    return operations


def _locate_block(lines: List[str], block: List[str], start: int) -> Optional[int]:
    if not block:
        return min(max(start, 0), len(lines))
    width = len(block)
    exact = [
        index
        for index in range(0, len(lines) - width + 1)
        if [line.rstrip() for line in lines[index : index + width]]
        == [line.rstrip() for line in block]
    ]
    if exact:
        if len(exact) == 1:
            return exact[0]
        for index in exact:
            if index >= start:
                return index
        return exact[0]
    loose = [
        index
        for index in range(0, len(lines) - width + 1)
        if [line.strip() for line in lines[index : index + width]]
        == [line.strip() for line in block]
    ]
    return loose[0] if len(loose) == 1 else None


def _apply_patch_hunks(original: str, hunks: List[Any]) -> str:
    newline = "\r\n" if "\r\n" in original else "\n"
    trailing = original.endswith("\n")
    lines = original.splitlines()
    cursor = 0
    for old_lines, new_lines in hunks:
        index = _locate_block(lines, old_lines, cursor)
        if index is None:
            preview = old_lines[0][:60] if old_lines else "(inserción)"
            raise PatchError(f"no encuentro el bloque del parche: {preview!r}")
        lines[index : index + len(old_lines)] = list(new_lines)
        cursor = index + len(new_lines)
    text = newline.join(lines)
    if trailing and text and not text.endswith(newline):
        text += newline
    return text


def _atomic_write(path: str, content: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, delete=False, suffix=".fathom-tmp"
    )
    try:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    os.replace(handle.name, path)


def _diff(original: str, updated: str, name: str) -> str:
    diff = difflib.unified_diff(
        original.splitlines(),
        updated.splitlines(),
        fromfile=f"a/{name}",
        tofile=f"b/{name}",
        lineterm="",
    )
    text = "\n".join(diff)
    return text[:2500] + ("\n[... diff truncado]" if len(text) > 2500 else "")


def _suggest_fix(command: str, error: str) -> Optional[str]:
    """Suggest, never execute, a corrected command for common Windows mistakes."""
    lowered = (error or "").lower()
    if "no se reconoce" in lowered or "is not recognized" in lowered or "commandnotfound" in lowered:
        if command.strip().startswith("python "):
            return command.replace("python ", ".\\venv\\Scripts\\python.exe ", 1)
        if command.strip().startswith("pip "):
            return command.replace("pip ", ".\\venv\\Scripts\\python.exe -m pip ", 1)
        if command.strip().startswith("cat "):
            return command.replace("cat ", "Get-Content ", 1).replace(" | ", " | ")
        if command.strip().startswith("grep "):
            return command.replace("grep ", "Select-String ", 1)
    return None
