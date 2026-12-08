"""Minimal GGUF header reader: which architecture is this file, really?

llama.cpp is architecture-agnostic; Nova does not need a per-family adapter.
This module only inspects the GGUF metadata block so the UI/CLI can show the
real architecture (qwen2, qwen3, lfm3, gemma3, llama, phi3, ...) and native
context length without loading weights.
"""

from __future__ import annotations

import os
import struct
from typing import Any, Dict, Optional, Tuple

MAGIC = b"GGUF"
_MAX_KEYS = 96
_MAX_STRING = 16_384

_FIXED_SIZES = {
    0: 1,   # uint8
    1: 1,   # int8
    2: 2,   # uint16
    3: 2,   # int16
    4: 4,   # uint32
    5: 4,   # int32
    6: 4,   # float32
    7: 1,   # bool
    10: 8,  # uint64
    11: 8,  # int64
    12: 8,  # float64
}

_WANTED_SUFFIXES = (".architecture", ".context_length", ".name", ".file_type", ".parameter_count")


def _read_exact(handle, size: int) -> bytes:
    data = handle.read(size)
    if len(data) != size:
        raise ValueError("GGUF truncado")
    return data


def _read_u32(handle) -> int:
    return struct.unpack("<I", _read_exact(handle, 4))[0]


def _read_u64(handle) -> int:
    return struct.unpack("<Q", _read_exact(handle, 8))[0]


def _read_string(handle) -> str:
    length = _read_u64(handle)
    if length > _MAX_STRING:
        handle.seek(length, os.SEEK_CUR)
        return ""
    return _read_exact(handle, length).decode("utf-8", errors="replace")


def _skip_array(handle) -> None:
    element_type = _read_u32(handle)
    count = _read_u64(handle)
    if element_type == 8:  # array of strings
        for _ in range(count):
            _read_string(handle)
        return
    size = _FIXED_SIZES.get(element_type)
    if size is None:
        raise ValueError(f"tipo GGUF desconocido en array: {element_type}")
    handle.seek(size * count, os.SEEK_CUR)


def _read_value(handle, value_type: int) -> Any:
    if value_type == 8:
        return _read_string(handle)
    if value_type == 9:
        _skip_array(handle)
        return None
    if value_type == 4:
        return _read_u32(handle)
    if value_type == 5:
        return struct.unpack("<i", _read_exact(handle, 4))[0]
    if value_type == 10:
        return _read_u64(handle)
    if value_type == 11:
        return struct.unpack("<q", _read_exact(handle, 8))[0]
    if value_type == 6:
        return struct.unpack("<f", _read_exact(handle, 4))[0]
    if value_type == 12:
        return struct.unpack("<d", _read_exact(handle, 8))[0]
    if value_type in (0, 1, 2, 3, 7):
        return struct.unpack("<B", _read_exact(handle, 1))[0]
    raise ValueError(f"tipo GGUF desconocido: {value_type}")


def read_metadata(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if os.path.getsize(path) < 24:
        raise ValueError("archivo demasiado pequeño para ser GGUF")

    with open(path, "rb") as handle:
        if _read_exact(handle, 4) != MAGIC:
            raise ValueError("no es un archivo GGUF")
        version = _read_u32(handle)
        _tensor_count = _read_u64(handle)
        kv_count = _read_u64(handle)
        metadata: Dict[str, Any] = {"gguf_version": version}
        for _ in range(min(int(kv_count), _MAX_KEYS)):
            key = _read_string(handle)
            value_type = _read_u32(handle)
            value = _read_value(handle, value_type)
            if key and (key.endswith(_WANTED_SUFFIXES) or key in {"general.architecture", "general.name"}):
                metadata[key] = value
        return metadata


def describe(path: str) -> Dict[str, Any]:
    """Best-effort description; never raises for caller convenience."""
    name = os.path.basename(path)
    try:
        metadata = read_metadata(path)
    except Exception as exc:
        return {"filename": name, "architecture": "", "context_length": 0, "error": str(exc)}
    arch = str(metadata.get("general.architecture") or "")
    context = 0
    for key, value in metadata.items():
        if key.endswith(".context_length") and isinstance(value, int):
            context = value
            break
    return {
        "filename": name,
        "architecture": arch,
        "name": metadata.get("general.name", ""),
        "context_length": context,
        "gguf_version": metadata.get("gguf_version"),
    }


def format_architecture(path: str) -> str:
    info = describe(path)
    if info.get("error"):
        return "desconocida"
    arch = info.get("architecture") or "?"
    ctx = info.get("context_length") or 0
    return f"{arch} (ctx {ctx})" if ctx else arch
