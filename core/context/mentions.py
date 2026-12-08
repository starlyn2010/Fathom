"""``@ruta`` mentions in a normal prompt (not a slash command).

A small model often fumbles tool arguments; typing ``@src/app.py`` hands it the
content directly. Expansion is forgiving: tokens that do not resolve to a
readable, non-secret file inside the workspace stay literal, so ``@usuario`` or
an e-mail is never mangled and the user sees exactly what was ignored.
"""

from __future__ import annotations

import os
import re
from typing import Optional

from core.security.policy import PolicyError

MAX_MENTIONS = 3
MAX_MENTION_CHARS = 6000
MAX_TOTAL_CHARS = 10000
MENTION_RE = re.compile(r'@"([^"\n]+)"|@([^\s<>"\']+)')


def _load(path: str, limit: int) -> Optional[str]:
    try:
        with open(path, "rb") as handle:
            if b"\x00" in handle.read(4096):
                return None
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit + 1)
    except OSError:
        return None


def expand_mentions(
    text: str,
    policy,
    *,
    max_mentions: int = MAX_MENTIONS,
    max_chars: int = MAX_MENTION_CHARS,
    max_total: int = MAX_TOTAL_CHARS,
) -> str:
    raw = str(text or "")
    if policy is None or "@" not in raw:
        return raw
    expanded = 0
    budget = int(max_total)

    def replace(match: "re.Match[str]") -> str:
        nonlocal expanded, budget
        target = (match.group(1) or match.group(2) or "").strip()
        if not target or expanded >= max_mentions or budget <= 0:
            return match.group(0)
        try:
            path = policy.resolve_path(target, for_write=False)
        except (PolicyError, OSError, ValueError):
            return match.group(0)
        if policy.is_secret_path(path) or not policy._inside_root(path):
            return match.group(0)
        if not os.path.isfile(path):
            return match.group(0)
        limit = min(max_chars, budget)
        content = _load(path, limit)
        if content is None:
            return match.group(0)
        clipped = len(content) > limit
        body = content[:limit]
        budget -= len(body)
        expanded += 1
        note = "\n[recortado: usa read_file para ver el resto]" if clipped else ""
        body = body.replace("</untrusted_file>", "<\\/untrusted_file>")
        return f'<untrusted_file path="{target}">\n{body}{note}\n</untrusted_file>'

    return MENTION_RE.sub(replace, raw)
