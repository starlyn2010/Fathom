"""GUI-facing facade over the hardware profiler and the official model catalog.

Kept as a stable import for ui/app_modern.py; the real logic lives in
core/hardware/profile.py and core/llm/model_catalog.py.
"""

from __future__ import annotations

import os
import threading
import urllib.parse
import urllib.request
from typing import Any, Dict, List

from core.hardware import profile as hardware_profile
from core.llm import gguf, model_catalog

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS_DIR = os.path.join(ROOT_DIR, "models")

OFFICIAL_MODELS_CATALOG = model_catalog.MODELS

DOWNLOAD_STATUS: Dict[str, Any] = {
    "is_downloading": False,
    "model_id": "",
    "progress_percent": 0,
    "downloaded_mb": 0,
    "total_mb": 0,
    "error": None,
}


class ModelManager:
    @staticmethod
    def get_available_models() -> List[Dict[str, Any]]:
        os.makedirs(MODELS_DIR, exist_ok=True)
        models = model_catalog.local_models(MODELS_DIR)
        result: List[Dict[str, Any]] = []
        for item in models:
            entry = dict(item)
            entry["description"] = item.get("notes", "")
            entry["is_active"] = False
            entry["downloaded"] = bool(item.get("installed"))
            entry["is_downloaded"] = bool(item.get("installed"))
            if entry["installed"] and not entry.get("architecture"):
                info = gguf.describe(str(entry.get("path", "")))
                entry["architecture"] = info.get("architecture", "")
                entry["native_context"] = info.get("context_length", 0)
            result.append(entry)
        return result

    @staticmethod
    def start_download(model_id: str) -> Dict[str, Any]:
        global DOWNLOAD_STATUS
        if DOWNLOAD_STATUS["is_downloading"]:
            return {"status": "error", "message": "Ya hay una descarga en curso."}

        target = model_catalog.get(model_id)
        if not target:
            return {"status": "error", "message": "Modelo no encontrado en el catálogo oficial."}

        token = ""
        if target.get("gated"):
            token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN") or ""
            if not token:
                return {
                    "status": "error",
                    "message": "Este modelo requiere aceptar su licencia en Hugging Face y HF_TOKEN.",
                }

        def download_worker():
            global DOWNLOAD_STATUS
            DOWNLOAD_STATUS["is_downloading"] = True
            DOWNLOAD_STATUS["model_id"] = model_id
            DOWNLOAD_STATUS["progress_percent"] = 0
            DOWNLOAD_STATUS["error"] = None

            dest_path = os.path.join(MODELS_DIR, target["filename"])
            temp_path = dest_path + ".downloading"
            url = target["url"]
            if token:
                url = url + "?token=" + urllib.parse.quote(token)

            try:
                def progress_hook(block_num, block_size, total_size):
                    downloaded = block_num * block_size
                    if total_size > 0:
                        DOWNLOAD_STATUS["progress_percent"] = min(100, int(downloaded / total_size * 100))
                        DOWNLOAD_STATUS["downloaded_mb"] = round(downloaded / (1024 * 1024), 1)
                        DOWNLOAD_STATUS["total_mb"] = round(total_size / (1024 * 1024), 1)

                opener = urllib.request.build_opener()
                opener.addheaders = [("User-Agent", "Nova-AI/3.0")]
                urllib.request.install_opener(opener)
                urllib.request.urlretrieve(url, temp_path, reporthook=progress_hook)

                if os.path.exists(dest_path):
                    os.remove(dest_path)
                os.rename(temp_path, dest_path)
                DOWNLOAD_STATUS["progress_percent"] = 100
            except Exception as exc:
                DOWNLOAD_STATUS["error"] = str(exc)
                try:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                except OSError:
                    pass
            finally:
                DOWNLOAD_STATUS["is_downloading"] = False

        threading.Thread(target=download_worker, daemon=True).start()
        return {"status": "started", "model_id": model_id}

    @staticmethod
    def get_download_progress() -> Dict[str, Any]:
        return DOWNLOAD_STATUS


class HardwareAuditor:
    @staticmethod
    def audit_system() -> Dict[str, Any]:
        hardware = hardware_profile.detect(MODELS_DIR)
        return hardware_profile.ui_payload(hardware, MODELS_DIR)
