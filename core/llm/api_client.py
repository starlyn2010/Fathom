"""Cloud LLM clients (Gemini, Groq, Anthropic and OpenAI-compatible) with free-tier-friendly defaults.

Keys come from `.env` (only `NOVA_*` keys) or from the process environment.
They never enter config.yaml, traces or logs, and every error is redacted
before it reaches the agent loop.

The harness keeps the same request shape for every backend: a list of
system/user/assistant messages in, an `LLMResult` out. No silent fallbacks.
"""

from __future__ import annotations

import os
import random
import threading
import time
from collections import deque
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from core.llm.images import ImageError, data_url
from core.llm.types import LLMResult, LLMUnavailable
from core.security.env_loader import read_nova_env
from core.security.redact import redact_secrets
from core.security.tls import certificate_problem

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GROQ_BASE = "https://api.groq.com/openai/v1"
ANTHROPIC_BASE = "https://api.anthropic.com/v1"

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "label": "Gemini",
        "base_url": GEMINI_BASE,
        "default_model": "gemini-2.5-flash",
        "key_env": "NOVA_GEMINI_API_KEY",
        "alt_env": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "default_tpm": 0,
    },
    "groq": {
        "label": "Groq",
        "base_url": GROQ_BASE,
        "default_model": "qwen/qwen3.8-27b",
        "key_env": "NOVA_GROQ_API_KEY",
        "alt_env": ("GROQ_API_KEY",),
        # Free tier for these chat models is 8000 tokens/minute.
        "default_tpm": 8000,
    },
    # Claude Code's native provider uses the Messages API, not /chat/completions.
    "anthropic": {
        "label": "Anthropic",
        "base_url": ANTHROPIC_BASE,
        "default_model": "claude-sonnet-4-5",
        "key_env": "NOVA_ANTHROPIC_API_KEY",
        "alt_env": ("ANTHROPIC_API_KEY",),
        "default_tpm": 0,
    },
    # Any /chat/completions endpoint: OpenRouter, DeepSeek, xAI, LM Studio, vLLM...
    # The model has no safe default, so llm.api_model is required.
    "openai": {
        "label": "API compatible con OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "",
        "key_env": "NOVA_OPENAI_API_KEY",
        "alt_env": ("OPENAI_API_KEY",),
        "default_tpm": 0,
    },
}

CLOUD_BACKENDS = frozenset(PROVIDERS)
_ALIASES = {
    "google": "gemini",
    "google-gemini": "gemini",
    "google_gemini": "gemini",
    "claude": "anthropic",
    "anthropic-claude": "anthropic",
    "openai-compatible": "openai",
    "openai_compatible": "openai",
    "compatible": "openai",
    "openrouter": "openai",
    "custom": "openai",
}
MAX_ERROR_CHARS = 300
_TURN_SEPARATOR = "\n\n"


def normalize_provider(value: str) -> str:
    name = str(value or "").strip().lower()
    name = _ALIASES.get(name, name)
    return name if name in PROVIDERS else ""


def provider_spec(provider: str) -> Dict[str, Any]:
    name = normalize_provider(provider)
    if not name:
        raise LLMUnavailable(
            f"Proveedor API desconocido: {provider!r}. Usa 'gemini', 'groq', 'anthropic' u 'openai'."
        )
    return {"name": name, **PROVIDERS[name]}


def resolve_api_key(
    provider: str,
    project_root: str = "",
    env: Optional[Dict[str, str]] = None,
    key_env: str = "",
) -> str:
    """Return the key for `provider`, preferring `.env` over the environment.

    `.env` is read privately by `read_nova_env`, so the value is never exported
    to child processes. The key is validated but never echoed.
    """
    spec = provider_spec(provider)
    sources: List[Dict[str, str]] = []
    if project_root:
        sources.append(read_nova_env(project_root))
    sources.append(os.environ if env is None else env)

    names = ([key_env] if key_env else []) + [spec["key_env"], *spec["alt_env"]]
    for name in names:
        for source in sources:
            value = str((source or {}).get(name) or "").strip()
            if not value:
                continue
            if len(value) < 8 or any(char.isspace() for char in value):
                raise LLMUnavailable(
                    f"La clave de {spec['label']} en {name} no tiene un formato válido. "
                    "Revísala en .env (no se muestra por seguridad)."
                )
            return value

    raise LLMUnavailable(
        f"Falta la clave de {spec['label']}. Añade {key_env or spec['key_env']}=... "
        "a .env (nunca a config.yaml)."
    )


def _requests():
    try:
        import requests
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise LLMUnavailable(
            "El backend API requiere 'requests' (pip install requests)."
        ) from exc
    return requests


class _Throttle:
    """Minimum spacing plus a rolling one-minute token budget.

    Lock-guarded and slot-reserving: overlapped calls (parallel subagents on a
    cloud backend) must not read the same `_last_start` and skip the spacing the
    provider asked for.
    """

    WINDOW_SECONDS = 60.0

    def __init__(self, min_interval: float, max_tokens_per_minute: int = 0):
        self.min_interval = max(0.0, float(min_interval or 0.0))
        self.token_limit = max(0, int(max_tokens_per_minute or 0))
        self._last_start = 0.0
        self._recent: deque = deque()
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        while self._recent and now - self._recent[0][0] >= self.WINDOW_SECONDS:
            self._recent.popleft()

    def _budget_delay(self, estimated_tokens: int, now: float) -> float:
        used = sum(tokens for _, tokens in self._recent)
        if used + estimated_tokens <= self.token_limit:
            return 0.0
        need = used + estimated_tokens - self.token_limit
        freed = 0
        for started_at, tokens in self._recent:
            freed += tokens
            if freed >= need:
                return started_at + self.WINDOW_SECONDS - now + 0.5
        return self.WINDOW_SECONDS + 0.5

    def wait(self, estimated_tokens: int = 0) -> float:
        with self._lock:
            now = time.monotonic()
            delay = 0.0
            if self.min_interval > 0:
                delay = self._last_start + self.min_interval - now
            if self.token_limit > 0 and 0 < estimated_tokens <= self.token_limit:
                self._purge(now)
                delay = max(delay, self._budget_delay(estimated_tokens, now))
            delay = max(0.0, delay)
            if self.min_interval > 0 or delay > 0:
                self._last_start = now + delay
        if delay > 0:
            time.sleep(min(delay, self.WINDOW_SECONDS + 1.0))
            return delay
        return 0.0

    def mark(self) -> None:
        with self._lock:
            self._last_start = max(self._last_start, time.monotonic())

    def record(self, tokens: int) -> None:
        if self.token_limit <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._purge(now)
            self._recent.append((now, max(0, int(tokens))))


IMAGE_TOKEN_ESTIMATE = 1024

# Reintento transitorio, al estilo de Codex y Claude Code: pocos intentos, espera corta y
# siempre con tope de tiempo, porque el turno sigue esperando mientras Nova duerme.
MAX_ATTEMPTS = 4
BACKOFF_BASE = 2.0
BACKOFF_CAP = 20.0
MAX_RETRY_AFTER_SECONDS = 90.0
RETRY_BUDGET_SECONDS = 150.0
TRANSIENT_STATUS = frozenset({500, 502, 503, 504, 520, 521, 522, 524, 529})
# Nombres que `requests` pone en sus excepciones de transporte. Lo que no está aquí es un
# error de configuración (URL inválida, clave mal formada) y no gana un segundo intento.
TRANSPORT_HICCUPS = frozenset(
    {
        "Timeout",
        "ReadTimeout",
        "ConnectTimeout",
        "ConnectionError",
        "ProtocolError",
        "ChunkedEncodingError",
        "RemoteDisconnected",
    }
)


def _estimate_tokens(
    messages: List[Dict[str, Any]],
    max_tokens: int,
    images: Optional[List[Dict[str, str]]] = None,
) -> int:
    chars = sum(len(str(message.get("content") or "")) for message in messages or [])
    # Images are billed by the provider, not by the text length; reserve a
    # conservative flat cost so the throttle does not undercount a request.
    return (
        int(chars / 3.3)
        + int(max_tokens)
        + 64
        + IMAGE_TOKEN_ESTIMATE * len(images or [])
    )


def _retry_after_seconds(response, default: float = 25.0) -> float:
    try:
        value = float((getattr(response, "headers", {}) or {}).get("Retry-After") or default)
    except (TypeError, ValueError):
        value = default
    return max(0.0, value)


class TransientTransport(LLMUnavailable):
    """Corte de conexión o timeout: merece otro intento, a diferencia de un certificado roto."""


def _jitter() -> float:
    # Subagentes en paralelo sobre el mismo proveedor reintentarían todos a la vez sin esto.
    return random.random() * 0.4


def _backoff_seconds(intento: int) -> float:
    return min(BACKOFF_BASE * (2 ** max(0, int(intento) - 1)), BACKOFF_CAP) + _jitter()


def _espera_antes_de_reintentar(response, status: int, intento: int):
    """Segundos a esperar antes del siguiente intento, o None si esto no se reintenta."""
    if status == 429:
        espera = _retry_after_seconds(response) + 1.0
        return espera if espera <= MAX_RETRY_AFTER_SECONDS else None
    if status in TRANSIENT_STATUS:
        # Un proveedor que dice cuánto esperar manda sobre el backoff propio.
        sugerida = _retry_after_seconds(response, default=0.0)
        if 0.0 < sugerida <= BACKOFF_CAP:
            return sugerida
        return _backoff_seconds(intento)
    return None


def _post_with_retry(
    url: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    timeout: float,
    label: str,
    throttle: _Throttle,
    estimated_tokens: int,
):
    """Reintenta lo que se arregla solo (5xx, cortes, 429) sin reintentar lo que no.

    Los 4xx de configuración y los certificados rotos se reportan a la primera: un segundo
    intento solo retrasa el mismo mensaje. El presupuesto de `RETRY_BUDGET_SECONDS` corta
    antes que el tope de intentos para que un turno no se quede minutos colgado.
    """
    intento = 0
    gastado = 0.0
    while True:
        intento += 1
        throttle.wait(estimated_tokens)
        throttle.mark()
        started = time.time()
        try:
            response = _http_post(url, payload, headers, timeout, label)
        except TransientTransport as exc:
            if intento >= MAX_ATTEMPTS or gastado >= RETRY_BUDGET_SECONDS:
                raise LLMUnavailable(
                    f"{exc} Tras {intento} intentos." if intento > 1 else str(exc)
                ) from exc
            espera = _backoff_seconds(intento)
            time.sleep(espera)
            gastado += espera
            continue
        status = int(getattr(response, "status_code", 0) or 0)
        espera = (
            None
            if intento >= MAX_ATTEMPTS or gastado >= RETRY_BUDGET_SECONDS
            else _espera_antes_de_reintentar(response, status, intento)
        )
        if espera is None:
            if intento > 1:
                # Se anota en la respuesta para que el error final cuente los intentos.
                try:
                    setattr(response, "_nova_intentos", intento)
                except Exception:
                    pass
            return response, started
        time.sleep(espera)
        gastado += espera


def _http_post(
    url: str,
    payload: Dict[str, Any],
    headers: Dict[str, str],
    timeout: float,
    label: str,
):
    requests = _requests()
    try:
        return requests.post(url, json=payload, headers=headers, timeout=timeout)
    except Exception as exc:
        name = type(exc).__name__
        if name in {"Timeout", "ReadTimeout", "ConnectTimeout"}:
            raise TransientTransport(f"{label} no respondió en {int(timeout)}s.") from exc
        # El certificado se mira antes que el corte: `requests` mete los fallos TLS dentro de
        # SSLError, que hereda de ConnectionError, y reintentar un certificado roto es ruido.
        aviso = certificate_problem(exc, label)
        if aviso:
            raise LLMUnavailable(aviso) from exc
        detail = redact_secrets(str(exc))[:MAX_ERROR_CHARS]
        if name in TRANSPORT_HICCUPS:
            raise TransientTransport(f"No se pudo conectar con {label}: {detail}") from exc
        raise LLMUnavailable(f"No se pudo conectar con {label}: {detail}") from exc



def _response_json(response, label: str) -> Dict[str, Any]:
    try:
        data = response.json()
    except Exception:
        data = None
    if not isinstance(data, dict):
        snippet = redact_secrets(str(getattr(response, "text", "") or ""))[:MAX_ERROR_CHARS]
        raise LLMUnavailable(f"{label} devolvió una respuesta ilegible. {snippet}".strip())
    return data


def _error_detail(response) -> str:
    detail = ""
    try:
        data = response.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        detail = str(error.get("message") or data.get("message") or "")
    if not detail:
        detail = str(getattr(response, "text", "") or "")
    return redact_secrets(detail)[:MAX_ERROR_CHARS]


def _check_status(response, label: str, model: str) -> None:
    status = int(getattr(response, "status_code", 0) or 0)
    if status < 400:
        return
    detail = _error_detail(response)
    intentos = int(getattr(response, "_nova_intentos", 1) or 1)
    tras = f" Tras {intentos} intentos." if intentos > 1 else ""
    if status in (401, 403):
        raise LLMUnavailable(
            f"{label} rechazó la clave (HTTP {status}). Revisa la clave en .env y que "
            f"la API esté habilitada. {detail}".strip()
        )
    if status == 429:
        retry = ""
        try:
            retry = str((getattr(response, "headers", {}) or {}).get("Retry-After") or "")
        except Exception:
            retry = ""
        suffix = f" Espera {retry}s antes de reintentar." if retry else " Espera un minuto antes de reintentar."
        raise LLMUnavailable(
            f"{label} alcanzó el límite del plan gratuito (HTTP 429).{suffix}{tras}"
        )
    if status == 404:
        raise LLMUnavailable(
            f"{label} no encontró el modelo '{model}' (HTTP 404). Cambia llm.api_model. {detail}".strip()
        )
    if status == 400:
        raise LLMUnavailable(f"{label} rechazó la petición (HTTP 400). {detail}".strip())
    raise LLMUnavailable(f"{label} falló (HTTP {status}).{tras} {detail}".strip())


def _clean_messages(
    messages: List[Dict[str, Any]], images: Optional[List[Dict[str, str]]] = None
) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for message in messages or []:
        role = str(message.get("role") or "user").strip().lower()
        content = str(message.get("content") or "")
        if not content.strip():
            continue
        cleaned.append({"role": role, "content": content})
    if not cleaned:
        raise LLMUnavailable("No hay mensajes que enviar al modelo.")
    if images:
        target = next((m for m in reversed(cleaned) if m["role"] == "user"), None)
        if target is None:
            raise LLMUnavailable("No hay mensaje de usuario al que adjuntar la imagen.")
        parts: List[Dict[str, Any]] = [{"type": "text", "text": target["content"]}]
        for image in images:
            try:
                url = data_url(image)
            except ImageError as exc:
                raise LLMUnavailable(str(exc)) from exc
            parts.append({"type": "image_url", "image_url": {"url": url}})
        target["content"] = parts
    return cleaned


def _is_loopback_url(url: str) -> bool:
    try:
        host = str(urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "::1", "localhost"}


def uses_local_server(base_url: str) -> bool:
    """Verdadero si la base apunta a un servidor del propio equipo.

    Ahí no hay clave que poner: `llama-server`, LM Studio o vLLM locales atienden sin
    credencial, y exigir una obligaría a escribir texto falso en `.env`.
    """
    return _is_loopback_url(str(base_url or ""))


def _https_base(base_url: str, default: str, label: str) -> str:
    value = str(base_url or default).strip().rstrip("/")
    if value.startswith("https://"):
        return value
    if value.startswith("http://") and _is_loopback_url(value):
        return value
    raise LLMUnavailable(
        f"La URL de {label} debe usar https; http solo se acepta en loopback "
        "(LM Studio, vLLM local) para no exponer la clave."
    )


def _gemini_payload(
    messages: List[Dict[str, str]],
    max_tokens: int,
    temperature: float,
    images: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    system_parts: List[str] = []
    contents: List[Dict[str, Any]] = []
    for message in _clean_messages(messages):
        role = message["role"]
        text = message["content"]
        if role == "system":
            system_parts.append(text)
            continue
        gemini_role = "model" if role == "assistant" else "user"
        if contents and contents[-1]["role"] == gemini_role:
            contents[-1]["parts"].append({"text": text})
        else:
            contents.append({"role": gemini_role, "parts": [{"text": text}]})
    if not contents:
        raise LLMUnavailable("Faltan mensajes de usuario para Gemini.")
    if images:
        target = next((c for c in reversed(contents) if c["role"] == "user"), None)
        if target is None:
            raise LLMUnavailable("No hay mensaje de usuario al que adjuntar la imagen.")
        for image in images:
            mime = str((image or {}).get("mime") or "").strip()
            data = str((image or {}).get("data") or "").strip()
            if not mime or not data:
                raise LLMUnavailable("Imagen adjunta inválida.")
            target["parts"].append({"inline_data": {"mime_type": mime, "data": data}})
    payload: Dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": float(temperature),
            "maxOutputTokens": int(max_tokens),
        },
    }
    if system_parts:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
    return payload


def _anthropic_payload(
    messages: List[Dict[str, Any]],
    max_tokens: int,
    temperature: float,
    images: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Translate the harness messages into the Messages API shape.

    Anthropic keeps the system prompt out of `messages` and only accepts
    alternating user/assistant turns, so same-role neighbours are merged.
    """
    system_parts: List[str] = []
    turns: List[Dict[str, Any]] = []
    for message in _clean_messages(messages):
        role = message["role"]
        text = message["content"]
        if role == "system":
            system_parts.append(text)
            continue
        anthropic_role = "assistant" if role == "assistant" else "user"
        if turns and turns[-1]["role"] == anthropic_role:
            turns[-1]["content"] = f"{turns[-1]['content']}{_TURN_SEPARATOR}{text}"
        else:
            turns.append({"role": anthropic_role, "content": text})
    if not turns:
        raise LLMUnavailable("Faltan mensajes de usuario para Anthropic.")
    if images:
        target = next((t for t in reversed(turns) if t["role"] == "user"), None)
        if target is None:
            raise LLMUnavailable("No hay mensaje de usuario al que adjuntar la imagen.")
        blocks: List[Dict[str, Any]] = [{"type": "text", "text": str(target["content"])}]
        for image in images:
            mime = str((image or {}).get("mime") or "").strip()
            data = str((image or {}).get("data") or "").strip()
            if not mime or not data:
                raise LLMUnavailable("Imagen adjunta inválida.")
            blocks.append(
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
            )
        target["content"] = blocks
    payload: Dict[str, Any] = {
        "messages": turns,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
    }
    if system_parts:
        payload["system"] = _TURN_SEPARATOR.join(system_parts)
    return payload


def _usage(data: Dict[str, Any]) -> Dict[str, int]:
    usage = data.get("usageMetadata") or data.get("usage") or {}
    return {
        "prompt": int(
            usage.get("promptTokenCount")
            or usage.get("prompt_tokens")
            or usage.get("input_tokens")
            or 0
        ),
        "completion": int(
            usage.get("candidatesTokenCount")
            or usage.get("completion_tokens")
            or usage.get("output_tokens")
            or 0
        ),
    }


class GeminiClient:
    provider = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "",
        base_url: str = "",
        timeout: float = 60,
        max_tokens: int = 1024,
        min_interval: float = 4.0,
        context_window: int = 16384,
        max_tokens_per_minute: int = 0,
    ):
        spec = provider_spec(self.provider)
        if not str(api_key or "").strip():
            raise LLMUnavailable(f"Falta la clave de {spec['label']}.")
        self.api_key = str(api_key).strip()
        self.model = str(model or spec["default_model"]).strip()
        if self.model.startswith("models/"):
            self.model = self.model[len("models/"):]
        self.base_url = _https_base(base_url, spec["base_url"], spec["label"])
        self.timeout = float(timeout)
        self.max_tokens = int(max_tokens)
        self.context_window = int(context_window)
        self._throttle = _Throttle(
            min_interval, max_tokens_per_minute or int(spec.get("default_tpm") or 0)
        )

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
        model: Optional[str] = None,
        images: Optional[List[Dict[str, str]]] = None,
    ) -> LLMResult:
        model_name = str(model or self.model)
        if model_name.startswith("models/"):
            model_name = model_name[len("models/"):]
        output_budget = int(max_tokens or self.max_tokens)
        payload = _gemini_payload(messages, output_budget, float(temperature), images)
        url = f"{self.base_url}/models/{quote(model_name, safe='')}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        estimate = _estimate_tokens(messages, output_budget, images)

        response, started = _post_with_retry(
            url,
            payload,
            headers,
            float(timeout or self.timeout),
            "Gemini",
            self._throttle,
            estimate,
        )
        _check_status(response, "Gemini", model_name)
        data = _response_json(response, "Gemini")
        usage = _usage(data)
        self._throttle.record(usage["prompt"] + usage["completion"] or estimate)

        candidates = data.get("candidates") or []
        if not candidates:
            reason = str((data.get("promptFeedback") or {}).get("blockReason") or "")
            if reason:
                raise LLMUnavailable(f"Gemini bloqueó la petición ({reason}).")
            raise LLMUnavailable("Gemini no devolvió candidatos.")
        candidate = candidates[0] if isinstance(candidates[0], dict) else {}
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(
            str(part.get("text") or "")
            for part in parts
            if isinstance(part, dict)
        )
        finish = str(candidate.get("finishReason") or "")
        if not text and finish in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"}:
            raise LLMUnavailable(f"Gemini detuvo la respuesta por política ({finish}).")

        return LLMResult(
            text=text,
            prompt_tokens=usage["prompt"],
            completion_tokens=usage["completion"] or max(0, len(text) // 4),
            duration=round(time.time() - started, 3),
            backend=self.provider,
            meta={"model": model_name, "finish_reason": finish},
        )


class OpenAICompatibleClient:
    provider = "openai"

    def __init__(
        self,
        api_key: str,
        model: str = "",
        base_url: str = "",
        timeout: float = 60,
        max_tokens: int = 1024,
        min_interval: float = 4.0,
        context_window: int = 16384,
        max_tokens_per_minute: int = 0,
    ):
        spec = provider_spec(self.provider)
        self.label = str(spec["label"])
        self.base_url = _https_base(base_url, spec["base_url"], self.label)
        # Un servidor en 127.0.0.1 (llama.cpp, LM Studio, vLLM) no tiene clave: pedir una
        # obligaría a meter texto falso en .env, que es justo lo que las reglas prohíben.
        self.es_local = _is_loopback_url(self.base_url)
        self.api_key = str(api_key or "").strip()
        if not self.api_key and not self.es_local:
            raise LLMUnavailable(f"Falta la clave de {self.label}.")
        self.model = str(model or spec["default_model"]).strip()
        if not self.model:
            raise LLMUnavailable(
                f"Falta el modelo para {self.label}. Fija llm.api_model "
                "(por ejemplo deepseek-chat u openrouter/auto)."
            )
        self.timeout = float(timeout)
        self.max_tokens = int(max_tokens)
        self.context_window = int(context_window)
        limite = int(
            max_tokens_per_minute or (0 if self.es_local else spec.get("default_tpm") or 0)
        )
        self._throttle = _Throttle(min_interval, limite)

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
        model: Optional[str] = None,
        images: Optional[List[Dict[str, str]]] = None,
    ) -> LLMResult:
        model_name = str(model or self.model)
        cleaned = _clean_messages(messages, images)
        output_budget = int(max_tokens or self.max_tokens)
        payload = {
            "model": model_name,
            "messages": cleaned,
            "temperature": float(temperature),
            "max_tokens": output_budget,
            "stream": False,
        }
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        estimate = _estimate_tokens(messages, output_budget, images)

        response, started = _post_with_retry(
            url,
            payload,
            headers,
            float(timeout or self.timeout),
            self.label,
            self._throttle,
            estimate,
        )
        _check_status(response, self.label, model_name)
        data = _response_json(response, self.label)
        usage = _usage(data)
        self._throttle.record(usage["prompt"] + usage["completion"] or estimate)

        choices = data.get("choices") or []
        if not choices:
            raise LLMUnavailable(f"{self.label} no devolvió respuestas.")
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        text = str(message.get("content") or "")
        finish = str(choice.get("finish_reason") or "")
        return LLMResult(
            text=text,
            prompt_tokens=usage["prompt"],
            completion_tokens=usage["completion"] or max(0, len(text) // 4),
            duration=round(time.time() - started, 3),
            backend=self.provider,
            meta={"model": model_name, "finish_reason": finish},
        )


class AnthropicClient:
    """Claude through the Messages API (the provider Claude Code itself uses)."""

    provider = "anthropic"
    VERSION = "2023-06-01"

    def __init__(
        self,
        api_key: str,
        model: str = "",
        base_url: str = "",
        timeout: float = 60,
        max_tokens: int = 1024,
        min_interval: float = 4.0,
        context_window: int = 16384,
        max_tokens_per_minute: int = 0,
    ):
        spec = provider_spec(self.provider)
        self.label = str(spec["label"])
        if not str(api_key or "").strip():
            raise LLMUnavailable(f"Falta la clave de {self.label}.")
        self.api_key = str(api_key).strip()
        self.model = str(model or spec["default_model"]).strip()
        self.base_url = _https_base(base_url, spec["base_url"], self.label)
        self.timeout = float(timeout)
        self.max_tokens = int(max_tokens)
        self.context_window = int(context_window)
        self._throttle = _Throttle(
            min_interval, max_tokens_per_minute or int(spec.get("default_tpm") or 0)
        )

    def chat(
        self,
        messages: List[Dict[str, Any]],
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
        model: Optional[str] = None,
        images: Optional[List[Dict[str, str]]] = None,
    ) -> LLMResult:
        model_name = str(model or self.model)
        output_budget = int(max_tokens or self.max_tokens)
        payload = _anthropic_payload(messages, output_budget, float(temperature), images)
        payload["model"] = model_name
        url = f"{self.base_url}/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": self.VERSION,
        }
        estimate = _estimate_tokens(messages, output_budget, images)

        response, started = _post_with_retry(
            url,
            payload,
            headers,
            float(timeout or self.timeout),
            self.label,
            self._throttle,
            estimate,
        )
        _check_status(response, self.label, model_name)
        data = _response_json(response, self.label)
        usage = _usage(data)
        self._throttle.record(usage["prompt"] + usage["completion"] or estimate)

        blocks = data.get("content") or []
        if isinstance(blocks, str):
            text = blocks
        else:
            text = "".join(
                str(block.get("text") or "")
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            )
        stop = str(data.get("stop_reason") or "")
        if not text and stop in {"refusal", "pause_turn"}:
            raise LLMUnavailable(f"Anthropic detuvo la respuesta ({stop}).")
        return LLMResult(
            text=text,
            prompt_tokens=usage["prompt"],
            completion_tokens=usage["completion"] or max(0, len(text) // 4),
            duration=round(time.time() - started, 3),
            backend=self.provider,
            meta={"model": model_name, "finish_reason": stop},
        )


class GroqClient(OpenAICompatibleClient):
    provider = "groq"


def build_api_client(
    provider: str,
    api_key: str,
    model: str = "",
    base_url: str = "",
    timeout: float = 60,
    max_tokens: int = 1024,
    min_interval: float = 4.0,
    context_window: int = 16384,
    max_tokens_per_minute: int = 0,
):
    name = normalize_provider(provider)
    if name == "gemini":
        return GeminiClient(
            api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            max_tokens=max_tokens,
            min_interval=min_interval,
            context_window=context_window,
            max_tokens_per_minute=max_tokens_per_minute,
        )
    if name == "groq":
        return GroqClient(
            api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            max_tokens=max_tokens,
            min_interval=min_interval,
            context_window=context_window,
            max_tokens_per_minute=max_tokens_per_minute,
        )
    if name == "anthropic":
        return AnthropicClient(
            api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            max_tokens=max_tokens,
            min_interval=min_interval,
            context_window=context_window,
            max_tokens_per_minute=max_tokens_per_minute,
        )
    if name == "openai":
        return OpenAICompatibleClient(
            api_key,
            model=model,
            base_url=base_url,
            timeout=timeout,
            max_tokens=max_tokens,
            min_interval=min_interval,
            context_window=context_window,
            max_tokens_per_minute=max_tokens_per_minute,
        )
    raise LLMUnavailable(
        f"Proveedor API desconocido: {provider!r}. Usa 'gemini', 'groq', 'anthropic' u 'openai'."
    )
