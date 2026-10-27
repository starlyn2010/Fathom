"""
Embedded In-Memory GGUF Engine for Nova (Zero-Ollama Architecture).
Uses native llama-cpp bindings directly into process RAM.
Eliminates HTTP/REST latency and external daemons.
"""

import os
import re
import logging
from typing import Optional

logger = logging.getLogger("EmbeddedInferenceEngine")


class EmbeddedInferenceEngine:
    """
    Direct in-memory GGUF runtime.
    Operates without Ollama or background network ports.
    Includes chain-of-thought stripping for reasoning models (LFM, DeepSeek, etc.).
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
        candidates = [os.path.join(self.models_dir, f)
                      for f in os.listdir(self.models_dir) if f.endswith(".gguf")]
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
            logger.info(f"Loading GGUF model into RAM: {self.model_path}")
            self.llm = Llama(
                model_path=self.model_path,
                n_ctx=self.n_ctx,
                n_threads=self.n_threads,
                verbose=False
            )
            return True
        except Exception as e:
            logger.error(f"Error loading GGUF: {e}")
            return False

    def generate(self, system: str, user_message: str, max_tokens: int = 512) -> str:
        """
        Chat generation with automatic chain-of-thought stripping.
        Handles reasoning models (LFM, DeepSeek-R1, etc.) that leak internal monologue.
        """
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
                stop=["<|im_end|>", "</s>", "<|eot_id|>", "\nUser:", "\nUsuario:", "\nHuman:"]
            )
            raw = result["choices"][0]["message"]["content"].strip()
            return self._strip_thinking(raw)
        except Exception as e:
            logger.error(f"Chat completion error: {e}")
            return f"Error en motor embebido: {e}"

    def _strip_thinking(self, text: str) -> str:
        """
        Elimina razonamiento interno visible que modelos como LFM generan antes
        de la respuesta real. Filtra <think> tags y patrones de monólogo interno en inglés.
        """
        # 1. Eliminar bloques XML de pensamiento (<think>, [think], etc.)
        text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'\[think\].*?\[/think\]', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<reasoning>.*?</reasoning>', '', text, flags=re.DOTALL | re.IGNORECASE)

        # 2. Detectar si el texto empieza con razonamiento en inglés (monólogo del LFM)
        #    Buscamos el primer párrafo en español o la primera oración que NO sea razonamiento
        lines = text.strip().split('\n')
        filtered = []
        skip_mode = True

        # Palabras que indican razonamiento interno en inglés
        english_reasoning_starts = [
            'the user', 'i need to', 'i should', 'i will', 'let me',
            'looking at', 'according to', 'since the', 'the context',
            'this is a', 'this seems', 'i must', 'my instructions',
            'however,', 'actually,', 'but i', 'wait,', 'now i',
            'i\'m going to', 'based on', 'given that', 'note that',
            'the current', 'i can see', 'it seems', 'i need'
        ]

        for line in lines:
            stripped = line.strip()
            if not stripped:
                # Línea vacía: si ya salimos del modo skip, la conservamos
                if not skip_mode:
                    filtered.append(line)
                continue

            lower = stripped.lower()
            is_reasoning = any(lower.startswith(m) for m in english_reasoning_starts)

            if skip_mode:
                if not is_reasoning:
                    # Encontramos la primera línea real — salimos del modo skip
                    skip_mode = False
                    filtered.append(line)
                # Si sigue siendo razonamiento, la descartamos
            else:
                filtered.append(line)

        result = '\n'.join(filtered).strip()

        # 3. Si después del filtrado quedó vacío, devolver el texto original sin tags
        if not result:
            # Intentar extrar texto entre comillas o después de puntos y aparte
            fallback = re.sub(r'^[^\n]+\n\n', '', text, count=1).strip()
            return fallback if fallback else text.strip()

        return result
