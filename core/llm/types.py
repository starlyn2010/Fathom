"""Shared LLM types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class LLMUnavailable(RuntimeError):
    """Raised when no local or remote backend can serve inference."""


@dataclass
class LLMResult:
    text: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration: float = 0.0
    backend: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    aborted: bool = False
    meta: Optional[Dict[str, Any]] = None
