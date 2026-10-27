"""
Nova Modern Native Web-GUI Launcher (Zero-Electron / Ultralight WebView)
Uses Microsoft Edge Chromium (WebView2) native to Windows.
Memory Footprint: ~40-60 MB RAM.
"""

import os
import sys
import webview
import psutil
from typing import Dict, Any

# Ensure project root in PATH
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(ROOT_DIR)

from orchestrator import Orchestrator


class NovaWebBridge:
    """JS-to-Python Bridge exposed via window.pywebview.api"""
    def __init__(self):
        self.orchestrator = Orchestrator()
        self.process = psutil.Process(os.getpid())

    def send_prompt(self, user_prompt: str) -> Dict[str, Any]:
        """Receives user input from HTML, executes ReAct loop, and returns JSON."""
        res = self.orchestrator.process_request(user_prompt)
        ram_mb = round(self.process.memory_info().rss / (1024 * 1024), 1)
        res["ram_mb"] = ram_mb
        return res

    def get_system_status(self) -> Dict[str, Any]:
        return {
            "version": "2.8.0 SOTA",
            "ram_mb": round(self.process.memory_info().rss / (1024 * 1024), 1),
            "cpu_percent": psutil.cpu_percent(interval=None)
        }


def launch_gui():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    bridge = NovaWebBridge()

    window = webview.create_window(
        title="Nova AI — Autonomous Agent (Local-First)",
        url=html_path,
        js_api=bridge,
        width=1000,
        height=720,
        min_size=(800, 550),
        background_color="#030712"
    )
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
