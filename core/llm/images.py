"""Image attachments for vision-capable backends.

Local GGUF models in Nova have no multimodal projector, so images are only
accepted by cloud providers. Files are validated before they leave the machine:
size cap, extension and magic bytes must agree, and the base64 payload is built
once. Nothing here loads a model or touches the network.
"""

from __future__ import annotations

import base64
import os
from typing import Dict, Iterable, List

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 4
MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class ImageError(ValueError):
    """An attachment the harness refuses to send; the message is user-facing."""


def _sniff_mime(head: bytes) -> str:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return ""


def load_image(path: str) -> Dict[str, str]:
    raw_path = str(path or "").strip().strip('"').strip("'")
    if not raw_path:
        raise ImageError("Falta la ruta de la imagen.")
    resolved = os.path.abspath(os.path.expanduser(raw_path))
    if not os.path.isfile(resolved):
        raise ImageError(f"No existe la imagen: {raw_path}")
    extension = os.path.splitext(resolved)[1].lower()
    expected = MIME_BY_EXT.get(extension)
    if not expected:
        raise ImageError(
            f"Formato no soportado ({extension or 'sin extensión'}). Usa PNG, JPEG, WEBP o GIF."
        )
    size = os.path.getsize(resolved)
    if size <= 0:
        raise ImageError(f"La imagen está vacía: {raw_path}")
    if size > MAX_IMAGE_BYTES:
        limit_mb = MAX_IMAGE_BYTES // (1024 * 1024)
        raise ImageError(f"La imagen supera {limit_mb} MB: {raw_path}")
    try:
        with open(resolved, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise ImageError(f"No pude leer la imagen {raw_path}: {exc.strerror or exc}") from exc

    sniffed = _sniff_mime(data[:16])
    if not sniffed:
        raise ImageError(f"El archivo no parece una imagen PNG/JPEG/WEBP/GIF: {raw_path}")
    if sniffed != expected:
        raise ImageError(
            f"La extensión {extension} no coincide con el contenido ({sniffed}): {raw_path}"
        )
    return {"mime": sniffed, "data": base64.b64encode(data).decode("ascii")}


def load_images(paths: Iterable[str]) -> List[Dict[str, str]]:
    items = [str(path) for path in (paths or []) if str(path or "").strip()]
    if not items:
        return []
    if len(items) > MAX_IMAGES:
        raise ImageError(f"Máximo {MAX_IMAGES} imágenes por turno.")
    return [load_image(path) for path in items]


def data_url(image: Dict[str, str]) -> str:
    mime = str((image or {}).get("mime") or "").strip()
    data = str((image or {}).get("data") or "").strip()
    if not mime or not data:
        raise ImageError("Imagen adjunta inválida.")
    return f"data:{mime};base64,{data}"
