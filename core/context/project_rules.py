"""Project instructions (the AGENTS.md convention from Codex/Claude Code/Pi).

Three sources, all bounded and labelled so the model knows these are project
conventions, not harness policy:

* the workspace root (``AGENTS.md`` wins over ``NOVA.md``/``CLAUDE.md``),
* the accumulated notes in ``.fathom/MEMORY.md``, written with ``/recordar``,
* the user's ``~/.fathom/AGENTS.md``, always lower priority than the project.

The global files are read-only context: they never change permissions and they
are capped so a large personal file cannot eat the 4 GB prompt budget.
"""

from __future__ import annotations

import os
import re
import tempfile
from typing import Any, Dict, List, Tuple

from core.security.redact import redact_secrets

PROJECT_FILES = ("AGENTS.md", "NOVA.md", "CLAUDE.md")
GLOBAL_FILES = ("AGENTS.md", "NOVA.md")
GLOBAL_DIR = ".fathom"
MEMORY_FILE = "MEMORY.md"
MEMORY_HEADER = "<!-- notas acumuladas con /recordar; edítalas o bórralas a mano -->"
MAX_CHARS = 1600
MAX_GLOBAL_CHARS = 600
MAX_FILE_BYTES = 64_000
MAX_NESTED_CHARS = 900
MAX_NESTED_FILE_CHARS = 500
MAX_MEMORY_CHARS = 400
MAX_MEMORY_ENTRIES = 60
MAX_MEMORY_FILE_BYTES = 32_000
MEMORY_BUDGET_CHARS = 700
MEMORY_RESERVE_DIVISOR = 4


def _read_rule_file(path: str, root: str, budget: int) -> str:
    try:
        if budget <= 0 or not os.path.isfile(path):
            return ""
        root_real = os.path.realpath(root)
        if not os.path.realpath(path).startswith(root_real + os.sep):
            return ""
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(budget)
    except Exception:
        return ""
    text = text.strip().replace("</project_rules>", "").replace("<project_rules>", "")
    return text


def memory_path(project_root: str, home: str = "", scope: str = "project") -> str:
    """Where accumulated notes live: the workspace, or the user's own ``~/.fathom``."""
    if str(scope or "project").strip().lower() in {"global", "user", "univers"}:
        base = os.path.realpath(os.path.expanduser(home or "~"))
        return os.path.join(base, GLOBAL_DIR, MEMORY_FILE)
    root = os.path.realpath(os.path.abspath(project_root))
    return os.path.join(root, GLOBAL_DIR, MEMORY_FILE)


def read_memory(project_root: str, home: str = "", budget: int = MEMORY_BUDGET_CHARS) -> str:
    """The accumulated notes as one block, project first, then the user's own."""
    lines: List[str] = []
    remaining = max(0, int(budget))
    for label, path in (
        (f"[{GLOBAL_DIR}/{MEMORY_FILE}]", memory_path(project_root, home)),
        (f"[~/{GLOBAL_DIR}/{MEMORY_FILE}]", memory_path(project_root, home, "global")),
    ):
        if remaining <= 0:
            break
        text = _read_rule_file(path, os.path.dirname(path), remaining)
        if not text:
            continue
        notes = [line[1:].strip() for line in text.splitlines() if line.strip().startswith("- ")]
        if not notes:
            continue
        chunk = label + "\n" + "\n".join(f"- {note}" for note in notes)[:remaining]
        lines.append(chunk)
        remaining = max(0, remaining - len(chunk))
    return "\n".join(lines)


def _memory_entries(text: str) -> List[str]:
    return [
        re.sub(r"\s+", " ", line.strip()[1:]).strip()
        for line in str(text or "").splitlines()
        if line.strip().startswith("- ") and line.strip()[1:].strip()
    ]


def _write_memory(path: str, body: str) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".fathom-", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(body)
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def remember(
    project_root: str,
    note: str,
    scope: str = "project",
    home: str = "",
) -> Dict[str, Any]:
    """Store one durable project note (the ``#`` shortcut from Claude Code).

    Only the user writes here, on purpose: a model-side tool would let anything
    the model read decide what the next session believes about the project.
    """
    clean = re.sub(r"\s+", " ", str(note or "")).strip()
    if not clean:
        return {"status": "error", "error": "La nota está vacía."}
    redacted = redact_secrets(clean)
    capped = redacted[:MAX_MEMORY_CHARS]
    path = memory_path(project_root, home, scope)
    root = os.path.realpath(os.path.abspath(project_root))
    home_root = os.path.realpath(os.path.expanduser(home or "~"))
    anchor = root if path.startswith(root + os.sep) else home_root
    if not path.startswith(anchor + os.sep):
        return {"status": "error", "error": "La ruta de memoria está fuera del workspace."}
    existing = ""
    try:
        if os.path.isfile(path):
            if os.path.getsize(path) > MAX_MEMORY_FILE_BYTES:
                return {
                    "status": "error",
                    "error": f"{MEMORY_FILE} pesa demasiado; revisa o divide el archivo.",
                }
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                existing = handle.read(MAX_MEMORY_FILE_BYTES)
    except OSError as exc:
        return {"status": "error", "error": f"No se pudo leer la memoria: {type(exc).__name__}"}
    entries = _memory_entries(existing)
    normalized = re.sub(r"\s+", " ", capped).strip()
    if normalized in entries:
        return {
            "status": "duplicada",
            "archivo": os.path.relpath(path, anchor).replace(os.sep, "/"),
            "entradas": len(entries),
            "nota": normalized,
            "message": "Esa nota ya estaba en la memoria del proyecto.",
        }
    if len(entries) >= MAX_MEMORY_ENTRIES:
        return {
            "status": "error",
            "error": (
                f"La memoria está en su máximo ({MAX_MEMORY_ENTRIES} notas); borra alguna en "
                f"{GLOBAL_DIR}/{MEMORY_FILE}."
            ),
        }
    body = existing.rstrip("\n")
    body = f"{body}\n" if body else f"{MEMORY_HEADER}\n"
    body += f"- {normalized}\n"
    try:
        _write_memory(path, body)
    except OSError as exc:
        return {"status": "error", "error": f"No se pudo escribir la memoria: {type(exc).__name__}"}
    return {
        "status": "success",
        "archivo": os.path.relpath(path, anchor).replace(os.sep, "/"),
        "entradas": len(entries) + 1,
        "nota": normalized,
        "oculta": redacted != clean,
        "recortada": len(redacted) > len(capped),
        "message": f"Nota guardada en {GLOBAL_DIR}/{MEMORY_FILE} ({len(entries) + 1} en total).",
    }


def load(project_root: str, max_chars: int = MAX_CHARS, home: str = "") -> str:
    root = os.path.realpath(os.path.abspath(project_root))
    budget = max(0, int(max_chars))
    if budget <= 0:
        return ""

    chunks: List[str] = []
    used = 0
    # Keep room for the notes and the user file: a long project file must not
    # hide what the user asked Nova to remember.
    memory_reserve = min(MEMORY_BUDGET_CHARS, budget // MEMORY_RESERVE_DIVISOR)
    reserve = min(MAX_GLOBAL_CHARS, budget // 4)
    for name in PROJECT_FILES:
        text = _read_rule_file(os.path.join(root, name), root, budget - reserve - memory_reserve)
        if not text:
            continue
        chunk = f"[{name}]\n{text}"
        chunks.append(chunk)
        used += len(chunk)
        break  # AGENTS.md wins; CLAUDE.md is only a fallback

    remaining = min(memory_reserve, max(0, budget - used - 2))
    if remaining > 0:
        memory_block = read_memory(root, home, remaining)
        if memory_block:
            chunks.append(memory_block)
            used += len(memory_block) + 2

    remaining = min(MAX_GLOBAL_CHARS, max(0, budget - used - 2))
    if remaining > 0:
        home_root = os.path.join(
            os.path.realpath(os.path.expanduser(home or "~")), GLOBAL_DIR
        )
        for name in GLOBAL_FILES:
            text = _read_rule_file(os.path.join(home_root, name), home_root, remaining)
            if not text:
                continue
            chunks.append(f"[~/{GLOBAL_DIR}/{name}]\n{text}")
            break

    return "\n\n".join(chunks)[:budget]


def load_nested(
    project_root: str,
    file_path: str,
    max_chars: int = MAX_NESTED_CHARS,
) -> List[Tuple[str, str, str]]:
    """Rules between the workspace root and a file: ``[(abs_path, label, text)]``.

    Claude Code loads the memory of parent directories; Nova cannot read above
    the workspace, so it applies the same idea downwards: reading
    ``pkg/mod/x.py`` also loads ``pkg/mod/AGENTS.md`` and ``pkg/AGENTS.md``.
    Root-level rules already live in the system prompt, so they are excluded.
    """
    root = os.path.realpath(os.path.abspath(project_root))
    target = os.path.realpath(os.path.abspath(file_path))
    if not target.startswith(root + os.sep):
        return []
    budget = max(0, int(max_chars))
    directory = os.path.dirname(target)
    found: List[Tuple[str, str, str]] = []
    while budget > 0 and directory != root and directory.startswith(root + os.sep):
        for name in PROJECT_FILES:
            candidate = os.path.join(directory, name)
            if os.path.islink(candidate) or not os.path.isfile(candidate):
                continue
            text = _read_rule_file(candidate, root, min(MAX_NESTED_FILE_CHARS, budget))
            if not text:
                continue
            label = os.path.relpath(candidate, root).replace(os.sep, "/")
            found.append((os.path.realpath(candidate), label, text))
            budget -= len(text)
            break  # AGENTS.md wins; CLAUDE.md is only a fallback
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    return found
