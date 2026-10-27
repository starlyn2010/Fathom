"""
Nova Modern Native Web-GUI Launcher (Zero-Electron / Ultralight WebView)
Features:
- Stop Generation (Instant Token Abort)
- Persistent Chat Sessions & History saving to disk
- Real Project & Workspace explorer
- Modular Settings (RAG On/Off, Sub-Agents On/Off, Context Tokens)
- Dark / Light Mode Toggle
- RAM & CPU Optimizer
"""

import os
import sys
import logging
import webview
import psutil
from typing import Dict, Any, List

logger = logging.getLogger("NovaGUI")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(ROOT_DIR)

from orchestrator import Orchestrator
from core.llm.hardware_auditor import HardwareAuditor, ModelManager
from core.memory.session_manager import SessionManager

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

    def abort_response(self) -> Dict[str, Any]:
        """Detiene inmediatamente la generación de texto del LLM (Stop Button)."""
        logger.info("User requested generation abort.")
        try:
            engine = self.orchestrator.integrator.embedded_engine
            engine.abort_generation()
            return {"status": "aborted"}
        except Exception as e:
            logger.error(f"Error aborting: {e}")
            return {"status": "error", "message": str(e)}

    def get_hardware_audit(self) -> Dict[str, Any]:
        """Auditoría de hardware y lista de modelos."""
        audit = HardwareAuditor.audit_system()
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
                "Qwen 2.5 (0.5B) - 650MB RAM" if "0.5b" in self.active_model_file.lower() else
                "Liquid LFM 2.5 (2.6B)" if "LFM" in self.active_model_file else
                "Qwen 2.5 Coder (1.5B)" if "qwen" in self.active_model_file.lower() else
                "SmolLM2 (1.7B)" if "smol" in self.active_model_file.lower() else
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
        """Hot-reload real del modelo en RAM."""
        target_path = os.path.join(MODELS_DIR, filename)
        if not os.path.exists(target_path):
            return {"status": "error", "message": f"El archivo {filename} no existe en disco."}

        if filename == self.active_model_file:
            return {"status": "ok", "message": "Ese modelo ya está activo.", "active_model": self.get_active_model()}

        logger.info(f"Switching model: {self.active_model_file} -> {filename}")
        self.active_model_file = filename

        try:
            engine = self.orchestrator.integrator.embedded_engine
            if engine.llm is not None:
                del engine.llm
                engine.llm = None
            engine.model_path = target_path
            success = engine.load_model()

            if success:
                return {
                    "status": "success",
                    "message": f"Modelo cambiado a {filename}",
                    "active_model": self.get_active_model()
                }
            return {"status": "error", "message": "No se pudo cargar el modelo."}
        except Exception as e:
            return {"status": "error", "message": f"Error al cambiar modelo: {e}"}

    def start_download_model(self, model_id: str) -> Dict[str, Any]:
        return ModelManager.start_download(model_id)

    def get_download_progress(self) -> Dict[str, Any]:
        return ModelManager.get_download_progress()

    # =========================================================================
    # REAL PERSISTENCE & SESSION MANAGEMENT
    # =========================================================================
    def get_saved_sessions(self) -> List[Dict[str, Any]]:
        return SessionManager.list_sessions()

    def load_session_history(self, session_id: str) -> Dict[str, Any]:
        return SessionManager.load_session(session_id)

    def save_current_session(self, session_data: Dict[str, Any]) -> Dict[str, Any]:
        success = SessionManager.save_session(session_data)
        return {"status": "success" if success else "error"}

    def get_user_settings(self) -> Dict[str, Any]:
        return SessionManager.get_user_settings()

    def update_user_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        SessionManager.save_user_settings(settings)
        # Apply to orchestrator
        if "context_window" in settings:
            try:
                self.orchestrator.integrator.embedded_engine.n_ctx = int(settings["context_window"])
            except Exception:
                pass
        return {"status": "success"}

    # =========================================================================
    # WORKSPACE & ARTIFACTS EXPLORER
    # =========================================================================
    def get_workspace_files(self) -> List[Dict[str, Any]]:
        files = []
        try:
            for entry in os.listdir(ROOT_DIR):
                full_path = os.path.join(ROOT_DIR, entry)
                if os.path.isfile(full_path) and not entry.startswith("."):
                    ext = os.path.splitext(entry)[1].lower().replace(".", "")
                    size_kb = round(os.path.getsize(full_path) / 1024, 1)
                    files.append({
                        "name": entry,
                        "path": full_path,
                        "ext": ext or "txt",
                        "size_kb": size_kb
                    })
        except Exception as e:
            logger.error(f"Error reading workspace: {e}")
        return files[:10]

    def read_file_content(self, filename: str) -> Dict[str, Any]:
        target = os.path.join(ROOT_DIR, os.path.basename(filename))
        if not os.path.exists(target):
            return {"status": "error", "message": "Archivo no encontrado"}
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(2500)
            return {"status": "success", "filename": os.path.basename(filename), "content": content}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def get_recent_memories(self) -> List[str]:
        try:
            mem_engine = self.orchestrator.memory
            if hasattr(mem_engine, "storage") and hasattr(mem_engine.storage, "memories"):
                mems = [m.content for m in mem_engine.storage.memories[-5:]]
                return mems if mems else ["Memoria inicializada sin registros previos."]
        except Exception:
            pass
        return ["Sistema ReAct listo. 0 telemetría activa."]


def launch_gui():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    bridge = NovaWebBridge()

    def on_closing():
        logger.info("Window closing: aborting active generation & cleaning up.")
        try:
            bridge.abort_response()
        except Exception:
            pass
        os._exit(0)

    window = webview.create_window(
        title="Nova AI — Autonomous Desktop Agent",
        url=html_path,
        js_api=bridge,
        width=1160,
        height=820,
        min_size=(920, 640),
        background_color="#ffffff"
    )
    window.events.closing += on_closing
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
