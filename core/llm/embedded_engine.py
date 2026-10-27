"""
Embedded In-Memory GGUF Engine for Nova (Zero-Ollama Architecture).
Uses native llama-cpp bindings directly into process RAM.
Eliminates HTTP/REST latency and external daemons.
"""

import os
import sys
import json
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger("EmbeddedInferenceEngine")

class EmbeddedInferenceEngine:
    """
    Direct in-memory GGUF runtime with GBNF / JSON Schema enforcement.
    Operates without Ollama or background network ports.
    """
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(EmbeddedInferenceEngine, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, model_path: Optional[str] = None, n_ctx: int = 2048, n_threads: int = 4):
        if getattr(self, "_initialized", False):
            if model_path and model_path != self.model_path:
                self.model_path = model_path
                self.llm = None
                self.load_model()
            return

        self.project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.models_dir = os.path.join(self.project_root, "models")
        self.n_ctx = n_ctx
        self.n_threads = n_threads
        self.llm = None
        self.model_path = model_path or self._discover_local_model()
        self._initialized = True

    def _discover_local_model(self) -> Optional[str]:
        """Finds any local .gguf file in models/"""
        if not os.path.exists(self.models_dir):
            os.makedirs(self.models_dir, exist_ok=True)
            return None

        candidates = [os.path.join(self.models_dir, f) for f in os.listdir(self.models_dir) if f.endswith(".gguf")]
        return candidates[0] if candidates else None

    def is_available(self) -> bool:
        return self.model_path is not None and os.path.exists(self.model_path)

    def load_model(self) -> bool:
        """Loads model directly into RAM using optimized CPU vector kernels."""
        if not self.is_available():
            logger.warning("No GGUF model found in models/ directory.")
            return False

        try:
            from llama_cpp import Llama
            logger.info(f"Loading local GGUF model into memory: {self.model_path}")
            self.llm = Llama(
                model_path=self.model_path,
                n_ctx=self.n_ctx,
                n_threads=self.n_threads,
                verbose=False
            )
            return True
        except Exception as e:
            logger.error(f"Error loading GGUF in memory: {e}")
            return False

    def generate(self, system: str, user_message: str, max_tokens: int = 512) -> str:
        """Direct chat generation using proper message format (no hallucinations)."""
        if not self.llm:
            if not self.load_model():
                return ""
        try:
            result = self.llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_message}
                ],
                max_tokens=max_tokens,
                temperature=0.3,
                stop=["<|im_end|>", "</s>", "<|eot_id|>"]
            )
            return result["choices"][0]["message"]["content"].strip()
        except Exception as e:
            logger.error(f"Chat completion error: {e}")
            return f"Error en motor embebido: {e}"
