"""
Nova Modern Native Web-GUI Launcher (Zero-Electron / Ultralight WebView)
Uses Microsoft Edge Chromium (WebView2) native to Windows.
Integrates Hardware Auditor and In-Memory Local Model Detection.
"""

import os
import sys
import webview
import psutil
from typing import Dict, Any

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(ROOT_DIR)

from orchestrator import Orchestrator
from core.llm.hardware_auditor import HardwareAuditor, OFFICIAL_MODELS_CATALOG


class NovaWebBridge:
    """JS-to-Python Bridge exposed via window.pywebview.api"""
    def __init__(self):
        self.orchestrator = Orchestrator()
        self.process = psutil.Process(os.getpid())
        self.models_dir = os.path.join(ROOT_DIR, "models")

    def send_prompt(self, user_prompt: str) -> Dict[str, Any]:
        res = self.orchestrator.process_request(user_prompt)
        ram_mb = round(self.process.memory_info().rss / (1024 * 1024), 1)
        res["ram_mb"] = ram_mb
        return res

    def get_hardware_audit(self) -> Dict[str, Any]:
        """Provides hardware recommendations for first-time launch."""
        return HardwareAuditor.audit_system()

    def get_active_model(self) -> Dict[str, Any]:
        """Checks for existing .gguf models in models/ directory."""
        if not os.path.exists(self.models_dir):
            return {"loaded": False, "name": "Ninguno"}

        files = [f for f in os.listdir(self.models_dir) if f.endswith(".gguf")]
        if files:
            active_name = files[0]
            # Human friendly display name
            display_name = "Liquid LFM 2.5 (2.6B)" if "LFM" in active_name else active_name
            return {
                "loaded": True,
                "filename": active_name,
                "name": display_name
            }
        return {"loaded": False, "name": "Ninguno"}


def launch_gui():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    bridge = NovaWebBridge()

    window = webview.create_window(
        title="Nova AI — Autonomous Agent (Local-First)",
        url=html_path,
        js_api=bridge,
        width=1050,
        height=740,
        min_size=(850, 580),
        background_color="#030712"
    )
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
