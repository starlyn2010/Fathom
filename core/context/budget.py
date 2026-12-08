"""Where the context window actually goes.

The agent prompt is assembled from pieces with very different value per token:
the tool catalog and the rules are fixed overhead, observations are the working
set, and the conversation history is what gets squeezed. This module reads the
messages the model was really sent and splits them by the markers the prompt
builder writes, so ``/context`` reports measured sizes instead of guesses.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Section markers written by core.agent.protocol / core.agent.loop.
SYSTEM_SECTIONS = (
    ("<entorno>", "entorno"),
    ("HERRAMIENTAS", "catálogo de herramientas"),
    ("<project_rules>", "reglas del proyecto"),
    ("<skills>", "habilidades"),
    ("<plan_mode>", "modo plan"),
)
SUMMARY_MARKERS = ("[RESUMEN PREVIO]", "[MEMORIA_RESUMIDA]")
MEMORY_OPEN = "<untrusted_memory>"
REQUEST_MARKER = "PETICIÓN DEL USUARIO:"
OBSERVATION_OPEN = "<observation"
ESTIMATE_PER_CHARS = 3.5

_LABELS = {
    "system": "instrucciones base",
    "entorno": "entorno",
    "catálogo de herramientas": "catálogo de herramientas",
    "reglas del proyecto": "reglas del proyecto",
    "habilidades": "habilidades",
    "modo plan": "modo plan",
    "resumen de charla": "resumen de charla",
    "memoria y RAG": "memoria y RAG",
    "archivo adjunto": "archivo adjunto",
    "petición actual": "petición actual",
    "observaciones": "observaciones de herramientas",
    "acciones del modelo": "acciones del modelo",
    "histórico literal": "histórico literal",
}


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / ESTIMATE_PER_CHARS) + 1)


def _split_system(text: str) -> List[tuple]:
    """Cut the system prompt at its own section headers, longest marker first."""
    found = []
    for marker, name in SYSTEM_SECTIONS:
        position = text.find(marker)
        if position > 0:
            found.append((position, name))
    found.sort()
    if not found:
        return [("instrucciones base", text)]
    parts: List[tuple] = [("instrucciones base", text[: found[0][0]])]
    for index, (position, name) in enumerate(found):
        end = found[index + 1][0] if index + 1 < len(found) else len(text)
        parts.append((name, text[position:end]))
    return [(label, body) for label, body in parts if body.strip()]


def _request_index(messages: List[Dict[str, Any]]) -> int:
    """Index of the message that carried the user's request for this turn.

    The assembler appends it last, so it is the final non-observation,
    non-summary user message; later calls add assistant actions and
    observations after it, which is why "the last message" is not the rule.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if str(message.get("role") or "user").lower() not in {"user", "system"}:
            continue
        content = str(message.get("content") or "")
        if content.strip().startswith(OBSERVATION_OPEN):
            continue
        if any(marker in content for marker in SUMMARY_MARKERS):
            continue
        return index
    return -1


def _user_message_kind(content: str, is_request: bool) -> str:
    if any(marker in content for marker in SUMMARY_MARKERS):
        return "resumen de charla"
    if content.strip().startswith(OBSERVATION_OPEN):
        return "observaciones"
    if is_request:
        return "petición actual"
    if MEMORY_OPEN in content:
        return "memoria y RAG"
    return "histórico literal"


def breakdown(
    messages: Optional[List[Dict[str, Any]]],
    context_window: int = 0,
    reserve_tokens: int = 0,
) -> Dict[str, Any]:
    """Measured sections of the prompt the model really received."""
    totals: Dict[str, int] = {}
    request_index = _request_index(messages or [])
    for index, message in enumerate(messages or []):
        content = str(message.get("content") or "")
        role = str(message.get("role") or "user").lower()
        if role == "system":
            for label, body in _split_system(content):
                totals[label] = totals.get(label, 0) + len(body)
            continue
        if role == "assistant":
            label = "acciones del modelo"
        else:
            label = _user_message_kind(content, index == request_index)
        if label == "petición actual" and MEMORY_OPEN in content:
            head, _, tail = content.partition(MEMORY_OPEN)
            inner = tail.split("</untrusted_memory>", 1)[0]
            rest = tail.split("</untrusted_memory>", 1)[-1]
            request = rest.split(REQUEST_MARKER, 1)[-1] if REQUEST_MARKER in rest else rest
            if inner.strip():
                totals["memoria y RAG"] = totals.get("memoria y RAG", 0) + len(inner)
            totals["petición actual"] = totals.get("petición actual", 0) + max(
                0, len(request.strip()) + len(head.strip())
            )
            continue
        totals[label] = totals.get(label, 0) + len(content)

    sections = [
        {
            "parte": _LABELS.get(label, label),
            "caracteres": chars,
            "tokens_est": estimate_tokens(" " * chars) if chars else 0,
        }
        for label, chars in sorted(totals.items(), key=lambda item: item[1], reverse=True)
        if chars > 0
    ]
    characters = sum(int(item["caracteres"]) for item in sections)
    tokens = sum(int(item["tokens_est"]) for item in sections)
    window = max(0, int(context_window or 0))
    usable = max(0, window - max(0, int(reserve_tokens)))
    return {
        "status": "success",
        "secciones": sections,
        "caracteres": characters,
        "tokens_estimados": tokens,
        "ventana": window,
        "presupuesto_entrada": usable,
        "uso_ratio": round(tokens / usable, 3) if usable else 0.0,
        "sobran": max(0, usable - tokens),
    }
