"""
Nova Hardware Profiler, Model Catalog & Downloader with Live Progress.
Enables comparing Liquid 2.6B vs Qwen 2.5 Coder 1.5B with RAM & CPU Benchmarking.
"""

import os
import psutil
import urllib.request
import threading
from typing import Dict, Any, List, Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS_DIR = os.path.join(ROOT_DIR, "models")

OFFICIAL_MODELS_CATALOG = [
    {
        "id": "qwen2.5-coder-1.5b",
        "name": "Qwen 2.5 Coder (1.5B Instruct)",
        "ram_required_gb": 1.4,
        "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "size_mb": 986,
        "description": "El micro-modelo más eficiente para código, comandos PowerShell y JSON tool calling.",
        "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
        "recommended_for": "Equipos de bajo consumo (4GB - 8GB RAM)"
    },
    {
        "id": "liquid-2.6b",
        "name": "Liquid Foundation Model 2.5 (2.6B)",
        "ram_required_gb": 2.2,
        "filename": "LFM2.5-2.6B-Q4_0.gguf",
        "size_mb": 1520,
        "description": "Arquitectura de dinámica lineal LFM. Procesamiento en CPU ultra veloz y bajo consumo.",
        "url": "https://huggingface.co/LiquidAI/LFM-2.5-2.6B-GGUF/resolve/main/LFM2.5-2.6B-Q4_0.gguf",
        "recommended_for": "Equipos equilibrados (8GB - 16GB RAM)"
    },
    {
        "id": "llama3.2-3b",
        "name": "Llama 3.2 (3B Instruct)",
        "ram_required_gb": 2.9,
        "filename": "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        "size_mb": 2020,
        "description": "Excelente capacidad de razonamiento general y conversación en español.",
        "url": "https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        "recommended_for": "Equipos de 8GB - 16GB RAM"
    }
]

# Estado global de descarga en segundo plano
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
        """Devuelve los modelos disponibles en disco y del catálogo."""
        os.makedirs(MODELS_DIR, exist_ok=True)
        local_files = [f for f in os.listdir(MODELS_DIR) if f.endswith(".gguf")]

        # Detectar modelo activo (el primero encontrado, LFM tiene prioridad)
        active_file = ""
        for pref in ["LFM", "qwen", "llama", "Llama"]:
            match = next((f for f in local_files if pref.lower() in f.lower()), None)
            if match:
                active_file = match
                break
        if not active_file and local_files:
            active_file = local_files[0]

        catalog = []
        for m in OFFICIAL_MODELS_CATALOG:
            item = dict(m)
            is_downloaded = m["filename"] in local_files
            item["is_downloaded"] = is_downloaded
            item["downloaded"] = is_downloaded  # compatibilidad
            item["is_active"] = (m["filename"] == active_file)
            item["model_id"] = m["id"]
            if is_downloaded:
                filepath = os.path.join(MODELS_DIR, m["filename"])
                try:
                    item["size_mb"] = round(os.path.getsize(filepath) / (1024 * 1024), 1)
                except Exception:
                    pass
            catalog.append(item)

        # También incluir cualquier GGUF local que no esté en el catálogo
        catalog_filenames = {m["filename"] for m in OFFICIAL_MODELS_CATALOG}
        for fname in local_files:
            if fname not in catalog_filenames:
                fpath = os.path.join(MODELS_DIR, fname)
                try:
                    size_mb = round(os.path.getsize(fpath) / (1024 * 1024), 1)
                except Exception:
                    size_mb = 0
                catalog.append({
                    "id": fname,
                    "model_id": fname,
                    "name": fname,
                    "filename": fname,
                    "description": "Modelo local personalizado",
                    "size_mb": size_mb,
                    "is_downloaded": True,
                    "downloaded": True,
                    "is_active": (fname == active_file),
                    "ram_required_gb": round(size_mb / 700, 1),
                })

        return catalog

    @staticmethod
    def start_download(model_id: str) -> Dict[str, Any]:
        """Inicia la descarga de un modelo en segundo plano con reporte de progreso."""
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

                urllib.request.urlretrieve(target["url"], temp_path, reporthook=progress_hook)
                if os.path.exists(dest_path):
                    os.remove(dest_path)
                os.rename(temp_path, dest_path)
                DOWNLOAD_STATUS["progress_percent"] = 100
            except Exception as e:
                DOWNLOAD_STATUS["error"] = str(e)
            finally:
                DOWNLOAD_STATUS["is_downloading"] = False

        thread = threading.Thread(target=download_worker, daemon=True)
        thread.start()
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
        cpu_count = os.cpu_count() or 2

        try:
            import platform
            cpu_name = platform.processor() or f"{cpu_count} núcleos"
        except Exception:
            cpu_name = f"{cpu_count} núcleos"

        if total_ram_gb <= 4.5:
            recommended_model_id = "qwen2.5-coder-1.5b"
            tier = "Ultra-Light (4GB RAM)"
        elif total_ram_gb <= 8.5:
            recommended_model_id = "liquid-2.6b"
            tier = "Equilibrado (8GB RAM)"
        else:
            recommended_model_id = "liquid-2.6b"
            tier = "Alto Rendimiento (16GB RAM)"

        catalog = ModelManager.get_available_models()
        active_model = next((m for m in catalog if m.get("is_active")), None)

        return {
            "total_ram_gb": total_ram_gb,
            "ram_total_gb": total_ram_gb,       # alias para la UI
            "avail_ram_gb": avail_ram_gb,
            "used_ram_gb": used_ram_gb,
            "ram_percent": mem.percent,
            "cpu_cores": cpu_count,
            "cpu_name": cpu_name,
            "tier": tier,
            "recommended_model_id": recommended_model_id,
            "catalog": catalog,
            "available_models": catalog,        # alias que usa la UI
            "active_model": active_model or {}
        }
