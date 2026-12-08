"""
Embedded In-Memory GGUF Engine with Pi-Harness Architecture:
- mmap memory mapping (lazy weight paging via OS kernel)
- Streaming generator token-by-token with atomic abort
- Dynamic context window resizing without restart
"""

import os
import re
import time
import logging
import threading
from typing import Dict, Any, List, Optional

from core.llm.types import LLMResult, LLMUnavailable

logger = logging.getLogger("EmbeddedInferenceEngine")

# Chat-template markers only. Generic stops like "\nUser:" used to cut valid
# answers (code blocks, file contents) in the middle of a line.
STOP_SEQUENCES = ["<|im_end|>", "</s>", "<|eot_id|>", "<|end_of_text|>"]
# Repetition and nucleus sampling keep small models from collapsing into the
# same refusal sentence over and over.
SAMPLING = {"top_p": 0.95, "top_k": 40, "repeat_penalty": 1.1}


class EmbeddedInferenceEngine:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(EmbeddedInferenceEngine, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(
        self,
        model_path: Optional[str] = None,
        n_ctx: int = 1536,
        n_threads: Optional[int] = None,
        n_batch: int = 64,
        n_gpu_layers: int = 0,
    ):
        if getattr(self, "_initialized", False):
            if model_path and model_path != self.model_path:
                if self.is_busy():
                    logger.warning("No se cambia el modelo: hay una generación activa.")
                    return
                self.model_path = model_path
                self.llm = None
                self.load_model()
            return

        self.project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.models_dir = os.path.join(self.project_root, "models")
        self.n_ctx = n_ctx
        
        # Hardware auto-adaptive thread allocation
        logical_cores = os.cpu_count() or 4
        self.n_threads = n_threads or max(1, logical_cores - 1)
        # Small prompt batches keep the compute buffer small on 4 GB machines.
        self.n_batch = max(16, int(n_batch))
        self.n_gpu_layers = max(-1, int(n_gpu_layers))
        
        self.llm = None
        self.model_path = model_path or self._discover_local_model()
        self.stop_requested = threading.Event()
        self._gen_lock = threading.Lock()
        self._load_lock = threading.RLock()
        self.last_used = 0.0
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

    def set_context_window(self, new_ctx: int):
        """Dynamically reconfigures context window; reloads model only if changed."""
        if new_ctx == self.n_ctx:
            return
        if self.is_busy():
            logger.warning("Contexto sin cambios: hay una generación activa.")
            return
        with self._load_lock:
            if self.is_busy():
                logger.warning("Contexto sin cambios: hay una generación activa.")
                return
            # A concurrent first turn may have just loaded the old size.
            old_ctx = self.n_ctx
            self.n_ctx = new_ctx
            if self.llm is not None:
                logger.info(f"Dynamically resizing context window: {old_ctx} -> {new_ctx}")
                self.llm = None
                self.load_model()

    def load_model(self) -> bool:
        if not self.is_available():
            logger.warning("No GGUF model found in models/ directory.")
            return False
        # Two concurrent turns (or a chat racing a model switch) must not each
        # load a full GGUF and double the resident memory.
        with self._load_lock:
            if self.llm is not None:
                return True
            try:
                from llama_cpp import Llama
                logger.info(f"Loading GGUF via Pi-harness mmap (n_ctx={self.n_ctx}, threads={self.n_threads}): {self.model_path}")
                # Pi Architecture: use_mmap=True prevents loading entire 2GB file directly into dirty private bytes
                self.llm = Llama(
                    model_path=self.model_path,
                    n_ctx=self.n_ctx,
                    n_threads=self.n_threads,
                    n_batch=self.n_batch,
                    n_gpu_layers=self.n_gpu_layers,
                    use_mmap=True,
                    verbose=False
                )
                self.last_used = time.time()
                return True
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                logger.error(f"Error loading GGUF: {e}")
                return False

    def is_busy(self) -> bool:
        """True while a native generation holds the engine lock."""
        return bool(getattr(self, "_gen_lock", None) and self._gen_lock.locked())

    def abort_generation(self):
        """Immediately halts active inference stream (Pi Harness atomic signal)."""
        logger.info("Abort generation requested.")
        self.stop_requested.set()

    def unload_model(self, idle_seconds: float = 300.0) -> bool:
        """Free the GGUF after an idle period; never interrupts a generation.

        A small model still holds 1+ GB of resident memory. On 4-8 GB machines
        that is the difference between a usable desktop and swapping.
        """
        if self.llm is None or getattr(self, "_gen_lock", None) is None:
            return False
        if (time.time() - self.last_used) < max(30.0, float(idle_seconds)):
            return False
        if not self._gen_lock.acquire(blocking=False):
            return False
        try:
            if self.llm is None:
                return False
            self.llm = None
            logger.info("Modelo liberado tras %ss sin uso.", int(idle_seconds))
            return True
        finally:
            self._gen_lock.release()

    def generate(self, system: str, user_message: str, max_tokens: int = 512) -> Dict[str, Any]:
        if not self.llm:
            if not self.load_model():
                return {"text": "", "thinking": "", "duration": 0}

        self.stop_requested.clear()
        start_time = time.time()
        try:
            # Stream generator loop allowing sub-10ms atomic stop button interruption
            stream = self.llm.create_chat_completion(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_message}
                ],
                max_tokens=max_tokens,
                temperature=0.3,
                stream=True,
                stop=STOP_SEQUENCES,
                **SAMPLING,
            )

            collected_chunks = []
            for chunk in stream:
                if self.stop_requested.is_set():
                    logger.info("Generation aborted atomically.")
                    collected_chunks.append("\n\n*[Respuesta detenida por el usuario]*")
                    break
                delta = chunk["choices"][0].get("delta", {})
                content = delta.get("content", "")
                if content:
                    collected_chunks.append(content)

            raw = "".join(collected_chunks).strip()
            duration = round(time.time() - start_time, 1)
            self.last_used = time.time()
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

    def _count_tokens(self, text: str) -> int:
        if not text:
            return 0
        try:
            return len(self.llm.tokenize(text.encode("utf-8"), add_bos=False))
        except Exception:
            return max(1, int(len(text) / 4))

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int = 512,
        temperature: float = 0.2,
        timeout: Optional[float] = None,
    ) -> LLMResult:
        """Guarded streaming chat.

        llama.cpp blocks inside its native call, so a plain timeout inside the
        chunk loop never fires while the model is stalled. The generation runs
        on a daemon thread and the caller gets control back at the deadline.
        """
        if not self.llm and not self.load_model():
            detail = getattr(self, "last_error", "")
            if not self.is_available():
                raise RuntimeError(f"No hay modelo GGUF en {self.models_dir}.")
            raise RuntimeError(
                "No se pudo cargar el modelo GGUF. "
                f"{detail or 'Instala llama-cpp-python: pip install llama-cpp-python'}"
            )

        self.stop_requested.clear()
        # A timed-out call leaves the native worker running through prefill.
        # Wait a short grace period instead of failing every later prompt.
        grace = 5.0 if timeout is None else min(5.0, max(0.1, float(timeout)))
        if not self._gen_lock.acquire(timeout=grace):
            raise LLMUnavailable(
                "El modelo local sigue ocupado con la generación anterior; "
                "espera un momento o pulsa Detener."
            )
        self.last_used = time.time()

        started = time.time()
        holder: Dict[str, Any] = {}
        done = threading.Event()

        def _worker() -> None:
            try:
                holder["result"] = self._stream_chat(
                    messages, max_tokens, temperature, timeout, started, holder
                )
            except BaseException as exc:  # surfaced to the caller below
                holder["error"] = exc
            finally:
                done.set()
                self._gen_lock.release()

        threading.Thread(target=_worker, name="nova-llm", daemon=True).start()

        deadline = started + timeout if timeout else None
        while not done.wait(0.2):
            if self.stop_requested.is_set() or (deadline and time.time() >= deadline):
                self.stop_requested.set()
                logger.warning(
                    "Generación interrumpida a los %.1fs; el hilo nativo se abandona.",
                    time.time() - started,
                )
                partial = str(holder.get("partial") or "")
                self.last_used = time.time()
                return LLMResult(
                    text=partial.strip(),
                    prompt_tokens=sum(
                        self._count_tokens(str(m.get("content", ""))) for m in messages
                    ),
                    completion_tokens=self._count_tokens(partial),
                    duration=round(time.time() - started, 3),
                    backend="llama_cpp",
                    aborted=True,
                    meta={"reason": "timeout"},
                )

        if "error" in holder:
            raise holder["error"]
        self.last_used = time.time()
        return holder["result"]

    def _stream_chat(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        timeout: Optional[float],
        started: float,
        holder: Dict[str, Any],
    ) -> LLMResult:
        prompt_tokens = sum(self._count_tokens(str(m.get("content", ""))) for m in messages)
        chunks: List[str] = []
        aborted = False

        stream = self.llm.create_chat_completion(
            messages=messages,
            max_tokens=max(32, int(max_tokens)),
            temperature=temperature,
            stream=True,
            stop=STOP_SEQUENCES,
            **SAMPLING,
        )
        try:
            for chunk in stream:
                if self.stop_requested.is_set():
                    aborted = True
                    break
                if timeout and (time.time() - started) > timeout:
                    aborted = True
                    break
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content") or ""
                if content:
                    chunks.append(content)
                    holder["partial"] = "".join(chunks)
        finally:
            holder["partial"] = "".join(chunks)
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

        raw = "".join(chunks).strip()
        return LLMResult(
            text=raw,
            prompt_tokens=prompt_tokens,
            completion_tokens=self._count_tokens(raw),
            duration=round(time.time() - started, 3),
            backend="llama_cpp",
            aborted=aborted,
        )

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
