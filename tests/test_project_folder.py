"""Un usuario normal abre su proyecto donde quiere, sin abrir config.yaml.

`--carpeta` y `/proyecto` re-enganchan la sesión entera a otra carpeta: la cárcel de rutas,
el prompt, los hooks, los comandos del proyecto y los roles de subagente. Lo que no viaja de
una carpeta a otra son los permisos ya concedidos ni los rebobinados de turnos ajenos.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fathom  # noqa: E402
nova = fathom  # compatibilidad tras el renombrado
from core.config import PolicySettings, load_settings  # noqa: E402
from core.observability.trace import Tracer  # noqa: E402
from core.security.checkpoints import CheckpointStore  # noqa: E402
from core.security.policy import (  # noqa: E402
    Capability,
    OutsideWorkspace,
    PolicyEngine,
    PolicyError,
)
from orchestrator import Orchestrator  # noqa: E402


def _real(path) -> str:
    return os.path.realpath(os.path.abspath(str(path)))


@pytest.fixture
def two_projects(tmp_path, monkeypatch):
    """Orquestador real cuyo proyecto es `uno`; `dos` todavía no existe."""
    uno = tmp_path / "uno"
    (uno / ".fathom" / "commands").mkdir(parents=True)
    (uno / ".fathom" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [{"matcher": "write_file", "command": [sys.executable, "-c", "pass"]}]
                }
            }
        ),
        encoding="utf-8",
    )
    (uno / ".fathom" / "commands" / "desplegar.md").write_text(
        "---\ndescription: despliega en uno\n---\nsube el sitio\n", encoding="utf-8"
    )
    (uno / "a.txt").write_text("contenido", encoding="utf-8")
    dos = tmp_path / "dos"
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "llm": {"backend": "groq", "model": "x"},
                "policy": {"workspace_root": str(uno)},
                "agent": {"hooks": True},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    # Que los comandos de ~/.fathom no se cuelen en el catálogo del proyecto.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    orchestrator = Orchestrator(config_path=str(config), backend="groq")
    # Esta sesión no escribe en logs/ ni data/ del repo de Nova.
    orchestrator.tracer = Tracer(
        str(tmp_path / "traces.jsonl"), str(tmp_path / "audit.jsonl"), enabled=False
    )
    orchestrator.checkpoints = CheckpointStore(str(tmp_path / "estado"), orchestrator.policy)
    try:
        yield orchestrator, uno, dos
    finally:
        orchestrator.shutdown()


def test_the_folder_moves_the_whole_session(two_projects):
    orchestrator, uno, dos = two_projects
    assert orchestrator.workspace == _real(uno)

    moved = orchestrator.set_workspace(str(dos))
    assert moved["status"] == "success"
    assert moved["creada"] is True and dos.is_dir()
    assert moved["anterior"] == _real(uno)
    assert moved["workspace"] == _real(dos) == orchestrator.workspace

    # La cárcel es ahora la carpeta nueva: escribir cae dentro y lo anterior queda fuera.
    assert orchestrator.policy.resolve_path("index.html", for_write=True) == os.path.join(
        _real(dos), "index.html"
    )
    with pytest.raises(OutsideWorkspace):
        orchestrator.policy.resolve_path(os.path.join(_real(uno), "a.txt"))


def test_a_folder_that_cannot_be_used_leaves_the_session_alone(two_projects):
    orchestrator, uno, dos = two_projects
    antes = orchestrator.workspace

    assert orchestrator.set_workspace("   ")["status"] == "error"
    contra_un_archivo = orchestrator.set_workspace(str(uno / "a.txt"))
    assert contra_un_archivo["status"] == "error" and "archivo" in contra_un_archivo["error"]
    assert orchestrator.workspace == antes

    le_jos = dos.parent / "nueva" / "anidada"
    creada = orchestrator.set_workspace(str(le_jos))
    assert creada["status"] == "success" and creada["creada"] is True and le_jos.is_dir()

    # Una ruta relativa se resuelve contra la carpeta activa, como un `write_file`.
    orchestrator.set_workspace(str(uno))
    relativa = orchestrator.set_workspace(os.path.join("hijo", "mi-web"))
    assert relativa["status"] == "success"
    assert relativa["workspace"] == os.path.join(_real(uno), "hijo", "mi-web")

    orchestrator.set_workspace(str(uno))
    falta = orchestrator.set_workspace(os.path.join(_real(uno), "sin-hacer"), create=False)
    assert falta["status"] == "error" and "no existe" in falta["error"]
    assert orchestrator.workspace == _real(uno) == antes


def test_project_surfaces_follow_the_folder(two_projects):
    orchestrator, uno, dos = two_projects
    detalle = orchestrator.hooks.describe()
    assert detalle["path"] == os.path.join(_real(uno), ".fathom", "hooks.json")
    assert detalle["hooks"]["PreToolUse"] == 1
    assert [item["name"] for item in orchestrator.commands.catalog()] == ["desplegar"]

    orchestrator.set_workspace(str(dos))
    movido = orchestrator.hooks.describe()
    assert movido["path"] == os.path.join(_real(dos), ".fathom", "hooks.json")
    assert movido["hooks"]["PreToolUse"] == 0
    assert not movido["error"]
    assert orchestrator.commands.catalog() == []

    (dos / ".fathom" / "commands").mkdir(parents=True)
    (dos / ".fathom" / "commands" / "publicar.md").write_text(
        "---\ndescription: publica en dos\n---\nmarcha\n", encoding="utf-8"
    )
    assert [item["name"] for item in orchestrator.commands.catalog()] == ["publicar"]


def test_the_prompt_says_where_the_session_works(two_projects):
    orchestrator, uno, dos = two_projects
    assert _real(uno) in orchestrator.loop.system and _real(dos) not in orchestrator.loop.system
    orchestrator.set_workspace(str(dos))
    assert _real(dos) in orchestrator.loop.system
    assert _real(uno) not in orchestrator.loop.system
    assert orchestrator.profile()["workspace"] == _real(dos)


def test_approvals_do_not_travel_to_the_next_folder(two_projects):
    orchestrator, uno, dos = two_projects
    policy = orchestrator.policy
    viejo_a = os.path.join(_real(uno), "a.txt")
    policy.grant(Capability.WRITE)
    policy.register_outside("write_file", {"path": viejo_a})
    assert policy.resolve_path(viejo_a) == viejo_a

    orchestrator.set_workspace(str(dos))
    assert policy._grants == {}
    with pytest.raises(OutsideWorkspace):
        policy.resolve_path(viejo_a)


def test_a_foreign_project_keeps_its_own_data_and_config_names(two_projects):
    orchestrator, _, dos = two_projects
    orchestrator.set_workspace(str(dos))
    assert orchestrator.policy.harness_guard is False
    assert orchestrator.policy.resolve_path(os.path.join("data", "datos.json"), for_write=True)
    assert orchestrator.policy.resolve_path("config.yaml", for_write=True)
    with pytest.raises(PolicyError):
        orchestrator.policy.resolve_path(os.path.join(".git", "cosas"), for_write=True)


def test_at_home_the_harness_names_stay_protected(tmp_path):
    """`data/` y `config.yaml` solo son intocables mientras la sesión está en el repo de Nova."""
    repo = tmp_path / "nova"
    (repo / "data").mkdir(parents=True)
    (repo / "config.yaml").write_text("llm: {}\n", encoding="utf-8")
    policy = PolicyEngine(PolicySettings(workspace_root=str(repo)))
    policy.set_harness_root(str(repo))
    assert policy.harness_guard is True
    with pytest.raises(PolicyError):
        policy.resolve_path("config.yaml", for_write=True)
    with pytest.raises(PolicyError):
        policy.resolve_path(os.path.join("data", "datos.json"), for_write=True)

    policy.set_root(str(tmp_path / "proyecto"))
    assert policy.harness_guard is False
    assert policy.resolve_path("config.yaml", for_write=True)

    # Volver a casa re-protege, así que /proyecto no deja la puerta abierta.
    policy.set_root(str(repo))
    assert policy.harness_guard is True
    with pytest.raises(PolicyError):
        policy.resolve_path(os.path.join("data", "datos.json"), for_write=True)


def test_nova_arranca_en_su_propio_repo_y_ahi_se_autoprotege():
    settings = load_settings(ROOT, os.path.join(ROOT, "config.yaml"))
    policy = PolicyEngine(settings.policy)
    policy.set_harness_root(ROOT)
    assert policy.harness_guard is True
    with pytest.raises(PolicyError):
        policy.resolve_path(os.path.join("data", "segmentos.jsonl"), for_write=True)


def test_rewind_refuses_turns_written_in_another_folder(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    policy = PolicyEngine(PolicySettings(workspace_root=str(a)))
    store = CheckpointStore(str(tmp_path / "estado"), policy)
    (a / "indice.html").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "indice.html"})

    policy.set_root(str(b))
    rows = store.list_for_session("s1")
    assert rows[0]["otra_carpeta"] == _real(a)
    negado = store.undo_last("s1")
    assert negado["status"] == "error" and "--carpeta" in negado["error"]
    rebobinado = store.rewind("s1", "run1")
    assert rebobinado["status"] == "error" and "otra carpeta" in rebobinado["error"]
    assert (a / "indice.html").read_text(encoding="utf-8") == "v1"

    policy.set_root(str(a))
    assert store.undo_last("s1")["status"] == "success"


def test_old_checkpoints_without_a_recorded_folder_still_rewind(tmp_path):
    """Un manifest anterior a este campo no puede quedar bloqueado para siempre."""
    a = tmp_path / "a"
    a.mkdir()
    policy = PolicyEngine(PolicySettings(workspace_root=str(a)))
    store = CheckpointStore(str(tmp_path / "estado"), policy)
    (a / "indice.html").write_text("v1", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "indice.html"})
    manifest = os.path.join(store.directory, "s1", "run1", "manifest.json")
    with open(manifest, encoding="utf-8") as handle:
        data = json.load(handle)
    data.pop("workspace")
    with open(manifest, "w", encoding="utf-8") as handle:
        json.dump(data, handle)

    assert store.undo_last("s1")["status"] == "success"


class _Spy:
    """Lo mínimo que la CLI le pide a un orquestador para probar la bandera."""

    def __init__(self, answer):
        self.answer = answer
        self.moved: list[str] = []
        self.closed = False

    def set_workspace(self, path: str, create: bool = True):
        self.moved.append(path)
        return self.answer

    def list_checkpoints(self, session_id):
        return {"status": "success", "checkpoints": []}

    def shutdown(self):
        self.closed = True


def test_the_cli_flag_opens_the_folder_first(tmp_path, monkeypatch):
    destino = tmp_path / "mi-web"
    spy = _Spy({"status": "success", "workspace": _real(destino), "anterior": "", "creada": True})
    monkeypatch.setattr(nova, "Orchestrator", lambda **kwargs: spy)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--carpeta", str(destino), "--checkpoints"])

    assert fathom.main() == 0
    assert spy.moved == [str(destino)] and spy.closed


def test_the_cli_flag_says_no_when_the_folder_is_broken(tmp_path, monkeypatch, capsys):
    spy = _Spy({"status": "error", "error": "no puedo leer ni escribir en /x"})
    monkeypatch.setattr(nova, "Orchestrator", lambda **kwargs: spy)
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--carpeta", "/x", "--checkpoints"])

    assert fathom.main() == 2
    assert "no puedo leer" in capsys.readouterr().err
    assert spy.closed

    monkeypatch.setattr(sys, "argv", ["fathom.py", "--carpeta", "/x", "--checkpoints", "--json"])
    capsys.readouterr()
    assert fathom.main() == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_the_repl_command_reports_the_move(two_projects):
    orchestrator, uno, dos = two_projects
    presentacion = fathom.repl_project_folder(orchestrator, "")
    assert any(orchestrator.workspace in line for line in presentacion)
    assert any("/proyecto" in line for line in presentacion)

    lineas = fathom.repl_project_folder(orchestrator, str(dos))
    assert any(f"proyecto: {_real(dos)}" in line for line in lineas)
    assert any("la he creado" in line for line in lineas)
    assert any("no se rebobina" in line for line in lineas)
    assert orchestrator.workspace == _real(dos)

    roto = fathom.repl_project_folder(orchestrator, os.path.join(_real(uno), "a.txt"))
    assert any(line.startswith("[no se pudo") for line in roto)


def test_staying_in_the_same_folder_adds_no_warnings(two_projects):
    orchestrator, uno, _ = two_projects
    lineas = fathom.repl_project_folder(orchestrator, str(uno))
    assert lineas == [f"[proyecto: {_real(uno)}]"]


def test_the_folder_command_is_announced_where_users_look():
    assert "/proyecto" in fathom.REPL_HELP
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
        readme = handle.read()
    for promise in ("--carpeta", "/proyecto", "/carpeta"):
        assert promise in readme, promise
