"""
Nova Conversation & Project Session Manager (Real Local Persistence).
Stores conversation histories, workspaces and settings in JSON.

Session ids arrive from the GUI, so they are validated before touching the
filesystem and every mutation is size-capped: a session file is untrusted input.
"""

import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

from core.agent.todos import normalize_todos
from core.security.redact import redact_secrets

logger = logging.getLogger("SessionManager")

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "sessions")
CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "user_settings.json")

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GGUF_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.gguf$", re.IGNORECASE)
MAX_SESSION_FILE_BYTES = 2_000_000
MAX_SESSION_FILES = 500
MAX_MESSAGES = 400
MAX_MESSAGE_CHARS = 40_000
MAX_TITLE_CHARS = 120
MAX_FOLDER_CHARS = 40
MAX_WORKSPACE_CHARS = 300
MAX_SUMMARY_CHARS = 4000
CONTEXT_WINDOW_MIN = 256
CONTEXT_WINDOW_MAX = 8192
ALLOWED_ROLES = {"user", "assistant", "nova", "system"}


def _atomic_write_text(path: str, text: str) -> None:
    """Write via a temp file so a crash never leaves a truncated JSON."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def _backup_file(path: str) -> None:
    try:
        if os.path.isfile(path):
            shutil.copyfile(path, path + ".bak")
    except OSError as exc:
        logger.warning("No se pudo crear copia de seguridad de %s: %s", path, exc)


def _read_json_dict(path: str, max_bytes: int) -> Optional[Dict[str, Any]]:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > max_bytes:
            return None
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


class SessionManager:
    # ── Guards ───────────────────────────────────────────────────────
    @staticmethod
    def validate_session_id(session_id: Any) -> str:
        sid = str(session_id or "").strip()
        if not SESSION_ID_RE.fullmatch(sid):
            raise ValueError("Identificador de sesión inválido.")
        return sid

    @classmethod
    def _session_path(cls, session_id: Any) -> str:
        sid = cls.validate_session_id(session_id)
        root = os.path.realpath(DATA_DIR)
        target = os.path.realpath(os.path.join(root, f"{sid}.json"))
        if os.path.commonpath([root, target]) != root:
            raise ValueError("Ruta de sesión fuera del directorio de datos.")
        return target

    @staticmethod
    def _sanitize_folder(value: Any) -> str:
        text = re.sub(r"[\x00-\x1f\x7f]", "", str(value or ""))
        return re.sub(r"\s+", " ", text).strip()[:MAX_FOLDER_CHARS]

    @staticmethod
    def _sanitize_workspace(value: Any) -> str:
        """The folder a conversation was worked in, or "" when it is unknown.

        Only absolute paths survive: this field decides which project the sidebar
        files the chat under, and a relative one could mean any folder.
        """
        text = re.sub(r"[\x00-\x1f\x7f]", "", str(value or ""))
        text = re.sub(r"\s+", " ", text).strip()[:MAX_WORKSPACE_CHARS]
        return text if os.path.isabs(text) else ""

    @staticmethod
    def _sanitize_messages(messages: Any) -> List[Dict[str, Any]]:
        if not isinstance(messages, list):
            return []
        sanitized: List[Dict[str, Any]] = []
        for item in messages[:MAX_MESSAGES]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "user")).lower()
            if role not in ALLOWED_ROLES:
                role = "user"
            content = redact_secrets(str(item.get("content", ""))[:MAX_MESSAGE_CHARS])
            entry: Dict[str, Any] = {"role": role, "content": content}
            thinking = item.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                entry["thinking"] = redact_secrets(thinking[:MAX_MESSAGE_CHARS])
            duration = item.get("duration")
            if isinstance(duration, (int, float)) and duration >= 0:
                entry["duration"] = min(float(duration), 86_400.0)
            sanitized.append(entry)
        return sanitized

    @staticmethod
    def _sanitize_todos(raw: Any) -> List[Dict[str, str]]:
        return normalize_todos(raw)

    @staticmethod
    def _sanitize_summary(value: Any) -> str:
        """Cap and clean the compacted context block; secrets never survive."""
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value or ""))
        return redact_secrets(text).strip()[:MAX_SUMMARY_CHARS]

    # ── Sessions ─────────────────────────────────────────────────────
    @staticmethod
    def _ensure_dirs():
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)

    @classmethod
    def list_sessions(cls) -> List[Dict[str, Any]]:
        cls._ensure_dirs()
        sessions = []
        try:
            names = sorted(
                name for name in os.listdir(DATA_DIR)
                if name.endswith(".json") and not name.startswith(".")
            )[:MAX_SESSION_FILES]
        except OSError as exc:
            logger.error(f"Error listing sessions: {exc}")
            return []
        for name in names:
            fpath = os.path.join(DATA_DIR, name)
            if os.path.islink(fpath) or not os.path.isfile(fpath):
                continue
            try:
                if os.path.getsize(fpath) > MAX_SESSION_FILE_BYTES:
                    continue
                with open(fpath, "r", encoding="utf-8") as file:
                    data = json.load(file)
                if not isinstance(data, dict):
                    continue
                raw_id = str(data.get("id") or name[:-5])
                if not SESSION_ID_RE.fullmatch(raw_id):
                    continue
                messages = data.get("messages")
                sessions.append({
                    "id": raw_id,
                    "title": str(data.get("title") or "Conversación")[:MAX_TITLE_CHARS],
                    "updated_at": float(data.get("updated_at") or os.path.getmtime(fpath)),
                    "message_count": len(messages) if isinstance(messages, list) else 0,
                    "pinned": bool(data.get("pinned")),
                    "folder": cls._sanitize_folder(data.get("folder")),
                    "workspace": cls._sanitize_workspace(data.get("workspace")),
                })
            except (OSError, ValueError, TypeError):
                continue
        sessions.sort(key=lambda item: item["updated_at"], reverse=True)
        return sessions

    @classmethod
    def load_session(cls, session_id: str) -> Dict[str, Any]:
        cls._ensure_dirs()
        filepath = cls._session_path(session_id)
        data = _read_json_dict(filepath, MAX_SESSION_FILE_BYTES)
        if data is None:
            data = _read_json_dict(filepath + ".bak", MAX_SESSION_FILE_BYTES)
            if data is not None:
                logger.warning("Sesión %s corrupta; recuperada desde la copia .bak", session_id)
        if data is not None:
            data["messages"] = cls._sanitize_messages(data.get("messages"))
            data["pinned"] = bool(data.get("pinned"))
            data["folder"] = cls._sanitize_folder(data.get("folder"))
            data["workspace"] = cls._sanitize_workspace(data.get("workspace"))
            data["todos"] = cls._sanitize_todos(data.get("todos"))
            data["summary"] = cls._sanitize_summary(data.get("summary"))
            return data
        return {
            "id": str(session_id),
            "title": "Nueva tarea",
            "messages": [],
            "pinned": False,
            "folder": "",
            "workspace": "",
            "todos": [],
            "summary": "",
        }

    @classmethod
    def save_session(cls, session_data: Dict[str, Any]) -> bool:
        cls._ensure_dirs()
        if not isinstance(session_data, dict):
            return False
        try:
            sid = cls.validate_session_id(session_data.get("id"))
        except ValueError:
            return False

        # Saving a conversation must not silently drop pin/folder metadata that
        # the sidebar owns; they are preserved unless the caller sends them.
        existing: Dict[str, Any] = {}
        existing_ok = False
        try:
            path = cls._session_path(sid)
            loaded = _read_json_dict(path, MAX_SESSION_FILE_BYTES)
            if loaded is not None:
                existing = loaded
                existing_ok = True
        except ValueError:
            return False

        pinned = session_data["pinned"] if "pinned" in session_data else existing.get("pinned")
        folder = session_data["folder"] if "folder" in session_data else existing.get("folder")
        workspace = (
            session_data["workspace"] if "workspace" in session_data else existing.get("workspace")
        )
        todos = session_data["todos"] if "todos" in session_data else existing.get("todos")
        summary = session_data["summary"] if "summary" in session_data else existing.get("summary")
        payload = {
            "id": sid,
            "title": str(session_data.get("title") or "Conversación")[:MAX_TITLE_CHARS],
            "messages": cls._sanitize_messages(session_data.get("messages")),
            "pinned": bool(pinned),
            "folder": cls._sanitize_folder(folder),
            "workspace": cls._sanitize_workspace(workspace),
            "todos": cls._sanitize_todos(todos),
            "summary": cls._sanitize_summary(summary),
            "updated_at": time.time(),
        }
        try:
            encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            return False
        if len(encoded.encode("utf-8")) > MAX_SESSION_FILE_BYTES:
            logger.warning("Sesión %s demasiado grande; no se guardó.", sid)
            return False
        try:
            if existing_ok:
                _backup_file(path)
            _atomic_write_text(path, encoded)
            return True
        except (OSError, ValueError) as exc:
            logger.error(f"Error saving session {sid}: {exc}")
            return False

    @classmethod
    def fork_session(cls, session_id: str, title: str = "") -> Dict[str, Any]:
        """Copy a conversation into a new session so the original stays intact."""
        source_id = cls.validate_session_id(session_id)
        if not cls.session_exists(source_id):
            return {"status": "error", "error": "La conversación no existe."}
        source = cls.load_session(source_id)
        messages = source.get("messages") or []
        if not messages:
            return {"status": "error", "error": "No se puede bifurcar una conversación vacía."}
        new_id = f"fork-{uuid.uuid4().hex[:10]}"
        base_title = str(title or "").strip() or f"Copia de {source.get('title') or 'Conversación'}"
        payload = {
            "id": new_id,
            "title": base_title[:MAX_TITLE_CHARS],
            "messages": messages,
            "todos": source.get("todos") or [],
        }
        if not cls.save_session(payload):
            return {"status": "error", "error": "No se pudo guardar la copia de la conversación."}
        saved = cls.load_session(new_id)
        return {"status": "success", "session": saved, "source": source_id}

    @classmethod
    def session_exists(cls, session_id: Any) -> bool:
        try:
            return os.path.isfile(cls._session_path(session_id))
        except ValueError:
            return False

    @classmethod
    def latest_session_id(cls) -> str:
        sessions = cls.list_sessions()
        return str(sessions[0]["id"]) if sessions else ""

    @classmethod
    def export_markdown(cls, session_id: str) -> Dict[str, Any]:
        """Render a stored conversation as a redacted Markdown transcript."""
        try:
            sid = cls.validate_session_id(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not cls.session_exists(sid):
            return {"status": "error", "error": "La conversación no existe."}
        data = cls.load_session(sid)
        title = redact_secrets(str(data.get("title") or "Conversación")).strip()
        title = title[:MAX_TITLE_CHARS] or "Conversación"
        messages = data.get("messages") or []
        labels = {"user": "Usuario", "assistant": "Nova", "nova": "Nova", "system": "Sistema"}
        lines = [f"# {title}", "", f"> Sesión `{sid}` · {len(messages)} mensajes", ""]
        for message in messages:
            content = str(message.get("content") or "").strip()
            if not content:
                continue
            role = str(message.get("role") or "user")
            lines.extend([f"## {labels.get(role, 'Usuario')}", "", content, ""])
        return {
            "status": "success",
            "id": sid,
            "title": title,
            "text": "\n".join(lines).strip() + "\n",
        }

    @classmethod
    def append_turn(
        cls,
        session_id: str,
        messages: List[Dict[str, Any]],
        title_hint: str = "",
        workspace: str = "",
    ) -> bool:
        """Append new messages to a stored conversation, keeping its metadata.

        Used by headless runs and the local API; the GUI keeps its own richer
        copies (thinking, durations) and saves the whole list after a turn.
        ``workspace`` re-stamps the project the turn was actually worked in, so a
        conversation follows the folder it was last written in.
        """
        sid = cls.validate_session_id(session_id)
        current = cls.load_session(sid)
        combined = list(current.get("messages") or []) + list(messages or [])
        title = str(current.get("title") or "").strip()
        if title in {"", "Nueva tarea", "Conversación"} and title_hint:
            title = redact_secrets(re.sub(r"\s+", " ", str(title_hint))).strip()[:80]
        payload = {
            "id": sid,
            "title": title or "Conversación",
            "messages": combined[-MAX_MESSAGES:],
        }
        stamped = cls._sanitize_workspace(workspace)
        if stamped:
            payload["workspace"] = stamped
        return cls.save_session(payload)

    @classmethod
    def truncate(cls, session_id: str, keep: int) -> Dict[str, Any]:
        """Drop the newest messages so only `keep` remain (rewind support).

        Metadata (title, pin, folder, todos) survives because `save_session`
        keeps whatever the caller does not send.
        """
        wanted = max(0, int(keep or 0))
        try:
            sid = cls.validate_session_id(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        current = cls.load_session(sid)
        messages = list(current.get("messages") or [])
        if wanted > len(messages):
            return {
                "status": "error",
                "error": f"La conversación tiene {len(messages)} mensajes, no {wanted}.",
            }
        removed = len(messages) - wanted
        if not removed:
            return {"status": "success", "id": sid, "removed": 0, "messages": messages}
        saved = cls.save_session(
            {"id": sid, "title": str(current.get("title") or "Conversación"), "messages": messages[:wanted]}
        )
        if not saved:
            return {"status": "error", "error": "No se pudo guardar la conversación recortada."}
        return {"status": "success", "id": sid, "removed": removed, "messages": messages[:wanted]}

    @classmethod
    def compact(cls, session_id: str, summary: str, keep_last: int = 6) -> Dict[str, Any]:
        """Replace the oldest messages with a context block (the /compact move).

        Only the tail survives in `messages`; the summary lives in its own field
        so the GUI, the CLI and the prompt builder all read the same thing. The
        conversation keeps growing from there — nothing is deleted behind Nova's
        back, and `--export` before compacting is how the full transcript is kept.
        """
        try:
            sid = cls.validate_session_id(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        block = cls._sanitize_summary(summary)
        if not block:
            return {"status": "error", "error": "El resumen está vacío; no se compacta nada."}
        current = cls.load_session(sid)
        messages = list(current.get("messages") or [])
        keep = max(0, int(keep_last))
        if len(messages) <= keep:
            return {
                "status": "success",
                "id": sid,
                "removed": 0,
                "messages": messages,
                "summary": current.get("summary") or "",
                "message": "La conversación ya es corta; no hace falta compactarla.",
            }
        dropped = len(messages) - keep
        saved = cls.save_session(
            {
                "id": sid,
                "title": str(current.get("title") or "Conversación"),
                "messages": messages[-keep:] if keep else [],
                "summary": block,
            }
        )
        if not saved:
            return {"status": "error", "error": "No se pudo guardar la conversación compactada."}
        return {
            "status": "success",
            "id": sid,
            "removed": dropped,
            "kept": keep,
            "messages": messages[-keep:] if keep else [],
            "summary": block,
            "message": f"Compactada: {dropped} mensaje(s) reemplazados por un bloque de contexto.",
        }

    @classmethod
    def delete_session(cls, session_id: str) -> Dict[str, Any]:
        try:
            path = cls._session_path(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not os.path.isfile(path):
            return {"status": "error", "error": "La conversación ya no existe."}
        try:
            os.remove(path)
        except OSError as exc:
            logger.error(f"Error deleting session {session_id}: {exc}")
            return {"status": "error", "error": "No se pudo borrar la conversación."}
        return {"status": "success", "id": str(session_id)}

    @classmethod
    def set_session_pinned(cls, session_id: str, pinned: Any) -> Dict[str, Any]:
        return cls._update_metadata(session_id, pinned=bool(pinned))

    @classmethod
    def set_session_folder(cls, session_id: str, folder: Any) -> Dict[str, Any]:
        return cls._update_metadata(session_id, folder=cls._sanitize_folder(folder))

    @classmethod
    def set_session_todos(cls, session_id: str, todos: Any) -> Dict[str, Any]:
        return cls._update_metadata(session_id, todos=cls._sanitize_todos(todos))

    @classmethod
    def set_session_title(cls, session_id: str, title: Any) -> Dict[str, Any]:
        return cls._update_metadata(session_id, title=title)

    @classmethod
    def update_session_metadata(
        cls,
        session_id: str,
        title: Any = None,
        pinned: Any = None,
        folder: Any = None,
    ) -> Dict[str, Any]:
        changes: Dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if pinned is not None:
            changes["pinned"] = pinned
        if folder is not None:
            changes["folder"] = folder
        if not changes:
            return {"status": "error", "error": "Nada que actualizar."}
        return cls._update_metadata(session_id, **changes)

    @classmethod
    def _update_metadata(cls, session_id: str, **changes: Any) -> Dict[str, Any]:
        """Rewrite only sidebar metadata so pinning does not reorder by date."""
        try:
            path = cls._session_path(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_SESSION_FILE_BYTES:
            if "todos" not in changes:
                return {"status": "error", "error": "La conversación no existe."}
            # A plan can be written before the conversation is saved.
            data: Dict[str, Any] = {
                "id": str(session_id),
                "title": "Nueva tarea",
                "messages": [],
                "pinned": False,
                "folder": "",
            }
        else:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    return {"status": "error", "error": "La conversación está dañada."}
            except (OSError, ValueError, TypeError) as exc:
                logger.error(f"Error updating session {session_id}: {exc}")
                return {"status": "error", "error": "No se pudo actualizar la conversación."}
        try:
            if "title" in changes:
                clean = redact_secrets(
                    re.sub(r"\s+", " ", str(changes["title"] or "")).strip()
                )[:MAX_TITLE_CHARS]
                if clean:
                    data["title"] = clean
            if "pinned" in changes:
                data["pinned"] = bool(changes["pinned"])
            if "folder" in changes:
                data["folder"] = cls._sanitize_folder(changes["folder"])
            if "todos" in changes:
                data["todos"] = cls._sanitize_todos(changes["todos"])
            encoded = json.dumps(data, ensure_ascii=False, indent=2)
            _backup_file(path)
            _atomic_write_text(path, encoded)
        except (OSError, ValueError, TypeError) as exc:
            logger.error(f"Error updating session {session_id}: {exc}")
            return {"status": "error", "error": "No se pudo actualizar la conversación."}
        return {
            "status": "success",
            "id": str(session_id),
            "title": str(data.get("title") or "Conversación")[:MAX_TITLE_CHARS],
            "pinned": bool(data.get("pinned")),
            "folder": cls._sanitize_folder(data.get("folder")),
            "todos": cls._sanitize_todos(data.get("todos")),
        }

    # ── Settings ─────────────────────────────────────────────────────
    @staticmethod
    def _sanitize_settings(raw: Any) -> Dict[str, Any]:
        defaults = {
            "dark_mode": False,
            "enable_rag": True,
            "enable_subagents": False,
            "context_window": 1536,
            "permission_mode": "balanced",
            "model_file": "",
            "rag_max_file_mb": 0,
            "plan_mode": False,
            "network_allow": None,
        }
        if not isinstance(raw, dict):
            return defaults
        model = os.path.basename(str(raw.get("model_file") or "").strip())
        if GGUF_NAME_RE.fullmatch(model):
            defaults["model_file"] = model
        for key in ("dark_mode", "enable_rag", "enable_subagents", "plan_mode"):
            if key in raw:
                defaults[key] = bool(raw[key])
        if "permission_mode" in raw:
            mode = str(raw["permission_mode"]).lower()
            if mode in {"strict", "balanced", "autonomous"}:
                defaults["permission_mode"] = mode
        if "context_window" in raw:
            try:
                value = int(raw["context_window"])
            except (TypeError, ValueError):
                value = defaults["context_window"]
            defaults["context_window"] = max(CONTEXT_WINDOW_MIN, min(CONTEXT_WINDOW_MAX, value))
        defaults["rag_max_file_mb"] = SessionManager._clamp_file_mb(raw.get("rag_max_file_mb"), 0)
        if "network_allow" in raw:
            defaults["network_allow"] = SessionManager._sanitize_hosts(raw.get("network_allow"))
        return defaults

    @staticmethod
    def _sanitize_hosts(value: Any) -> List[str]:
        items = re.split(r"[\s,;]+", value) if isinstance(value, str) else list(value or ())
        hosts: List[str] = []
        for item in items:
            name = str(item or "").strip().lower()
            name = re.sub(r"^https?://", "", name).rstrip(".")
            name = name.split("/", 1)[0].split(":", 1)[0]
            if name and len(name) <= 120 and re.fullmatch(r"[a-z0-9.*_-]+", name):
                if name not in hosts:
                    hosts.append(name)
        return hosts[:50]

    @staticmethod
    def _clamp_file_mb(value: Any, fallback: float) -> float:
        try:
            number = float(value or 0)
        except (TypeError, ValueError):
            return fallback
        if number <= 0:
            return 0
        return round(max(1.0, min(256.0, number)), 1)

    @classmethod
    def get_user_settings(cls) -> Dict[str, Any]:
        cls._ensure_dirs()
        data = _read_json_dict(CONFIG_FILE, 64_000)
        if data is None:
            data = _read_json_dict(CONFIG_FILE + ".bak", 64_000)
        if data is not None:
            return cls._sanitize_settings(data)
        return cls._sanitize_settings({})

    @classmethod
    def save_user_settings(cls, settings: Dict[str, Any]) -> bool:
        cls._ensure_dirs()
        if not isinstance(settings, dict):
            return False
        current = cls.get_user_settings()
        patch: Dict[str, Any] = {}
        for key in ("dark_mode", "enable_rag", "enable_subagents", "plan_mode"):
            if key in settings:
                patch[key] = bool(settings[key])
        if "permission_mode" in settings:
            mode = str(settings["permission_mode"]).lower()
            if mode in {"strict", "balanced", "autonomous"}:
                patch["permission_mode"] = mode
        if "model_file" in settings:
            model = os.path.basename(str(settings["model_file"] or "").strip())
            if GGUF_NAME_RE.fullmatch(model):
                patch["model_file"] = model
        if "context_window" in settings:
            try:
                value = int(settings["context_window"])
            except (TypeError, ValueError):
                value = current["context_window"]
            patch["context_window"] = max(CONTEXT_WINDOW_MIN, min(CONTEXT_WINDOW_MAX, value))
        if "rag_max_file_mb" in settings:
            patch["rag_max_file_mb"] = cls._clamp_file_mb(
                settings["rag_max_file_mb"], current.get("rag_max_file_mb", 0)
            )
        if "network_allow" in settings:
            patch["network_allow"] = cls._sanitize_hosts(settings["network_allow"])
        current.update(patch)
        try:
            if _read_json_dict(CONFIG_FILE, 64_000) is not None:
                _backup_file(CONFIG_FILE)
            _atomic_write_text(CONFIG_FILE, json.dumps(current, ensure_ascii=False, indent=2))
            return True
        except OSError as exc:
            logger.error(f"Error saving settings: {exc}")
            return False
