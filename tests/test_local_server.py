import http.client
import json
import threading
import time

import pytest

from core import health
from core.server.local import MAX_BODY_BYTES, build_server


class FakeOrchestrator:
    version = "1.2.3"
    settings = None
    base_path = ""

    def __init__(self):
        self.chat_calls = []
        self.image_calls = []
        self.resume_calls = []
        self.undo_calls = []
        self.rewind_calls = []
        self.diff_calls = []
        self.fail_rewind = False
        self.fork_calls = []
        self.compact_calls = []
        self.context_calls = []
        self.memory_calls = []
        self.edit_calls = []
        self.delete_calls = []
        self.update_calls = []
        self.export_calls = []
        self.fail_undo = False
        self.fail_fork = False
        self.fail_export = False
        self.profile_calls = 0
        self.commands = None
        self.steer_calls = []
        self.steer_status = "delivered"
        self.fail_chat = False
        self.fail_profile = False
        self.sessions = {}
        self.cancel_flags = []
        self.block_until_cancel = False
        self.started = threading.Event()
        self.abort_calls = 0

    def steer_active(self, message, session_id=""):
        """Llamada con /chat aún dueño del candado del turno: no puede esperar."""
        self.steer_calls.append((message, session_id))
        if self.steer_status == "delivered":
            return {
                "status": "delivered",
                "text": "lo leerá en este turno",
                "delivered": 1,
                "session_id": session_id,
            }
        return {"status": "idle", "text": "no hay turno", "delivered": 0, "session_id": session_id}

    def process_request(
        self, message, session_id="", persist=False, cancel=None, on_step=None, images=None
    ):
        _ = on_step
        if self.fail_chat:
            raise RuntimeError("boom with sk-secret")
        self.chat_calls.append((message, session_id, persist))
        self.image_calls.append(images)
        self.cancel_flags.append(cancel)
        if self.block_until_cancel:
            self.started.set()
            if cancel is not None:
                cancel.wait(timeout=5)
            if cancel is not None and cancel.is_set():
                return {"status": "cancelled", "text": "", "session_id": session_id}
        return {"status": "success", "text": f"eco:{message}", "session_id": session_id}

    def abort_active(self):
        self.abort_calls += 1
        return {"status": "cancelled", "pending": 0}

    def resume(self, approval_id, approved, remember=False, persist=False):
        self.resume_calls.append((approval_id, approved, remember, persist))
        return {"status": "success", "approved": approved}

    def undo_last(self, session_id):
        if self.fail_undo:
            raise RuntimeError("boom sk-secret")
        self.undo_calls.append(session_id)
        return {"status": "success", "restored": ["a.txt"]}

    def list_checkpoints(self, session_id):
        return {
            "status": "success",
            "checkpoints": [{"run_id": "r1", "files": ["a.txt"]}],
        }

    def remember_note(self, note, scope="project"):
        self.memory_calls.append((note, scope))
        if str(note or "").strip() == "revienta":
            raise RuntimeError("boom sk-secret")
        if not str(note or "").strip():
            return {"status": "error", "error": "La nota está vacía."}
        if str(note or "").strip() == "repetida":
            return {"status": "duplicada", "entradas": 1}
        return {"status": "success", "archivo": ".fathom/MEMORY.md", "entradas": len(self.memory_calls)}

    def edit_from_message(self, session_id, index, scope="code"):
        self.edit_calls.append((session_id, index, scope))
        if int(index) >= 90:
            return {"status": "error", "error": f"El mensaje {index} no existe: la conversación tiene 4."}
        if int(index) == 42:
            raise RuntimeError("boom sk-secret")
        return {"status": "success", "id": session_id, "index": int(index), "removed": 2,
                "messages": int(index), "prompt": "reescríbeme", "run_id": "r1",
                "code": {"status": "success", "restored": ["a.txt"]}, "message": "Listo."}

    def context_report(self, session_id=""):
        if self.fail_undo:
            raise RuntimeError("boom sk-secret")
        self.context_calls.append(session_id)
        return {
            "status": "success",
            "sesion": session_id,
            "ventana": 8192,
            "presupuesto_entrada": 7168,
            "medido": True,
            "secciones": [{"parte": "catálogo de herramientas", "caracteres": 2400, "tokens_est": 690}],
            "tokens_estimados": 690,
            "uso_ratio": 0.096,
            "sobran": 6478,
        }

    def checkpoint_diff(self, session_id, run_id):
        if self.fail_rewind:
            raise RuntimeError("boom sk-secret")
        self.diff_calls.append((session_id, run_id))
        return {
            "status": "success",
            "run_id": run_id,
            "files": [{"path": "a.txt", "added": 2, "removed": 1, "note": "", "diff": "-uno\n+DOS"}],
            "truncated": False,
            "message": "1 archivo(s) en este turno",
        }

    def rewind_checkpoint(self, session_id, run_id, scope="both"):
        if self.fail_rewind:
            raise RuntimeError("boom sk-secret")
        self.rewind_calls.append((session_id, run_id, scope))
        return {"status": "success", "run_id": run_id, "restored": ["a.txt"], "discarded": 1, "scope": scope}

    def list_sessions(self):
        return list(self.sessions.values())

    def load_session(self, session_id):
        return self.sessions[session_id]

    def session_exists(self, session_id):
        return session_id in self.sessions

    def fork_session(self, session_id, title=""):
        if self.fail_fork:
            raise RuntimeError("boom sk-secret")
        self.fork_calls.append((session_id, title))
        source = self.sessions.get(session_id) or {}
        if not source.get("messages"):
            return {"status": "error", "error": "No se puede bifurcar una conversación vacía."}
        fork = {
            "id": "fork-1",
            "title": title or "Copia de Prueba",
            "messages": list(source["messages"]),
        }
        self.sessions["fork-1"] = fork
        return {"status": "success", "session": fork, "source": session_id}

    def compact_session(self, session_id, keep_last=6):
        if self.fail_fork:
            raise RuntimeError("boom sk-secret")
        self.compact_calls.append((session_id, keep_last))
        session = self.sessions.get(session_id) or {}
        messages = list(session.get("messages") or [])
        if len(messages) <= keep_last:
            return {
                "status": "success",
                "id": session_id,
                "removed": 0,
                "mode": "nada",
                "message": "La conversación ya es corta; no hace falta compactarla.",
            }
        session["messages"] = messages[-keep_last:] if keep_last else []
        session["summary"] = "Resumen del historial compactado:\n- decisión"
        return {
            "status": "success",
            "id": session_id,
            "removed": len(messages) - len(session["messages"]),
            "kept": keep_last,
            "mode": "modelo",
            "tokens_ahorrados": 120,
            "message": "Compactada.",
        }

    def delete_session(self, session_id):
        self.delete_calls.append(session_id)
        self.sessions.pop(session_id, None)
        return {"status": "success", "id": session_id}

    def update_session(self, session_id, title=None, pinned=None, folder=None):
        if title is None and pinned is None and folder is None:
            return {"status": "error", "error": "Nada que actualizar."}
        self.update_calls.append((session_id, title, pinned, folder))
        session = self.sessions[session_id]
        if title is not None:
            session["title"] = title
        if pinned is not None:
            session["pinned"] = bool(pinned)
        if folder is not None:
            session["folder"] = folder
        return {"status": "success", "id": session_id, "title": session.get("title", "")}

    def export_session(self, session_id):
        if self.fail_export:
            raise RuntimeError("boom sk-secret")
        self.export_calls.append(session_id)
        session = self.sessions.get(session_id) or {}
        if not session:
            return {"status": "error", "error": "La conversación no existe."}
        title = session.get("title") or "Conversación"
        lines = [f"# {title}", ""]
        for message in session.get("messages") or []:
            lines.extend([f"## {message.get('role')}", "", str(message.get("content") or ""), ""])
        return {"status": "success", "id": session_id, "title": title, "text": "\n".join(lines)}

    def profile(self):
        self.profile_calls += 1
        if self.fail_profile:
            raise RuntimeError("nope")
        return {"llm": {"configured": True}}


class FakeCommands:
    def catalog(self):
        return [{"name": "revisar", "description": "Revisa"}]


@pytest.fixture
def api():
    orchestrator = FakeOrchestrator()
    server, token = build_server(orchestrator, host="127.0.0.1", port=0, token="t0ken")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    yield orchestrator, host, port, token
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _request(host, port, method, path, token=None, payload=None, raw=None, headers=None):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    body = raw
    extra = dict(headers or {})
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        extra.setdefault("Content-Type", "application/json")
    if token:
        extra.setdefault("Authorization", f"Bearer {token}")
    conn.request(method, path, body=body, headers=extra)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    try:
        parsed = json.loads(data.decode("utf-8"))
    except ValueError:
        parsed = None
    return response.status, parsed


def _request_text(host, port, path, token=None):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers=headers)
    response = conn.getresponse()
    data = response.read()
    content_type = response.getheader("Content-Type") or ""
    conn.close()
    return response.status, content_type, data.decode("utf-8", errors="replace")


def test_health_requires_token(api):
    _orch, host, port, token = api
    status, body = _request(host, port, "GET", "/health", token=token)
    assert status == 200
    assert body["status"] == "ok"
    assert body["version"] == "1.2.3"

    status, body = _request(host, port, "GET", "/health")
    assert status == 401
    assert body["status"] == "error"

    status, _ = _request(host, port, "GET", "/health", token="wrong")
    assert status == 401

    status, body = _request(
        host, port, "GET", "/health", headers={"X-Nova-Token": token}
    )
    assert status == 200


def test_doctor_reports_checks_without_exposing_secrets(api, monkeypatch):
    orchestrator, host, port, token = api
    orchestrator.settings = object()
    orchestrator.base_path = "C:/workspace"
    seen = {}

    def fake_run(settings, **kwargs):
        seen["settings"] = settings
        seen.update(kwargs)
        return [
            health.Check("model", "warn", "sin GGUF"),
            health.Check("credentials", "ok", "presente"),
        ]

    monkeypatch.setattr("core.server.local.run_checks", fake_run)

    status, body = _request(host, port, "GET", "/doctor", token=token)

    assert status == 200
    assert body["status"] == "ok"
    assert body["doctor"]["overall"] == "warn"
    assert [item["key"] for item in body["doctor"]["checks"]] == ["model", "credentials"]
    assert seen["project_root"] == "C:/workspace"
    assert "sk-" not in json.dumps(body)


def test_doctor_fails_closed_without_settings(api):
    _orch, host, port, token = api
    status, body = _request(host, port, "GET", "/doctor", token=token)
    assert status == 500
    assert body["status"] == "error"


def test_profile_and_commands(api):
    orchestrator, host, port, token = api
    status, body = _request(host, port, "GET", "/profile", token=token)
    assert status == 200
    assert body["profile"]["llm"]["configured"] is True
    assert "sk-" not in json.dumps(body)
    assert orchestrator.profile_calls == 1

    status, body = _request(host, port, "GET", "/commands", token=token)
    assert status == 200
    assert body["commands"] == []

    orchestrator.commands = FakeCommands()
    status, body = _request(host, port, "GET", "/commands", token=token)
    assert body["commands"] == [{"name": "revisar", "description": "Revisa"}]


def test_profile_failure_hides_details(api):
    orchestrator, host, port, token = api
    orchestrator.fail_profile = True
    status, body = _request(host, port, "GET", "/profile", token=token)
    assert status == 500
    assert body["error"] == "profile failed: RuntimeError"


def test_chat_forwards_message_and_session(api):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/chat", token=token,
        payload={"message": "lee a.txt", "session_id": "s1"},
    )
    assert status == 200
    assert body["text"] == "eco:lee a.txt"
    assert body["session_id"] == "s1"
    assert orchestrator.chat_calls == [("lee a.txt", "s1", True)]

    status, body = _request(host, port, "POST", "/chat", token=token, payload={"message": "hola"})
    assert status == 200
    assert body["session_id"].startswith("api_")
    assert orchestrator.chat_calls[-1] == ("hola", body["session_id"], True)


def test_chat_forwards_image_paths_when_present(api):
    orchestrator, host, port, token = api
    paths = ["C:/fotos/a.png", "C:/fotos/b.jpg"]

    status, body = _request(
        host, port, "POST", "/chat", token=token,
        payload={"message": "describe", "images": paths},
    )

    assert status == 200
    assert body["status"] == "success"
    assert orchestrator.image_calls[-1] == paths

    status, _ = _request(host, port, "POST", "/chat", token=token, payload={"message": "hola"})
    assert status == 200
    assert orchestrator.image_calls[-1] is None


@pytest.mark.parametrize(
    "images",
    [
        "C:/fotos/a.png",
        ["a.png"] * 5,
        [""],
        ["   "],
        [3],
        ["x" * 4097],
    ],
)
def test_chat_rejects_invalid_image_lists(api, images):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/chat", token=token,
        payload={"message": "hola", "images": images},
    )
    assert status == 400
    assert body["status"] == "error"
    assert orchestrator.chat_calls == []


@pytest.mark.parametrize("session_id", ["../escape", "bad id", "x" * 65, "a/b"])
def test_chat_rejects_invalid_session_id(api, session_id):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/chat", token=token,
        payload={"message": "hola", "session_id": session_id},
    )
    assert status == 400
    assert orchestrator.chat_calls == []


def test_sessions_list_and_detail(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {
        "id": "s1",
        "title": "Prueba",
        "messages": [{"role": "user", "content": "hola"}],
    }

    status, body = _request(host, port, "GET", "/sessions", token=token)
    assert status == 200
    assert [item["id"] for item in body["sessions"]] == ["s1"]

    status, body = _request(host, port, "GET", "/sessions/s1", token=token)
    assert status == 200
    assert body["session"]["title"] == "Prueba"

    status, _ = _request(host, port, "GET", "/sessions/desconocida", token=token)
    assert status == 404

    status, _ = _request(host, port, "GET", "/sessions/bad%20id", token=token)
    assert status == 400

    status, _ = _request(host, port, "GET", "/sessions")
    assert status == 401


def test_sessions_unsupported_without_orchestrator_methods(api):
    orchestrator, host, port, token = api
    orchestrator.load_session = None
    status, body = _request(host, port, "GET", "/sessions", token=token)
    assert status == 501
    assert body["status"] == "error"


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "   "}, {"message": 3}])
def test_chat_rejects_bad_message(api, payload):
    _orch, host, port, token = api
    status, body = _request(host, port, "POST", "/chat", token=token, payload=payload)
    assert status == 400
    assert body["status"] == "error"


def test_chat_rejects_long_message(api):
    _orch, host, port, token = api
    status, _ = _request(host, port, "POST", "/chat", token=token, payload={"message": "x" * 20_001})
    assert status == 400


def test_chat_failure_hides_details(api):
    orchestrator, host, port, token = api
    orchestrator.fail_chat = True
    status, body = _request(host, port, "POST", "/chat", token=token, payload={"message": "hola"})
    assert status == 500
    assert body["error"] == "chat failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)


def test_approve_forwards_flags(api):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/approve", token=token,
        payload={"approval_id": "a1", "approved": True, "remember": True},
    )
    assert status == 200
    assert body["approved"] is True
    assert orchestrator.resume_calls == [("a1", True, True, True)]

    status, _ = _request(host, port, "POST", "/approve", token=token, payload={})
    assert status == 400


def test_undo_restores_last_turn(api):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1"}
    )
    assert status == 200
    assert body["restored"] == ["a.txt"]
    assert orchestrator.undo_calls == ["s1"]

    for payload in ({}, {"session_id": "bad id"}, {"session_id": "../escape"}):
        status, _ = _request(host, port, "POST", "/undo", token=token, payload=payload)
        assert status == 400
    assert orchestrator.undo_calls == ["s1"]

    orchestrator.fail_undo = True
    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1"}
    )
    assert status == 500
    assert body["error"] == "undo failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)

    status, _ = _request(host, port, "POST", "/undo", payload={"session_id": "s1"})
    assert status == 401


def test_undo_unsupported_without_method(api):
    orchestrator, host, port, token = api
    orchestrator.undo_last = None
    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1"}
    )
    assert status == 501


def test_checkpoints_route_lists_and_rewinds(api):
    orchestrator, host, port, token = api
    status, body = _request(
        host, port, "POST", "/checkpoints", token=token, payload={"session_id": "s1"}
    )
    assert status == 200
    assert body["checkpoints"][0]["run_id"] == "r1"

    status, body = _request(
        host, port, "POST", "/diff", token=token, payload={"session_id": "s1", "run_id": "r1"}
    )
    assert status == 200
    assert body["files"][0]["diff"] == "-uno\n+DOS"
    assert orchestrator.diff_calls == [("s1", "r1")]

    status, body = _request(
        host, port, "POST", "/diff", token=token, payload={"session_id": "s1"}
    )
    assert status == 400
    assert "identificador del turno" in body["error"]

    status, _ = _request(
        host, port, "POST", "/diff", token=token, payload={"session_id": "bad id", "run_id": "r1"}
    )
    assert status == 400
    assert len(orchestrator.diff_calls) == 1

    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1", "run_id": "r1"}
    )
    assert status == 200
    assert body["discarded"] == 1
    assert orchestrator.rewind_calls == [("s1", "r1", "both")]
    assert orchestrator.undo_calls == []

    status, body = _request(
        host,
        port,
        "POST",
        "/undo",
        token=token,
        payload={"session_id": "s1", "run_id": "r1", "scope": "code"},
    )
    assert status == 200
    assert orchestrator.rewind_calls[-1] == ("s1", "r1", "code")

    status, body = _request(
        host,
        port,
        "POST",
        "/undo",
        token=token,
        payload={"session_id": "s1", "run_id": "r1", "scope": "nada"},
    )
    assert status == 400
    assert "conversation" in body["error"]
    assert len(orchestrator.rewind_calls) == 2

    status, _ = _request(
        host, port, "POST", "/checkpoints", token=token, payload={"session_id": "bad id"}
    )
    assert status == 400

    orchestrator.fail_rewind = True
    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1", "run_id": "r1"}
    )
    assert status == 500
    assert body["error"] == "rewind failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)

    orchestrator.rewind_checkpoint = None
    status, body = _request(
        host, port, "POST", "/undo", token=token, payload={"session_id": "s1", "run_id": "r2"}
    )
    assert status == 501
    assert body["status"] == "error"


def test_invalid_and_oversized_bodies(api):
    _orch, host, port, token = api
    status, _ = _request(host, port, "POST", "/chat", token=token, raw=b"{not json")
    assert status == 400

    status, _ = _request(host, port, "POST", "/chat", token=token, raw=b"[]")
    assert status == 400

    big = b"x" * (MAX_BODY_BYTES + 10)
    status, _ = _request(host, port, "POST", "/chat", token=token, raw=big)
    assert status == 400


def test_fork_session_creates_copy(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {
        "id": "s1",
        "title": "Prueba",
        "messages": [{"role": "user", "content": "hola"}],
    }

    status, body = _request(
        host, port, "POST", "/sessions/s1/fork", token=token, payload={"title": "rama"}
    )
    assert status == 201
    assert body["session"]["id"] == "fork-1"
    assert body["source"] == "s1"
    assert orchestrator.fork_calls == [("s1", "rama")]

    status, body = _request(host, port, "POST", "/sessions/s1/fork", token=token, raw=b"")
    assert status == 201
    assert orchestrator.fork_calls[-1] == ("s1", "")

    status, _ = _request(host, port, "POST", "/sessions/bad%20id/fork", token=token, payload={})
    assert status == 400
    status, _ = _request(host, port, "POST", "/sessions/nope/fork", token=token, payload={})
    assert status == 404
    status, _ = _request(host, port, "POST", "/sessions/s1/fork", token=token, raw=b"{no json")
    assert status == 400
    status, _ = _request(host, port, "POST", "/sessions/s1/fork", payload={})
    assert status == 401

    orchestrator.sessions["empty"] = {"id": "empty", "messages": []}
    status, body = _request(host, port, "POST", "/sessions/empty/fork", token=token, payload={})
    assert status == 409
    assert "vacía" in body["error"]

    orchestrator.fail_fork = True
    status, body = _request(host, port, "POST", "/sessions/s1/fork", token=token, payload={})
    assert status == 500
    assert "sk-secret" not in json.dumps(body)

    orchestrator.fork_session = None
    status, _ = _request(host, port, "POST", "/sessions/s1/fork", token=token, payload={})
    assert status == 501


def test_compact_session_route_replaces_the_old_turns(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {
        "id": "s1",
        "title": "Prueba",
        "messages": [{"role": "user", "content": f"m{i}"} for i in range(9)],
    }

    status, body = _request(
        host, port, "POST", "/sessions/s1/compact", token=token, payload={"keep_last": 3}
    )
    assert status == 200
    assert body["removed"] == 6 and body["mode"] == "modelo"
    assert orchestrator.compact_calls == [("s1", 3)]
    assert len(orchestrator.sessions["s1"]["messages"]) == 3
    assert orchestrator.sessions["s1"]["summary"].startswith("Resumen del historial compactado")

    status, body = _request(host, port, "POST", "/sessions/s1/compact", token=token, payload={})
    assert status == 200
    assert body["removed"] == 0 and body["mode"] == "nada"
    assert orchestrator.compact_calls[-1] == ("s1", 6)

    status, _ = _request(host, port, "POST", "/sessions/nope/compact", token=token, payload={})
    assert status == 404
    status, _ = _request(host, port, "POST", "/sessions/bad%20id/compact", token=token, payload={})
    assert status == 400
    status, _ = _request(host, port, "POST", "/sessions/s1/compact", token=token, raw=b"{no json")
    assert status == 400
    status, body = _request(
        host, port, "POST", "/sessions/s1/compact", token=token, payload={"keep_last": "muchos"}
    )
    assert status == 400 and "keep_last" in body["error"]
    status, _ = _request(host, port, "POST", "/sessions/s1/compact", payload={})
    assert status == 401

    orchestrator.fail_fork = True
    status, body = _request(host, port, "POST", "/sessions/s1/compact", token=token, payload={})
    assert status == 500
    assert body["error"] == "compact failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)
    orchestrator.fail_fork = False

    orchestrator.compact_session = None
    status, body = _request(host, port, "POST", "/sessions/s1/compact", token=token, payload={})
    assert status == 501


def test_context_route_measures_the_prompt(api):
    orchestrator, host, port, token = api

    status, body = _request(host, port, "GET", "/context", token=token)
    assert status == 200
    assert body["medido"] is True
    assert body["secciones"][0]["parte"] == "catálogo de herramientas"
    assert orchestrator.context_calls == [""]

    status, body = _request(host, port, "GET", "/context?session_id=s1", token=token)
    assert status == 200
    assert body["sesion"] == "s1"
    assert orchestrator.context_calls[-1] == "s1"

    status, body = _request(host, port, "GET", "/context?session_id=bad%20id", token=token)
    assert status == 400
    assert "inválido" in body["error"]

    orchestrator.fail_undo = True
    status, body = _request(host, port, "GET", "/context", token=token)
    assert status == 500
    assert body["error"] == "context failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)
    orchestrator.fail_undo = False

    orchestrator.context_report = None
    status, body = _request(host, port, "GET", "/context", token=token)
    assert status == 501

    status, _ = _request(host, port, "GET", "/context")
    assert status == 401


def test_memory_route_stores_notes(api):
    orchestrator, host, port, token = api

    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": "gate: ruff"})
    assert status == 200
    assert body["status"] == "success"
    assert orchestrator.memory_calls == [("gate: ruff", "project")]

    status, body = _request(
        host, port, "POST", "/memory", token=token, payload={"note": " globally", "scope": "global"}
    )
    assert status == 200
    assert orchestrator.memory_calls[-1] == (" globally", "global")

    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": "repetida"})
    assert status == 200
    assert body["status"] == "duplicada"

    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": ""})
    assert status == 400
    assert "vacía" in body["error"]

    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": "x", "scope": "todos"})
    assert status == 400
    assert "project" in body["error"]

    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": "revienta"})
    assert status == 500
    assert body["error"] == "memory failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)

    status, _ = _request(host, port, "POST", "/memory", payload={"note": "x"})
    assert status == 401

    orchestrator.remember_note = None
    status, body = _request(host, port, "POST", "/memory", token=token, payload={"note": "x"})
    assert status == 501


def test_edit_route_returns_the_message_to_rewrite(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {
        "id": "s1",
        "title": "Prueba",
        "messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}] * 2,
    }

    status, body = _request(
        host, port, "POST", "/sessions/s1/edit", token=token, payload={"index": 2, "scope": "code"}
    )

    assert status == 200
    assert body["prompt"] == "reescríbeme"
    assert body["code"]["restored"] == ["a.txt"]
    assert orchestrator.edit_calls == [("s1", 2, "code")]

    status, body = _request(host, port, "POST", "/sessions/s1/edit", token=token, payload={})
    assert status == 400
    assert "índice" in body["error"]

    status, body = _request(host, port, "POST", "/sessions/s1/edit", token=token, payload={"index": "dos"})
    assert status == 400
    assert "número" in body["error"]

    status, body = _request(
        host, port, "POST", "/sessions/s1/edit", token=token, payload={"index": 99}
    )
    assert status == 404

    status, body = _request(host, port, "POST", "/sessions/s1/edit", token=token, payload={"index": 42})
    assert status == 500
    assert body["error"] == "edit failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)

    status, _ = _request(host, port, "POST", "/sessions/nope/edit", token=token, payload={"index": 0})
    assert status == 404

    status, _ = _request(host, port, "POST", "/sessions/s1/edit", payload={"index": 0})
    assert status == 401

    orchestrator.edit_from_message = None
    status, body = _request(host, port, "POST", "/sessions/s1/edit", token=token, payload={"index": 1})
    assert status == 501


def test_delete_session_removes_it(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {"id": "s1", "title": "Prueba", "messages": []}

    status, body = _request(host, port, "DELETE", "/sessions/s1", token=token)
    assert status == 200
    assert body["id"] == "s1"
    assert "s1" not in orchestrator.sessions
    assert orchestrator.delete_calls == ["s1"]

    status, _ = _request(host, port, "DELETE", "/sessions/s1", token=token)
    assert status == 404
    status, _ = _request(host, port, "DELETE", "/sessions/bad%20id", token=token)
    assert status == 400
    status, _ = _request(host, port, "DELETE", "/sessions/s1")
    assert status == 401

    orchestrator.sessions["s1"] = {"id": "s1", "title": "Prueba", "messages": []}
    orchestrator.delete_session = None
    status, _ = _request(host, port, "DELETE", "/sessions/s1", token=token)
    assert status == 501


def test_patch_session_metadata(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {"id": "s1", "title": "Prueba", "messages": []}

    status, body = _request(
        host, port, "PATCH", "/sessions/s1", token=token,
        payload={"title": "nuevo", "pinned": True, "folder": "trabajo"},
    )
    assert status == 200
    assert body["title"] == "nuevo"
    assert orchestrator.update_calls == [("s1", "nuevo", True, "trabajo")]

    status, _ = _request(host, port, "PATCH", "/sessions/s1", token=token, payload={"title": 3})
    assert status == 400
    status, _ = _request(host, port, "PATCH", "/sessions/s1", token=token, payload={})
    assert status == 400
    status, _ = _request(host, port, "PATCH", "/sessions/nope", token=token, payload={"title": "x"})
    assert status == 404
    status, _ = _request(host, port, "PATCH", "/sessions/bad%20id", token=token, payload={"title": "x"})
    assert status == 400
    status, _ = _request(host, port, "PATCH", "/sessions/s1", payload={"title": "x"})
    assert status == 401

    orchestrator.update_session = None
    status, _ = _request(host, port, "PATCH", "/sessions/s1", token=token, payload={"title": "x"})
    assert status == 501


def test_export_session_markdown(api):
    orchestrator, host, port, token = api
    orchestrator.sessions["s1"] = {
        "id": "s1",
        "title": "Prueba",
        "messages": [{"role": "user", "content": "hola"}],
    }

    status, content_type, text = _request_text(host, port, "/sessions/s1/export", token=token)
    assert status == 200
    assert content_type == "text/markdown; charset=utf-8"
    assert text.startswith("# Prueba")
    assert "## user" in text
    assert "hola" in text
    assert orchestrator.export_calls == ["s1"]

    status, _, _ = _request_text(host, port, "/sessions/nope/export", token=token)
    assert status == 404
    status, _, _ = _request_text(host, port, "/sessions/bad%20id/export", token=token)
    assert status == 400
    status, _, _ = _request_text(host, port, "/sessions/s1/export")
    assert status == 401

    orchestrator.fail_export = True
    status, body = _request(host, port, "GET", "/sessions/s1/export", token=token)
    assert status == 500
    assert body["error"] == "export failed: RuntimeError"
    assert "sk-secret" not in json.dumps(body)

    orchestrator.fail_export = False
    orchestrator.export_session = lambda sid: {"status": "error", "error": "La conversación no existe."}
    status, body = _request(host, port, "GET", "/sessions/s1/export", token=token)
    assert status == 404

    orchestrator.export_session = lambda sid: {"status": "error", "error": "boom"}
    status, body = _request(host, port, "GET", "/sessions/s1/export", token=token)
    assert status == 500
    assert body["error"] == "boom"

    orchestrator.export_session = None
    status, _ = _request(host, port, "GET", "/sessions/s1/export", token=token)
    assert status == 501


def test_unknown_routes_and_methods(api):
    _orch, host, port, token = api
    status, _ = _request(host, port, "GET", "/nope", token=token)
    assert status == 404
    status, _ = _request(host, port, "POST", "/nope", token=token, payload={"message": "x"})
    assert status == 404
    status, _ = _request(host, port, "PUT", "/health", token=token)
    assert status == 405
    status, _ = _request(host, port, "DELETE", "/chat", token=token)
    assert status == 405


def test_non_loopback_without_token_is_refused():
    with pytest.raises(ValueError):
        build_server(FakeOrchestrator(), host="0.0.0.0", port=0, token="")


def test_abort_stops_a_running_chat_without_waiting_for_the_lock(api):
    orchestrator, host, port, token = api
    orchestrator.block_until_cancel = True
    outcome = {}

    def chat():
        status, body = _request(
            host, port, "POST", "/chat", token=token, payload={"message": "hola"}
        )
        outcome["status"] = status
        outcome["body"] = body

    worker = threading.Thread(target=chat, daemon=True)
    worker.start()
    assert orchestrator.started.wait(5), "el chat no llegó a arrancar"

    status, body = _request(host, port, "POST", "/abort", token=token, payload={})
    assert status == 200
    assert body["status"] == "cancelled"
    assert orchestrator.abort_calls == 1

    worker.join(timeout=5)
    assert not worker.is_alive()
    assert outcome["status"] == 200
    assert outcome["body"]["status"] == "cancelled"


def test_chat_clears_the_cancel_flag_left_by_an_abort(api):
    orchestrator, host, port, token = api
    status, _ = _request(host, port, "POST", "/abort", token=token, payload={})
    assert status == 200

    status, body = _request(
        host, port, "POST", "/chat", token=token, payload={"message": "sigue"}
    )
    assert status == 200
    assert body["status"] == "success"
    assert orchestrator.cancel_flags and orchestrator.cancel_flags[-1] is not None
    assert orchestrator.cancel_flags[-1].is_set() is False


def test_steer_llega_al_turno_que_sostiene_el_candado(api):
    """El mensaje a mitad de turno no puede quedarse esperando al candado."""
    orchestrator, host, port, token = api
    orchestrator.block_until_cancel = True
    outcome = {}

    def chat():
        status, body = _request(
            host, port, "POST", "/chat", token=token, payload={"message": "hola"}
        )
        outcome["status"] = status

    worker = threading.Thread(target=chat, daemon=True)
    worker.start()
    assert orchestrator.started.wait(5), "el chat no llegó a arrancar"

    status, body = _request(
        host,
        port,
        "POST",
        "/steer",
        token=token,
        payload={"message": "usa comas simples", "session_id": "steer0001"},
    )
    assert status == 200
    assert body["status"] == "delivered"
    assert orchestrator.steer_calls == [("usa comas simples", "steer0001")]

    _request(host, port, "POST", "/abort", token=token, payload={})
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert outcome["status"] == 200


def test_steer_sin_turno_en_marcha_se_responde_cuarenta_nueve(api):
    orchestrator, host, port, token = api
    orchestrator.steer_status = "idle"
    status, body = _request(
        host, port, "POST", "/steer", token=token, payload={"message": "hola"}
    )
    assert status == 409
    assert body["status"] == "idle"
    assert orchestrator.steer_calls == [("hola", "")]


def test_steer_rechaza_lo_que_no_es_texto_y_sin_token(api):
    _orch, host, port, token = api
    status, body = _request(host, port, "POST", "/steer", token=token, raw=b"no es json")
    assert status == 400
    assert body["status"] == "error"

    status, body = _request(
        host, port, "POST", "/steer", payload={"message": "hola", "session_id": "../otra"}
    )
    assert status == 401

    status, body = _request(
        host, port, "POST", "/steer", token=token, payload={"message": "hola", "session_id": "../otra"}
    )
    assert status == 400
    assert body["status"] == "error"


def test_dos_turnos_http_no_se_solapan(api):
    """El candado del turno es real: dos /chat simultáneos se esperan.

    El bucle y el modelo local no son hilo-seguro; dos turnos a la vez
    duplicarían el GGUF en RAM y mezclarían el contexto. Sin `with self.lock`
    en el handler, este test ve dos turnos dentro a la vez.
    """
    orq, host, port, token = api
    medico = threading.Lock()
    dentro = {"activos": 0, "maximo": 0}
    original = orq.process_request

    def lento(*args, **kwargs):
        with medico:
            dentro["activos"] += 1
            dentro["maximo"] = max(dentro["maximo"], dentro["activos"])
        time.sleep(0.2)
        try:
            return original(*args, **kwargs)
        finally:
            with medico:
                dentro["activos"] -= 1

    orq.process_request = lento
    resultados = []
    hilos = [
        threading.Thread(
            target=lambda indice: resultados.append(
                _request(host, port, "POST", "/chat", token=token, payload={"message": f"m{indice}"})
            ),
            args=(indice,),
        )
        for indice in (1, 2)
    ]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(timeout=15)

    assert dentro["maximo"] == 1, dentro
    assert [estado for estado, _ in resultados] == [200, 200]
    assert sorted(cuerpo["text"] for _, cuerpo in resultados) == ["eco:m1", "eco:m2"]
