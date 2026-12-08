"""Turn user-chosen files and conversations into chunks of local RAG memory."""

from __future__ import annotations

import os
from typing import Any, Dict, List

from core.memory.engine import MemoryEngine
from core.security.policy import PolicyError

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".htm",
    ".css",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".csv",
    ".log",
    ".tex",
    ".sql",
    ".sh",
    ".bat",
    ".ps1",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".xml",
}
MAX_FILE_BYTES = 2_000_000
MAX_PDF_PAGES = 200
MAX_MESSAGES = 400
MAX_CONVERSATION_CHUNKS = 240


class DocumentIngestor:
    """Policy-checked ingestion for the "Memorias" panel."""

    def __init__(
        self,
        policy: Any,
        memory: MemoryEngine,
        *,
        max_file_bytes: int = MAX_FILE_BYTES,
        max_chunks: int = 120,
    ):
        self.policy = policy
        self.memory = memory
        self.max_file_bytes = max(1024, int(max_file_bytes))
        self.max_chunks = max(1, int(max_chunks))

    # ── Files ────────────────────────────────────────────────────────
    def ingest_path(self, raw_path: str) -> Dict[str, Any]:
        raw = str(raw_path or "").strip().strip('"')
        if not raw or "\x00" in raw:
            return {"status": "error", "path": raw, "error": "Ruta inválida."}
        try:
            target = self.policy.resolve_path(raw, allow_outside=True)
        except PolicyError as exc:
            return {"status": "error", "path": raw, "error": str(exc)}

        inside = self._inside_workspace(target)
        if not inside and self.policy.external_action() == "deny":
            return {
                "status": "error",
                "path": raw,
                "error": "Acceso denegado: policy.external_directory está en 'deny'.",
            }
        level = self.policy.secret_level(target)
        if level in {"private", "env"}:
            return {
                "status": "error",
                "path": raw,
                "error": "No se indexan credenciales ni claves privadas en la memoria.",
            }
        if level == "protected":
            return {
                "status": "error",
                "path": raw,
                "error": "No se indexan carpetas internas como .git, models o node_modules.",
            }
        if not os.path.isfile(target):
            return {"status": "error", "path": raw, "error": "Archivo no encontrado."}

        try:
            size = os.path.getsize(target)
        except OSError as exc:
            return {"status": "error", "path": raw, "error": str(exc)}
        if size <= 0:
            return {"status": "error", "path": raw, "error": "El archivo está vacío."}
        if size > self.max_file_bytes:
            limit_mb = round(self.max_file_bytes / (1024 * 1024), 1)
            size_mb = round(size / (1024 * 1024), 1)
            return {
                "status": "error",
                "path": raw,
                "error": (
                    f"Archivo demasiado grande ({size_mb} MB). "
                    f"Tu perfil de hardware permite hasta {limit_mb} MB por documento."
                ),
            }

        text, error = self._extract_text(target)
        if error:
            return {"status": "error", "path": raw, "error": error}
        if not text.strip():
            return {"status": "error", "path": raw, "error": "El archivo no contiene texto legible."}

        source = self._source_for(target, inside)
        label = os.path.basename(target)
        result = self.memory.ingest_document(
            text,
            source=source,
            metadata={"kind": "document", "label": label, "path": target, "bytes": size},
            max_chunks=self.max_chunks,
        )
        result.update({"path": target, "label": label})
        return result

    # ── Conversations ────────────────────────────────────────────────
    def ingest_messages(
        self,
        messages: List[Dict[str, Any]],
        session_id: str,
        title: str = "",
    ) -> Dict[str, Any]:
        if not isinstance(messages, list) or not messages:
            return {"status": "error", "error": "La conversación no tiene mensajes."}
        source = f"conversación:{session_id}"
        label = str(title or "").strip() or "Conversación"
        indexed = 0
        added = 0
        duplicates = 0
        budget = MAX_CONVERSATION_CHUNKS
        # The newest messages matter most when the store hits its cap.
        offset = max(0, len(messages) - MAX_MESSAGES)
        recent = list(enumerate(messages[offset:], start=offset))
        for index, message in reversed(recent):
            if budget <= 0:
                break
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "user").lower()
            who = "Usuario" if role in {"user", "system"} else "Nova"
            content = str(message.get("content") or "").strip()
            if len(content) < 8:
                continue
            result = self.memory.ingest_document(
                f"{who}: {content}",
                source=source,
                metadata={
                    "kind": "conversation",
                    "label": label,
                    "session": session_id,
                    "index": index,
                    "role": role,
                },
                max_chunks=4,
                persist=False,
            )
            indexed += 1
            added += int(result.get("added") or 0)
            duplicates += int(result.get("duplicates") or 0)
            budget -= int(result.get("chunks") or 0)
        if not indexed:
            return {"status": "error", "error": "No hay mensajes con texto para indexar."}
        self.memory.save()
        return {
            "status": "success",
            "source": source,
            "label": label,
            "messages": indexed,
            "added": added,
            "duplicates": duplicates,
        }

    # ── Sources ──────────────────────────────────────────────────────
    def sources(self) -> List[Dict[str, Any]]:
        return self.memory.sources()

    def forget(self, source: str) -> Dict[str, Any]:
        removed = self.memory.forget_source(source)
        return {"status": "success", "removed": removed}

    # ── Internals ────────────────────────────────────────────────────
    def _inside_workspace(self, target: str) -> bool:
        try:
            root = os.path.normcase(os.path.realpath(self.policy.root))
            candidate = os.path.normcase(os.path.realpath(target))
            return os.path.commonpath([root, candidate]) == root
        except (ValueError, OSError):
            return False

    def _source_for(self, target: str, inside: bool) -> str:
        if inside:
            relative = os.path.relpath(target, self.policy.root).replace(os.sep, "/")
            return f"archivo:{relative}"
        return f"archivo:{target.replace(os.sep, '/')}"

    def _extract_text(self, target: str) -> tuple[str, str]:
        ext = os.path.splitext(target)[1].lower()
        if ext == ".pdf":
            return self._extract_pdf(target)
        if ext == ".docx":
            return self._extract_docx(target)
        if ext and ext not in TEXT_EXTENSIONS:
            return "", f"Extensión no soportada ({ext}). Usa texto, Markdown, código, PDF o DOCX."
        try:
            with open(target, "rb") as handle:
                raw = handle.read(self.max_file_bytes + 1)
        except OSError as exc:
            return "", f"No se pudo leer el archivo: {exc}"
        if b"\x00" in raw[:4096]:
            return "", "El archivo parece binario, no texto."
        return raw.decode("utf-8", errors="replace"), ""

    @staticmethod
    def _extract_pdf(target: str) -> tuple[str, str]:
        try:
            import pdfplumber
        except ImportError:
            return "", "PDF no soportado: instala pdfplumber desde requirements-extra.txt."
        try:
            with pdfplumber.open(target) as pdf:
                pages = [page.extract_text() or "" for page in pdf.pages[:MAX_PDF_PAGES]]
        except Exception as exc:
            return "", f"No se pudo extraer el PDF: {exc}"
        return "\n\n".join(pages), ""

    @staticmethod
    def _extract_docx(target: str) -> tuple[str, str]:
        try:
            import docx
        except ImportError:
            return "", "DOCX no soportado: instala python-docx desde requirements-extra.txt."
        try:
            document = docx.Document(target)
            parts = [paragraph.text for paragraph in document.paragraphs]
            for table in document.tables:
                for row in table.rows:
                    parts.append(" | ".join(cell.text for cell in row.cells))
        except Exception as exc:
            return "", f"No se pudo extraer el DOCX: {exc}"
        return "\n".join(part for part in parts if part.strip()), ""
