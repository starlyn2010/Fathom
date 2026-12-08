"""Check whether the bundled llama.cpp knows a GGUF architecture.

llama-cpp-python wheels ship their own copy of llama.cpp. An architecture
released after the wheel (for example ``lfm3`` in 0.3.36) fails only when the
engine tries to load a multi-GB file. Scanning the native library avoids that
wasted download and lets the UI explain the limit up front.
"""

from __future__ import annotations

import glob
import os
import threading
from typing import Dict, Optional

_LOCK = threading.Lock()
_CACHE: Dict[str, bool] = {}
_BLOB: Optional[bytes] = None
_BLOB_READ = False


def _library_blob() -> Optional[bytes]:
    global _BLOB, _BLOB_READ
    if _BLOB_READ:
        return _BLOB
    with _LOCK:
        if _BLOB_READ:
            return _BLOB
        _BLOB_READ = True
        try:
            import llama_cpp  # type: ignore
        except Exception:
            _BLOB = None
            return None
        base = os.path.dirname(os.path.abspath(llama_cpp.__file__))
        patterns = (
            "lib/llama*.dll",
            "lib/libllama*.so*",
            "lib/libllama*.dylib",
            "libllama*.so*",
            "*.dll",
        )
        for pattern in patterns:
            chunks = []
            for path in sorted(glob.glob(os.path.join(base, pattern))):
                try:
                    with open(path, "rb") as handle:
                        chunks.append(handle.read())
                except OSError:
                    continue
            if chunks:
                _BLOB = b"\0".join(chunks)
                return _BLOB
        _BLOB = None
        return None


def _scan(blob: bytes, arch: str) -> bool:
    return arch.encode("utf-8") in blob


def supports_architecture(arch: str) -> bool:
    """True when the native engine names this GGUF architecture.

    Returns True when no local llama.cpp build is found (for example an Ollama
    backend), so an unknown backend is never blocked by a false negative.
    """
    name = str(arch or "").strip().lower()
    if not name or name in {"llama", "unknown"}:
        return True
    with _LOCK:
        cached = _CACHE.get(name)
    if cached is not None:
        return cached
    blob = _library_blob()
    supported = True if blob is None else _scan(blob, name)
    with _LOCK:
        _CACHE[name] = supported
    return supported
