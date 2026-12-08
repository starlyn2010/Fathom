"""Minimal Ollama HTTP client (optional backend)."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from core.llm.types import LLMResult, LLMUnavailable


def _requests():
    try:
        import requests
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise LLMUnavailable(
            "El backend Ollama requiere 'requests' (pip install requests). "
            "También puedes usar el modelo GGUF local."
        ) from exc
    return requests


class OllamaClient:
    def __init__(
        self,
        host: str = "http://localhost:11434",
        model: str = "qwen2.5-coder",
        request_timeout: int = 120,
        context_window: int = 2048,
    ):
        self.host = host.rstrip("/")
        self.model = model
        self.request_timeout = request_timeout
        self.context_window = context_window

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 512,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
        model: Optional[str] = None,
    ) -> LLMResult:
        payload = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": self.context_window,
            },
        }
        started = time.time()
        requests = _requests()
        try:
            response = requests.post(
                f"{self.host}/api/chat",
                json=payload,
                timeout=timeout or self.request_timeout,
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.ConnectionError as exc:
            raise LLMUnavailable(
                f"No se pudo conectar con Ollama en {self.host}. Inicia Ollama o usa el motor GGUF local."
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise LLMUnavailable(f"Ollama no respondió en {timeout or self.request_timeout}s.") from exc
        except Exception as exc:
            raise LLMUnavailable(f"Error de Ollama: {exc}") from exc

        message = data.get("message", {}) or {}
        tool_calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function", {}) if isinstance(call, dict) else {}
            tool_calls.append(
                {"name": function.get("name"), "arguments": function.get("arguments") or {}}
            )
        return LLMResult(
            text=message.get("content", "") or "",
            prompt_tokens=int(data.get("prompt_eval_count", 0) or 0),
            completion_tokens=int(data.get("eval_count", 0) or 0),
            duration=round(time.time() - started, 3),
            backend="ollama",
            tool_calls=tool_calls,
        )

    def generate(self, prompt: str, system: str = "", model: Optional[str] = None, stream: bool = False) -> Dict[str, Any]:
        _ = stream
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        try:
            result = self.chat(messages, model=model)
        except LLMUnavailable as exc:
            return {"error": str(exc), "response": ""}
        return {"response": result.text, "done": True}
