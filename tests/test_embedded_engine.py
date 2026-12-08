"""Tests for the llama.cpp generation watchdog.

llama.cpp blocks inside its native call, so the engine must return control to
the caller even when the model never yields another chunk.
"""

import threading
import time

import pytest

from core.llm.embedded_engine import EmbeddedInferenceEngine
from core.llm.types import LLMUnavailable


class FakeLlama:
    def __init__(self, stall, chunks=("hola ", "mundo"), stall_after=1):
        self.stall = stall
        self.chunks = chunks
        self.stall_after = stall_after

    def tokenize(self, data, add_bos=False):
        return list(range(max(1, len(data) // 4)))

    def create_chat_completion(self, **kwargs):
        stall = self.stall
        chunks = self.chunks
        stall_after = self.stall_after

        def stream():
            for index, text in enumerate(chunks):
                if index == stall_after:
                    stall.wait(10)
                yield {"choices": [{"delta": {"content": text}}]}

        return stream()


def _engine(llm):
    engine = EmbeddedInferenceEngine()
    engine.llm = llm
    engine.model_path = engine.model_path or "fake.gguf"
    engine.stop_requested.clear()
    return engine


def _wait_released(engine, seconds=5.0):
    deadline = time.time() + seconds
    while engine._gen_lock.locked() and time.time() < deadline:
        time.sleep(0.02)


def test_stalled_generation_returns_at_deadline_and_blocks_new_calls():
    stall = threading.Event()
    engine = _engine(FakeLlama(stall, chunks=("parcial ", "resto"), stall_after=1))

    started = time.time()
    result = engine.chat([{"role": "user", "content": "hola"}], timeout=0.3)
    elapsed = time.time() - started

    assert elapsed < 2.0
    assert result.aborted is True
    assert result.text == "parcial"
    assert result.prompt_tokens > 0

    with pytest.raises(LLMUnavailable):
        engine.chat([{"role": "user", "content": "hola"}], timeout=0.3)

    stall.set()
    _wait_released(engine)
    assert not engine._gen_lock.locked()


def test_abort_signal_returns_without_waiting_for_timeout():
    stall = threading.Event()
    engine = _engine(FakeLlama(stall, chunks=("uno ", "dos"), stall_after=1))

    threading.Timer(0.1, engine.abort_generation).start()
    started = time.time()
    result = engine.chat([{"role": "user", "content": "hola"}], timeout=None)
    elapsed = time.time() - started

    assert elapsed < 2.0
    assert result.aborted is True

    stall.set()
    _wait_released(engine)


def test_normal_generation_still_completes():
    stall = threading.Event()
    engine = _engine(FakeLlama(stall, chunks=("hola ", "mundo"), stall_after=99))

    result = engine.chat([{"role": "user", "content": "hola"}], timeout=5)

    assert result.text == "hola mundo"
    assert result.aborted is False
    assert result.completion_tokens > 0
    assert not engine._gen_lock.locked()


def test_idle_model_is_unloaded_only_after_the_window():
    engine = _engine(object())
    engine.last_used = time.time()
    assert engine.unload_model(300) is False
    assert engine.llm is not None

    engine.last_used = time.time() - 1000
    assert engine.unload_model(300) is True
    assert engine.llm is None
    assert engine.unload_model(300) is False


def test_unload_never_interrupts_an_active_generation():
    engine = _engine(object())
    engine.last_used = time.time() - 1000
    engine._gen_lock.acquire()
    try:
        assert engine.unload_model(300) is False
        assert engine.llm is not None
    finally:
        engine._gen_lock.release()


def test_is_busy_tracks_the_generation_lock():
    engine = _engine(object())
    assert engine.is_busy() is False
    engine._gen_lock.acquire()
    try:
        assert engine.is_busy() is True
    finally:
        engine._gen_lock.release()


def test_concurrent_loads_build_only_one_model(tmp_path, monkeypatch):
    import sys
    import types

    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    built = []

    class SlowLlama:
        def __init__(self, **kwargs):
            built.append(kwargs)
            time.sleep(0.2)

    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=SlowLlama))
    engine = EmbeddedInferenceEngine()
    engine.model_path = str(model)
    engine.llm = None

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(engine.load_model()))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results == [True, True]
    assert len(built) == 1


def test_context_window_change_is_deferred_while_generating():
    engine = _engine(object())
    engine.n_ctx = 1024
    engine._gen_lock.acquire()
    try:
        engine.set_context_window(2048)
        assert engine.n_ctx == 1024
    finally:
        engine._gen_lock.release()

    engine.set_context_window(2048)
    assert engine.n_ctx == 2048


def test_constructor_model_swap_is_ignored_while_generating(tmp_path):
    model = tmp_path / "m2.gguf"
    model.write_bytes(b"GGUF")
    engine = EmbeddedInferenceEngine()
    engine.model_path = "old.gguf"
    engine.llm = object()
    engine._gen_lock.acquire()
    try:
        EmbeddedInferenceEngine(model_path=str(model))
        assert engine.model_path == "old.gguf"
        assert engine.llm is not None
    finally:
        engine._gen_lock.release()
