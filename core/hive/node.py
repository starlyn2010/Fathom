"""Identidad de un nodo Hive: manifiesto local, token y clave de flota cifrada."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from core.hive.crypto import HiveCrypto


PREVIEW_HINT = "(vista previa: el nodo está en la red local o por Tailscale)"
NODE_FILE = "node.json"


@dataclass
class HiveNode:
    name: str = "fathom-node"
    host: str = "127.0.0.1"
    port: int = 4096
    token: str = ""
    phrase_b64: str = ""
    capabilities: List[str] = field(default_factory=list)
    created_at: str = ""

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


def _node_path(root: str) -> str:
    return os.path.join(str(root), ".fathom", NODE_FILE)


def _mask_phrase(phrase: str, token: str) -> str:
    """La frase nunca va en claro a disco: se cifra con el token del nodo."""
    return HiveCrypto(token).encrypt_text(phrase)


def save_node(root: str, node: HiveNode, phrase: str = "") -> str:
    """Guarda el manifiesto en <.fathom/node.json>; la frase va cifrada con el token."""
    directory = os.path.join(str(root), ".fathom")
    os.makedirs(directory, exist_ok=True)
    data = asdict(node)
    if phrase:
        data["phrase_b64"] = _mask_phrase(phrase, node.token)
    with open(_node_path(root), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    return _node_path(root)


def load_node(root: str) -> Optional[HiveNode]:
    """Lee el manifiesto; devuelve None si esta PC aún no es nodo Hive."""
    path = _node_path(root)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return HiveNode(**{k: data.get(k) for k in HiveNode.__dataclass_fields__})


def phrase_of(node: HiveNode) -> Optional[str]:
    """Descifra la frase de la flota guardada (solo en esta PC, con su token)."""
    if not node.phrase_b64 or not node.token:
        return None
    try:
        return HiveCrypto(node.token).decrypt_text(node.phrase_b64)
    except Exception:
        return None


def fingerprint(text: str) -> str:
    """Huella corta para enseñar la clave sin mostrarla."""
    digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()
    return ":".join(digest[i : i + 4] for i in range(0, 16, 4))


def capabilities(orchestrator: Any) -> List[str]:
    """Qué sabe hacer este nodo, declarado para que otros puedan enrutarlo."""
    caps: List[str] = []
    try:
        api = orchestrator.gateway.api_status()
    except Exception:
        api = {}
    if api.get("enabled"):
        caps.append(f"api:{api.get('provider') or 'cloud'}")
        if api.get("model"):
            caps.append(f"model:{api.get('model')}")
    caps.append("agent")
    caps.append("steer")
    return caps


def new_node(name: str, host: str, port: int, phrase: str) -> HiveNode:
    """Manifiesto nuevo con token aleatorio (el que usa --serve)."""
    return HiveNode(
        name=name or "fathom-node",
        host=host or "127.0.0.1",
        port=int(port or 4096),
        token=secrets.token_urlsafe(24),
        phrase_b64="",  # save_node la cifra en el manifiesto
    )
