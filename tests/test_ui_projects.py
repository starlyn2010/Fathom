"""La barra lateral de la GUI enseña los proyectos y se abren con un clic.

Cada conversación recuerda la carpeta donde se trabajó y la lista de proyectos se
deriva de ahí, así que no hay un registro aparte que se pueda quedar viejo. Abrir un
chat de otra carpeta lleva la sesión entera allí (la cárcel, el prompt, los hooks) y el
selector nativo de carpetas es el permiso del usuario: nada de tocar config.yaml.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

UI_HTML = Path(ROOT) / "ui" / "index.html"

from core.memory import session_manager  # noqa: E402
from core.memory.session_manager import SessionManager  # noqa: E402
from core.observability.trace import Tracer  # noqa: E402
from core.security.checkpoints import CheckpointStore  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402


def _real(path) -> str:
    return os.path.realpath(os.path.abspath(str(path)))


def _app_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


def _bridge(app_module, workspace="", orchestrator=None, window=None):
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = orchestrator if orchestrator is not None else SimpleNamespace(workspace=workspace)
    bridge.session_id = ""
    bridge.window = window
    return bridge


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(session_manager, "DATA_DIR", str(tmp_path / "sesiones"))
    return tmp_path / "sesiones"


@pytest.fixture
def dos_carpetas(tmp_path, monkeypatch):
    """Orquestador real trabajando en `uno`; `dos` todavía no existe en el disco."""
    uno = tmp_path / "uno"
    uno.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "llm": {"backend": "groq", "model": "x"},
                "policy": {"workspace_root": str(uno)},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    orchestrator = Orchestrator(config_path=str(config), backend="groq")
    orchestrator.tracer = Tracer(
        str(tmp_path / "traces.jsonl"), str(tmp_path / "audit.jsonl"), enabled=False
    )
    orchestrator.checkpoints = CheckpointStore(str(tmp_path / "estado"), orchestrator.policy)
    try:
        yield orchestrator, uno, tmp_path / "dos"
    finally:
        orchestrator.shutdown()


# ── La carpeta queda escrita en la conversación ──────────────────────
def test_un_turno_recuerda_donde_se_trabajo(sessions_dir, dos_carpetas):
    orchestrator, _uno, dos = dos_carpetas

    orchestrator._persist_turn("gusano", "hola", "adios", "success")
    assert SessionManager.load_session("gusano")["workspace"] == orchestrator.workspace

    orchestrator.set_workspace(str(dos))
    orchestrator._persist_turn("cii", "hola", "adios", "success")

    sesiones = {item["id"]: item["workspace"] for item in SessionManager.list_sessions()}
    assert sesiones["gusano"] == _real(_uno)
    assert sesiones["cii"] == orchestrator.workspace == _real(dos)


def test_una_ruta_relativa_nunca_se_registra(sessions_dir):
    assert SessionManager._sanitize_workspace(os.path.join("hijo", "mi-web")) == ""

    SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], workspace="hijo/mi-web")

    stored = SessionManager.load_session("s1")
    assert stored["workspace"] == ""
    assert [item["workspace"] for item in SessionManager.list_sessions() if item["id"] == "s1"] == [""]


def test_guardar_sin_la_carpeta_no_la_borra(sessions_dir, tmp_path):
    ruta = _real(tmp_path / "proyecto")
    SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], workspace=ruta)

    # La página manda solo id, título y mensajes: la carpeta del disco tiene que seguir ahí.
    assert SessionManager.save_session(
        {"id": "s1", "title": "Renombrado", "messages": [{"role": "user", "content": "hola"}]}
    )

    assert SessionManager.load_session("s1")["workspace"] == ruta


def test_un_chat_anterior_a_la_lista_no_inventa_un_proyecto(sessions_dir, tmp_path, monkeypatch):
    SessionManager.save_session(
        {"id": "viejo", "title": "Viejo", "messages": [{"role": "user", "content": "hola"}]}
    )
    assert [item["workspace"] for item in SessionManager.list_sessions() if item["id"] == "viejo"] == [""]

    activa = _real(tmp_path / "hoy")
    bridge = _bridge(_app_module(monkeypatch), workspace=activa)

    assert [fila["ruta"] for fila in bridge.get_projects()["proyectos"]] == [activa]


def test_el_guardado_de_la_gui_sella_la_carpeta_activa(sessions_dir, dos_carpetas, monkeypatch):
    orchestrator, uno, _dos = dos_carpetas
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)

    resultado = bridge.save_current_session(
        {"id": "s1", "title": "Título", "messages": [{"role": "user", "content": "hola"}]}
    )

    assert resultado["status"] == "success"
    assert SessionManager.load_session("s1")["workspace"] == _real(uno)


# ── La lista de proyectos ─────────────────────────────────────────────
def test_los_chats_se_agrupan_por_carpeta(sessions_dir, tmp_path, monkeypatch):
    gusano = _real(tmp_path / "gusano")
    cii = _real(tmp_path / "cii")
    SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], workspace=gusano)
    SessionManager.append_turn("s2", [{"role": "user", "content": "hola"}], workspace=gusano)
    SessionManager.append_turn("s3", [{"role": "user", "content": "hola"}], workspace=cii)

    bridge = _bridge(_app_module(monkeypatch), workspace=cii)
    data = bridge.get_projects()

    assert data["status"] == "success" and data["activo"] == cii
    nombres = [fila["nombre"] for fila in data["proyectos"]]
    assert nombres[0] == "cii"  # la usada más reciente va primero
    por_nombre = {fila["nombre"]: fila for fila in data["proyectos"]}
    assert por_nombre["gusano"]["chats"] == 2 and por_nombre["gusano"]["ruta"] == gusano
    assert por_nombre["cii"]["chats"] == 1


def test_la_carpeta_activa_se_muestra_aunque_no_tenga_chats(sessions_dir, tmp_path, monkeypatch):
    nueva = _real(tmp_path / "nueva-web")
    bridge = _bridge(_app_module(monkeypatch), workspace=nueva)

    proyectos = bridge.get_projects()["proyectos"]

    assert len(proyectos) == 1
    assert proyectos[0]["ruta"] == nueva and proyectos[0]["nombre"] == "nueva-web"
    assert proyectos[0]["chats"] == 0


def test_el_tope_de_proyectos_nunca_deja_fuera_la_carpeta_activa(sessions_dir, tmp_path, monkeypatch):
    app_module = _app_module(monkeypatch)
    for index in range(30):
        SessionManager.append_turn(
            f"s{index}",
            [{"role": "user", "content": "hola"}],
            workspace=_real(tmp_path / f"p{index:02d}"),
        )
    activa = _real(tmp_path / "zz-activa")
    bridge = _bridge(app_module, workspace=activa)

    rutas = [fila["ruta"] for fila in bridge.get_projects()["proyectos"]]

    assert len(rutas) == app_module.MAX_PROJECTS
    assert rutas.count(activa) == 1


# ── Cambiar de proyecto ───────────────────────────────────────────────
def test_elegir_una_carpeta_nueva_la_crea_y_muda_la_sesion(sessions_dir, dos_carpetas, monkeypatch):
    orchestrator, _uno, dos = dos_carpetas
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)

    moved = bridge.switch_project(str(dos))

    assert moved == {"status": "success", "workspace": _real(dos), "nombre": "dos", "creada": True}
    assert dos.is_dir() and orchestrator.workspace == _real(dos)


def test_una_carpeta_invalida_no_deja_la_sesion_sin_carcel(sessions_dir, dos_carpetas, monkeypatch):
    orchestrator, uno, _dos = dos_carpetas
    (uno / "archivo.txt").write_text("no soy una carpeta", encoding="utf-8")
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)

    vacia = bridge.switch_project("")
    archivo = bridge.switch_project(str(uno / "archivo.txt"))

    assert vacia["status"] == "error" and "carpeta" in vacia["error"]
    assert archivo["status"] == "error" and "archivo" in archivo["error"]
    assert orchestrator.workspace == _real(uno)


# ── El selector nativo de carpetas ────────────────────────────────────
def _window(chosen, calls):
    def create_file_dialog(dialog_type, directory="", **kwargs):
        calls.append({"dialog": dialog_type, "directory": directory, "kwargs": kwargs})
        return chosen

    return SimpleNamespace(create_file_dialog=create_file_dialog)


def _moves(orchestrator_result):
    llamadas = []

    def set_workspace(ruta, create=True):
        llamadas.append((ruta, create))
        return orchestrator_result

    return llamadas, SimpleNamespace(workspace="", set_workspace=set_workspace)


def test_sin_ventana_nativa_no_hay_selector(sessions_dir, monkeypatch):
    bridge = _bridge(_app_module(monkeypatch), window=None)

    assert bridge.pick_project_folder()["status"] == "error"


def test_cancelar_el_selector_no_mueve_nada(sessions_dir, monkeypatch):
    app_module = _app_module(monkeypatch)
    monkeypatch.setattr(app_module.webview, "FileDialog", SimpleNamespace(FOLDER=20), raising=False)
    llamadas, orchestrator = _moves({"status": "success"})
    bridge = _bridge(app_module, orchestrator=orchestrator, window=_window(None, []))

    assert bridge.pick_project_folder() == {"status": "cancelled"}
    assert llamadas == []


def test_elegir_en_el_selector_mueve_la_sesion_a_esa_carpeta(sessions_dir, monkeypatch, tmp_path):
    app_module = _app_module(monkeypatch)
    monkeypatch.setattr(app_module.webview, "FileDialog", SimpleNamespace(FOLDER=20), raising=False)
    elegida = _real(tmp_path / "yorki")
    llamadas, orchestrator = _moves(
        {"status": "success", "workspace": elegida, "proyecto": "yorki", "creada": True}
    )
    bridge = _bridge(app_module, orchestrator=orchestrator, window=_window([elegida], []))

    moved = bridge.pick_project_folder()

    assert llamadas == [(elegida, True)]
    assert moved == {"status": "success", "workspace": elegida, "nombre": "yorki", "creada": True}


def test_una_carpeta_suelta_elegida_tambien_funciona(sessions_dir, monkeypatch, tmp_path):
    app_module = _app_module(monkeypatch)
    monkeypatch.setattr(app_module.webview, "FileDialog", SimpleNamespace(FOLDER=20), raising=False)
    elegida = _real(tmp_path / "bioia")
    llamadas, orchestrator = _moves({"status": "success", "workspace": elegida, "proyecto": "bioia"})
    bridge = _bridge(app_module, orchestrator=orchestrator, window=_window(elegida, []))

    assert bridge.pick_project_folder()["nombre"] == "bioia"
    assert llamadas == [(elegida, True)]


def test_el_selector_arranca_en_la_carpeta_actual(sessions_dir, monkeypatch, tmp_path):
    app_module = _app_module(monkeypatch)
    monkeypatch.setattr(app_module.webview, "FileDialog", SimpleNamespace(FOLDER=20), raising=False)
    actual = _real(tmp_path / "actual")
    registros = []
    llamadas, orchestrator = _moves({"status": "success"})
    bridge = _bridge(
        app_module,
        orchestrator=SimpleNamespace(workspace=actual, set_workspace=orchestrator.set_workspace),
        window=_window(None, registros),
    )

    bridge.pick_project_folder()

    assert registros[0]["dialog"] == 20
    assert registros[0]["directory"] == actual


def test_el_selector_usa_la_costante_antigua_si_no_existe_la_nueva(sessions_dir, monkeypatch, tmp_path):
    app_module = _app_module(monkeypatch)
    monkeypatch.delattr(app_module.webview, "FileDialog", raising=False)
    monkeypatch.setattr(app_module.webview, "FOLDER_DIALOG", 20, raising=False)
    registros = []
    elegida = _real(tmp_path / "nuevo")
    llamadas, orchestrator = _moves({"status": "success", "workspace": elegida, "proyecto": "nuevo"})
    bridge = _bridge(app_module, orchestrator=orchestrator, window=_window(elegida, registros))

    moved = bridge.pick_project_folder()

    assert registros[0]["dialog"] == 20
    assert llamadas == [(elegida, True)] and moved["status"] == "success"


def test_un_selector_que_revienta_no_tumba_el_puente(sessions_dir, monkeypatch):
    app_module = _app_module(monkeypatch)
    monkeypatch.setattr(app_module.webview, "FileDialog", SimpleNamespace(FOLDER=20), raising=False)
    llamadas, orchestrator = _moves({"status": "success"})

    def explode(dialog_type, directory="", **kwargs):
        raise RuntimeError("el diálogo nativo murió")

    bridge = _bridge(
        app_module,
        orchestrator=orchestrator,
        window=SimpleNamespace(create_file_dialog=explode),
    )

    resultado = bridge.pick_project_folder()

    assert resultado["status"] == "error" and "selector" in resultado["error"]
    assert llamadas == []


# ── Abrir un chat de otro proyecto lleva la sesión allí ───────────────
def test_abrir_un_chat_de_otro_proyecto_mueve_la_sesion(sessions_dir, dos_carpetas, monkeypatch):
    orchestrator, _uno, dos = dos_carpetas
    dos.mkdir()
    SessionManager.append_turn("s-dos", [{"role": "user", "content": "hola"}], workspace=_real(dos))
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)

    data = bridge.load_session_history("s-dos")

    assert data["workspace_movido"] is True and data["nombre_proyecto"] == "dos"
    assert orchestrator.workspace == _real(dos)
    assert len(data["messages"]) == 1


def test_un_chat_cuya_carpeta_desaparecio_no_recrea_nada(sessions_dir, dos_carpetas, tmp_path, monkeypatch):
    orchestrator, uno, _dos = dos_carpetas
    borrada = _real(tmp_path / "borrada")
    SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], workspace=borrada)
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)

    data = bridge.load_session_history("s1")

    assert data["workspace_movido"] is False
    assert not os.path.exists(borrada)
    assert orchestrator.workspace == _real(uno)


def test_abrir_un_chat_del_mismo_proyecto_no_mueve_nada(sessions_dir, dos_carpetas, monkeypatch):
    orchestrator, uno, _dos = dos_carpetas
    SessionManager.append_turn("s1", [{"role": "user", "content": "hola"}], workspace=_real(uno))
    bridge = _bridge(_app_module(monkeypatch), orchestrator=orchestrator)
    set_workspace = orchestrator.set_workspace
    movimientos = []
    orchestrator.set_workspace = lambda ruta, create=True: movimientos.append(ruta) or set_workspace(
        ruta, create=create
    )

    data = bridge.load_session_history("s1")

    assert data["workspace_movido"] is False
    assert movimientos == [] and orchestrator.workspace == _real(uno)


# ── Lo que ve el usuario en la página ─────────────────────────────────
def test_la_barra_lateral_tiene_la_seccion_de_proyectos():
    html = UI_HTML.read_text(encoding="utf-8")

    assert '<div class="sidebar-section projects">' in html
    assert "<span>Proyectos</span>" in html
    assert 'id="pick-project"' in html
    assert 'id="projects-list"' in html


def test_la_pagina_llama_a_los_tres_metodos_del_puente():
    html = UI_HTML.read_text(encoding="utf-8")

    assert "api().get_projects()" in html
    assert "api().switch_project(ruta)" in html
    assert "api().pick_project_folder()" in html


def test_un_clic_en_un_proyecto_o_en_el_mas_llama_al_puente():
    html = UI_HTML.read_text(encoding="utf-8")

    assert '$("#projects-list").addEventListener("click"' in html
    assert "switchProject(row.dataset.project)" in html
    assert '$("#pick-project").addEventListener("click", pickProjectFolder)' in html


def test_reclinar_la_carpeta_activa_no_tira_los_permisos_concedidos():
    html = UI_HTML.read_text(encoding="utf-8")

    bloque = html.split('$("#projects-list").addEventListener')[1].split("});")[0]
    assert 'row.classList.contains("is-active")' in bloque


def test_cada_fila_del_proyecto_muestra_su_ruta_completa_y_esta_escapada():
    html = UI_HTML.read_text(encoding="utf-8")

    assert "data-project=\"' + esc(row.ruta)" in html
    assert "\" title=\"' + esc(row.ruta)" in html
    assert "class=\"project' + (active ? \" is-active\"" in html


def test_la_lista_de_proyectos_se_refresca_con_los_chats():
    html = UI_HTML.read_text(encoding="utf-8")

    bloque = html.split("async function loadSessions()")[1].split("/* ── Projects")[0]
    assert "loadProjects();" in bloque


def test_abrir_un_chat_de_otra_carpeta_refresca_el_panel_de_archivos():
    html = UI_HTML.read_text(encoding="utf-8")

    assert "if (data.workspace_movido) {" in html
    bloque = html.split("if (data.workspace_movido) {")[1].split("}")[0]
    assert "loadFiles();" in bloque
