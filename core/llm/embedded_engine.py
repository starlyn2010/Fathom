"""
Embedded In-Memory GGUF Engine with Streaming & Stop Generation support.
"""

import os
import re
import time
import logging
import threading
from typing import Dict, Any, Optional

logger = logging.getLogger("EmbeddedInferenceEngine")


class EmbeddedInferenceEngine:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(EmbeddedInferenceEngine, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, model_path: Optional[str] = None, n_ctx: int = 1536, n_threads: int = 4):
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
        self.stop_requested = threading.Event()
        self._initialized = True

    def _discover_local_model(self) -> Optional[str]:
        if not os.path.exists(self.models_dir):
            os.makedirs(self.models_dir, exist_ok=True)
            return None
        candidates = [os.path.join(self.models_dir, f)
                      for f in os.listdir(self.models_dir) if f.endswith(".gguf")]
        return candidates[0] if candidates else None

    def is_available(self) -> bool:
        return self.model_path is not None and os.path.exists(self.model_path)

    def load_model(self) -> bool:
        if not self.is_available():
            logger.warning("No GGUF model found in models/ directory.")
            return False
        try:
            from llama_cpp import Llama
            logger.info(f"Loading GGUF model into RAM: {self.model_path}")
            # Memory optimization: use mmap=True to allow OS paging, tuned n_ctx for low RAM
            self.llm = Llama(
                model_path=self.model_path,
                n_ctx=self.n_ctx,
                n_threads=self.n_threads,
                use_mmap=True,
                verbose=False
            )
            return True
        except Exception as e:
            logger.error(f"Error loading GGUF: {e}")
            return False

    def abort_generation(self):
        """Immediately halts active inference generation."""
        logger.info("Abort generation requested.")
        self.stop_requested.set()

    def generate(self, system: str, user_message: str, max_tokens: int = 512) -> Dict[str, Any]:
        if not self.llm:
            if not self.load_model():
                return {"text": "", "thinking": "", "duration": 0}

        self.stop_requested.clear()
        start_time = time.time()
        try:
            # Stream generator loop allowing instant stop button interruption
            stream = self.llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_message}
                ],
                max_tokens=max_tokens,
                temperature=0.3,
                stream=True,
                stop=["<|im_end|>", "</s>", "<|eot_id|>", "\nUser:", "\nUsuario:", "\nHuman:"]
            )

            collected_chunks = []
            for chunk in stream:
                if self.stop_requested.is_set():
                    logger.info("Generation stopped by user.")
                    collected_chunks.append("\n\n*[Respuesta detenida por el usuario]*")
                    break
                delta = chunk["choices"][0].get("delta", {})
                content = delta.get("content", "")
                if content:
                    collected_chunks.append(content)

            raw = "".join(collected_chunks).strip()
            duration = round(time.time() - start_time, 1)
            thought, answer = self.separate_thinking_and_answer(raw)
            return {
                "text": answer,
                "thinking": thought,
                "duration": duration,
                "aborted": self.stop_requested.is_set()
            }
        except Exception as e:
            logger.error(f"Chat completion error: {e}")
            return {"text": f"Error en motor embebido: {e}", "thinking": "", "duration": 0}

    @staticmethod
    def separate_thinking_and_answer(raw: str) -> (str, str):
        raw = (raw or "").strip()
        if not raw:
            return "", ""

        xml_match = re.search(r'<(?:think|reasoning|thought)>(.*?)</(?:think|reasoning|thought)>(.*)', raw, re.DOTALL | re.IGNORECASE)
        if xml_match:
            thought = xml_match.group(1).strip()
            answer = xml_match.group(2).strip()
            thought = re.sub(r'</?(?:think|reasoning|thought)>', '', thought, flags=re.IGNORECASE).strip()
            answer = re.sub(r'</?(?:think|reasoning|thought)>', '', answer, flags=re.IGNORECASE).strip()
            return thought, answer if answer else raw

        inv_match = re.search(r'^(.*?)(¡.*|¿.*)', raw, re.DOTALL)
        if inv_match and len(inv_match.group(1).strip()) > 10:
            thought = inv_match.group(1).strip()
            answer = inv_match.group(2).strip()
            thought = re.sub(r'</?(?:think|reasoning|thought)>', '', thought, flags=re.IGNORECASE).strip()
            answer = re.sub(r'</?(?:think|reasoning|thought)>', '', answer, flags=re.IGNORECASE).strip()
            return thought, answer

        pattern = r'(\.|\n)\s*([¡¿]|(?:Sí|No|Hola|Soy|Para|El|La|Los|Las|De acuerdo|Entendido|Claro|Por supuesto|Aquí|Con gusto|Como asistente|Nova:?)\b)'
        for m in re.finditer(pattern, raw):
            candidate_pos = m.start(2)
            if candidate_pos > 15:
                thought = raw[:candidate_pos].strip()
                answer = raw[candidate_pos:].strip()
                thought_lower = thought.lower()
                if any(w in thought_lower for w in [
                    'user', 'respond', 'spanish', 'english', 'instruction',
                    'greeting', 'think', 'rule', 'let me', 'should', 'must', 'always', 'never'
                ]):
                    thought = re.sub(r'</?(?:think|reasoning|thought)>', '', thought, flags=re.IGNORECASE).strip()
                    answer = re.sub(r'</?(?:think|reasoning|thought)>', '', answer, flags=re.IGNORECASE).strip()
                    return thought, answer

        return "", raw
