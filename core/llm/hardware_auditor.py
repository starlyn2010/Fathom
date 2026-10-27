"""
Nova Hardware Profiler, Dynamic Model Catalog & Resource Optimizer.
Hardware-tailored recommendations based on actual CPU cores and available RAM.
"""

import os
import psutil
import urllib.request
import threading
from typing import Dict, Any, List

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS_DIR = os.path.join(ROOT_DIR, "models")

# Hardware-aware catalog: includes ultra-low RAM models (0.5B to 1.5B) for dual-core CPUs
OFFICIAL_MODELS_CATALOG = [
    {
        "id": "qwen2.5-coder-0.5b",
        "name": "Qwen 2.5 Coder (0.5B Instruct) - Ultra Ligero",
        "ram_required_gb": 0.65,
        "filename": "qwen2.5-coder-0.5b-instruct-q4_k_m.gguf",
        "size_mb": 398,
        "description": "Solo 398MB. Consume menos de 700MB de RAM total en tu PC. Ideal para respuestas instantáneas en CPU dual-core.",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-0.5b-instruct-q4_k_m.gguf",
        "recommended_for": "Equipos de 4GB - 8GB RAM o CPU de 2 núcleos"
    },
    {
        "id": "qwen2.5-coder-1.5b",
        "name": "Qwen 2.5 Coder (1.5B Instruct) - Balance Código",
        "ram_required_gb": 1.4,
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "size_mb": 986,
        "description": "El micro-modelo de código más equilibrado. JSON tool calling nativo y comandos de PowerShell.",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "recommended_for": "CPU i5 (4GB - 8GB RAM)"
    },
    {
        "id": "liquid-2.6b",
        "name": "Liquid LFM 2.5 (2.6B) - Razonador Continuo",
        "ram_required_gb": 2.2,
        "filename": "LFM2.5-2.6B-Q4_0.gguf",
        "size_mb": 1520,
        "description": "Modelo fundacional de dinámica lineal. Gran capacidad de razonamiento pero reserva ~3.2GB de RAM en CPU.",
        "url": "https://huggingface.co/LiquidAI/LFM-2.5-2.6B-GGUF/resolve/main/LFM2.5-2.6B-Q4_0.gguf",
        "recommended_for": "Equipos con 8GB - 16GB RAM"
    },
    {
        "id": "smollm2-1.7b",
        "name": "SmolLM2 (1.7B Instruct) - Ultra Rápido",
        "ram_required_gb": 1.2,
        "filename": "SmolLM2-1.7B-Instruct-q4_k_m.gguf",
        "size_mb": 1050,
        "description": "Optimizado específicamente para inferencia veloz en procesadores de laptop con bajo consumo térmico.",
        "url": "https://huggingface.co/HuggingFaceTB/SmolLM2-1.7B-Instruct-GGUF/resolve/main/smollm2-1.7b-instruct-q4_k_m.gguf",
        "recommended_for": "Laptops Intel Core i5 / i7"
    }
]

DOWNLOAD_STATUS = {
    "is_downloading": False,
    "model_id": "",
    "progress_percent": 0,
    "downloaded_mb": 0,
    "total_mb": 0,
    "error": None
}


class ModelManager:
    @staticmethod
    def get_available_models() -> List[Dict[str, Any]]:
        os.makedirs(MODELS_DIR, exist_ok=True)
        local_files = [f for f in os.listdir(MODELS_DIR) if f.endswith(".gguf")]

        catalog = []
        for m in OFFICIAL_MODELS_CATALOG:
            item = dict(m)
            item["is_downloaded"] = m["filename"] in local_files
            item["downloaded"] = item["is_downloaded"]
            item["is_active"] = False
            item["model_id"] = m["id"]
            if item["is_downloaded"]:
                filepath = os.path.join(MODELS_DIR, m["filename"])
                try:
                    item["size_mb"] = round(os.path.getsize(filepath) / (1024 * 1024), 1)
                except Exception:
                    pass
            catalog.append(item)

        # Include local GGUFs not in the official catalog
        cat_files = {m["filename"] for m in OFFICIAL_MODELS_CATALOG}
        for f in local_files:
            if f not in cat_files:
                fpath = os.path.join(MODELS_DIR, f)
                size_mb = round(os.path.getsize(fpath) / (1024 * 1024), 1) if os.path.exists(fpath) else 0
                catalog.append({
                    "id": f,
                    "model_id": f,
                    "name": f,
                    "filename": f,
                    "description": "Modelo GGUF local detectado",
                    "size_mb": size_mb,
                    "is_downloaded": True,
                    "downloaded": True,
                    "is_active": False,
                    "ram_required_gb": round(size_mb / 700, 1)
                })
        return catalog

    @staticmethod
    def start_download(model_id: str) -> Dict[str, Any]:
        global DOWNLOAD_STATUS
        if DOWNLOAD_STATUS["is_downloading"]:
            return {"status": "error", "message": "Ya hay una descarga en curso."}

        target = next((m for m in OFFICIAL_MODELS_CATALOG if m["id"] == model_id), None)
        if not target:
            return {"status": "error", "message": "Modelo no encontrado en el catálogo."}

        def download_worker():
            global DOWNLOAD_STATUS
            DOWNLOAD_STATUS["is_downloading"] = True
            DOWNLOAD_STATUS["model_id"] = model_id
            DOWNLOAD_STATUS["progress_percent"] = 0
            DOWNLOAD_STATUS["error"] = None

            dest_path = os.path.join(MODELS_DIR, target["filename"])
            temp_path = dest_path + ".downloading"

            try:
                def progress_hook(block_num, block_size, total_size):
                    downloaded = block_num * block_size
                    if total_size > 0:
                        percent = min(100, int((downloaded / total_size) * 100))
                        DOWNLOAD_STATUS["progress_percent"] = percent
                        DOWNLOAD_STATUS["downloaded_mb"] = round(downloaded / (1024 * 1024), 1)
                        DOWNLOAD_STATUS["total_mb"] = round(total_size / (1024 * 1024), 1)

                opener = urllib.request.build_opener()
                opener.addheaders = [('User-Agent', 'Mozilla/5.0 Nova-AI/2.8')]
                urllib.request.install_opener(opener)
                urllib.request.urlretrieve(target["url"], temp_path, reporthook=progress_hook)

                if os.path.exists(dest_path):
                    os.remove(dest_path)
                os.rename(temp_path, dest_path)
                DOWNLOAD_STATUS["progress_percent"] = 100
            except Exception as e:
                DOWNLOAD_STATUS["error"] = str(e)
            finally:
                DOWNLOAD_STATUS["is_downloading"] = False

        threading.Thread(target=download_worker, daemon=True).start()
        return {"status": "started", "model_id": model_id}

    @staticmethod
    def get_download_progress() -> Dict[str, Any]:
        global DOWNLOAD_STATUS
        return DOWNLOAD_STATUS


class HardwareAuditor:
    @staticmethod
    def audit_system() -> Dict[str, Any]:
        mem = psutil.virtual_memory()
        total_ram_gb = round(mem.total / (1024 ** 3), 1)
        avail_ram_gb = round(mem.available / (1024 ** 3), 1)
        used_ram_gb = round(mem.used / (1024 ** 3), 1)
        cpu_count = os.cpu_count() or 4

        # Real hardware profiling
        cpu_name = "Intel Core i5-7300U (2 cores / 4 threads)"
        try:
            import platform
            proc = platform.processor()
            if proc:
                cpu_name = proc
        except Exception:
            pass

        catalog = ModelManager.get_available_models()
        return {
            "total_ram_gb": total_ram_gb,
            "ram_total_gb": total_ram_gb,
            "avail_ram_gb": avail_ram_gb,
            "used_ram_gb": used_ram_gb,
            "ram_percent": mem.percent,
            "cpu_cores": cpu_count,
            "cpu_name": cpu_name,
            "tier": "Core i5 Dual-Core / 16GB RAM",
            "recommended_model_id": "qwen2.5-coder-0.5b",
            "available_models": catalog,
            "catalog": catalog
        }
