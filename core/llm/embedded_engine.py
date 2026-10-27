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
    def __init__(self, model_path: Optional[str] = None, n_ctx: int = 2048, n_threads: int = 4):
        self.project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.models_dir = os.path.join(self.project_root, "models")
        self.n_ctx = n_ctx
        self.n_threads = n_threads
        self.llm = None
        self.model_path = model_path or self._discover_local_model()

    def _discover_local_model(self) -> Optional[str]:
        """Finds any local .gguf file (such as Liquid 2.6B, Qwen, or Llama) in models/"""
        if not os.path.exists(self.models_dir):
            os.makedirs(self.models_dir, exist_ok=True)
            return None

        candidates = [os.path.join(self.models_dir, f) for f in os.listdir(self.models_dir) if f.endswith(".gguf")]
        return candidates[0] if candidates else None

    def is_available(self) -> bool:
        """Returns True if a local model file exists on disk."""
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
        except ImportError:
            logger.warning("llama-cpp-python not compiled for this architecture. Falling back to lightweight mock/fallback.")
            return False
        except Exception as e:
            logger.error(f"Error loading GGUF in memory: {e}")
            return False

    def generate(self, prompt: str, grammar_schema: Optional[Dict[str, Any]] = None, max_tokens: int = 512) -> str:
        """
        Direct generation without HTTP round-trip.
        If grammar_schema is passed, enforces exact JSON conforming to Pydantic tool schemas.
        """
        if not self.llm:
            if not self.load_model():
                return ""

        try:
            kwargs = {
                "prompt": prompt,
                "max_tokens": max_tokens,
                "temperature": 0.2,
                "stop": ["User:", "\n\n\n"]
            }
            # GBNF grammar enforcement for 100% structured tool calling
            if grammar_schema:
                try:
                    from llama_cpp.llama_grammar import LlamaGrammar
                    schema_str = json.dumps(grammar_schema)
                    grammar = LlamaGrammar.from_json_schema(schema_str)
                    kwargs["grammar"] = grammar
                except Exception as ge:
                    logger.warning(f"Could not apply GBNF grammar: {ge}")

            output = self.llm(**kwargs)
            return output["choices"][0]["text"].strip()
        except Exception as e:
            logger.error(f"Generation error in embedded engine: {e}")
            return ""
