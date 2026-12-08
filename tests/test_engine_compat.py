from core.llm import engine_compat


def test_scan_detects_architecture_names():
    blob = b"llama.cpp lfm2 qwen3 gemma3"
    assert engine_compat._scan(blob, "lfm2")
    assert engine_compat._scan(blob, "qwen3")
    assert not engine_compat._scan(blob, "lfm3")


def test_empty_architecture_is_never_blocked():
    assert engine_compat.supports_architecture("")
    assert engine_compat.supports_architecture("unknown")
    assert engine_compat.supports_architecture("llama")


def test_results_are_cached(monkeypatch):
    engine_compat._CACHE.clear()
    calls = []

    def fake_blob():
        calls.append(1)
        return b"lfm2"

    monkeypatch.setattr(engine_compat, "_library_blob", fake_blob)
    assert engine_compat.supports_architecture("lfm2") is True
    assert engine_compat.supports_architecture("lfm2") is True
    assert len(calls) == 1
    engine_compat._CACHE.clear()
