"""LLM integration: local GGUF first, Ollama optional. No silent mocks."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from core.config import (
    Settings,
    effective_context_window,
    load_settings,
    uses_cloud_api,
)
from core.llm.api_client import (
    build_api_client,
    normalize_provider,
    provider_spec,
    resolve_api_key,
    uses_local_server,
)
from core.llm.embedded_engine import EmbeddedInferenceEngine
from core.llm.ollama_client import OllamaClient
from core.llm.types import LLMResult, LLMUnavailable
from core.memory.dynamic_memory import DynamicMemory


class NovaIntegrator:
    """Single entry point for inference.

    The harness must fail loudly when no backend is available: returning a
    synthetic answer from a dataset is worse than returning an error.
    """

    def __init__(self, settings: Optional[Settings] = None, config_path: str = "config.yaml"):
        self.settings = settings or load_settings(config_path=config_path)
        llm = self.settings.llm
        model_path = llm.model_path
        if model_path and not os.path.isabs(model_path):
            model_path = os.path.join(self.settings.base_path, model_path)

        self.embedded = EmbeddedInferenceEngine(
            model_path=model_path or None,
            n_ctx=llm.context_window,
            n_threads=llm.n_threads,
            n_batch=llm.n_batch,
            n_gpu_layers=llm.n_gpu_layers,
        )
        self.embedded.set_context_window(llm.context_window)
        self.ollama = OllamaClient(
            host=llm.host,
            model=llm.model,
            request_timeout=llm.request_timeout_sec,
            context_window=llm.context_window,
        )
        self.context_window = effective_context_window(llm)
        self.dynamic_memory = DynamicMemory(
            token_limit=self.context_window,
            preserve_recent_turns=4,
            summary_soft_limit=max(256, min(600, self.context_window // 4)),
        )
        self._api_client = None
        self.system_prompt = (
            "Eres Nova, un agente local en Windows. Responde en español, breve y directo. "
            "No inventes resultados."
        )

    @property
    def backend(self) -> str:
        return self.settings.llm.backend

    def _resolve_provider(self) -> str:
        llm = self.settings.llm
        explicit = normalize_provider(llm.api_provider)
        if explicit:
            return explicit
        backend = str(llm.backend or "").lower()
        if backend in {"gemini", "groq", "anthropic", "openai"}:
            return backend
        if backend == "api":
            errors = []
            for candidate in ("gemini", "groq", "openai", "anthropic"):
                try:
                    resolve_api_key(candidate, self.settings.base_path)
                    return candidate
                except LLMUnavailable as exc:
                    errors.append(str(exc))
            raise LLMUnavailable(
                "Backend 'api' sin clave. Añade NOVA_GEMINI_API_KEY, NOVA_GROQ_API_KEY, "
                f"NOVA_OPENAI_API_KEY o NOVA_ANTHROPIC_API_KEY a .env, o fija "
                f"llm.api.api_provider. {' '.join(errors)}"
            )
        raise LLMUnavailable(
            f"El backend '{llm.backend}' no es una API en la nube. "
            "Usa gemini, groq, anthropic, openai o api."
        )

    def _get_api_client(self):
        if self._api_client is not None:
            return self._api_client
        llm = self.settings.llm
        provider = self._resolve_provider()
        api_key = (
            ""
            if uses_local_server(llm.api_base_url)
            else resolve_api_key(provider, self.settings.base_path, key_env=llm.api_key_env)
        )
        self._api_client = build_api_client(
            provider,
            api_key,
            model=llm.api_model,
            base_url=llm.api_base_url,
            timeout=llm.api_timeout_sec,
            max_tokens=llm.api_max_tokens,
            min_interval=llm.api_min_interval_sec,
            context_window=self.context_window,
            max_tokens_per_minute=llm.api_max_tokens_per_minute,
        )
        return self._api_client

    def api_status(self) -> Dict[str, Any]:
        """Describe the cloud backend without ever returning the key."""
        llm = self.settings.llm
        if not uses_cloud_api(llm.backend):
            return {"enabled": False, "provider": "", "model": "", "configured": False, "key_env": ""}
        try:
            provider = self._resolve_provider()
            spec = provider_spec(provider)
            local = uses_local_server(llm.api_base_url)
            try:
                if local:
                    configured = True
                else:
                    resolve_api_key(provider, self.settings.base_path, key_env=llm.api_key_env)
                    configured = True
            except LLMUnavailable:
                configured = False
            return {
                "enabled": True,
                "provider": provider,
                "model": llm.api_model or spec["default_model"],
                "configured": configured,
                "local": local,
                "key_env": "" if local else (llm.api_key_env or spec["key_env"]),
            }
        except LLMUnavailable as exc:
            return {
                "enabled": True,
                "provider": "",
                "model": "",
                "configured": False,
                "key_env": "",
                "error": str(exc),
            }

    def maybe_unload_idle(self, seconds: float = 300.0) -> bool:
        """Release the GGUF after an idle period (no-op while generating)."""
        return bool(self.embedded.unload_model(seconds))

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        timeout: Optional[float] = None,
        images: Optional[List[Dict[str, str]]] = None,
    ) -> LLMResult:
        llm = self.settings.llm
        max_tokens = int(max_tokens or llm.max_tokens)
        temperature = llm.temperature if temperature is None else temperature

        if uses_cloud_api(llm.backend):
            call_kwargs: Dict[str, Any] = {}
            if images:
                call_kwargs["images"] = images
            return self._get_api_client().chat(
                messages,
                max_tokens=llm.api_max_tokens,
                temperature=temperature,
                timeout=timeout or llm.api_timeout_sec,
                **call_kwargs,
            )

        if images:
            raise LLMUnavailable(
                "El backend local no procesa imágenes (falta un proyector multimodal). "
                "Usa un backend de visión en la nube o quita --image."
            )

        if llm.backend in {"llama_cpp", "local", "auto"} and self.embedded.is_available():
            return self.embedded.chat(
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                timeout=timeout,
            )
        if llm.backend == "llama_cpp":
            raise LLMUnavailable(
                "No se encontró el modelo GGUF. Coloca un .gguf en models/ "
                "o configura llm.model_path en config.yaml."
            )
        return self.ollama.chat(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=timeout,
        )

    def process(
        self,
        original_request: str,
        engine_outputs: Optional[Dict[str, Any]] = None,
        engine_name: str = "general",
        model_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Single-shot call kept for diagnostic scripts (no tool loop)."""
        observations = (engine_outputs or {}).get("observations") or []
        if observations:
            last = observations[-1].get("observation", {})
            for key, label in (("solution", "Resultado"), ("output", "Salida"), ("content", "Contenido"), ("message", "Resultado")):
                if last.get(key):
                    return {
                        "text": f"{label}:\n{str(last[key])[:1500]}",
                        "thinking": "",
                        "duration": 0,
                        "context": [],
                        "meta": {"backend": "observation"},
                    }

        messages: List[Dict[str, str]] = [{"role": "system", "content": self.system_prompt}]
        messages.extend(self.dynamic_memory.snapshot())
        messages.append({"role": "user", "content": original_request[:4000]})
        self.dynamic_memory.add_turn("user", original_request[:1500])
        try:
            result = self.chat(messages)
        except LLMUnavailable as exc:
            return {
                "text": f"No hay modelo disponible: {exc}",
                "thinking": "",
                "duration": 0,
                "context": [],
                "meta": {"backend": "unavailable"},
            }
        self.dynamic_memory.add_turn("assistant", result.text[:1500])
        return {
            "text": result.text,
            "thinking": "",
            "duration": result.duration,
            "context": [],
            "meta": {"backend": result.backend, "engine": engine_name},
        }
