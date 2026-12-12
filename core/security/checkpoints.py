"""Per-run file snapshots so a turn can be undone without git.

Before a write, an edit or a patch the previous bytes are copied under
`data/checkpoints/<session>/<run>/` — one entry per file an `apply_patch` names,
so an added file is deleted again and an updated or deleted one comes back.
Secrets, private keys and files outside the workspace are never copied;
`undo_last` restores the newest snapshot of a session and removes files the run
created. `rewind` walks back to any listed run and can also cut the saved
transcript, which is why each manifest records the conversation length captured
at that point. What a `run_command` touched is not recoverable: only the file
tools Nova can read before executing are snapshot.

Turns that never touch a file have no manifest, so they also land in
`data/checkpoints/<session>/turns.json` — the turn ledger `list_for_session`
merges with the snapshots and the conversation scope rewinds from. Each ledger
entry also carries the line count the turn changed (`added`/`removed`), measured
against the snapshot backups, so a listing can say what a rewind would discard;
`turn_diff` shows the same comparison as unified text.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.security.policy import PolicyError, PolicyEngine, parse_patch_summary
from core.security.redact import redact_secrets

MAX_SNAPSHOTS_PER_SESSION = 12
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
DIFF_MAX_LINES = 4000
DIFF_MAX_FILES = 12
DIFF_TEXT_MAX_LINES = 400
WRITE_TOOLS = {"write_file", "edit_file"}
PATCH_TOOL = "apply_patch"
REWIND_SCOPES = ("code", "conversation", "both")
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe(name: str, fallback: str = "run") -> str:
    cleaned = SAFE_NAME.sub("_", str(name or "").strip())[:80].strip("._")
    return cleaned or fallback


def _diff_lines(data: Optional[bytes]) -> Optional[List[str]]:
    """Split one version into lines, or None when it is too big to measure."""
    if data is None:
        return []
    if len(data) > MAX_FILE_BYTES:
        return None
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines if len(lines) <= DIFF_MAX_LINES else None


def _count_diff(before: Optional[bytes], after: Optional[bytes]) -> Optional[Tuple[int, int]]:
    """Added and removed lines between two versions; None if either is too big."""
    a = _diff_lines(before)
    b = _diff_lines(after)
    if a is None or b is None:
        return None
    if not a or not b:
        return len(b), len(a)
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        removed += i2 - i1
        added += j2 - j1
    return added, removed


def _atomic_write_bytes(path: str, data: bytes) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".fathom-", dir=directory)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def _looks_binary(*blobs: Optional[bytes]) -> bool:
    return any(data is not None and b"\x00" in data[:4096] for data in blobs)


def _unified_diff(path: str, before: Optional[bytes], after: Optional[bytes]) -> Optional[str]:
    """Unified diff text for one file, or None when it cannot be shown."""
    if _looks_binary(before, after):
        return None
    a = _diff_lines(before)
    b = _diff_lines(after)
    if a is None or b is None:
        return None
    if a == b:
        return ""
    return "\n".join(
        difflib.unified_diff(
            a,
            b,
            fromfile=f"{path} (antes)",
            tofile=f"{path} (ahora)",
            lineterm="",
        )
    )


class CheckpointStore:
    def __init__(self, data_dir: str, policy: PolicyEngine):
        self.root = os.path.realpath(os.path.abspath(data_dir))
        self.policy = policy
        self.directory = os.path.join(self.root, "checkpoints")
        self._lock = threading.Lock()

    # ── Capture ──────────────────────────────────────────────────────
    @staticmethod
    def capture_paths(tool: str, args: Dict[str, Any]) -> List[str]:
        """Archivos que esta acción puede escribir, antes de que exista en disco.

        `apply_patch` se mide con el mismo parser que la política y el ejecutor
        (`parse_patch_summary`): si aquí se leyera otro set de rutas, el turno
        dejaría copias de archivos que no cambió y ninguna del que sí cambió.
        """
        if tool in WRITE_TOOLS:
            return [str(args.get("path", "") or "")]
        if tool == PATCH_TOOL:
            return [path for _action, path in parse_patch_summary(str(args.get("patch_text", "") or ""))]
        return []

    def capture(
        self,
        run_id: str,
        session_id: str,
        tool: str,
        args: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        raw_paths = self.capture_paths(tool, args)
        if not raw_paths:
            return None
        run_dir = os.path.join(self.directory, _safe(session_id, "default"), _safe(run_id, uuid.uuid4().hex))
        manifest_path = os.path.join(run_dir, "manifest.json")
        captured: List[Dict[str, Any]] = []
        with self._lock:
            manifest = self._read_manifest(manifest_path) or {
                "run_id": str(run_id),
                "session": str(session_id or ""),
                "created": time.time(),
                # The paths below are relative to THIS project folder. A rewind is
                # only meaningful while that folder is still the workspace.
                "workspace": self.policy.root,
                "entries": [],
            }
            total = sum(int(item.get("size") or 0) for item in manifest["entries"])
            for raw_path in raw_paths:
                target = self._target(raw_path)
                if target is None:
                    continue
                relative = os.path.relpath(target, self.policy.root).replace("\\", "/")
                if any(entry.get("path") == relative for entry in manifest["entries"]):
                    continue
                entry: Dict[str, Any] = {"path": relative, "existed": os.path.isfile(target)}
                if entry["existed"]:
                    size = os.path.getsize(target)
                    if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES:
                        entry["skipped"] = "demasiado grande"
                    else:
                        backup_name = f"{len(manifest['entries']):03d}.bin"
                        try:
                            with open(target, "rb") as source:
                                data = source.read(MAX_FILE_BYTES + 1)
                            _atomic_write_bytes(os.path.join(run_dir, backup_name), data)
                            entry["backup"] = backup_name
                            entry["size"] = len(data)
                            total += len(data)
                        except OSError:
                            entry["skipped"] = "no se pudo leer"
                manifest["entries"].append(entry)
                captured.append(entry)
            if not captured:
                return None
            self._write_manifest(manifest_path, manifest)
            self._prune(session_id)
        first = captured[0]
        return {
            "run_id": run_id,
            "path": first["path"],
            "existed": first["existed"],
            "skipped": first.get("skipped", ""),
            "files": [entry["path"] for entry in captured],
        }

    # ── Undo / rewind ────────────────────────────────────────────────
    def _manifest_path(self, session_id: str, run_id: str) -> Optional[str]:
        """Path of the manifest for one run, or None when nothing was captured."""
        candidate = os.path.join(
            self.directory,
            _safe(session_id, "default"),
            _safe(run_id, uuid.uuid4().hex),
            "manifest.json",
        )
        return candidate if os.path.isfile(candidate) else None

    def mark_history(self, session_id: str, run_id: str, history_len: int) -> bool:
        """Remember how many transcript messages existed before this turn.

        Without a snapshot there is nothing to rewind to, so the marker is
        skipped instead of creating an empty checkpoint directory.
        """
        manifest_path = self._manifest_path(session_id, run_id)
        if manifest_path is None:
            return False
        with self._lock:
            manifest = self._read_manifest(manifest_path)
            if manifest is None:
                return False
            manifest["history_len"] = max(0, int(history_len))
            self._write_manifest(manifest_path, manifest)
        return True

    def history_len_for(self, session_id: str, run_id: str) -> Optional[int]:
        manifest_path = self._manifest_path(session_id, run_id)
        if manifest_path is not None:
            manifest = self._read_manifest(manifest_path)
            if isinstance(manifest, dict) and manifest.get("history_len") is not None:
                return self._as_count(manifest.get("history_len"))
        marker = self.turn_record(session_id, run_id)
        if marker is not None and marker.get("history_len") is not None:
            return self._as_count(marker.get("history_len"))
        return None

    @staticmethod
    def _as_count(value: Any) -> Optional[int]:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return None

    # ── Registro de turnos (rebobinar la charla) ─────────────────────
    def _turns_path(self, session_id: str) -> str:
        return os.path.join(self.directory, _safe(session_id, "default"), "turns.json")

    def _read_turns(self, session_id: str) -> List[Dict[str, Any]]:
        try:
            with open(self._turns_path(session_id), "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [dict(item) for item in data if isinstance(item, dict) and item.get("run_id")]

    def _turn_versions(self, session_id: str, run_id: str) -> List[Dict[str, Any]]:
        """Stored copies of this turn's files next to how they look right now.

        Each item carries the relative path, the bytes before the turn (None when
        the turn created the file), the bytes now (None when the file is gone) and
        a `reason` when a side could not be read.
        """
        manifest_path = self._manifest_path(session_id, run_id)
        if manifest_path is None:
            return []
        manifest = self._read_manifest(manifest_path)
        if not manifest or not manifest.get("entries"):
            return []
        run_dir = os.path.dirname(manifest_path)
        versions: List[Dict[str, Any]] = []
        for entry in manifest.get("entries", []):
            relative = str(entry.get("path", ""))
            item: Dict[str, Any] = {"path": relative, "before": None, "after": None, "reason": ""}
            versions.append(item)
            if entry.get("skipped"):
                item["reason"] = str(entry.get("skipped"))
                continue
            target = self._inside(relative)
            if target is None:
                item["reason"] = "fuera del workspace"
                continue
            if entry.get("existed"):
                try:
                    with open(os.path.join(run_dir, str(entry.get("backup", ""))), "rb") as handle:
                        item["before"] = handle.read(MAX_FILE_BYTES + 1)
                except OSError:
                    item["reason"] = "no se pudo leer la copia"
                    continue
            if os.path.isfile(target):
                try:
                    with open(target, "rb") as handle:
                        item["after"] = handle.read(MAX_FILE_BYTES + 1)
                except OSError:
                    item["reason"] = "no se pudo leer el archivo"
        return versions

    def _turn_diff(self, session_id: str, run_id: str) -> Optional[Dict[str, int]]:
        """Lines this turn changed, measured against the backups it captured.

        None means "no fiable": the turn has no snapshot, a file was too big to
        copy or to diff, or a backup is missing. The listing then shows no
        diffstat instead of one that undercounts what a rewind would discard.
        """
        versions = self._turn_versions(session_id, run_id)
        if not versions:
            return None
        added = removed = 0
        for item in versions:
            if item["reason"]:
                return None
            counts = _count_diff(item["before"], item["after"])
            if counts is None:
                return None
            added += counts[0]
            removed += counts[1]
        return {"added": added, "removed": removed}

    def turn_diff(
        self,
        session_id: str,
        run_id: str,
        max_files: int = DIFF_MAX_FILES,
        max_lines: int = DIFF_TEXT_MAX_LINES,
    ) -> Dict[str, Any]:
        """Unified diff of one turn: what a rewind would throw away.

        Both sides come from disk, so the text is capped and redacted like the
        rest of Nova's output; a turn that never wrote a file reports no files
        rather than an error.
        """
        wanted = str(run_id or "").strip()
        if not wanted:
            return {"status": "error", "error": "Falta el identificador del checkpoint."}
        versions = self._turn_versions(session_id, wanted)
        if not versions:
            if not self.manifest_exists(session_id, wanted) and self.turn_record(session_id, wanted) is None:
                return {"status": "error", "error": "No existe ese checkpoint en esta sesión."}
            return {
                "status": "success",
                "run_id": wanted,
                "files": [],
                "truncated": False,
                "message": "Este turno no tocó archivos.",
            }
        files: List[Dict[str, Any]] = []
        budget = max(0, int(max_lines))
        used = 0
        truncated = len(versions) > max_files
        for item in versions[:max_files]:
            record: Dict[str, Any] = {
                "path": item["path"],
                "added": None,
                "removed": None,
                "diff": "",
                "note": item["reason"],
            }
            files.append(record)
            if record["note"]:
                continue
            text = _unified_diff(item["path"], item["before"], item["after"])
            if text is None:
                record["note"] = (
                    "no es texto"
                    if _looks_binary(item["before"], item["after"])
                    else "demasiado grande para mostrar"
                )
                continue
            counts = _count_diff(item["before"], item["after"])
            if counts is not None:
                record["added"], record["removed"] = counts
            lines = text.split("\n")
            if used + len(lines) > budget:
                record["note"] = "omitido por límite de líneas"
                truncated = True
                continue
            used += len(lines)
            record["diff"] = redact_secrets(text)
        return {
            "status": "success",
            "run_id": wanted,
            "files": files,
            "truncated": truncated,
            "message": (
                f"{len(files)} archivo(s) en este turno"
                + (" (recortado)" if truncated else "")
            ),
        }

    def record_turn(self, session_id: str, run_id: str, history_len: int, prompt: str = "") -> bool:
        """Ledger a finished turn so conversation rewind works without a snapshot."""
        wanted = str(run_id or "").strip()
        if not wanted:
            return False
        entry = {
            "run_id": wanted,
            "created": time.time(),
            "history_len": max(0, int(history_len)),
            "prompt": redact_secrets(" ".join(str(prompt or "").split()))[:90],
        }
        stats = self._turn_diff(session_id, wanted)
        if stats is not None:
            entry["added"] = stats["added"]
            entry["removed"] = stats["removed"]
        with self._lock:
            items = [
                item for item in self._read_turns(session_id) if str(item.get("run_id", "")) != wanted
            ]
            items.append(entry)
            payload = json.dumps(items[-MAX_SNAPSHOTS_PER_SESSION:], ensure_ascii=False, indent=1)
            try:
                _atomic_write_bytes(self._turns_path(session_id), payload.encode("utf-8"))
            except OSError:
                return False
        return True

    def turn_record(self, session_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        wanted = str(run_id or "").strip()
        if not wanted:
            return None
        for item in reversed(self._read_turns(session_id)):
            if str(item.get("run_id", "")) == wanted:
                return item
        return None

    def manifest_exists(self, session_id: str, run_id: str) -> bool:
        return self._manifest_path(session_id, run_id) is not None

    def _drop_turns_locked(self, session_id: str, run_id: str) -> None:
        """Forget the rewound turn and the ones after it; the ledger is append-order."""
        items = self._read_turns(session_id)
        wanted = str(run_id or "").strip()
        keep: List[Dict[str, Any]] = []
        for item in items:
            if str(item.get("run_id", "")) == wanted:
                break
            keep.append(item)
        else:
            return
        try:
            _atomic_write_bytes(
                self._turns_path(session_id),
                json.dumps(keep, ensure_ascii=False, indent=1).encode("utf-8"),
            )
        except OSError:
            pass

    def drop_turns_from(self, session_id: str, run_id: str) -> None:
        with self._lock:
            self._drop_turns_locked(session_id, run_id)

    def _manifests(self, session_id: str):
        session_dir = os.path.join(self.directory, _safe(session_id, "default"))
        entries: List[Any] = []
        if not os.path.isdir(session_dir):
            return entries
        try:
            names = os.listdir(session_dir)
        except OSError:
            return entries
        for name in names:
            manifest_path = os.path.join(session_dir, name, "manifest.json")
            if not os.path.isfile(manifest_path):
                continue
            manifest = self._read_manifest(manifest_path)
            if manifest is None:
                continue
            entries.append((os.path.getmtime(manifest_path), name, manifest_path, manifest))
        entries.sort(key=lambda item: item[0], reverse=True)
        return entries

    @staticmethod
    def _summary(manifest: Dict[str, Any]) -> Dict[str, Any]:
        entries = manifest.get("entries", [])
        summary = {
            "run_id": manifest.get("run_id", ""),
            "created": manifest.get("created", 0),
            "files": [entry.get("path") for entry in entries],
            "file_count": len(entries),
        }
        history_len = manifest.get("history_len")
        summary["history_len"] = int(history_len) if history_len is not None else None
        return summary

    def list_for_session(self, session_id: str, limit: int = MAX_SNAPSHOTS_PER_SESSION) -> List[Dict[str, Any]]:
        """Snapshots plus ledgered turns, newest first, capped like the snapshots."""
        capped = max(1, min(int(limit or MAX_SNAPSHOTS_PER_SESSION), MAX_SNAPSHOTS_PER_SESSION))
        ledger = {str(item.get("run_id", "")): item for item in self._read_turns(session_id)}
        merged: List[Dict[str, Any]] = []
        for _, _, _, manifest in self._manifests(session_id):
            summary = self._summary(manifest)
            summary["otra_carpeta"] = self._foreign_root(manifest)
            summary["added"] = None
            summary["removed"] = None
            marker = ledger.get(str(summary.get("run_id", "")))
            if marker is not None:
                if summary.get("history_len") is None:
                    summary["history_len"] = self._as_count(marker.get("history_len"))
                summary["prompt"] = str(marker.get("prompt") or "")
                summary["added"] = self._as_count(marker.get("added"))
                summary["removed"] = self._as_count(marker.get("removed"))
                summary["created"] = max(float(summary.get("created") or 0), float(marker.get("created") or 0))
            merged.append(summary)
        for run_id, marker in ledger.items():
            if any(item.get("run_id") == run_id for item in merged):
                continue
            merged.append({
                "run_id": run_id,
                "created": float(marker.get("created") or 0),
                "files": [],
                "file_count": 0,
                "history_len": self._as_count(marker.get("history_len")),
                "prompt": str(marker.get("prompt") or ""),
                "added": self._as_count(marker.get("added")),
                "removed": self._as_count(marker.get("removed")),
                "otra_carpeta": "",
            })
        merged.sort(key=lambda item: float(item.get("created") or 0), reverse=True)
        return merged[:capped]

    def last_for_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        entries = self._manifests(session_id)
        if not entries:
            return None
        summary = self._summary(entries[0][3])
        return {
            "run_id": summary["run_id"],
            "created": summary["created"],
            "files": summary["files"],
            "history_len": summary["history_len"],
        }

    def _apply(self, manifest: Dict[str, Any], run_dir: str):
        restored: List[str] = []
        deleted: List[str] = []
        skipped: List[str] = []
        for entry in manifest.get("entries", []):
            relative = str(entry.get("path", ""))
            target = self._inside(relative)
            if target is None:
                skipped.append(relative or "(ruta inválida)")
                continue
            if entry.get("skipped"):
                skipped.append(relative)
                continue
            try:
                if entry.get("existed"):
                    backup = os.path.join(run_dir, str(entry.get("backup", "")))
                    if not os.path.isfile(backup):
                        skipped.append(relative)
                        continue
                    with open(backup, "rb") as source:
                        data = source.read()
                    _atomic_write_bytes(target, data)
                    restored.append(relative)
                else:
                    if os.path.isfile(target):
                        os.remove(target)
                    deleted.append(relative)
            except OSError:
                skipped.append(relative)
        return restored, deleted, skipped

    def undo_last(self, session_id: str) -> Dict[str, Any]:
        with self._lock:
            entries = self._manifests(session_id)
            if not entries:
                return {"status": "error", "error": "No hay cambios que deshacer en esta sesión."}
            _, run_name, manifest_path, manifest = entries[0]
            foreign = self._foreign_root(manifest)
            if foreign:
                return {
                    "status": "error",
                    "error": (
                        f"ese turno se escribió en otra carpeta ({foreign}); "
                        "vuelve a ella con --carpeta o /proyecto antes de deshacer."
                    ),
                }
            run_dir = os.path.dirname(manifest_path)
            restored, deleted, skipped = self._apply(manifest, run_dir)
            if not restored and not deleted:
                return {
                    "status": "error",
                    "error": "No se pudo restaurar ningún archivo.",
                    "skipped": skipped,
                }
            shutil.rmtree(run_dir, ignore_errors=True)
            raw_history = manifest.get("history_len")
            return {
                "status": "success",
                "run_id": manifest.get("run_id", run_name),
                "history_len": int(raw_history) if raw_history is not None else None,
                "restored": restored,
                "deleted": deleted,
                "skipped": skipped,
                "message": f"Turno deshecho: {len(restored)} restaurado(s), {len(deleted)} eliminado(s).",
            }

    def rewind(self, session_id: str, run_id: str) -> Dict[str, Any]:
        """Restore the workspace to before ``run_id`` and drop newer snapshots.

        The target may be a turn that never wrote a file: it only exists in the
        ledger, so the runs captured after its marker are the ones reverted.
        """
        wanted = str(run_id or "").strip()
        if not wanted:
            return {"status": "error", "error": "Falta el identificador del checkpoint."}
        with self._lock:
            entries = self._manifests(session_id)
            index = None
            for position, (_, run_name, _, manifest) in enumerate(entries):
                if wanted in {run_name, str(manifest.get("run_id", ""))}:
                    index = position
                    break
            marker = None if index is not None else self.turn_record(session_id, wanted)
            if index is None and marker is None:
                return {"status": "error", "error": "No existe ese checkpoint en esta sesión."}
            if index is not None:
                targets = entries[: index + 1]
                history_len = self._as_count(entries[index][3].get("history_len"))
                if history_len is None:
                    history_len = self._as_count(
                        (self.turn_record(session_id, wanted) or {}).get("history_len")
                    )
            else:
                started = float(marker.get("created") or 0)
                targets = [item for item in entries if float(item[3].get("created") or 0) >= started]
                history_len = self._as_count(marker.get("history_len"))
            restored: List[str] = []
            deleted: List[str] = []
            skipped: List[str] = []
            foreign = ""
            for _, _, _, candidate in targets:
                foreign = self._foreign_root(candidate)
                if foreign:
                    break
            if foreign:
                return {
                    "status": "error",
                    "error": (
                        f"ese turno y lo que vino después se escribieron en otra carpeta ({foreign}); "
                        "vuelve a ella con --carpeta o /proyecto antes de rebobinar."
                    ),
                }
            # Newest first, target last: replaying the backups in reverse leaves
            # every file as it was before the target run.
            for _, _, manifest_path, manifest in targets:
                r, d, s = self._apply(manifest, os.path.dirname(manifest_path))
                restored.extend(r)
                deleted.extend(d)
                skipped.extend(s)
            if index is not None and not restored and not deleted:
                return {
                    "status": "error",
                    "error": "No se pudo restaurar ningún archivo.",
                    "skipped": skipped,
                }
            discarded = 0
            for _, _, manifest_path, _ in targets:
                shutil.rmtree(os.path.dirname(manifest_path), ignore_errors=True)
                discarded += 1
            self._drop_turns_locked(session_id, wanted)
            return {
                "status": "success",
                "run_id": wanted,
                "history_len": history_len,
                "restored": restored,
                "deleted": deleted,
                "skipped": skipped,
                "discarded": discarded,
                "message": (
                    f"Rebobinado a {wanted}: {len(restored)} restaurado(s), "
                    f"{len(deleted)} eliminado(s), {discarded} checkpoint(s) descartados."
                ),
            }

    # ── Helpers ──────────────────────────────────────────────────────
    def _target(self, raw_path: str) -> Optional[str]:
        if not raw_path:
            return None
        try:
            resolved = self.policy.resolve_path(raw_path, for_write=True)
        except PolicyError:
            return None
        if not self._is_inside(resolved):
            return None
        if self.policy.is_secret_path(resolved):
            return None
        if os.path.commonpath([self.directory, resolved]) == self.directory:
            return None
        return resolved

    def _foreign_root(self, manifest: Dict[str, Any]) -> str:
        """The folder a snapshot was taken in, when it is not the current one.

        Entry paths are relative to that folder, so restoring here would write the
        old project's files into the new one. Manifests written before the field
        existed are treated as local: refusing them would break old sessions.
        """
        recorded = str(manifest.get("workspace") or "")
        if not recorded or os.path.normcase(recorded) == os.path.normcase(self.policy.root):
            return ""
        return recorded

    def _inside(self, relative: str) -> Optional[str]:
        if not relative:
            return None
        try:
            target = os.path.realpath(os.path.abspath(os.path.join(self.policy.root, relative)))
        except OSError:
            return None
        if not self._is_inside(target) or self.policy.is_secret_path(target):
            return None
        return target

    def _is_inside(self, path: str) -> bool:
        try:
            root = os.path.normcase(self.policy.root)
            return os.path.commonpath([root, os.path.normcase(os.path.realpath(path))]) == root
        except ValueError:
            return False

    def _read_manifest(self, path: str) -> Optional[Dict[str, Any]]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) and isinstance(data.get("entries"), list) else None
        except (OSError, ValueError):
            return None

    def _write_manifest(self, path: str, manifest: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic_write_bytes(path, json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"))

    def _prune(self, session_id: str) -> None:
        session_dir = os.path.join(self.directory, _safe(session_id, "default"))
        runs = []
        try:
            for name in os.listdir(session_dir):
                manifest_path = os.path.join(session_dir, name, "manifest.json")
                if os.path.isfile(manifest_path):
                    runs.append((os.path.getmtime(manifest_path), name))
        except OSError:
            return
        runs.sort(reverse=True)
        for _, name in runs[MAX_SNAPSHOTS_PER_SESSION:]:
            shutil.rmtree(os.path.join(session_dir, name), ignore_errors=True)
