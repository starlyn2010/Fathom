"""Loopback HTTP API for headless Nova sessions.

The server exposes the same orchestrator the UI uses: chat, approvals, profile
and commands. It binds to 127.0.0.1 by default, requires a bearer token when the
address is not loopback, caps request bodies, serializes turns (the agent loop
and the model are not thread-safe) and never returns credentials: ``/profile``
reports whether a key is configured, not the key itself. ``POST /abort`` stops
the active turn without waiting for the turn lock; the loop checks the cancel
flag between the model call and the next tool, and a pending approval resumes
as cancelled instead of executing. ``POST /steer`` hands the turn in flight a
new instruction, which it reads in the same turn instead of losing the steps
already done.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
from typing import Any, Dict, Optional, Tuple

from core.health import run_checks, to_payload
from core.llm.images import MAX_IMAGES
from core.memory.session_manager import SessionManager
from core.security.checkpoints import REWIND_SCOPES

MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 20_000
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _is_loopback(host: str) -> bool:
    return str(host or "").strip().lower() in LOOPBACK


class NovaRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "NovaLocal/1.0"

    # Injected by build_server.
    orchestrator: Any = None
    token: str = ""
    lock: threading.Lock = threading.Lock()
    cancel_event: threading.Event = threading.Event()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        _ = (format, args)

    # ── helpers ──────────────────────────────────────────────────────
    def _json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, status: int, body_text: str, content_type: str) -> None:
        body = str(body_text or "").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = self.token
        if not expected:
            return True
        header = str(self.headers.get("Authorization") or "")
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not supplied:
            supplied = str(self.headers.get("X-Nova-Token") or "").strip()
        return bool(supplied) and secrets.compare_digest(supplied, expected)

    def _read_json(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _sessions_route(self) -> Optional[str]:
        path = self.path.split("?", 1)[0]
        if path == "/sessions":
            return ""
        if path.startswith("/sessions/"):
            return path[len("/sessions/"):]
        return None

    def _session_id_path(self) -> Optional[str]:
        path = self.path.split("?", 1)[0]
        if not path.startswith("/sessions/"):
            return None
        return path[len("/sessions/"):].strip("/") or None

    def _fork_route(self) -> Optional[str]:
        session_id = self._session_id_path()
        if session_id and session_id.endswith("/fork"):
            return session_id[: -len("/fork")].strip("/") or None
        return None

    def _export_route(self) -> Optional[str]:
        session_id = self._session_id_path()
        if session_id and session_id.endswith("/export"):
            return session_id[: -len("/export")].strip("/") or None
        return None

    def _compact_route(self) -> Optional[str]:
        session_id = self._session_id_path()
        if session_id and session_id.endswith("/compact"):
            return session_id[: -len("/compact")].strip("/") or None
        return None

    def _edit_route(self) -> Optional[str]:
        session_id = self._session_id_path()
        if session_id and session_id.endswith("/edit"):
            return session_id[: -len("/edit")].strip("/") or None
        return None

    def _edit_message(self, raw_source: str) -> None:
        session_id = self._resolve_session_id(raw_source)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        payload = self._read_json()
        if payload is None:
            self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
            return
        if "index" not in payload:
            self._json(400, {"status": "error", "error": "Falta el índice del mensaje."})
            return
        scope = str(payload.get("scope") or "code").strip().lower()
        editor = getattr(self.orchestrator, "edit_from_message", None)
        if not callable(editor):
            self._json(501, {"status": "error", "error": "Editar mensajes no soportado."})
            return
        try:
            index = int(payload.get("index"))
        except (TypeError, ValueError):
            self._json(400, {"status": "error", "error": "El índice debe ser un número."})
            return
        with self.lock:
            try:
                result = editor(session_id, index, scope)
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"edit failed: {type(exc).__name__}"})
                return
        status = result.get("status") if isinstance(result, dict) else "error"
        if status == "success":
            self._json(200, result)
        elif "no existe" in str(result.get("error") or ""):
            self._json(404, result)
        else:
            self._json(400, result if isinstance(result, dict) else {"status": "error"})

    def _shells_view(self) -> Dict[str, Any]:
        registry = getattr(getattr(self.orchestrator, "tools", None), "shells", None)
        if registry is None:
            return {"status": "error", "error": "Sin registro de comandos."}
        from core.tools.shells import MAX_SHELLS

        rows = registry.summary()
        return {
            "status": "success",
            "shells": rows,
            "vivos": sum(1 for row in rows if row.get("running")),
            "maximos": MAX_SHELLS,
        }

    def _context_route(self) -> Optional[str]:
        """`GET /context` with an optional `?session_id=`; None when not the route."""
        base, _, query = self.path.partition("?")
        if base != "/context":
            return None
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            if key == "session_id":
                return unquote(value).strip()
        return ""

    def _context_report(self, raw_session: str) -> None:
        session_id = ""
        if raw_session:
            try:
                session_id = SessionManager.validate_session_id(raw_session)
            except ValueError:
                self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                return
        reporter = getattr(self.orchestrator, "context_report", None)
        if not callable(reporter):
            self._json(501, {"status": "error", "error": "Medida de contexto no soportada."})
            return
        try:
            result = reporter(session_id)
        except Exception as exc:
            self._json(500, {"status": "error", "error": f"context failed: {type(exc).__name__}"})
            return
        self._json(200, result if isinstance(result, dict) else {"status": "error"})

    def _resolve_session_id(self, raw: str) -> Optional[str]:
        try:
            return SessionManager.validate_session_id(raw)
        except ValueError:
            self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
            return None

    def _require_session(self, session_id: str) -> bool:
        exists = getattr(self.orchestrator, "session_exists", None)
        if callable(exists) and not exists(session_id):
            self._json(404, {"status": "error", "error": "La conversación no existe."})
            return False
        return True

    def _get_session(self, session_id: str) -> None:
        loader = getattr(self.orchestrator, "load_session", None)
        if not callable(loader):
            self._json(501, {"status": "error", "error": "Sesiones no soportadas."})
            return
        if not session_id:
            lister = getattr(self.orchestrator, "list_sessions", None)
            if not callable(lister):
                self._json(501, {"status": "error", "error": "Sesiones no soportadas."})
                return
            try:
                with self.lock:
                    sessions = lister()
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"sessions failed: {type(exc).__name__}"})
                return
            self._json(
                200,
                {"status": "ok", "sessions": sessions if isinstance(sessions, list) else []},
            )
            return
        try:
            sid = SessionManager.validate_session_id(session_id)
        except ValueError:
            self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
            return
        exists = getattr(self.orchestrator, "session_exists", None)
        try:
            if callable(exists) and not exists(sid):
                self._json(404, {"status": "error", "error": "La conversación no existe."})
                return
            with self.lock:
                payload = loader(sid)
        except Exception as exc:
            self._json(500, {"status": "error", "error": f"session failed: {type(exc).__name__}"})
            return
        self._json(200, {"status": "ok", "session": payload})

    def _fork_session(self, raw_source: str) -> None:
        session_id = self._resolve_session_id(raw_source)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        fork = getattr(self.orchestrator, "fork_session", None)
        if not callable(fork):
            self._json(501, {"status": "error", "error": "Bifurcar sesiones no soportado."})
            return
        payload = self._read_json()
        if payload is None:
            if int(self.headers.get("Content-Length") or 0) > 0:
                self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
                return
            payload = {}
        title = payload.get("title") if isinstance(payload.get("title"), str) else ""
        with self.lock:
            try:
                result = fork(session_id, title)
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"fork failed: {type(exc).__name__}"})
                return
        if not isinstance(result, dict):
            self._json(500, {"status": "error", "error": "No se pudo bifurcar la conversación."})
            return
        if result.get("status") == "success":
            self._json(201, result)
        elif "vacía" in str(result.get("error") or ""):
            self._json(409, result)
        else:
            self._json(500, result)

    def _compact_session(self, raw_source: str) -> None:
        session_id = self._resolve_session_id(raw_source)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        compactor = getattr(self.orchestrator, "compact_session", None)
        if not callable(compactor):
            self._json(501, {"status": "error", "error": "Compactar sesiones no soportado."})
            return
        payload = self._read_json()
        if payload is None:
            if int(self.headers.get("Content-Length") or 0) > 0:
                self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
                return
            payload = {}
        raw_keep = payload.get("keep_last")
        try:
            keep_last = 6 if raw_keep is None else max(0, int(raw_keep))
        except (TypeError, ValueError):
            self._json(400, {"status": "error", "error": "keep_last debe ser un número."})
            return
        with self.lock:
            try:
                result = compactor(session_id, keep_last)
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"compact failed: {type(exc).__name__}"})
                return
        if not isinstance(result, dict):
            self._json(500, {"status": "error", "error": "No se pudo compactar la conversación."})
            return
        self._json(200 if result.get("status") == "success" else 500, result)

    def _export_session(self, raw_source: str) -> None:
        session_id = self._resolve_session_id(raw_source)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        exporter = getattr(self.orchestrator, "export_session", None)
        if not callable(exporter):
            self._json(501, {"status": "error", "error": "Exportar sesiones no soportado."})
            return
        with self.lock:
            try:
                result = exporter(session_id)
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"export failed: {type(exc).__name__}"})
                return
        if not isinstance(result, dict):
            self._json(500, {"status": "error", "error": "No se pudo exportar la conversación."})
            return
        if result.get("status") != "success":
            if "existe" in str(result.get("error") or ""):
                self._json(404, result)
            else:
                self._json(500, result)
            return
        self._text(200, str(result.get("text") or ""), "text/markdown; charset=utf-8")

    # ── routes ───────────────────────────────────────────────────────
    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._json(401, {"status": "error", "error": "Token requerido."})
            return
        export_source = self._export_route()
        if export_source is not None:
            self._export_session(export_source)
            return
        sessions_route = self._sessions_route()
        if sessions_route is not None:
            self._get_session(sessions_route)
            return
        if self.path == "/shells":
            try:
                report = self._shells_view()
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"shells failed: {type(exc).__name__}"})
                return
            self._json(200 if report.get("status") == "success" else 500, report)
            return
        context_session = self._context_route()
        if context_session is not None:
            self._context_report(context_session)
            return
        if self.path == "/health":
            self._json(
                200,
                {
                    "status": "ok",
                    "version": str(getattr(self.orchestrator, "version", "")),
                },
            )
            return
        if self.path == "/doctor":
            settings = getattr(self.orchestrator, "settings", None)
            base = str(getattr(self.orchestrator, "base_path", "") or "")
            if settings is None:
                self._json(500, {"status": "error", "error": "diagnóstico no disponible."})
                return
            try:
                report = to_payload(run_checks(settings, project_root=base))
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"doctor failed: {type(exc).__name__}"})
                return
            self._json(
                200,
                {"status": "ok", "doctor": {"overall": report["status"], "checks": report["checks"]}},
            )
            return
        if self.path == "/profile":
            try:
                with self.lock:
                    profile = self.orchestrator.profile()
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"profile failed: {type(exc).__name__}"})
                return
            self._json(200, {"status": "ok", "profile": profile})
            return
        if self.path == "/commands":
            commands = getattr(self.orchestrator, "commands", None)
            catalog = commands.catalog() if commands is not None else []
            self._json(200, {"status": "ok", "commands": catalog})
            return
        self._json(404, {"status": "error", "error": "Ruta desconocida."})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            self._json(401, {"status": "error", "error": "Token requerido."})
            return
        if self.path == "/abort":
            # Must not take self.lock: a running /chat holds it for the whole turn.
            self.cancel_event.set()
            abort = getattr(self.orchestrator, "abort_active", None)
            if callable(abort):
                try:
                    abort()
                except Exception:
                    pass
            self._json(200, {"status": "cancelled"})
            return
        if self.path == "/steer":
            # Like /abort, this must not take self.lock: the turn in flight holds
            # it, and the whole point is to speak to it while it works.
            payload = self._read_json()
            if payload is None:
                self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
                return
            steer = getattr(self.orchestrator, "steer_active", None)
            if not callable(steer):
                self._json(501, {"status": "error", "error": "Dirección en caliente no soportada."})
                return
            raw_session = str(payload.get("session_id") or "").strip()
            try:
                session_id = SessionManager.validate_session_id(raw_session) if raw_session else ""
            except Exception:
                self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                return
            try:
                result = steer(str(payload.get("message") or ""), session_id or "")
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"steer failed: {type(exc).__name__}"})
                return
            status = {"delivered": 200, "idle": 409}.get(str(result.get("status")), 400)
            self._json(status, result)
            return
        fork_source = self._fork_route()
        if fork_source is not None:
            self._fork_session(fork_source)
            return
        compact_source = self._compact_route()
        if compact_source is not None:
            self._compact_session(compact_source)
            return
        edit_source = self._edit_route()
        if edit_source is not None:
            self._edit_message(edit_source)
            return
        if self.path not in {"/chat", "/approve", "/undo", "/checkpoints", "/diff", "/memory",
                             "/init", "/shells/kill"}:
            self._json(404, {"status": "error", "error": "Ruta desconocida."})
            return
        if self.path == "/init":
            # The body is optional: `force` is the only knob and its default is the safe
            # one, so `POST /init` with nothing typed already does the right thing.
            try:
                has_body = int(self.headers.get("Content-Length") or 0) > 0
            except ValueError:
                has_body = False
            body: Dict[str, Any] = {}
            if has_body:
                parsed = self._read_json()
                if parsed is None:
                    self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
                    return
                body = parsed
            init = getattr(self.orchestrator, "init_project", None)
            if not callable(init):
                self._json(501, {"status": "error", "error": "Bootstrap de proyecto no soportado."})
                return
            with self.lock:
                try:
                    result = init(bool(body.get("force")))
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"init failed: {type(exc).__name__}"})
                    return
            if not isinstance(result, dict):
                self._json(500, {"status": "error", "error": "init devolvió algo inesperado."})
                return
            status = {"success": 200, "ya_existe": 409}.get(str(result.get("status")), 400)
            self._json(status, result)
            return
        payload = self._read_json()
        if payload is None:
            self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
            return

        if self.path == "/checkpoints":
            try:
                session_id = SessionManager.validate_session_id(
                    str(payload.get("session_id") or "").strip()
                )
            except ValueError:
                self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                return
            list_checkpoints = getattr(self.orchestrator, "list_checkpoints", None)
            if not callable(list_checkpoints):
                self._json(501, {"status": "error", "error": "Checkpoints no soportados."})
                return
            with self.lock:
                try:
                    result = list_checkpoints(session_id)
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"checkpoints failed: {type(exc).__name__}"})
                    return
            self._json(200, result if isinstance(result, dict) else {"status": "error"})
            return

        if self.path == "/shells/kill":
            registry = getattr(getattr(self.orchestrator, "tools", None), "shells", None)
            if registry is None:
                self._json(501, {"status": "error", "error": "Gestión de comandos no soportada."})
                return
            killed = registry.kill(str(payload.get("shell_id") or ""))
            if not isinstance(killed, dict):
                self._json(500, {"status": "error", "error": "No se pudo terminar el comando."})
                return
            if killed.get("status") == "success":
                self._json(200, killed)
            elif "No existe" in str(killed.get("error") or ""):
                self._json(404, killed)
            else:
                self._json(400, killed)
            return
        if self.path == "/memory":
            payload_note = str(payload.get("note") or "")
            scope = str(payload.get("scope") or "project").strip().lower()
            if scope not in {"project", "global"}:
                self._json(400, {"status": "error", "error": "Alcance inválido: usa project o global."})
                return
            remember = getattr(self.orchestrator, "remember_note", None)
            if not callable(remember):
                self._json(501, {"status": "error", "error": "Memoria de proyecto no soportada."})
                return
            with self.lock:
                try:
                    result = remember(payload_note, scope)
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"memory failed: {type(exc).__name__}"})
                    return
            status = 200 if result.get("status") in {"success", "duplicada"} else 400
            self._json(status, result if isinstance(result, dict) else {"status": "error"})
            return

        if self.path == "/diff":
            try:
                session_id = SessionManager.validate_session_id(
                    str(payload.get("session_id") or "").strip()
                )
            except ValueError:
                self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                return
            run_id = str(payload.get("run_id") or "").strip()
            if not run_id:
                self._json(400, {"status": "error", "error": "Falta el identificador del turno."})
                return
            differ = getattr(self.orchestrator, "checkpoint_diff", None)
            if not callable(differ):
                self._json(501, {"status": "error", "error": "Diff de turnos no soportado."})
                return
            with self.lock:
                try:
                    result = differ(session_id, run_id)
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"diff failed: {type(exc).__name__}"})
                    return
            self._json(200, result if isinstance(result, dict) else {"status": "error"})
            return

        if self.path == "/undo":
            try:
                session_id = SessionManager.validate_session_id(
                    str(payload.get("session_id") or "").strip()
                )
            except ValueError:
                self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                return
            run_id = str(payload.get("run_id") or "").strip()
            if run_id:
                scope = str(payload.get("scope") or "both").strip().lower()
                if scope not in REWIND_SCOPES:
                    self._json(
                        400,
                        {"status": "error", "error": "Alcance inválido: usa code, conversation o both."},
                    )
                    return
                rewind = getattr(self.orchestrator, "rewind_checkpoint", None)
                if not callable(rewind):
                    self._json(501, {"status": "error", "error": "Rebobinar no soportado."})
                    return
                with self.lock:
                    try:
                        result = rewind(session_id, run_id, scope)
                    except Exception as exc:
                        self._json(
                            500, {"status": "error", "error": f"rewind failed: {type(exc).__name__}"}
                        )
                        return
                self._json(200, result if isinstance(result, dict) else {"status": "error"})
                return
            undo = getattr(self.orchestrator, "undo_last", None)
            if not callable(undo):
                self._json(501, {"status": "error", "error": "Deshacer no soportado."})
                return
            with self.lock:
                try:
                    result = undo(session_id)
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"undo failed: {type(exc).__name__}"})
                    return
            self._json(200, result if isinstance(result, dict) else {"status": "error"})
            return

        if self.path == "/chat":
            message = payload.get("message")
            if not isinstance(message, str) or not message.strip():
                self._json(400, {"status": "error", "error": "Falta 'message'."})
                return
            if len(message) > MAX_MESSAGE_CHARS:
                self._json(400, {"status": "error", "error": "Mensaje demasiado largo."})
                return
            raw_session = str(payload.get("session_id") or "").strip()
            if raw_session:
                try:
                    session_id = SessionManager.validate_session_id(raw_session)
                except ValueError:
                    self._json(400, {"status": "error", "error": "Identificador de sesión inválido."})
                    return
            else:
                session_id = f"api_{uuid.uuid4().hex[:10]}"
            raw_images = payload.get("images")
            image_paths = []
            if raw_images is not None:
                if not isinstance(raw_images, list) or len(raw_images) > MAX_IMAGES:
                    self._json(
                        400,
                        {
                            "status": "error",
                            "error": f"'images' debe ser una lista de hasta {MAX_IMAGES} rutas.",
                        },
                    )
                    return
                for item in raw_images:
                    if not isinstance(item, str) or not item.strip() or len(item) > 4096:
                        self._json(400, {"status": "error", "error": "Ruta de imagen inválida."})
                        return
                    image_paths.append(item.strip())
            chat_kwargs: Dict[str, Any] = {}
            if image_paths:
                chat_kwargs["images"] = image_paths
            with self.lock:
                self.cancel_event.clear()
                try:
                    result = self.orchestrator.process_request(
                        message,
                        session_id=session_id,
                        persist=True,
                        cancel=self.cancel_event,
                        **chat_kwargs,
                    )
                except Exception as exc:
                    self._json(500, {"status": "error", "error": f"chat failed: {type(exc).__name__}"})
                    return
            self._json(200, result if isinstance(result, dict) else {"status": "error"})
            return

        approval_id = str(payload.get("approval_id") or "").strip()
        if not approval_id:
            self._json(400, {"status": "error", "error": "Falta 'approval_id'."})
            return
        with self.lock:
            try:
                result = self.orchestrator.resume(
                    approval_id,
                    bool(payload.get("approved")),
                    remember=bool(payload.get("remember")),
                    persist=True,
                )
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"approve failed: {type(exc).__name__}"})
                return
        self._json(200, result if isinstance(result, dict) else {"status": "error"})

    def do_PUT(self) -> None:  # noqa: N802
        self._json(405, {"status": "error", "error": "Método no permitido."})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._authorized():
            self._json(401, {"status": "error", "error": "Token requerido."})
            return
        raw = self._session_id_path()
        if raw is None:
            self._json(405, {"status": "error", "error": "Método no permitido."})
            return
        session_id = self._resolve_session_id(raw)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        remover = getattr(self.orchestrator, "delete_session", None)
        if not callable(remover):
            self._json(501, {"status": "error", "error": "Borrar sesiones no soportado."})
            return
        with self.lock:
            try:
                result = remover(session_id)
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"delete failed: {type(exc).__name__}"})
                return
        if isinstance(result, dict) and result.get("status") == "success":
            self._json(200, result)
        else:
            self._json(500, result if isinstance(result, dict) else {"status": "error"})

    def do_PATCH(self) -> None:  # noqa: N802
        if not self._authorized():
            self._json(401, {"status": "error", "error": "Token requerido."})
            return
        raw = self._session_id_path()
        if raw is None:
            self._json(405, {"status": "error", "error": "Método no permitido."})
            return
        session_id = self._resolve_session_id(raw)
        if session_id is None:
            return
        if not self._require_session(session_id):
            return
        payload = self._read_json()
        if payload is None:
            self._json(400, {"status": "error", "error": "JSON inválido o cuerpo demasiado grande."})
            return
        if "title" in payload and not isinstance(payload["title"], str):
            self._json(400, {"status": "error", "error": "'title' debe ser texto."})
            return
        updater = getattr(self.orchestrator, "update_session", None)
        if not callable(updater):
            self._json(501, {"status": "error", "error": "Editar sesiones no soportado."})
            return
        with self.lock:
            try:
                result = updater(
                    session_id,
                    title=payload.get("title"),
                    pinned=payload.get("pinned") if "pinned" in payload else None,
                    folder=payload.get("folder") if "folder" in payload else None,
                )
            except Exception as exc:
                self._json(500, {"status": "error", "error": f"update failed: {type(exc).__name__}"})
                return
        if isinstance(result, dict) and result.get("status") == "success":
            self._json(200, result)
        else:
            self._json(400, result if isinstance(result, dict) else {"status": "error"})


def build_server(
    orchestrator: Any,
    host: str = "127.0.0.1",
    port: int = 4096,
    token: Optional[str] = None,
) -> Tuple[ThreadingHTTPServer, str]:
    host = str(host or "127.0.0.1").strip()
    token_value = (token or "").strip() or os.environ.get("NOVA_SERVER_TOKEN", "").strip()
    if not token_value:
        if not _is_loopback(host):
            raise ValueError("Sin token, el servidor solo puede escuchar en loopback.")
        token_value = secrets.token_hex(16)

    handler = type(
        "BoundNovaHandler",
        (NovaRequestHandler,),
        {
            "orchestrator": orchestrator,
            "token": token_value,
            "lock": threading.Lock(),
            "cancel_event": threading.Event(),
        },
    )
    server = ThreadingHTTPServer((host, int(port)), handler)
    server.daemon_threads = True
    return server, token_value


def serve(
    orchestrator: Any,
    host: str = "127.0.0.1",
    port: int = 4096,
    token: Optional[str] = None,
) -> int:
    server, used_token = build_server(orchestrator, host, port, token)
    address = f"http://{host}:{server.server_address[1]}"
    print(f"Nova API escuchando en {address}")
    print(f"Token: {used_token}")
    print("Ejemplos:")
    print(f'  curl -H "Authorization: Bearer {used_token}" {address}/health')
    print(f'  curl -H "Authorization: Bearer {used_token}" {address}/doctor')
    print(
        f'  curl -H "Authorization: Bearer {used_token}" -H "Content-Type: application/json" '
        f'-d \'{{"message":"lee a.txt"}}\' {address}/chat'
    )
    print(
        f'  # visión (backend en la nube): '
        f'-d \'{{"message":"describe","images":["C:\\\\ruta\\\\foto.png"]}}\' {address}/chat'
    )
    print(f'  curl -X POST -H "Authorization: Bearer {used_token}" {address}/abort')
    print(
        f'  # dirigir el turno en marcha: '
        f'-d \'{{"message":"usa commas simples"}}\' {address}/steer'
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0
