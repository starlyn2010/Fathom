"""Cliente Hive: habla con el servidor de Fathom de OTRA máquina por HTTP.

El nodo remoto corre `fathom.py --serve --host 0.0.0.0 --port P --token T`.
Aquí solo se usa la stdlib (urllib) y todo va con el token del manifiesto.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from core.hive.crypto import HiveCrypto
from core.hive.node import HiveNode


class HiveClient:
    """Un nodo remoto: /health, /chat, /steer, /abort y envíos cifrados."""

    def __init__(self, node: HiveNode, phrase: str = "") -> None:
        self.node = node
        self.crypto = HiveCrypto(phrase) if phrase else None

    # ── transporte ───────────────────────────────────────────────────
    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self.node.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if self.node.token:
            headers["Authorization"] = f"Bearer {self.node.token}"
            headers["X-Nova-Token"] = self.node.token
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300] if exc.fp else ""
            raise ConnectionError(f"{self.node.name} respondió HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(
                f"No se pudo conectar con {self.node.name} en {self.node.base_url}: {exc.reason}"
            ) from exc
        try:
            return json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return {"raw": raw}

    # ── acciones ─────────────────────────────────────────────────────
    def health(self) -> Dict[str, Any]:
        return self._request("GET", "/health")

    def profile(self) -> Dict[str, Any]:
        return self._request("GET", "/profile")

    def chat(self, prompt: str, session_id: str = "") -> Dict[str, Any]:
        return self._request("POST", "/chat", {"prompt": prompt, "session_id": session_id})

    def steer(self, text: str, session_id: str = "") -> Dict[str, Any]:
        return self._request("POST", "/steer", {"text": text, "session_id": session_id})

    def abort(self) -> Dict[str, Any]:
        return self._request("POST", "/abort", {})

    def approve(self, approval_id: str, approved: bool, remember: bool = False) -> Dict[str, Any]:
        return self._request(
            "POST", "/approve", {"id": approval_id, "approved": approved, "remember": remember}
        )

    def sessions(self) -> Any:
        return self._request("GET", "/sessions")

    # ── cifrado de flota ─────────────────────────────────────────────
    def send_file(self, path: str, session_id: str = "") -> Dict[str, Any]:
        """Sube un archivo cifrado con la frase de la flota y lo entrega al agente."""
        if self.crypto is None:
            raise ValueError("Este nodo no tiene frase de flota configurada.")
        with open(path, "rb") as fh:
            blob = fh.read()
        encoded = base64.b64encode(self.crypto.encrypt(blob)).decode("ascii")
        name = __import__("os").path.basename(path)
        return self._request(
            "POST",
            "/chat",
            {
                "prompt": (
                    f"Te envío el archivo {name} cifrado con la clave de la flota. "
                    f"Contenido en base64 (FHV1):\n{encoded}"
                ),
                "session_id": session_id,
            },
        )

    def describe(self) -> Dict[str, Any]:
        """Manifiesto visible para la CLI: nombre, dirección y capacidades."""
        return {
            "name": self.node.name,
            "base_url": self.node.base_url,
            "capabilities": list(self.node.capabilities or []),
        }
