"""
Nova Conversation & Project Session Manager (Real Local Persistence).
Stores conversation histories, workspaces and settings in JSON.
"""

import os
import json
import time
import logging
from typing import Dict, Any, List

logger = logging.getLogger("SessionManager")

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "sessions")
CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "user_settings.json")


class SessionManager:
    @staticmethod
    def _ensure_dirs():
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)

    @classmethod
    def list_sessions(cls) -> List[Dict[str, Any]]:
        cls._ensure_dirs()
        sessions = []
        try:
            for f in os.listdir(DATA_DIR):
                if f.endswith(".json"):
                    fpath = os.path.join(DATA_DIR, f)
                    try:
                        with open(fpath, "r", encoding="utf-8") as file:
                            data = json.load(file)
                            sessions.append({
                                "id": data.get("id", f.replace(".json", "")),
                                "title": data.get("title", "Conversación"),
                                "updated_at": data.get("updated_at", os.path.getmtime(fpath)),
                                "message_count": len(data.get("messages", []))
                            })
                    except Exception:
                        pass
            sessions.sort(key=lambda x: x["updated_at"], reverse=True)
        except Exception as e:
            logger.error(f"Error listing sessions: {e}")
        return sessions

    @classmethod
    def load_session(cls, session_id: str) -> Dict[str, Any]:
        cls._ensure_dirs()
        filepath = os.path.join(DATA_DIR, f"{session_id}.json")
        if os.path.exists(filepath):
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error loading session {session_id}: {e}")
        return {"id": session_id, "title": "Nueva tarea", "messages": []}

    @classmethod
    def save_session(cls, session_data: Dict[str, Any]) -> bool:
        cls._ensure_dirs()
        sid = session_data.get("id", str(int(time.time())))
        session_data["id"] = sid
        session_data["updated_at"] = time.time()
        filepath = os.path.join(DATA_DIR, f"{sid}.json")
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(session_data, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            logger.error(f"Error saving session {sid}: {e}")
            return False

    @classmethod
    def get_user_settings(cls) -> Dict[str, Any]:
        cls._ensure_dirs()
        defaults = {
            "dark_mode": False,
            "enable_rag": True,
            "enable_subagents": False,
            "context_window": 1536
        }
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    defaults.update(saved)
            except Exception:
                pass
        return defaults

    @classmethod
    def save_user_settings(cls, settings: Dict[str, Any]) -> bool:
        cls._ensure_dirs()
        try:
            current = cls.get_user_settings()
            current.update(settings)
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(current, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            logger.error(f"Error saving settings: {e}")
            return False
