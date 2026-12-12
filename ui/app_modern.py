"""
Fathom Modern Native Web-GUI Launcher (Zero-Electron / Ultralight WebView)
Features:
- Stop Generation (Instant Token Abort)
- Dynamic Auto-Adaptive Hardware Detection & Context Calculator
- Persistent Chat Sessions & History saving to disk
- Real Project & Workspace explorer
- Modular Settings (RAG On/Off, Sub-Agents On/Off, Context Slider)
- Dark / Light Mode Toggle
- RAM & CPU Optimizer
"""

import json
import os
import sys
import logging
import threading
import webview
import psutil
from typing import Dict, Any, List

logger = logging.getLogger("NovaGUI")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(ROOT_DIR)

from orchestrator import Orchestrator
from core.llm import model_catalog
from core.llm.engine_compat import supports_architecture
from core.llm.hardware_auditor import HardwareAuditor, ModelManager
from core.llm.images import MAX_IMAGES, ImageError, load_image, load_images
from core.memory.session_manager import SessionManager
from core.security.checkpoints import REWIND_SCOPES
from core.security.policy import mask_env_text
from core.tools import shells as shells_module

MODELS_DIR = os.path.join(ROOT_DIR, "models")
# La barra lateral muestra los proyectos por los que se ha pasado, no un histórico infinito.
MAX_PROJECTS = 24


def _hide_from_js_api(*objects: Any) -> None:
    """Evita que pywebview convierta objetos internos en API.

    ``get_functions`` recorre recursivamente todo atributo público del puente
    y los expone como ``api.objeto.método``. Eso convertía el orquestador en
    miles de funciones y tocaba el COM de WebView2 fuera del hilo de UI, que
    se bloqueaba: la ventana parecía congelada y la API no llegaba a enlazarse.
    """
    for obj in objects:
        try:
            obj._serializable = False
        except (AttributeError, TypeError):
            pass


class NovaWebBridge:
    """JS-to-Python Bridge exposed via window.pywebview.api"""
    def __init__(self):
        self.orchestrator = Orchestrator()
        self.process = psutil.Process(os.getpid())
        self._cancel_event = threading.Event()
        _hide_from_js_api(self.orchestrator, self.process)
        self.active_model_file = self._detect_initial_model()
        self.session_id = ""
        self.window = None
        self._apply_stored_settings()

    def _detect_initial_model(self) -> str:
        """The engine's real model wins; never guess from directory order."""
        engine = getattr(self.orchestrator.gateway, "embedded", None)
        configured = str(getattr(engine, "model_path", "") or self.orchestrator.settings.llm.model_path or "")
        if configured:
            absolute = configured if os.path.isabs(configured) else os.path.join(ROOT_DIR, configured)
            name = os.path.basename(absolute)
            if name.lower().endswith(".gguf") and os.path.isfile(absolute):
                return name
        if os.path.exists(MODELS_DIR):
            files = sorted(f for f in os.listdir(MODELS_DIR) if f.lower().endswith(".gguf"))
            if files:
                return files[0]
        return ""

    def _apply_stored_model(self, filename: str) -> bool:
        target = self._resolve_model_file(filename)
        if not target:
            return False
        self.orchestrator.gateway.embedded.model_path = target
        self.active_model_file = os.path.basename(target)
        return True

    def _apply_stored_settings(self) -> None:
        """Apply what the user saved last session, not only the permission mode."""
        try:
            settings = SessionManager.get_user_settings()
        except Exception as exc:
            logger.warning(f"No se pudieron leer los ajustes guardados: {exc}")
            return
        stored_rag_mb = float(settings.get("rag_max_file_mb") or 0)
        steps = [
            ("modelo", lambda: self._apply_stored_model(str(settings.get("model_file") or ""))),
            (
                "contexto",
                lambda: self.orchestrator.set_context_window(
                    int(settings.get("context_window") or self.orchestrator.settings.llm.context_window)
                ),
            ),
            ("RAG", lambda: self.orchestrator.set_rag_enabled(bool(settings.get("enable_rag", True)))),
            (
                "subagentes",
                lambda: self.orchestrator.set_subagents_enabled(bool(settings.get("enable_subagents", False))),
            ),
            ("permisos", lambda: self.orchestrator.set_permission_mode(str(settings.get("permission_mode") or "balanced"))),
            (
                "límite RAG",
                lambda: (
                    self.orchestrator.set_rag_file_limit(stored_rag_mb)
                    if stored_rag_mb > 0
                    else None
                ),
            ),
        ]
        if "plan_mode" in settings:
            steps.append(("modo plan", lambda: self.orchestrator.set_plan_mode(bool(settings.get("plan_mode")))))
        if "network_allow" in settings:
            steps.append(
                ("allowlist de red", lambda: self.orchestrator.set_network_allow(settings.get("network_allow") or []))
            )
        for label, apply in steps:
            try:
                apply()
            except Exception as exc:
                logger.warning(f"No se pudo aplicar {label}: {exc}")

    def _seed_session_memory(self, session_id: str) -> None:
        """Load the stored conversation before each prompt.

        The loop snapshots dynamic memory at start, so this keeps concurrent
        UI tabs from sharing context after one of them finishes.
        """
        try:
            stored = SessionManager.load_session(session_id)
            messages = stored.get("messages") or stored.get("history") or []
        except Exception:
            stored = {}
            messages = []
        self.orchestrator.set_session_history(messages, str(stored.get("summary") or ""))

    def send_prompt(
        self, user_prompt: str, session_id: str = "", images: Any = None
    ) -> Dict[str, Any]:
        """Procesa solicitud a través del bucle ReAct (puede devolver needs_approval)."""
        if session_id:
            self.session_id = session_id
        if isinstance(images, (list, tuple)):
            image_paths = [str(path) for path in images if str(path or "").strip()][:MAX_IMAGES]
        else:
            image_paths = []
        self._seed_session_memory(self.session_id)
        cancel = threading.Event()
        self._cancel_event = cancel
        try:
            res = self.orchestrator.process_request(
                user_prompt,
                session_id=self.session_id,
                cancel=cancel,
                images=image_paths or None,
            )
        except Exception as e:
            logger.error(f"Error in orchestrator: {e}")
            res = {"status": "error", "text": f"Error interno: {e}", "steps": []}
        res.update(self.get_system_telemetry())
        return res

    def resolve_approval(self, approval_id: str, approved: bool, remember: bool = False) -> Dict[str, Any]:
        """Reanuda una ejecución pausada esperando consentimiento humano."""
        try:
            res = self.orchestrator.resume(approval_id, bool(approved), remember=bool(remember))
        except Exception as e:
            logger.error(f"Error resolving approval: {e}")
            res = {"status": "error", "text": f"No se pudo resolver la aprobación: {e}", "steps": []}
        res.update(self.get_system_telemetry())
        return res

    def steer_response(self, text: str, session_id: str = "") -> Dict[str, Any]:
        """Pasa una instrucción al turno en marcha; no detiene lo que ya hace."""
        target = session_id or self.session_id
        try:
            return self.orchestrator.steer_active(str(text or ""), target)
        except Exception as e:
            logger.error(f"Error steering: {e}")
            return {
                "status": "error",
                "text": f"No se pudo entregar el mensaje: {e}",
                "delivered": 0,
            }

    def abort_response(self) -> Dict[str, Any]:
        """Detiene el turno: aborta la generación y cancela pasos y aprobaciones pendientes."""
        logger.info("User requested turn abort.")
        self._cancel_event.set()
        try:
            return self.orchestrator.abort_active()
        except Exception as e:
            logger.error(f"Error aborting: {e}")
            return {"status": "error", "message": str(e)}

    def _engine(self):
        return getattr(self.orchestrator.gateway, "embedded", None)

    def _engine_loaded(self) -> bool:
        engine = self._engine()
        return bool(engine is not None and getattr(engine, "llm", None) is not None)

    def get_hardware_audit(self, include_engine: bool = False) -> Dict[str, Any]:
        """Auditoría de hardware y catálogo, sin tocar el motor por defecto.

        Comprobar la compatibilidad nativa importa llama.cpp (~1 s y decenas
        de MB): solo hace falta al abrir la lista de modelos, no al arrancar.
        """
        try:
            audit = self.orchestrator.profile()
        except Exception:
            audit = HardwareAuditor.audit_system()
        models = audit.get("available_models", audit.get("catalog", []))
        loaded = self._engine_loaded()
        for m in models:
            is_active = m.get("filename") == self.active_model_file
            m["is_active"] = is_active
            if is_active:
                m["loaded"] = loaded
            if include_engine:
                m["engine_supported"] = supports_architecture(str(m.get("architecture") or ""))
        active = next((m for m in models if m.get("is_active")), None)
        if active:
            audit["active_model"] = active
        return audit

    def _process_tree_rss(self) -> int:
        total = self.process.memory_info().rss
        for child in self.process.children(recursive=True):
            try:
                total += child.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return total

    def get_system_telemetry(self) -> Dict[str, Any]:
        """Rastreador de RAM y CPU en tiempo real."""
        try:
            self.orchestrator.maybe_unload_idle_model()
        except Exception:
            pass
        try:
            nova_ram_mb = round(self.process.memory_info().rss / (1024 * 1024), 1)
            nova_tree_mb = round(self._process_tree_rss() / (1024 * 1024), 1)
        except Exception:
            nova_ram_mb = 0
            nova_tree_mb = 0
        mem = psutil.virtual_memory()
        return {
            "nova_ram_mb": nova_ram_mb,
            "nova_tree_mb": nova_tree_mb,
            "system_ram_used_gb": round(mem.used / (1024 ** 3), 2),
            "system_ram_total_gb": round(mem.total / (1024 ** 3), 1),
            "system_ram_percent": mem.percent,
            "cpu_percent": psutil.cpu_percent(interval=None),
            "active_model": self.get_active_model()
        }

    def get_active_model(self) -> Dict[str, Any]:
        """Modelo seleccionado y si de verdad está cargado en RAM.

        ``loaded`` refleja el motor, no la existencia del archivo: el GGUF se
        carga en el primer mensaje (o al pulsar el modelo) para no ocupar RAM
        al abrir la app.
        """
        if not self.active_model_file:
            self.active_model_file = self._detect_initial_model()

        if self.active_model_file:
            path = os.path.join(MODELS_DIR, self.active_model_file)
            size_mb = round(os.path.getsize(path) / (1024 * 1024), 1) if os.path.exists(path) else 0
            entry = next(
                (m for m in model_catalog.MODELS if m["filename"] == self.active_model_file),
                None,
            )
            display_name = entry["name"] if entry else self.active_model_file
            return {
                "loaded": self._engine_loaded(),
                "filename": self.active_model_file,
                "name": display_name,
                "size_mb": size_mb
            }
        return {"loaded": False, "name": "Ninguno", "filename": "", "size_mb": 0}

    def _resolve_model_file(self, filename: str) -> str:
        raw = str(filename or "").strip()
        name = os.path.basename(raw)
        if not raw or name != raw or not name.lower().endswith(".gguf"):
            return ""
        root = os.path.realpath(MODELS_DIR)
        target = os.path.realpath(os.path.join(root, name))
        try:
            if os.path.commonpath([root, target]) != root:
                return ""
        except ValueError:
            return ""
        return target if os.path.isfile(target) else ""

    def switch_model(self, filename: str) -> Dict[str, Any]:
        """Hot-reload real del modelo en RAM (solo .gguf dentro de models/)."""
        target_path = self._resolve_model_file(filename)
        if not target_path:
            return {"status": "error", "message": "Modelo inválido: debe ser un .gguf dentro de models/."}
        name = os.path.basename(target_path)
        engine = self.orchestrator.gateway.embedded

        entry = next((m for m in model_catalog.MODELS if m["filename"] == name), None)
        if entry:
            arch = str(entry.get("architecture") or "")
            if arch and not supports_architecture(arch):
                requirement = entry.get("engine_requirement") or "una versión más reciente de llama.cpp"
                hint = (
                    " Prueba LFM2.5 2.6B (formato lfm2), que tu motor ya carga, o saca este con"
                    " el `llama-server` de llama.cpp: arráncalo con el GGUF y apunta Fathom a"
                    " http://127.0.0.1:8080/v1 con el backend openai-compatible, sin clave."
                    if arch.lower().startswith("lfm")
                    else " Descarga llama.cpp y usa su servidor local, o actualiza llama-cpp-python."
                )
                return {
                    "status": "error",
                    "message": f"{entry['name']} requiere {requirement}; el motor incluido no "
                    f"reconoce la arquitectura «{arch}» del GGUF.{hint}",
                }

        if name == self.active_model_file and engine.llm is not None:
            return {"status": "ok", "message": "Ese modelo ya está cargado en RAM.", "active_model": self.get_active_model()}
        busy = getattr(engine, "is_busy", None)
        if callable(busy) and busy():
            return {
                "status": "error",
                "message": "Hay una generación en curso; espera o pulsa Detener antes de cambiar de modelo.",
            }

        logger.info(f"Switching model: {self.active_model_file} -> {name}")
        previous_path = engine.model_path
        previous_name = self.active_model_file

        try:
            if engine.llm is not None:
                del engine.llm
                engine.llm = None
            engine.model_path = target_path
            if engine.load_model():
                self.active_model_file = name
                SessionManager.save_user_settings({"model_file": name})
                return {
                    "status": "success",
                    "message": f"Modelo cambiado a {name}",
                    "active_model": self.get_active_model()
                }
            engine.model_path = previous_path
            self.active_model_file = previous_name
            return {"status": "error", "message": "No se pudo cargar el modelo. Se mantuvo el anterior."}
        except Exception as e:
            engine.model_path = previous_path
            self.active_model_file = previous_name
            return {"status": "error", "message": f"Error al cambiar modelo: {e}"}

    def start_download_model(self, model_id: str) -> Dict[str, Any]:
        entry = model_catalog.get(str(model_id or ""))
        if entry and not supports_architecture(str(entry.get("architecture") or "")):
            requirement = entry.get("engine_requirement") or "una versión más reciente de llama.cpp"
            return {
                "status": "error",
                "message": f"{entry['name']} requiere {requirement}; tu motor actual no la carga. "
                "Descarga llama.cpp y arranca su `llama-server` con este GGUF, o usa un "
                "modelo que tu motor ya conozca.",
            }
        return ModelManager.start_download(model_id)

    def get_download_progress(self) -> Dict[str, Any]:
        return ModelManager.get_download_progress()

    def get_saved_sessions(self) -> List[Dict[str, Any]]:
        return SessionManager.list_sessions()

    def load_session_history(self, session_id: str) -> Dict[str, Any]:
        try:
            payload = SessionManager.load_session(session_id)
        except ValueError as exc:
            return {"id": "", "title": "Sesión inválida", "messages": [], "status": "error", "error": str(exc)}
        messages = payload.get("messages") or payload.get("history") or []
        summary = str(payload.get("summary") or "")
        if messages or summary:
            self.session_id = payload.get("id", session_id)
            self.orchestrator.set_session_history(messages, summary)
        seguido = self._follow_session_workspace(payload.get("workspace"))
        payload["workspace_movido"] = bool(seguido)
        if seguido:
            payload["nombre_proyecto"] = os.path.basename(seguido.rstrip("\\/")) or seguido
        return payload

    def _follow_session_workspace(self, workspace: Any) -> str:
        """Abrir un chat de otro proyecto mueve la sesión a esa carpeta.

        Sin esto el panel de archivos y los permisos quedarían en una carpeta
        distinta de la conversación que se está leyendo. Solo se sigue una carpeta
        que todavía existe: si desapareció, la sesión se queda donde estaba.
        Devuelve la carpeta a la que se mudó, o "" cuando no hay que avisar de nada.
        """
        ruta = str(workspace or "")
        actual = str(getattr(self.orchestrator, "workspace", "") or "")
        if not ruta or os.path.normcase(ruta) == os.path.normcase(actual):
            return ""
        moved = self.orchestrator.set_workspace(ruta, create=False)
        if moved.get("status") != "success":
            logger.info("La carpeta de la sesión no está disponible: %s", moved.get("error"))
            return ""
        return ruta

    def edit_message(self, session_id: str, index: Any, scope: str = "code") -> Dict[str, Any]:
        """Vuelve al mensaje indicado para reescribirlo; el código vuelve con él."""
        try:
            position = int(index)
        except (TypeError, ValueError):
            return {"status": "error", "error": "El índice debe ser un número."}
        wanted = str(scope or "code").strip().lower()
        if wanted not in {"code", "conversation", "none"}:
            return {"status": "error", "error": "Alcance inválido: usa code, conversation o none."}
        try:
            return self.orchestrator.edit_from_message(session_id or self.session_id, position, wanted)
        except Exception as exc:
            logger.error(f"Message edit failed: {exc}")
            return {"status": "error", "error": "No se pudo editar desde ese mensaje."}

    def get_shells(self) -> Dict[str, Any]:
        """Comandos en segundo plano, vivos o terminados, para que el usuario los vea."""
        try:
            rows = self.orchestrator.tools.shells.summary()
            return {
                "status": "success",
                "shells": rows,
                "vivos": sum(1 for row in rows if row.get("running")),
                "maximos": shells_module.MAX_SHELLS,
            }
        except Exception as exc:
            logger.error(f"Shell list failed: {exc}")
            return {"status": "error", "error": "No se pudieron listar los comandos."}

    def kill_shell(self, shell_id: str) -> Dict[str, Any]:
        try:
            result = self.orchestrator.tools.shells.kill(str(shell_id or ""))
            if result.get("status") != "success":
                return {
                    "status": "error",
                    "error": result.get("error") or "No se pudo terminar el comando.",
                }
            return result
        except Exception as exc:
            logger.error(f"Shell kill failed: {exc}")
            return {"status": "error", "error": "No se pudo terminar el comando."}

    def remember_note(self, note: str, scope: str = "project") -> Dict[str, Any]:
        """Guarda una nota durable del proyecto (lo que Claude Code hace con #)."""
        try:
            return self.orchestrator.remember_note(note, scope)
        except Exception as exc:
            logger.error(f"Remember failed: {exc}")
            return {"status": "error", "error": "No se pudo guardar la nota."}

    def get_context_report(self, session_id: str = "") -> Dict[str, Any]:
        """Cuánto ocupa cada parte del último prompt medido."""
        try:
            return self.orchestrator.context_report(session_id or self.session_id)
        except Exception as exc:
            logger.error(f"Context report failed: {exc}")
            return {"status": "error", "error": "No se pudo medir el contexto."}

    def compact_session(self, session_id: str) -> Dict[str, Any]:
        """Resume la conversación guardada y deja solo los últimos turnos."""
        try:
            return self.orchestrator.compact_session(session_id or self.session_id)
        except Exception as exc:
            logger.error(f"Compact failed: {exc}")
            return {"status": "error", "error": "No se pudo compactar la conversación."}

    def fork_session(self, session_id: str) -> Dict[str, Any]:
        try:
            return SessionManager.fork_session(session_id or self.session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}

    def undo_last_turn(self, session_id: str) -> Dict[str, Any]:
        try:
            return self.orchestrator.undo_last(session_id or self.session_id)
        except Exception as exc:
            logger.error(f"Undo failed: {exc}")
            return {"status": "error", "error": "No se pudo deshacer el turno."}

    def get_checkpoint_status(self, session_id: str) -> Dict[str, Any]:
        try:
            return self.orchestrator.checkpoint_status(session_id or self.session_id)
        except Exception as exc:
            logger.error(f"Checkpoint status failed: {exc}")
            return {"available": False, "last": None}

    def list_turn_snapshots(self, session_id: str) -> Dict[str, Any]:
        try:
            return self.orchestrator.list_checkpoints(session_id or self.session_id)
        except Exception as exc:
            logger.error(f"Checkpoint listing failed: {exc}")
            return {"status": "error", "error": "No se pudo leer el historial de turnos."}

    def turn_changes(self, session_id: str, run_id: str) -> Dict[str, Any]:
        wanted = str(run_id or "").strip()
        if not wanted:
            return {"status": "error", "error": "Falta el identificador del checkpoint."}
        try:
            return self.orchestrator.checkpoint_diff(session_id or self.session_id, wanted)
        except Exception as exc:
            logger.error(f"Turn diff failed: {exc}")
            return {"status": "error", "error": "No se pudo leer el cambio del turno."}

    def rewind_to_snapshot(
        self, session_id: str, run_id: str, scope: str = "both"
    ) -> Dict[str, Any]:
        wanted = str(scope or "both").strip().lower()
        if wanted not in REWIND_SCOPES:
            return {"status": "error", "error": "Alcance inválido: usa code, conversation o both."}
        if not str(run_id or "").strip():
            return {"status": "error", "error": "Falta el identificador del checkpoint."}
        try:
            return self.orchestrator.rewind_checkpoint(
                session_id or self.session_id, str(run_id), wanted
            )
        except Exception as exc:
            logger.error(f"Rewind failed: {exc}")
            return {"status": "error", "error": "No se pudo rebobinar el turno."}

    def save_current_session(self, session_data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(session_data, dict):
            return {"status": "error", "message": "Datos de sesión inválidos."}
        # La GUI es dueña del transcript, pero la carpeta la decide el motor: se
        # pisa aquí en vez de fiarse de lo que llegue desde JavaScript.
        stamped = dict(session_data)
        workspace = str(getattr(self.orchestrator, "workspace", "") or "")
        if workspace:
            stamped["workspace"] = workspace
        success = SessionManager.save_session(stamped)
        return {"status": "success" if success else "error"}

    def delete_session(self, session_id: str) -> Dict[str, Any]:
        try:
            result = SessionManager.delete_session(session_id)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if result.get("status") == "success" and str(session_id) == self.session_id:
            self.session_id = ""
            self.orchestrator.set_session_history([])
        return result

    def set_session_pinned(self, session_id: str, pinned: bool) -> Dict[str, Any]:
        try:
            return SessionManager.set_session_pinned(session_id, pinned)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}

    def set_session_folder(self, session_id: str, folder: str) -> Dict[str, Any]:
        try:
            return SessionManager.set_session_folder(session_id, folder)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}

    # ── Proyectos (la carpeta donde se trabaja) ──────────────────────
    def _project_row(self, ruta: str) -> Dict[str, Any]:
        clean = str(ruta or "").rstrip("\\/")
        return {
            "ruta": str(ruta or ""),
            "nombre": os.path.basename(clean) or str(ruta),
            "chats": 0,
            "ultimo_uso": 0.0,
        }

    def get_projects(self) -> Dict[str, Any]:
        """Los proyectos de la barra lateral: las carpetas donde hay conversaciones.

        No hay una lista aparte que se pueda quedar vieja; un proyecto existe
        porque hubo un turno escrito en esa carpeta. La activa se muestra siempre,
        aunque todavía no tenga chats.
        """
        activo = str(getattr(self.orchestrator, "workspace", "") or "")
        por_clave: Dict[str, Dict[str, Any]] = {}
        for session in SessionManager.list_sessions():
            ruta = str(session.get("workspace") or "")
            if not ruta:
                continue
            clave = os.path.normcase(ruta)
            fila = por_clave.get(clave) or self._project_row(ruta)
            fila["chats"] += 1
            fila["ultimo_uso"] = max(fila["ultimo_uso"], float(session.get("updated_at") or 0))
            por_clave[clave] = fila
        if activo:
            por_clave.setdefault(os.path.normcase(activo), self._project_row(activo))
        ordenadas = sorted(
            por_clave.values(), key=lambda item: (-item["ultimo_uso"], item["nombre"].lower())
        )
        if len(ordenadas) > MAX_PROJECTS:
            # La carpeta activa nunca se cae de la lista: el usuario está ahí ahora.
            clave_activa = os.path.normcase(activo)
            reservas = 1 if activo else 0
            visibles = [
                fila for fila in ordenadas if os.path.normcase(fila["ruta"]) != clave_activa
            ][: MAX_PROJECTS - reservas]
            if activo:
                visibles.append(por_clave[clave_activa])
            ordenadas = visibles
        return {"status": "success", "activo": activo, "proyectos": ordenadas}

    def switch_project(self, ruta: str) -> Dict[str, Any]:
        """Mover la sesión entera a otra carpeta; el clic del usuario es el permiso."""
        moved = self.orchestrator.set_workspace(str(ruta or ""))
        if moved.get("status") != "success":
            error = str(moved.get("error") or "no se pudo abrir la carpeta")
            logger.warning(f"No se pudo abrir el proyecto: {error}")
            return {"status": "error", "error": error}
        return {
            "status": "success",
            "workspace": str(moved.get("workspace") or ""),
            "nombre": str(moved.get("proyecto") or ""),
            "creada": bool(moved.get("creada")),
        }

    def pick_project_folder(self) -> Dict[str, Any]:
        """Native folder picker; choosing the folder is the consent to work in it."""
        if self.window is None:
            return {"status": "error", "error": "La ventana nativa no está disponible."}
        try:
            dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
            if dialog is None:
                dialog = webview.FOLDER_DIALOG
            chosen = self.window.create_file_dialog(
                dialog, directory=str(getattr(self.orchestrator, "workspace", "") or "")
            )
        except Exception as exc:
            logger.error(f"Folder picker failed: {exc}")
            return {"status": "error", "error": f"No se pudo abrir el selector: {exc}"}
        if not chosen:
            return {"status": "cancelled"}
        ruta = chosen[0] if isinstance(chosen, (list, tuple)) else str(chosen)
        return self.switch_project(ruta)

    def get_user_settings(self) -> Dict[str, Any]:
        return SessionManager.get_user_settings()

    def update_user_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(settings, dict):
            return {"status": "error", "message": "Ajustes inválidos."}
        SessionManager.save_user_settings(settings)
        applied: Dict[str, Any] = {}
        try:
            if "context_window" in settings:
                requested = SessionManager.get_user_settings()["context_window"]
                max_ctx = int(self.orchestrator.hardware.get("profile", {}).get("context_window") or requested)
                applied["context_window"] = min(requested, max_ctx)
                self.orchestrator.set_context_window(applied["context_window"])
            if "enable_rag" in settings:
                applied["enable_rag"] = self.orchestrator.set_rag_enabled(bool(settings["enable_rag"]))
            if "enable_subagents" in settings:
                applied["enable_subagents"] = self.orchestrator.set_subagents_enabled(
                    bool(settings["enable_subagents"])
                )
            if "permission_mode" in settings:
                applied["permission_mode"] = self.orchestrator.set_permission_mode(
                    str(settings["permission_mode"])
                )
            if "rag_max_file_mb" in settings:
                requested = SessionManager.get_user_settings()["rag_max_file_mb"]
                applied["rag_limits"] = self.orchestrator.set_rag_file_limit(requested)
            if "plan_mode" in settings:
                applied["plan_mode"] = self.orchestrator.set_plan_mode(bool(settings["plan_mode"]))
            if "network_allow" in settings:
                applied["network_allow"] = self.orchestrator.set_network_allow(settings["network_allow"])
        except Exception as e:
            logger.error(f"Error updating settings: {e}")
            return {"status": "error", "message": str(e)}
        return {"status": "success", "applied": applied}

    def set_plan_mode(self, enabled: bool) -> Dict[str, Any]:
        try:
            active = self.orchestrator.set_plan_mode(bool(enabled))
            SessionManager.save_user_settings({"plan_mode": active})
            return {"status": "success", "plan_mode": active}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def set_network_allow(self, hosts) -> Dict[str, Any]:
        try:
            applied = self.orchestrator.set_network_allow(hosts)
            SessionManager.save_user_settings({"network_allow": applied})
            return {"status": "success", "network_allow": applied}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def get_todos(self, session_id: str = "") -> Dict[str, Any]:
        sid = str(session_id or self.session_id or "")
        try:
            return {"status": "success", "todos": self.orchestrator.tools.ensure_plan(sid)}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def clear_todos(self, session_id: str = "") -> Dict[str, Any]:
        sid = str(session_id or self.session_id or "")
        try:
            return self.orchestrator.clear_todos(sid)
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def get_workspace_files(self) -> List[Dict[str, Any]]:
        files = []
        try:
            for entry in os.listdir(ROOT_DIR):
                full_path = os.path.join(ROOT_DIR, entry)
                if os.path.isfile(full_path) and not entry.startswith("."):
                    ext = os.path.splitext(entry)[1].lower().replace(".", "")
                    size_kb = round(os.path.getsize(full_path) / 1024, 1)
                    files.append({
                        "name": entry,
                        "path": full_path,
                        "ext": ext or "txt",
                        "size_kb": size_kb
                    })
        except Exception as e:
            logger.error(f"Error reading workspace: {e}")
        return files[:10]

    def get_command_catalog(self) -> List[Dict[str, str]]:
        """Lo que el compositor puede autocompletar con `/`: sólo lo que de verdad se entiende.

        Son los comandos de `.fathom/commands` y `~/.fathom/commands`, los prompts MCP y
        `/help`. Los comandos de la REPL (`/compact`, `/modo`) no están aquí porque la
        GUI los ofrece con sus botones; escribirlos a mano no haría nada.
        """
        piezas: List[Dict[str, str]] = [{"name": "help", "description": "lista de comandos"}]
        try:
            piezas.extend(
                {"name": item["name"], "description": item["description"] or "sin descripción"}
                for item in self.orchestrator.commands.catalog()
            )
        except Exception as exc:
            logger.warning(f"Catálogo de comandos indisponible: {exc}")
        mcp = getattr(self.orchestrator, "mcp", None)
        if mcp is not None:
            try:
                piezas.extend(
                    {
                        "name": item["name"],
                        "description": "prompt MCP · "
                        + (item["description"] or item["server"]),
                        "arguments": list(item["arguments"] or []),
                    }
                    for item in mcp.prompt_specs()
                )
            except Exception as exc:
                logger.warning(f"Prompts MCP indisponibles: {exc}")
        return piezas

    def search_workspace_files(self, query: str = "", limit: int = 30) -> List[str]:
        """Rutas relativas para el autocompletado de `@`, con las reglas de la herramienta glob.

        Pasa por el mismo `ToolRegistry` que usa el modelo, así que se heredan los
        directorios ignorados, el tope de exploración y el veto a secretos y claves.
        """
        texto = str(query or "").strip().replace("\\", "/").strip("/")
        try:
            tope = max(1, min(int(limit or 30), 50))
        except (TypeError, ValueError):
            tope = 30
        try:
            resultado = self.orchestrator.tools.execute(
                "glob", {"pattern": f"*{texto}*", "path": ".", "max_results": tope}
            )
        except Exception as exc:
            logger.warning(f"Búsqueda de archivos para @ indisponible: {exc}")
            return []
        if not isinstance(resultado, dict) or resultado.get("status") != "success":
            return []
        return [str(ruta) for ruta in resultado.get("matches") or []][:tope]

    def read_file_content(self, filename: str) -> Dict[str, Any]:
        try:
            target = self.orchestrator.policy.resolve_path(filename)
        except Exception as exc:
            return {"status": "error", "message": str(exc)}
        if self.orchestrator.policy.is_private_key_path(target):
            return {"status": "error", "message": "Claves privadas: lectura bloqueada."}
        if not os.path.isfile(target):
            return {"status": "error", "message": "Archivo no encontrado"}
        try:
            if os.path.getsize(target) > self.orchestrator.policy.settings.max_read_bytes:
                return {"status": "error", "message": "Archivo demasiado grande para la vista previa."}
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(4000)
            if self.orchestrator.policy.is_env_path(target):
                return {
                    "status": "success",
                    "filename": os.path.basename(target),
                    "content": mask_env_text(content),
                    "masked": True,
                }
            return {"status": "success", "filename": os.path.basename(target), "content": content}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def get_recent_memories(self, session_id: str = "") -> List[str]:
        sid = str(session_id or self.session_id or "").strip()
        try:
            return self.orchestrator.memory.recent(sid, limit=5)
        except Exception:
            return []

    def pick_rag_files(self) -> Dict[str, Any]:
        """Open the native picker; the user's choice is the consent to read."""
        if self.window is None:
            return {"status": "error", "error": "La ventana nativa no está disponible.", "results": []}
        try:
            dialog = getattr(webview, "OPEN_DIALOG", None)
            if dialog is None:
                dialog = webview.FileDialog.OPEN
            paths = self.window.create_file_dialog(
                dialog,
                allow_multiple=True,
                file_types=(
                    "Documentos y código (*.txt;*.md;*.pdf;*.docx;*.py;*.json;*.csv;*.yaml;*.html)",
                    "Todos los archivos (*.*)",
                ),
            )
        except Exception as exc:
            logger.error(f"File picker failed: {exc}")
            return {"status": "error", "error": f"No se pudo abrir el selector: {exc}", "results": []}
        if not paths:
            return {"status": "cancelled", "results": []}
        return self.add_rag_files(list(paths))

    def pick_images(self) -> Dict[str, Any]:
        """Open the native picker and validate the selection before sending it."""
        if self.window is None:
            return {"status": "error", "error": "La ventana nativa no está disponible.", "paths": []}
        try:
            dialog = getattr(webview, "OPEN_DIALOG", None)
            if dialog is None:
                dialog = webview.FileDialog.OPEN
            paths = self.window.create_file_dialog(
                dialog,
                allow_multiple=True,
                file_types=("Imágenes (*.png;*.jpg;*.jpeg;*.webp;*.gif)",),
            )
        except Exception as exc:
            logger.error(f"Image picker failed: {exc}")
            return {"status": "error", "error": f"No se pudo abrir el selector: {exc}", "paths": []}
        if not paths:
            return {"status": "cancelled", "paths": []}
        cleaned = [str(path) for path in paths if str(path or "").strip()][:MAX_IMAGES]
        try:
            load_images(cleaned)
        except ImageError as exc:
            return {"status": "error", "error": str(exc), "paths": []}
        return {"status": "success", "paths": cleaned}

    def add_image_paths(self, paths: Any) -> Dict[str, Any]:
        """Validate images dropped onto the window, rejecting files one by one.

        A drop can mix a screenshot with a text file or a folder; unlike the
        picker, one bad entry must not discard the valid ones.
        """
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, (list, tuple)) or not paths:
            return {"status": "error", "error": "No se recibieron archivos.", "paths": [], "errors": []}
        accepted: List[str] = []
        errors: List[str] = []
        for raw in paths:
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                load_image(raw)
            except ImageError as exc:
                errors.append(str(exc))
                continue
            accepted.append(raw)
        if not accepted:
            message = errors[0] if errors else "No hay imágenes válidas en lo que soltaste."
            return {"status": "error", "error": message, "paths": [], "errors": errors}
        if len(accepted) > MAX_IMAGES:
            accepted = accepted[:MAX_IMAGES]
            errors.append(f"Solo se adjuntan {MAX_IMAGES} imágenes por turno.")
        return {"status": "success", "paths": accepted, "errors": errors}

    def _install_drop_target(self) -> None:
        """Register a Python-side DOM drop listener after the page loads.

        WebView2 only reports full file paths when pywebview has a DOM ``drop``
        handler; a JS-only listener gets names that cannot be opened. The
        listener hands delivery back to the page through ``__novaAttachDropped``.
        """
        if self.window is None:
            return
        try:
            self.window.dom.body.events.drop += self._on_files_dropped
        except Exception as exc:
            logger.error(f"Drop target unavailable: {exc}")

    def _on_files_dropped(self, event: Dict[str, Any]) -> None:
        files = ((event or {}).get("dataTransfer") or {}).get("files") or []
        paths = [
            str(item.get("pywebviewFullPath") or "").strip()
            for item in files
            if isinstance(item, dict)
        ]
        paths = [path for path in paths if path]
        if not paths:
            return
        result = self.add_image_paths(paths)
        if self.window is None:
            return
        try:
            self.window.evaluate_js(
                "window.__novaAttachDropped && window.__novaAttachDropped("
                f"{json.dumps(result)}); true"
            )
        except Exception as exc:
            logger.error(f"Dropped image delivery failed: {exc}")

    def add_rag_files(self, paths: Any) -> Dict[str, Any]:
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, (list, tuple)) or not paths:
            return {"status": "error", "error": "No se recibieron archivos.", "results": []}
        cleaned = [str(path) for path in paths if isinstance(path, str) and path.strip()][:20]
        if not cleaned:
            return {"status": "error", "error": "Rutas inválidas.", "results": []}
        try:
            return self.orchestrator.ingest_rag_files(cleaned)
        except Exception as exc:
            logger.error(f"RAG ingestion failed: {exc}")
            return {"status": "error", "error": str(exc), "results": []}

    def index_conversation(self, session_id: str = "") -> Dict[str, Any]:
        sid = str(session_id or self.session_id or "").strip()
        if not sid:
            return {"status": "error", "error": "No hay una conversación activa."}
        try:
            return self.orchestrator.index_conversation(sid)
        except Exception as exc:
            logger.error(f"Conversation indexing failed: {exc}")
            return {"status": "error", "error": str(exc)}

    def get_rag_sources(self) -> List[Dict[str, Any]]:
        try:
            return self.orchestrator.rag_sources()
        except Exception as exc:
            logger.error(f"RAG sources failed: {exc}")
            return []

    def forget_rag_source(self, source: str) -> Dict[str, Any]:
        if not str(source or "").strip():
            return {"status": "error", "error": "Fuente inválida."}
        try:
            return self.orchestrator.forget_rag_source(source)
        except Exception as exc:
            logger.error(f"RAG forget failed: {exc}")
            return {"status": "error", "error": str(exc)}


def launch_gui():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    # Cap WebView2's renderer/JS heap: the default can balloon well past what a
    # 4 GB laptop can spare next to the GGUF, without any benefit for this UI.
    os.environ.setdefault(
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        "--renderer-process-limit=1 --js-flags=--max-old-space-size=192",
    )
    bridge = NovaWebBridge()

    def on_closing():
        logger.info("Window closing: aborting active generation & cleaning up.")
        try:
            bridge.abort_response()
        except Exception:
            pass
        try:
            bridge.orchestrator.shutdown()
        except Exception:
            pass
        os._exit(0)

    window = webview.create_window(
        title="Fathom AI v3.2 — Agente local con MCP y subagentes",
        url=html_path,
        js_api=bridge,
        width=1160,
        height=820,
        min_size=(920, 640),
        background_color="#ffffff"
    )
    bridge.window = window
    _hide_from_js_api(window)
    window.events.loaded += bridge._install_drop_target
    window.events.closing += on_closing
    webview.start(debug=False)


if __name__ == "__main__":
    launch_gui()
