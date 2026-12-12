"""Repo bootstrap: the ``/init`` command Codex and Claude Code have.

Everything here is measured from the filesystem, never guessed by a model.  That
is the point: on a 1.5 B local engine the user cannot ask for a project summary
and expect it to be true, but the harness can read ``pyproject.toml`` and say
what test command actually exists.

The output is bounded on purpose.  :func:`core.context.project_rules.load` only
gives the project file ~1400 characters of the prompt, so a longer file would be
cut mid-sentence and the tail would cost tokens and never be read.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import tempfile
from typing import Any, Dict, List, Tuple

AGENTS_FILE = "AGENTS.md"
OTHER_RULE_FILES = ("NOVA.md", "CLAUDE.md")
# ``project_rules.load`` gives the project file 800 characters of a 1600-character
# budget (the rest is reserved for the notes and ``~/.fathom``), so anything longer
# would be cut mid-file on the way to the model.  This cap is what a whole file
# is guaranteed to survive that trip.
MAX_OUTPUT_CHARS = 780
MAX_SCAN_FILES = 4000
MAX_MARKER_BYTES = 64_000
MAX_SECTIONS = 4
MAX_DIRS = 6
MAX_COMMANDS = 6

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    "target",
    "out",
    ".next",
    ".nuxt",
    "site-packages",
    ".idea",
    ".vscode",
    "vendor",
}

LANGUAGE_BY_EXT = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".rs": "Rust",
    ".go": "Go",
    ".java": "Java",
    ".kt": "Kotlin",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".sql": "SQL",
    ".sh": "shell",
    ".ps1": "PowerShell",
}

DOC_EXTS = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".lock"}


def _marker(root: str, name: str) -> str:
    """Read one known config file, bounded and never through a symlink."""
    path = os.path.join(root, name)
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return ""
        if os.path.getsize(path) > MAX_MARKER_BYTES:
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(MAX_MARKER_BYTES)
    except OSError:
        return ""


def _has(root: str, name: str) -> bool:
    return os.path.exists(os.path.join(root, name))


def _scan(root: str) -> Dict[str, Any]:
    """Walk the tree once, with the same prunes the ``glob`` tool uses."""
    extensions: Dict[str, int] = {}
    dirs: Dict[str, int] = {}
    nested_rules: List[str] = []
    total = 0
    truncated = False
    for current, names, files in os.walk(root):
        names[:] = sorted(
            name
            for name in names
            if name.lower() not in SKIP_DIRS and not os.path.islink(os.path.join(current, name))
        )
        relative = os.path.relpath(current, root).replace(os.sep, "/")
        for name in files:
            total += 1
            if total > MAX_SCAN_FILES:
                truncated = True
                break
            extension = os.path.splitext(name)[1].lower()
            extensions[extension] = extensions.get(extension, 0) + 1
            if name in (AGENTS_FILE, *OTHER_RULE_FILES) and relative not in (".", ""):
                nested_rules.append(f"{relative}/")
            if relative not in (".", ""):
                top = relative.split("/")[0]
                dirs[top] = dirs.get(top, 0) + 1
        if truncated:
            break
    return {
        "archivos": total,
        "recortado": truncated,
        "extensiones": extensions,
        "carpetas": dirs,
        "reglas_anidadas": sorted(nested_rules)[:MAX_SECTIONS],
    }


def _language(extensions: Dict[str, int]) -> Tuple[str, int]:
    ranked = sorted(
        ((count, ext) for ext, count in extensions.items() if ext in LANGUAGE_BY_EXT),
        reverse=True,
    )
    if not ranked:
        return "sin código detectado", 0
    count, ext = ranked[0]
    return LANGUAGE_BY_EXT[ext], count


def _package_manager(root: str) -> str:
    if _has(root, "pnpm-lock.yaml"):
        return "pnpm"
    if _has(root, "yarn.lock") or _has(root, ".yarnrc.yml"):
        return "yarn"
    if _has(root, "bun.lockb") or _has(root, "bun.lock"):
        return "bun"
    return "npm"


def _commands(root: str) -> List[str]:
    """Only commands this repo really declares, with the file that says so."""
    found: List[str] = []

    def add(command: str) -> None:
        if command not in found:
            found.append(command)

    pyproject = _marker(root, "pyproject.toml")
    has_pytest = bool(re.search(r"^\s*\[tool\.pytest", pyproject, re.M)) or any(
        _has(root, name) for name in ("pytest.ini", "tox.ini", "conftest.py")
    )
    if not has_pytest:
        has_pytest = _has(root, "tests") or _has(root, "test")
    if has_pytest:
        add("python -m pytest")
    if re.search(r"^\s*\[tool\.ruff", pyproject, re.M) or any(
        _has(root, name) for name in ("ruff.toml", ".ruff.toml")
    ):
        add("python -m ruff check .")
    if re.search(r"^\s*\[tool\.mypy", pyproject, re.M) or _has(root, "mypy.ini"):
        add("python -m mypy .")
    if _has(root, "requirements.txt"):
        add("python -m pip install -r requirements.txt")

    raw = _marker(root, "package.json")
    if raw:
        try:
            scripts = (json.loads(raw) or {}).get("scripts") or {}
        except ValueError:
            scripts = {}
        manager = _package_manager(root)
        wanted = ("test", "lint", "build", "check", "dev", "start", "typecheck")
        for name in [key for key in wanted if key in scripts] + [
            key for key in scripts if key not in wanted
        ]:
            if len(found) >= MAX_COMMANDS:
                break
            add(f"{manager} run {name}")

    makefile = _marker(root, "Makefile")
    if makefile:
        targets = [
            match.group(1)
            for match in re.finditer(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*):", makefile, re.M)
            if match.group(1) != ".PHONY"
        ]
        for target in targets[:3]:
            if len(found) >= MAX_COMMANDS:
                break
            add(f"make {target}")

    if _has(root, "Cargo.toml"):
        add("cargo test")
    if _has(root, "go.mod"):
        add("go test ./...")
    if _has(root, "pom.xml"):
        add("mvn test")
    if any(_has(root, name) for name in ("docker-compose.yml", "compose.yaml", "docker-compose.yaml")):
        add("docker compose up")
    return found[:MAX_COMMANDS]


def _readme(root: str) -> str:
    for name in ("README.md", "readme.md", "README.rst", "README.txt", "LEEME.md"):
        if _has(root, name):
            return name
    return ""


def profile(root: str) -> Dict[str, Any]:
    root = os.path.realpath(os.path.abspath(root))
    scanned = _scan(root)
    language, code_files = _language(scanned["extensiones"])
    docs = sum(count for ext, count in scanned["extensiones"].items() if ext in DOC_EXTS)
    return {
        "nombre": os.path.basename(root),
        "lenguaje": language,
        "archivos_codigo": code_files,
        "archivos_documento": docs,
        "archivos": scanned["archivos"],
        "recortado": scanned["recortado"],
        "carpetas": sorted(scanned["carpetas"].items(), key=lambda item: (-item[1], item[0]))[:MAX_DIRS],
        "comandos": _commands(root),
        "leePrimero": _readme(root),
        "reglas_anidadas": scanned["reglas_anidadas"],
        "extensiones": sorted(scanned["extensiones"].items(), key=lambda item: -item[1])[:6],
    }


def render(data: Dict[str, Any], today: str = "") -> str:
    """The AGENTS.md text, always inside the budget the reader will actually use.

    Blocks are appended in priority order and the first one that does not fit is
    dropped whole: a truncated sentence in a rules file teaches the model nothing.
    """
    stamp = today or datetime.date.today().isoformat()
    first = f"{data['lenguaje']}: {data['archivos_codigo']} archivos de código"
    if data["archivos_documento"]:
        first += f", {data['archivos_documento']} de texto y config"
    first += f". {data['archivos']} archivos en total"
    if data["recortado"]:
        first += f" (se cortó al contar en {MAX_SCAN_FILES})"

    blocks: List[str] = [
        f"<!-- Generado con Nova /init ({stamp}) midiendo el disco. -->",
        f"# Proyecto {data['nombre']}\n{first}",
    ]
    if data["comandos"]:
        blocks.append(
            "## Comandos que existen aquí\n"
            + "\n".join(f"- `{command}`" for command in data["comandos"])
        )
    working = [
        (
            f"- Lee `{data['leePrimero']}` antes de tocar nada."
            if data["leePrimero"]
            else "- No hay README: mira `list_directory` antes de escribir."
        ),
        "- Después de editar, ejecuta el comando de prueba de arriba; si no hay, di que no lo hay "
        "en vez de inventarlo.",
        "- No leas ni muestres `.env`, claves ni tokens; pide lo que falte.",
    ]
    if data["reglas_anidadas"]:
        working.append(
            "- Reglas propias en: " + ", ".join(f"`{name}`" for name in data["reglas_anidadas"])
        )
    blocks.append("## Cómo trabajar aquí\n" + "\n".join(working))
    if data["carpetas"]:
        blocks.append(
            "## Carpetas\n" + "\n".join(f"- {name}/ ({count})" for name, count in data["carpetas"])
        )

    used = len(blocks[0]) + len(blocks[1]) + 2
    out = blocks[:2]
    for block in blocks[2:]:
        if used + len(block) + 2 > MAX_OUTPUT_CHARS:
            break
        out.append(block)
        used += len(block) + 2
    return "\n\n".join(out).rstrip() + "\n"


def init_project(root: str, force: bool = False, today: str = "") -> Dict[str, Any]:
    """Write ``AGENTS.md`` from what the disk says.  Never overwrites without ``force``."""
    root = os.path.realpath(os.path.abspath(root))
    if not os.path.isdir(root):
        return {"status": "error", "error": "La carpeta del proyecto no existe."}
    target = os.path.join(root, AGENTS_FILE)
    if os.path.islink(target):
        return {
            "status": "error",
            "error": f"{AGENTS_FILE} es un enlace simbólico; no escribo a través de él.",
        }
    if os.path.exists(target) and not force:
        return {
            "status": "ya_existe",
            "archivo": AGENTS_FILE,
            "error": (
                f"{AGENTS_FILE} ya tiene "
                f"{os.path.getsize(target)} bytes. Repite con fuerza si quieres regenerarlo."
            ),
        }
    shadow = [name for name in OTHER_RULE_FILES if os.path.isfile(os.path.join(root, name))]
    data = profile(root)
    text = render(data, today=today)
    handle, temp = tempfile.mkstemp(prefix=".fathom-init-", dir=root)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temp, target)
    except OSError as exc:
        try:
            os.remove(temp)
        except OSError:
            pass
        return {"status": "error", "error": f"No se pudo escribir {AGENTS_FILE}: {type(exc).__name__}"}
    except Exception as exc:
        try:
            os.remove(temp)
        except OSError:
            pass
        return {"status": "error", "error": f"No se pudo generar {AGENTS_FILE}: {type(exc).__name__}"}
    return {
        "status": "success",
        "archivo": AGENTS_FILE,
        "bytes": len(text.encode("utf-8")),
        "caracteres": len(text),
        "lenguaje": data["lenguaje"],
        "archivos": data["archivos"],
        "comandos": data["comandos"],
        "reglas_previas": shadow,
        "mensaje": (
            f"{AGENTS_FILE} escrito con {data['archivos']} archivos medidos"
            + (f" y {len(data['comandos'])} comandos reales." if data["comandos"] else ".")
            + (
                f" Ojo: {', '.join(shadow)} también existe y {AGENTS_FILE} pasa a tener prioridad."
                if shadow
                else ""
            )
        ),
    }
