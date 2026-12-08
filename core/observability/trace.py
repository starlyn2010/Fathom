"""Structured JSONL traces plus an append-only tool audit log."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Dict


class Tracer:
    def __init__(self, traces_path: str, audit_path: str, enabled: bool = True, max_bytes: int = 2_000_000):
        self.traces_path = traces_path
        self.audit_path = audit_path
        self.enabled = enabled
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        if self.enabled:
            os.makedirs(os.path.dirname(traces_path) or ".", exist_ok=True)

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:12]

    def emit(self, kind: str, **fields: Any) -> None:
        if not self.enabled:
            return
        record = {"ts": time.time(), "kind": kind}
        record.update(fields)
        self._append(self.traces_path, record)

    def audit_tool(self, **fields: Any) -> None:
        if not self.enabled:
            return
        record = {"ts": time.time(), "kind": "tool"}
        record.update(fields)
        self._append(self.audit_path, record)

    def _append(self, path: str, record: Dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            try:
                self._rotate(path)
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except Exception:
                pass

    def _rotate(self, path: str) -> None:
        try:
            if os.path.exists(path) and os.path.getsize(path) > self.max_bytes:
                backup = path + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.replace(path, backup)
        except Exception:
            pass
