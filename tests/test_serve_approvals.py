"""Quién aprueba cuando Nova se lanza desde la CLI (tarea #150).

El servidor HTTP tiene su propia ruta de aprobaciones (`/approve`), pero la CLI
construía el orquestador con `confirm` también para `--serve`. Como un cliente no
mira la consola, el bucle leía el fallo de lectura como un «no» y el turno moría
en `denied`: la única forma documentada de aprobar por HTTP no aprobaba nada.
"""

from types import SimpleNamespace

import http.client
import json
import threading

import yaml

import fathom
nova = fathom  # compatibilidad tras el renombrado
from conftest import ScriptedGateway
from core.memory import session_manager as session_module
from core.memory.engine import MemoryEngine
from core.observability.trace import Tracer
from core.security.checkpoints import CheckpointStore
from core.server.local import build_server
from orchestrator import Orchestrator


class _Tuberia:
    """stdin de mentirijillas: lo único que consulta la CLI es isatty()."""

    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_sirviendo_las_aprobaciones_se_quedan_en_http(monkeypatch):
    monkeypatch.setattr(fathom.sys, "stdin", _Tuberia(True))
    args = SimpleNamespace(serve=True, json=False)
    assert fathom.pick_approver(args) is None


def test_json_sin_consola_no_autoriza_nada(monkeypatch):
    monkeypatch.setattr(fathom.sys, "stdin", _Tuberia(False))
    args = SimpleNamespace(serve=False, json=True)
    assert fathom.pick_approver(args) is fathom.deny_all


def test_en_una_terminal_sigue_preguntando(monkeypatch):
    monkeypatch.setattr(fathom.sys, "stdin", _Tuberia(True))
    assert fathom.pick_approver(SimpleNamespace(serve=False, json=False)) is fathom.confirm
    assert fathom.pick_approver(SimpleNamespace(serve=False, json=True)) is fathom.confirm


def test_el_servidor_arrancado_desde_la_cli_difiere_aprobaciones(monkeypatch):
    entregado = {}

    class FakeOrchestrator:
        def __init__(self, **kwargs):
            entregado["kwargs"] = kwargs

        def shutdown(self):
            pass

    def fake_serve(orchestrator, host, port, token):
        entregado["orquestador"] = orchestrator
        return 0

    import core.server.local as local

    monkeypatch.setattr(fathom, "Orchestrator", FakeOrchestrator)
    monkeypatch.setattr(local, "serve", fake_serve)
    monkeypatch.setattr(
        fathom.sys, "argv", ["fathom.py", "--serve", "--port", "4999", "hola"]
    )
    assert fathom.main() == 0
    assert entregado["kwargs"]["approval_callback"] is None
    assert isinstance(entregado["orquestador"], FakeOrchestrator)


def _post(host, port, path, token, payload):
    conexion = http.client.HTTPConnection(host, port, timeout=30)
    conexion.request(
        "POST",
        path,
        body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    respuesta = conexion.getresponse()
    datos = respuesta.read()
    conexion.close()
    return respuesta.status, json.loads(datos.decode("utf-8"))


def test_aprobar_por_http_deja_el_archivo_en_el_disco(tmp_path, monkeypatch):
    """El viaje completo de #150: `/chat` pide permiso, `POST /approve` lo ejecuta y el archivo aparece.

    Con un orquestador de mentira sólo se comprobaba que las banderas se reenvíen. Aquí
    decide el bucle real, contesta el servidor real y lo que se mide está en el disco: sin
    consola en medio y con sesiones, memoria, trazas y snapshots fuera del repo.
    """
    carpeta = tmp_path / "proyecto"
    carpeta.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "llm": {"backend": "groq", "model": "x"},
                "policy": {"workspace_root": str(carpeta), "permission_mode": "strict"},
                "observability": {
                    "traces": str(tmp_path / "trazas.jsonl"),
                    "audit": str(tmp_path / "auditoria.jsonl"),
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    orquestador = Orchestrator(config_path=str(config), backend="groq")
    orquestador.tracer = Tracer(
        str(tmp_path / "trazas.jsonl"), str(tmp_path / "auditoria.jsonl"), enabled=False
    )
    orquestador.checkpoints = CheckpointStore(str(tmp_path / "estado"), orquestador.policy)
    orquestador.loop.checkpoints = orquestador.checkpoints
    orquestador.memory = MemoryEngine(
        str(tmp_path / "memoria"), max_units=10, max_context_chars=200
    )
    orquestador.loop.memory = orquestador.memory
    orquestador.loop.gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"nota.txt",'
            '"content":"hola desde http"}}</action>',
            "<final>Listo</final>",
        ]
    )
    session_antes = session_module.DATA_DIR
    session_module.DATA_DIR = str(tmp_path / "sesiones")
    server, token = build_server(orquestador, host="127.0.0.1", port=0, token="t0ken")
    hilo = threading.Thread(target=server.serve_forever, daemon=True)
    hilo.start()
    host, puerto = server.server_address[:2]
    try:
        estado, primera = _post(
            host, puerto, "/chat", token, {"message": "escribe nota.txt", "session_id": "s1"}
        )
        assert estado == 200, primera
        assert primera["status"] == "needs_approval", primera
        aprobacion = primera["approval"]
        assert aprobacion["tool"] == "write_file"
        assert "nota.txt" in aprobacion["preview"]
        assert not (carpeta / "nota.txt").exists(), "nada se escribe antes de que alguien apruebe"

        estado, reanudado = _post(
            host,
            puerto,
            "/approve",
            token,
            {"approval_id": aprobacion["id"], "approved": True},
        )
        assert estado == 200, reanudado
        assert reanudado["status"] == "success", reanudado
        assert (carpeta / "nota.txt").read_text(encoding="utf-8") == "hola desde http"

        estado, fantasma = _post(
            host, puerto, "/approve", token, {"approval_id": "no-existe", "approved": True}
        )
        assert estado == 200, fantasma
        assert fantasma["status"] != "success", fantasma
        assert (carpeta / "nota.txt").read_text(encoding="utf-8") == "hola desde http"
    finally:
        session_module.DATA_DIR = session_antes
        server.shutdown()
        server.server_close()
        hilo.join(timeout=5)
        orquestador.shutdown()
