"""
Hardware Profiler & Model Catalog for Nova AI
Detects CPU cores, RAM, and recommends optimal GGUF models.
Provides direct download links from HuggingFace.
"""

import os
import psutil
from typing import Dict, Any, List

OFFICIAL_MODELS_CATALOG = [
    {
        "id": "liquid-2.6b",
        "name": "Liquid Foundation Model 2.5 (2.6B)",
        "ram_required_gb": 2.5,
        "filename": "LFM2.5-2.6B-Q4_0.gguf",
        "size_mb": 1520,
        "description": "Modelo líquido de arquitectura dinámica lineal. Rendimiento ultra-rápido en CPU.",
        "url": "https://huggingface.co/LiquidAI/LFM-2.5-2.6B-GGUF/resolve/main/LFM2.5-2.6B-Q4_0.gguf",
        "recommended_for": "Laptops con 4GB - 8GB RAM"
    },
    {
        "id": "qwen2.5-coder-1.5b",
        "name": "Qwen 2.5 Coder (1.5B Instruct)",
        "ram_required_gb": 1.8,
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "size_mb": 980,
        "description": "El mejor micro-modelo del mundo para programación, PowerShell y Tool Calling JSON.",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "recommended_for": "Equipos de bajo consumo (4GB RAM)"
    },
    {
        "id": "llama3.2-3b",
        "name": "Llama 3.2 (3B Instruct)",
        "ram_required_gb": 3.0,
        "filename": "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        "size_mb": 2020,
        "description": "Excelente capacidad de razonamiento general y fluidez natural en español.",
        "url": "https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        "recommended_for": "Equipos de 8GB - 16GB RAM"
    }
]


class HardwareAuditor:
    @staticmethod
    def audit_system() -> Dict[str, Any]:
        """Detects hardware specifications and selects the best model for this PC."""
        mem = psutil.virtual_memory()
        total_ram_gb = round(mem.total / (1024 ** 3), 1)
        avail_ram_gb = round(mem.available / (1024 ** 3), 1)
        cpu_count = os.cpu_count() or 2

        # Model Recommendation Logic
        if total_ram_gb <= 4.5:
            recommended_model_id = "qwen2.5-coder-1.5b"
            tier = "Ultra-Light (4GB RAM)"
        elif total_ram_gb <= 8.5:
            recommended_model_id = "liquid-2.6b"
            tier = "Equilibrado (8GB RAM)"
        else:
            recommended_model_id = "llama3.2-3b"
            tier = "Alto Rendimiento (16GB RAM)"

        return {
            "total_ram_gb": total_ram_gb,
            "avail_ram_gb": avail_ram_gb,
            "cpu_cores": cpu_count,
            "tier": tier,
            "recommended_model_id": recommended_model_id,
            "catalog": OFFICIAL_MODELS_CATALOG
        }
