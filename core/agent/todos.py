"""Task plan helpers shared by the todo_write tool, the loop and the session store.

Small local models emit plans as plain strings, as {"title", "status"} objects
or with "[x]" prefixes; every shape is normalized to the same tiny schema.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

MAX_TODOS = 12
MAX_TITLE_CHARS = 160
STATUSES = ("pending", "in_progress", "completed")

_STATUS_ALIASES = {
    "": "",
    "pending": "pending",
    "pendiente": "pending",
    "todo": "pending",
    "open": "pending",
    "abierto": "pending",
    "in_progress": "in_progress",
    "in-progress": "in_progress",
    "inprogress": "in_progress",
    "doing": "in_progress",
    "active": "in_progress",
    "activo": "in_progress",
    "en_curso": "in_progress",
    "en curso": "in_progress",
    "completed": "completed",
    "complete": "completed",
    "done": "completed",
    "finished": "completed",
    "hecho": "completed",
    "hecha": "completed",
    "listo": "completed",
    "completado": "completed",
    "ok": "completed",
    "x": "completed",
}

_STATUS_LABELS = {
    "pending": "pendiente",
    "in_progress": "en curso",
    "completed": "hecho",
}

_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
_CHECK_RE = re.compile(r"^\s*\[([ xX>~\-])\]\s*")
_CHECK_STATUS = {"x": "completed", "X": "completed", ">": "in_progress", "~": "in_progress"}


def normalize_status(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    return _STATUS_ALIASES.get(text, "pending" if text else "")


def _clean_title(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _BULLET_RE.sub("", text)
    text = _CHECK_RE.sub("", text)
    return text.strip()[:MAX_TITLE_CHARS]


def _status_from_marker(value: Any) -> str:
    match = _CHECK_RE.match(str(value or ""))
    if not match:
        return ""
    return _CHECK_STATUS.get(match.group(1), "pending")


def normalize_todos(raw: Any) -> List[Dict[str, str]]:
    """Return [{"title": str, "status": pending|in_progress|completed}]."""
    items = raw
    if isinstance(raw, dict):
        for key in ("todos", "items", "plan", "steps", "tasks", "tareas", "pasos", "lista"):
            if key in raw:
                items = raw[key]
                break
        else:
            items = [raw]
    elif isinstance(raw, str):
        items = raw.splitlines()
    if not isinstance(items, (list, tuple)):
        return []

    todos: List[Dict[str, str]] = []
    for item in items:
        if isinstance(item, dict):
            title = (
                item.get("title")
                or item.get("content")
                or item.get("text")
                or item.get("task")
                or item.get("step")
                or item.get("paso")
                or item.get("tarea")
                or item.get("description")
            )
            marker = _status_from_marker(title)
            status = normalize_status(
                item.get("status") or item.get("state") or item.get("estado")
            ) or marker
        else:
            marker = _status_from_marker(item)
            title = item
            status = marker
        title = _clean_title(title)
        if not title:
            continue
        todos.append({"title": title, "status": status or "pending"})
        if len(todos) >= MAX_TODOS:
            break
    return todos


def render_plan(todos: List[Dict[str, str]]) -> str:
    lines = []
    for index, item in enumerate(todos or [], 1):
        label = _STATUS_LABELS.get(str(item.get("status")), "pendiente")
        lines.append(f"{index}. [{label}] {item.get('title', '')}")
    return "\n".join(lines)


def plan_summary(todos: List[Dict[str, str]]) -> str:
    total = len(todos or [])
    done = sum(1 for item in todos or [] if item.get("status") == "completed")
    return f"{done}/{total} hechos" if total else "sin pasos"
