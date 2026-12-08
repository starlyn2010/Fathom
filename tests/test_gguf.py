import struct

import pytest

from core.llm import gguf


def _string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _kv_string(key: str, value: str) -> bytes:
    return _string(key) + struct.pack("<I", 8) + _string(value)


def _kv_u32(key: str, value: int) -> bytes:
    return _string(key) + struct.pack("<I", 4) + struct.pack("<I", value)


def _kv_string_array(key: str, values) -> bytes:
    payload = struct.pack("<I", 8) + struct.pack("<Q", len(values))
    payload += b"".join(_string(v) for v in values)
    return _string(key) + struct.pack("<I", 9) + payload


def _write_gguf(path, pairs) -> None:
    header = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(pairs))
    path.write_bytes(header + b"".join(pairs))


def test_reads_architecture_and_context(tmp_path):
    path = tmp_path / "model.gguf"
    _write_gguf(
        path,
        [
            _kv_string("general.architecture", "lfm3"),
            _kv_string("general.name", "LFM3 test"),
            _kv_string_array("tokenizer.ggml.tokens", ["<s>", "</s>", "hola"]),
            _kv_u32("lfm3.context_length", 262144),
        ],
    )

    info = gguf.describe(str(path))
    assert info["architecture"] == "lfm3"
    assert info["context_length"] == 262144
    assert info["name"] == "LFM3 test"
    assert gguf.format_architecture(str(path)).startswith("lfm3")


def test_rejects_non_gguf(tmp_path):
    path = tmp_path / "fake.gguf"
    path.write_bytes(b"not a model at all, just text")
    with pytest.raises(ValueError):
        gguf.read_metadata(str(path))
    assert gguf.describe(str(path))["error"]


def test_missing_file_is_described_not_raised(tmp_path):
    info = gguf.describe(str(tmp_path / "missing.gguf"))
    assert info["architecture"] == ""
    assert info["error"]
