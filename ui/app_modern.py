"""
Nova Modern Native Web-GUI Launcher (Zero-Electron / Ultralight WebView)
Features:
- Live RAM & CPU Tracker (Nova process + System RAM usage)
- Dynamic Model Switcher with hot-reload (compare Liquid 2.6B vs Qwen 1.5B)
- Background In-App Model Downloader with Progress Bar
"""

import os
import sys
import logging
import webview
import psutil
from typing import Dict, Any

logger = logging.getLogger("NovaGUI")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(ROOT_DIR)

from orchestrator import Orchestrator
from core.llm.hardware_auditor import HardwareAuditor, ModelManager

MODELS_DIR = os.path.join(ROOT_DIR, "models")


class NovaWebBridge:
    """JS-to-Python Bridge exposed via window.pywebview.api"""
    def __init__(self):
        self.orchestrator = Orchestrator()
        self.process = psutil.Process(os.getpid())
        self.active_model_file = self._detect_initial_model()

    def _detect_initial_model(self) -> str:
        if os.path.exists(MODELS_DIR):
            files = [f for f in os.listdir(MODELS_DIR) if f.endswith(".gguf")]
            if files:
                return files[0]
        return ""

    def send_prompt(self, user_prompt: str) -> Dict[str, Any]:
        """Procesa solicitud a través del bucle ReAct."""
        try:
            res = self.orchestrator.process_request(user_prompt)
        except Exception as e:
            logger.error(f"Error in orchestrator: {e}")
            res = {"text": f"Error interno: {e}", "status": "error"}
        res.update(self.get_system_telemetry())
        return res

    def get_hardware_audit(self) -> Dict[str, Any]:
        """Auditoría de hardware y lista de modelos."""
        audit = HardwareAuditor.audit_system()
        # Marcar modelo activo actual
        for m in audit.get("available_models", audit.get("catalog", [])):
            m["is_active"] = (m.get("filename") == self.active_model_file)
        active = next((m for m in audit.get("available_models", audit.get("catalog", []))
                       if m.get("is_active")), None)
        if active:
            audit["active_model"] = active
        return audit

    def get_system_telemetry(self) -> Dict[str, Any]:
        """Rastreador de RAM y CPU en tiempo real."""
        try:
            nova_ram_mb = round(self.process.memory_info().rss / (1024 * 1024), 1)
        except Exception:
            nova_ram_mb = 0
        mem = psutil.virtual_memory()
        return {
            "nova_ram_mb": nova_ram_mb,
            "system_ram_used_gb": round(mem.used / (1024 ** 3), 2),
            "system_ram_total_gb": round(mem.total / (1024 ** 3), 1),
            "system_ram_percent": mem.percent,
            "cpu_percent": psutil.cpu_percent(interval=None),
            "active_model": self.get_active_model()
        }

    def get_active_model(self) -> Dict[str, Any]:
        """Información del modelo actualmente activo."""
        if not self.active_model_file:
            self.active_model_file = self._detect_initial_model()

        if self.active_model_file:
            path = os.path.join(MODELS_DIR, self.active_model_file)
            size_mb = round(os.path.getsize(path) / (1024 * 1024), 1) if os.path.exists(path) else 0
            display_name = (
                "Liquid LFM 2.5 (2.6B)" if "LFM" in self.active_model_file else
                "Qwen 2.5 Coder (1.5B)" if "qwen" in self.active_model_file.lower() else
                "Llama 3.2 (3B)" if "llama" in self.active_model_file.lower() else
                self.active_model_file
            )
            return {
                "loaded": True,
                "filename": self.active_model_file,
                "name": display_name,
                "size_mb": size_mb
            }
        return {"loaded": False, "name": "Ninguno", "filename": "", "size_mb": 0}

    def switch_model(self, filename: str) -> Dict[str, Any]:
        """
        Cambia el modelo activo: descarga el anterior de RAM y carga el nuevo.
        Hot-reload real — no solo cambia el string.
        """
        target_path = os.path.join(MODELS_DIR, filename)
        if not os.path.exists(target_path):
            return {"status": "error", "message": f"El archivo {filename} no existe en disco."}

        if filename == self.active_model_file:
            return {"status": "ok", "message": "Ese modelo ya está activo.", "active_model": self.get_active_model()}

        logger.info(f"Switching model from {self.active_model_file} -> {filename}")
        self.active_model_file = filename

        # Hot-reload: recargar el motor embebido con el nuevo modelo
        try:
            engine = self.orchestrator.integrator.embedded_engine
            # Liberar modelo anterior de RAM
            if engine.llm is not None:
                del engine.llm
                engine.llm = None
                logger.info("Previous model freed from RAM.")

            # Cargar nuevo modelo
            engine.model_path = target_path
            success = engine.load_model()

            if success:
                logger.info(f"Model {filename} loaded successfully.")
                return {
                    "status": "success",
                    "message": f"Modelo cambiado a {filename}",
                    "active_model": self.get_active_model()
                }
            else:
                return {"status": "error", "message": "No se pudo cargar el modelo."}
        except Exception as e:
            logger.error(f"Error switching model: {e}")
            return {"status": "error", "message": f"Error al cambiar modelo: {e}"}

    def start_download_model(self, model_id: str) -> Dict[str, Any]:
        """Inicia la descarga de un modelo oficial (ej: Qwen 1.5B)."""
        return ModelManager.start_download(model_id)

    def get_download_progress(self) -> Dict[str, Any]:
        """Consulta el estado del progreso de la descarga en vivo."""
        return ModelManager.get_download_progress()


def launch_gui():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    bridge = NovaWebBridge()

    window = webview.create_window(
        title="Nova AI",
        url=html_path,
        js_api=bridge,
        width=1100,
        height=780,
        min_size=(880, 600),
        background_color="#f7f7f8"
    )
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
