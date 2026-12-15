"""Cifrado de Fathom Hive con la stdlib: flujo HMAC-SHA256 (tipo Fernet).

Sin dependencias externas: PBKDF2 deriva la clave desde la frase compartida
de la flota, cada mensaje usa un IV aleatorio y autenticación HMAC. No es
AES — es un cifrado de flujo correcto y auditável a propósito, documentado
como tal; para producción podrías sustituirlo por `cryptography` sin cambiar
la API.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets


MAGIC = b"FHV1"
SALT_LEN = 16
IV_LEN = 16
ITERATIONS = 200_000
_HEADER_LEN = len(MAGIC) + SALT_LEN + IV_LEN + 32  # magic + salt + iv + tag


class HiveCrypto:
    """Frase de la flota -> clave -> cifrar/descifrar con autenticación."""

    def __init__(self, phrase: str) -> None:
        cleaned = str(phrase or "").strip()
        if len(cleaned) < 8:
            raise ValueError("La frase de la flota debe tener al menos 8 caracteres.")
        self.phrase = cleaned

    @staticmethod
    def _derive(phrase: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac(
            "sha256", phrase.encode("utf-8"), salt, ITERATIONS, dklen=32
        )

    @staticmethod
    def _keystream(key: bytes, iv: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            out += hmac.new(key, iv + counter.to_bytes(8, "big"), hashlib.sha256).digest()
            counter += 1
        return bytes(out[:length])

    def encrypt(self, data: bytes) -> bytes:
        salt = os.urandom(SALT_LEN)
        iv = os.urandom(IV_LEN)
        key = self._derive(self.phrase, salt)
        stream = self._keystream(key, iv, len(data))
        cipher = bytes(a ^ b for a, b in zip(data, stream))
        tag = hmac.new(key, MAGIC + salt + iv + cipher, hashlib.sha256).digest()
        return MAGIC + salt + iv + cipher + tag

    def decrypt(self, blob: bytes) -> bytes:
        if len(blob) < _HEADER_LEN or blob[: len(MAGIC)] != MAGIC:
            raise ValueError("Mensaje Hive inválido o corrupto.")
        salt = blob[len(MAGIC) : len(MAGIC) + SALT_LEN]
        iv = blob[len(MAGIC) + SALT_LEN : len(MAGIC) + SALT_LEN + IV_LEN]
        cipher = blob[len(MAGIC) + SALT_LEN + IV_LEN : -32]
        tag = blob[-32:]
        key = self._derive(self.phrase, salt)
        expected = hmac.new(key, MAGIC + salt + iv + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, tag):
            raise ValueError("Autenticación Hive fallida: la frase no es la correcta.")
        stream = self._keystream(key, iv, len(cipher))
        return bytes(a ^ b for a, b in zip(cipher, stream))

    def encrypt_text(self, text: str) -> str:
        return base64.b64encode(self.encrypt(text.encode("utf-8"))).decode("ascii")

    def decrypt_text(self, encoded: str) -> str:
        return self.decrypt(base64.b64decode(encoded)).decode("utf-8")


def new_phrase(word_count: int = 4) -> str:
    """Frase de flota legible y memorizable (para copiar en ambos PCs)."""
    words = [
        "faro", "mar", "rio", "luz", "veta", "cauce", "odon", "puerto",
        "brisa", "sable", "roble", "nieve", "campo", "onda", "isla", "duna",
    ]
    return "-".join(secrets.choice(words) for _ in range(max(2, word_count)))
