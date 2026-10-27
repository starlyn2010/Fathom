import os
import sys
import yaml
from typing import Dict, Any, Optional

from .ollama_client import OllamaClient
from .embedded_engine import EmbeddedInferenceEngine
from core.memory.dynamic_memory import DynamicMemory


class NovaIntegrator:
    def __init__(self):
        config_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "config.yaml",
        )
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            llm_cfg = config.get("llm", {})
            self.model = llm_cfg.get("chat_model", "local-gguf")
            self.request_timeout = int(llm_cfg.get("timeout", 30))
            self.context_window = int(llm_cfg.get("context_window", 2048))
        except Exception:
            self.model = "local-gguf"
            self.request_timeout = 30
            self.context_window = 2048

        self.test_mode = os.getenv("NOVA_TEST_MODE", "").strip().lower() in {"1", "true", "mock"}

        # Embedded Direct In-Memory Engine (Zero-Ollama)
        self.embedded_engine = EmbeddedInferenceEngine(n_ctx=self.context_window)
        # Fallback to Ollama client only if explicitly desired
        self.client = OllamaClient(default_model=self.model, request_timeout=self.request_timeout)

        self.dynamic_memory = DynamicMemory(token_limit=self.context_window)
        self.system_prompt = (
            "Eres Nova, un asistente IA autonomo local-first de alto rendimiento.\n"
            "Responde de forma concisa, clara, directa y ejecutiva en espanol."
        )

    def _finalize_response(self, text: str, meta: dict = None) -> dict:
        self.dynamic_memory.add_turn("assistant", text)
        res = {"text": text, "context": []}
        if meta:
            res["meta"] = meta
        return res

    def process(
        self,
        original_request: str,
        engine_outputs: dict,
        engine_name: str,
        model_override: str = None,
    ) -> dict:
        self.dynamic_memory.add_turn("user", original_request)

        # 1. Si el motor ya tiene una respuesta observada directa (ReAct Tool)
        if engine_outputs and engine_outputs.get("observations"):
            last_obs = engine_outputs["observations"][-1].get("observation", {})
            if "solution" in last_obs:
                return self._finalize_response(f"Resultado del cálculo: {last_obs['solution']}", meta={"tool": "math"})
            elif "output" in last_obs:
                return self._finalize_response(f"Salida del comando:\n```powershell\n{last_obs['output']}\n```", meta={"tool": "shell"})
            elif "content" in last_obs:
                return self._finalize_response(f"Contenido de {original_request}:\n```\n{last_obs['content'][:500]}\n```", meta={"tool": "file"})
            elif "message" in last_obs:
                return self._finalize_response(last_obs["message"], meta={"tool": "edit"})

        # 2. Inferencia con Motor Embebido Local (GGUF directo en RAM)
        if self.embedded_engine.is_available():
            system = self.system_prompt
            prompt = f"Usuario: {original_request}"
            if engine_outputs.get("context"):
                prompt = f"Contexto de memoria: {engine_outputs.get('context')}\n" + prompt

            text = self.embedded_engine.generate(prompt=prompt, system=system)
            if text:
                return self._finalize_response(text, meta={"backend": "embedded_gguf"})

        # 3. Fallback a Ollama si el modelo embebido no está o falló
        system = self.system_prompt
        prompt = f"SOLICITUD: {original_request}"
        response = self.client.generate(prompt=prompt, system=system, model=self.model)

        if not response.get("error"):
            return self._finalize_response(response.get("text", ""), meta={"backend": "ollama"})

        # 4. Respuesta de contingencia si no hay LLM activo
        return self._finalize_response(
            f"Solicitud recibida: '{original_request}'. Para respuestas conversacionales libres, activa tu modelo local en el menú superior.",
            meta={"backend": "offline_fallback"}
        )
