"""Read-only diagnostics: pyright when installed, Python syntax check otherwise.

The model should correct code with real data instead of guessing. Pyright is
optional (it needs Node); the fallback compiles each file in-process, which
catches syntax errors on a 4 GB laptop without spawning anything.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from typing import Any, Dict, List, Optional

from core.security.runner import run_argv

MAX_FILES = 24
MAX_DIAGNOSTICS = 25
MAX_MESSAGE_CHARS = 1600
PYRIGHT_TIMEOUT = 25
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
FILE_LIMIT_BYTES = 400_000


def _is_python(name: str) -> bool:
    return name.lower().endswith(".py")


def _collect_files(target: str, max_files: int) -> tuple[List[str], bool]:
    if os.path.isfile(target):
        return ([target] if _is_python(target) else []), False
    if not os.path.isdir(target):
        return [], False
    found: List[str] = []
    for current, dirs, files in os.walk(target):
        dirs[:] = sorted(
            name
            for name in dirs
            if name.lower() not in SKIP_DIRS and not os.path.islink(os.path.join(current, name))
        )
        for name in sorted(files):
            path = os.path.join(current, name)
            if _is_python(name) and not os.path.islink(path) and os.path.isfile(path):
                found.append(path)
                if len(found) >= max_files:
                    return found, True
    return found, False


def collect_files(target: str, max_files: int = MAX_FILES) -> List[str]:
    return _collect_files(target, max_files)[0]


def pyright_command() -> List[str]:
    for name in ("pyright", "pyright.cmd", "pyright.exe"):
        found = shutil.which(name)
        if found:
            return [found, "--outputjson"]
    try:
        if importlib.util.find_spec("pyright") is not None:
            return [sys.executable, "-m", "pyright", "--outputjson"]
    except (ImportError, ValueError):
        pass
    return []


def _relative(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path


def _parse_json(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        return payload if isinstance(payload, dict) else None
    except ValueError:
        pass
    start = raw.find("{")
    if start < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(raw[start:])
        return payload if isinstance(payload, dict) else None
    except ValueError:
        return None


def _pyright_diagnostics(payload: Dict[str, Any], root: str) -> List[Dict[str, Any]]:
    diagnostics: List[Dict[str, Any]] = []
    for item in payload.get("generalDiagnostics") or []:
        if not isinstance(item, dict):
            continue
        position = (item.get("range") or {}).get("start") or {}
        diagnostics.append(
            {
                "path": _relative(str(item.get("file") or ""), root),
                "line": int(position.get("line") or 0) + 1,
                "column": int(position.get("character") or 0) + 1,
                "severity": str(item.get("severity") or "error"),
                "message": " ".join(str(item.get("message") or "").split())[:240],
            }
        )
    return diagnostics


def _syntax_diagnostics(files: List[str], root: str) -> List[Dict[str, Any]]:
    diagnostics: List[Dict[str, Any]] = []
    for path in files:
        try:
            if os.path.getsize(path) > FILE_LIMIT_BYTES:
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                source = handle.read()
            compile(source, path, "exec")
        except SyntaxError as exc:
            diagnostics.append(
                {
                    "path": _relative(path, root),
                    "line": int(exc.lineno or 0),
                    "column": int(exc.offset or 0),
                    "severity": "error",
                    "message": " ".join(str(exc.msg or "Sintaxis inválida").split())[:240],
                }
            )
        except (OSError, ValueError) as exc:
            diagnostics.append(
                {
                    "path": _relative(path, root),
                    "line": 0,
                    "column": 0,
                    "severity": "error",
                    "message": f"No se pudo analizar: {type(exc).__name__}",
                }
            )
    return diagnostics


def _format(engine: str, checked: int, diagnostics: List[Dict[str, Any]], truncated: bool) -> str:
    errors = sum(1 for item in diagnostics if item["severity"] == "error")
    warnings = len(diagnostics) - errors
    head = f"{engine}: {checked} archivo(s), {errors} error(es), {warnings} aviso(s)"
    if not diagnostics:
        return head + ". Sin problemas detectados."
    lines = [head + ":"]
    for item in diagnostics[:MAX_DIAGNOSTICS]:
        location = f"{item['path']}:{item['line']}"
        if item["column"]:
            location += f":{item['column']}"
        lines.append(f"- {location} {item['severity']}: {item['message']}")
    if truncated:
        lines.append(f"[... solo se muestran {MAX_DIAGNOSTICS} diagnósticos]")
    text = "\n".join(lines)
    return text[:MAX_MESSAGE_CHARS]


def diagnose(target: str, root: str, max_files: int = MAX_FILES) -> Dict[str, Any]:
    root = os.path.realpath(root)
    target = os.path.realpath(target)
    collected, capped = _collect_files(target, max_files=max_files)
    files: List[str] = []
    oversized = 0
    for path in collected:
        try:
            if os.path.getsize(path) > FILE_LIMIT_BYTES:
                oversized += 1
                continue
        except OSError:
            continue
        files.append(path)
    if not files:
        return {
            "status": "error",
            "error": "No hay archivos .py analizables en la ruta indicada.",
            "checked": 0,
        }

    notes: List[str] = []
    if capped:
        notes.append(f"solo se revisaron los primeros {max_files} archivos .py")
    if oversized:
        notes.append(f"{oversized} archivo(s) omitidos por superar {FILE_LIMIT_BYTES // 1000} KB")
    suffix = ("\n(" + "; ".join(notes) + ".)") if notes else ""

    command = pyright_command()
    if command:
        # Pass the bounded file list, never the directory: pyright would scan
        # every file and blow the timeout on a large workspace.
        result = run_argv(
            command + files,
            cwd=root,
            timeout=PYRIGHT_TIMEOUT,
            max_output=200_000,
        )
        payload = _parse_json(result.output)
        if payload is not None and isinstance(payload.get("generalDiagnostics"), list):
            diagnostics = _pyright_diagnostics(payload, root)
            truncated = len(diagnostics) > MAX_DIAGNOSTICS
            return {
                "status": "success",
                "engine": "pyright",
                "checked": len(files),
                "errors": sum(1 for item in diagnostics if item["severity"] == "error"),
                "warnings": sum(1 for item in diagnostics if item["severity"] != "error"),
                "diagnostics": diagnostics[:MAX_DIAGNOSTICS],
                "truncated": truncated,
                "message": _format("pyright", len(files), diagnostics, truncated) + suffix,
            }
        notes.append(
            "pyright no devolvió JSON válido"
            + (" (tiempo agotado)" if result.timed_out else "")
        )
        suffix = "\n(" + "; ".join(notes) + ".)"

    diagnostics = _syntax_diagnostics(files, root)
    truncated = len(diagnostics) > MAX_DIAGNOSTICS
    message = _format("python -m py_compile", len(files), diagnostics, truncated)
    if notes:
        message += f"\n(Usando verificación de sintaxis: {'; '.join(notes)}.)"
    return {
        "status": "success",
        "engine": "py_compile",
        "checked": len(files),
        "errors": sum(1 for item in diagnostics if item["severity"] == "error"),
        "warnings": sum(1 for item in diagnostics if item["severity"] != "error"),
        "diagnostics": diagnostics[:MAX_DIAGNOSTICS],
        "truncated": truncated,
        "message": message,
    }
