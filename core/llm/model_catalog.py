"""Official GGUF model catalog (Hugging Face official orgs only).

Every entry points at an official repository, not a community re-upload.
Sizes are approximate Q4/Q8 file sizes; RAM is the measured budget the harness
plans for (weights + KV cache + process overhead).
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

MODELS: List[Dict[str, Any]] = [
    {
        "id": "qwen2.5-coder-0.5b",
        "name": "Qwen2.5-Coder 0.5B Instruct (Q4_K_M)",
        "architecture": "qwen2",
        "params_b": 0.5,
        "filename": "qwen2.5-coder-0.5b-instruct-q4_k_m.gguf",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-0.5b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF",
        "official": "Qwen",
        "size_mb": 398,
        "ram_required_gb": 0.8,
        "native_context": 32768,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "micro",
        "notes": "Perfil 4 GB. Respuestas cortas, tool calling básico.",
    },
    {
        "id": "qwen2.5-coder-1.5b",
        "name": "Qwen2.5-Coder 1.5B Instruct (Q4_K_M)",
        "architecture": "qwen2",
        "params_b": 1.5,
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF",
        "official": "Qwen",
        "size_mb": 986,
        "ram_required_gb": 1.5,
        "native_context": 32768,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "lite",
        "notes": "Mejor relación calidad/RAM para agentes en 4–8 GB.",
    },
    {
        "id": "lfm3-1.7b",
        "name": "LFM3 1.7B Instruct (Q4_K_M)",
        "architecture": "lfm3",
        "params_b": 1.7,
        "filename": "LFM3-1.7B-Q4_K_M.gguf",
        "url": "https://huggingface.co/LiquidAI/LFM3-1.7B-GGUF/resolve/main/LFM3-1.7B-Q4_K_M.gguf",
        "repo": "LiquidAI/LFM3-1.7B-GGUF",
        "official": "LiquidAI",
        "size_mb": 1050,
        "ram_required_gb": 1.8,
        "native_context": 262144,
        "license": "lfm1.0",
        "gated": False,
        "min_tier": "lite",
        "engine_requirement": "llama.cpp b11960+",
        "notes": "Contexto nativo enorme; requiere un motor llama.cpp reciente (b11960+).",
    },
    {
        "id": "lfm2.5-1.2b",
        "name": "LFM2.5 1.2B Instruct (Q4_K_M)",
        "architecture": "lfm2",
        "params_b": 1.2,
        "filename": "LFM2.5-1.2B-Instruct-Q4_K_M.gguf",
        "url": "https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct-GGUF/resolve/main/LFM2.5-1.2B-Instruct-Q4_K_M.gguf",
        "repo": "LiquidAI/LFM2.5-1.2B-Instruct-GGUF",
        "official": "LiquidAI",
        "size_mb": 697,
        "ram_required_gb": 1.3,
        "native_context": 128000,
        "license": "lfm1.0",
        "gated": False,
        "min_tier": "lite",
        "notes": "Alternativa rápida con contexto largo en 8 GB; en 4 GB conviene el 0.5B.",
    },
    {
        "id": "lfm2.5-2.6b",
        "name": "LFM2.5 2.6B (Q4_0)",
        "architecture": "lfm2",
        "params_b": 2.6,
        "filename": "LFM2.5-2.6B-Q4_0.gguf",
        "url": "https://huggingface.co/LiquidAI/LFM2.5-2.6B-GGUF/resolve/main/LFM2.5-2.6B-Q4_0.gguf",
        "repo": "LiquidAI/LFM2.5-2.6B-GGUF",
        "official": "LiquidAI",
        "size_mb": 1520,
        "ram_required_gb": 2.4,
        "native_context": 131072,
        "license": "lfm1.0",
        "gated": False,
        "min_tier": "lite",
        "notes": "Modelo activo típico en 8–16 GB; buena calidad en CPU.",
    },
    {
        "id": "qwen2.5-coder-3b",
        "name": "Qwen2.5-Coder 3B Instruct (Q4_K_M)",
        "architecture": "qwen2",
        "params_b": 3.1,
        "filename": "qwen2.5-coder-3b-instruct-q4_k_m.gguf",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-3B-Instruct-GGUF/resolve/main/qwen2.5-coder-3b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
        "official": "Qwen",
        "size_mb": 2007,
        "ram_required_gb": 2.6,
        "native_context": 32768,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "lite",
        "notes": "Punto dulce en CPU de 2 nucleos: ~5 t/s frente a ~4 del 4B y ~10 del 1.5B.",
    },
    {
        "id": "gemma3-1b",
        "name": "Gemma 3 1B Instruct (QAT Q4_0)",
        "architecture": "gemma3",
        "params_b": 1.0,
        "filename": "gemma-3-1b-it-q4_0.gguf",
        "url": "https://huggingface.co/google/gemma-3-1b-it-qat-q4_0-gguf/resolve/main/gemma-3-1b-it-q4_0.gguf",
        "repo": "google/gemma-3-1b-it-qat-q4_0-gguf",
        "official": "Google",
        "size_mb": 958,
        "ram_required_gb": 1.4,
        "native_context": 32768,
        "license": "gemma",
        "gated": True,
        "min_tier": "lite",
        "notes": "Requiere aceptar la licencia Gemma en Hugging Face y HF_TOKEN.",
    },
    {
        "id": "qwen3-4b",
        "name": "Qwen3 4B (Q4_K_M)",
        "architecture": "qwen3",
        "params_b": 4.0,
        "filename": "Qwen3-4B-Q4_K_M.gguf",
        "url": "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf",
        "repo": "Qwen/Qwen3-4B-GGUF",
        "official": "Qwen",
        "size_mb": 2382,
        "ram_required_gb": 3.2,
        "native_context": 40960,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "lite",
        "notes": "Calidad media. En un i5-7300U ronda 4 t/s: útil si priorizas calidad sobre fluidez.",
    },
    {
        "id": "qwen3-1.7b",
        "name": "Qwen3 1.7B (Q8_0)",
        "architecture": "qwen3",
        "params_b": 1.7,
        "filename": "Qwen3-1.7B-Q8_0.gguf",
        "url": "https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q8_0.gguf",
        "repo": "Qwen/Qwen3-1.7B-GGUF",
        "official": "Qwen",
        "size_mb": 1800,
        "ram_required_gb": 2.4,
        "native_context": 40960,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "balanced",
        "notes": "Razonamiento con modo thinking; el repo oficial solo trae Q8_0.",
    },
    {
        "id": "qwen2.5-coder-7b",
        "name": "Qwen2.5-Coder 7B Instruct (Q4_K_M)",
        "architecture": "qwen2",
        "params_b": 7.6,
        "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q4_k_m.gguf",
        "repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "official": "Qwen",
        "size_mb": 4700,
        "ram_required_gb": 6.2,
        "native_context": 131072,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "balanced",
        "notes": "Salto real de calidad en 16 GB; sigue siendo CPU-friendly.",
    },
    {
        "id": "qwen3-8b",
        "name": "Qwen3 8B (Q4_K_M)",
        "architecture": "qwen3",
        "params_b": 8.2,
        "filename": "Qwen3-8B-Q4_K_M.gguf",
        "url": "https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf",
        "repo": "Qwen/Qwen3-8B-GGUF",
        "official": "Qwen",
        "size_mb": 5000,
        "ram_required_gb": 6.8,
        "native_context": 40960,
        "license": "apache-2.0",
        "gated": False,
        "min_tier": "power",
        "notes": "Gama alta local; recomendado con 32 GB o GPU con 8 GB VRAM.",
    },
]

TIER_ORDER = ["micro", "lite", "balanced", "power", "workstation"]


def get(model_id: str) -> Optional[Dict[str, Any]]:
    return next((m for m in MODELS if m["id"] == model_id), None)


def catalog() -> List[Dict[str, Any]]:
    return [dict(m) for m in MODELS]


def local_models(models_dir: str) -> List[Dict[str, Any]]:
    """Catalog entries plus any extra GGUF found on disk (any architecture)."""
    files = set()
    if models_dir and os.path.isdir(models_dir):
        files = {name for name in os.listdir(models_dir) if name.lower().endswith(".gguf")}
    entries: List[Dict[str, Any]] = []
    for item in MODELS:
        entry = dict(item)
        entry["installed"] = item["filename"] in files
        entry["path"] = os.path.join(models_dir, item["filename"]) if models_dir else ""
        entries.append(entry)
    known = {item["filename"] for item in MODELS}
    for name in sorted(files - known):
        path = os.path.join(models_dir, name)
        try:
            size_mb = round(os.path.getsize(path) / (1024 * 1024), 1)
        except OSError:
            size_mb = 0
        entries.append(
            {
                "id": name,
                "name": name,
                "architecture": "",
                "params_b": 0,
                "filename": name,
                "url": "",
                "repo": "",
                "official": "",
                "size_mb": size_mb,
                "ram_required_gb": round(size_mb / 900, 1),
                "native_context": 0,
                "license": "desconocida",
                "gated": False,
                "min_tier": "",
                "notes": "GGUF local detectado; arquitectura según llama.cpp.",
                "installed": True,
                "path": path,
            }
        )
    return entries
