"""Read `.env` without exporting it to the process environment.

Anything placed in `os.environ` is inherited by every child process (commands,
connectors, MCP servers), so Nova never loads `.env` globally. This module
returns a private mapping containing only `NOVA_*` keys, which are the ones
connectors opt into via `NOVA_<NAME>_<KEY>`.
"""

from __future__ import annotations

import os
import re
from typing import Dict

NOVA_PREFIX = "NOVA_"
_KEY_RE = re.compile(r"^NOVA_[A-Za-z0-9_]{1,96}$")
MAX_BYTES = 256_000


def parse_env_text(text: str) -> Dict[str, str]:
    """Parse KEY=VALUE lines, keeping only Nova-namespaced keys."""
    values: Dict[str, str] = {}
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not _KEY_RE.match(key):
            continue
        values[key] = value.strip().strip('"').strip("'")
    return values


def read_nova_env(project_root: str) -> Dict[str, str]:
    """Return the `NOVA_*` entries of `<project_root>/.env` (empty on any error)."""
    path = os.path.join(os.path.realpath(os.path.abspath(str(project_root))), ".env")
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
            return {}
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return parse_env_text(handle.read())
    except OSError:
        return {}
