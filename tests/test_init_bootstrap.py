"""`/init`: que el arnéslea el disco y escriba las reglas, sin pedirle nada al modelo.

Codex y Claude Code tienen `/init` para arrancar un proyecto con contexto.  Nova ya leía
`AGENTS.md`, pero escribirlo lo dejaba o en la mano del usuario o en la cabeza del modelo, y
un 1.5 B local inventa comandos que no existen.  Aquí todo lo que va al archivo está medido:
extensiones, carpetas y los comandos que el propio repo declara en sus archivos de config.
Lo que se comprueba, entonces: que mide de verdad, que no filtra el contenido de los
archivos, que cabe en el presupuesto con el que el lector lo va a leer, que no pisa lo que
el usuario ya escribió y que el turno siguiente ya lo lleva en el prompt.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import threading

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fathom  # noqa: E402
nova = fathom  # compatibilidad tras el renombrado
from core.context import bootstrap, project_rules  # noqa: E402
from core.observability.trace import Tracer  # noqa: E402
from core.security.checkpoints import CheckpointStore  # noqa: E402
from core.server.local import build_server  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402


def _repo(base, **files):
    """Monta un proyecto artificial: `base` es un pathlib.Path, las claves rutas relativas."""
    for name, body in files.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return base


def _text(base):
    return (base / "AGENTS.md").read_text(encoding="utf-8")


def _symlink(target, link):
    try:
        os.symlink(str(target), str(link))
    except (OSError, NotImplementedError):
        pytest.skip("esta Windows no permite crear enlaces sin privilegios")


# ── lo que mide ──────────────────────────────────────────────────────


def test_un_proyecto_python_sabe_a_que_parece_python(tmp_path):
    repo = _repo(
        tmp_path,
        **{
            "pyproject.toml": "[tool.pytest.ini_options]\naddopts = \"-q\"\n\n[tool.ruff]\n",
            "requirements.txt": "numpy\n",
            "src/app.py": "print(1)\n",
            "tests/test_app.py": "def test_ok():\n    assert True\n",
            "README.md": "# mi app\n",
        },
    )
    data = bootstrap.profile(str(repo))
    assert data["lenguaje"] == "Python"
    assert "python -m pytest" in data["comandos"]
    assert "python -m ruff check ." in data["comandos"]
    assert "python -m pip install -r requirements.txt" in data["comandos"]
    assert data["leePrimero"] == "README.md"
    assert [nombre for nombre, _ in data["carpetas"]] == ["src", "tests"]


def test_el_archivo_generado_dice_lo_que_se_midio(tmp_path):
    repo = _repo(
        tmp_path,
        **{
            "pyproject.toml": "[tool.pytest.ini_options]\n",
            "src/app.py": "LLAVE_MAESTRA_QUE_NADIE_DEBE_COPIAR\n",
            ".env": "API_KEY=no_deberia_salir_a_pasar\n",
        },
    )
    done = bootstrap.init_project(str(repo), today="2026-11-04")
    assert done["status"] == "success"
    cuerpo = _text(repo)
    assert "python -m pytest" in cuerpo
    assert "# Proyecto" in cuerpo and "2026-11-04" in cuerpo
    # Nombres y recuentos sí; el contenido de los archivos nunca.
    assert "LLAVE_MAESTRA" not in cuerpo
    assert "no_deberia_salir_a_pasar" not in cuerpo


def test_sin_tests_ni_config_no_inventa_un_comando(tmp_path):
    repo = _repo(tmp_path, **{"main.py": "print(1)\n"})
    data = bootstrap.profile(str(repo))
    assert data["comandos"] == []
    lineas = bootstrap.render(data, today="2026-11-04")
    assert "## Comandos" not in lineas
    assert "No hay README" in lineas


@pytest.mark.parametrize(
    "extra,esperado",
    [
        ({"Cargo.toml": "[package]\n"}, "cargo test"),
        ({"go.mod": "module x\n"}, "go test ./..."),
        ({"pom.xml": "<project/>\n"}, "mvn test"),
        ({"compose.yaml": "services: {}\n"}, "docker compose up"),
        ({"tests/test_a.py": "def test_a():\n    pass\n"}, "python -m pytest"),
        ({"pytest.ini": "[pytest]\n"}, "python -m pytest"),
        ({"mypy.ini": "[mypy]\n"}, "python -m mypy ."),
        ({"Makefile": ".PHONY: todo\notra:\n\techo\n"}, "make otra"),
    ],
)
def test_cada_marker_aporta_su_comando_y_ni_uno_mas(tmp_path, extra, esperado):
    repo = _repo(tmp_path, **extra)
    comandos = bootstrap.profile(str(repo))["comandos"]
    assert esperado in comandos
    if esperado == "make otra":
        assert "make .PHONY" not in comandos and "make todo" not in comandos


def test_los_scripts_de_npm_salen_con_su_gestor_real(tmp_path):
    repo = _repo(
        tmp_path,
        **{
            "package.json": json.dumps({"scripts": {"test": "jest", "build": "vite build"}}),
            "pnpm-lock.yaml": "",
            "index.ts": "1\n",
        },
    )
    comandos = bootstrap.profile(str(repo))["comandos"]
    assert "pnpm run test" in comandos and "pnpm run build" in comandos
    assert not any(command.startswith("npm ") for command in comandos)
    assert bootstrap.profile(str(repo))["lenguaje"] == "TypeScript"


@pytest.mark.parametrize(
    "lock,gestor",
    [("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("package-lock.json", "npm")],
)
def test_el_gestor_se_deduce_del_lock(tmp_path, lock, gestor):
    repo = _repo(tmp_path, **{"package.json": json.dumps({"scripts": {"dev": "vite"}}), lock: ""})
    assert f"{gestor} run dev" in bootstrap.profile(str(repo))["comandos"]


def test_el_tope_de_comandos_es_seis_y_no_rebasa(tmp_path):
    scripts = {f"paso-{i}": "echo" for i in range(20)}
    repo = _repo(tmp_path, **{"package.json": json.dumps({"scripts": scripts})})
    assert bootstrap.MAX_COMMANDS == 6
    assert len(bootstrap.profile(str(repo))["comandos"]) == 6


def test_las_carpetas_se_ordenan_por_lo_que_pesan_y_se_topean(tmp_path):
    cuerpos = {}
    for index in range(10):
        for number in range(index + 1):
            cuerpos[f"carpeta-{index:02d}/h{number}.py"] = "x"
    repo = _repo(tmp_path, **cuerpos)
    data = bootstrap.profile(str(repo))
    assert len(data["carpetas"]) == bootstrap.MAX_DIRS
    assert data["carpetas"][0][0] == "carpeta-09"
    counts = [count for _, count in data["carpetas"]]
    assert counts == sorted(counts, reverse=True)


def test_lo_generado_por_herramientas_no_cuenta(tmp_path):
    repo = _repo(
        tmp_path,
        **{
            "src/app.py": "x",
            "node_modules/paquete/index.js": "x",
            "__pycache__/app.cpython-311.pyc": "x",
            ".git/config": "x",
        },
    )
    data = bootstrap.profile(str(repo))
    assert data["archivos"] == 1
    assert [name for name, _ in data["carpetas"]] == ["src"]
    assert "JavaScript" not in data["lenguaje"]


def test_un_enlace_a_otra_carpeta_no_se_sigue(tmp_path):
    afuera = _repo(tmp_path / "afuera", **{"secreto.rb": "x", "otro.rb": "x"})
    adentro = _repo(tmp_path / "adentro", **{"app.py": "x"})
    _symlink(afuera, adentro / "escondido")
    data = bootstrap.profile(str(adentro))
    assert data["archivos"] == 1
    assert data["carpetas"] == []
    assert data["lenguaje"] == "Python"


def test_lo_que_marca_como_enlace_se_poda_aunque_no_hayan_privilegios(tmp_path, monkeypatch):
    """Windows sin permisos no crea enlaces, así que la poda se comprueba mintiendo por `islink`."""
    repo = _repo(tmp_path, **{"src/app.py": "x", "escondido/secreto.py": "y", "escondido/otro.py": "z"})
    monkeypatch.setattr(
        bootstrap.os.path, "islink", lambda path: os.path.basename(path) == "escondido"
    )
    data = bootstrap.profile(str(repo))
    assert data["archivos"] == 1
    assert [nombre for nombre, _ in data["carpetas"]] == ["src"]


def test_el_recorrido_se_corta_y_lo_dice(tmp_path, monkeypatch):
    repo = _repo(tmp_path, **{f"src/a{i}.py": "x" for i in range(30)})
    monkeypatch.setattr(bootstrap, "MAX_SCAN_FILES", 5)
    data = bootstrap.profile(str(repo))
    assert data["recortado"] is True
    assert "se cortó al contar" in bootstrap.render(data, today="2026-11-04")


def test_las_reglas_de_subcarpeta_se_anuncian(tmp_path):
    repo = _repo(
        tmp_path,
        **{"mod/AGENTS.md": "no tocar\n", "mod/codigo.py": "x", "README.md": "hola\n"},
    )
    data = bootstrap.profile(str(repo))
    assert "mod/" in data["reglas_anidadas"]
    assert "Reglas propias en: `mod/`" in bootstrap.render(data, today="2026-11-04")


# ── el presupuesto ───────────────────────────────────────────────────


def test_cabe_entero_en_lo_que_el_lector_va_a_leer(tmp_path):
    """El archivo no sirve de nada si `project_rules.load` lo recorta por el camino."""
    bodies = {"pyproject.toml": "[tool.pytest.ini_options]\n[tool.ruff]\n", "README.md": "hola\n"}
    for index in range(30):
        for number in range(3):
            bodies[f"carpeta-con-un-nombre-largo-{index:02d}/archivo-{number}.py"] = "x"
    bodies["package.json"] = json.dumps({"scripts": {f"p{i}": "echo" for i in range(12)}})
    repo = _repo(tmp_path, **bodies)
    done = bootstrap.init_project(str(repo), today="2026-11-04")
    assert done["status"] == "success"
    texto = _text(repo)
    assert len(texto) <= bootstrap.MAX_OUTPUT_CHARS
    cargado = project_rules.load(str(repo), home=str(tmp_path / "home"))
    assert texto.strip() in cargado
    assert "python -m pytest" in cargado


def test_el_techo_deja_sitio_dentro_del_presupuesto_de_las_reglas():
    # load() reserva parte del presupuesto para la memoria y ~/.fathom: si el techo del
    # bootstrap se acerca al presupuesto total, el archivo llegaría recortado.
    disponible = (
        project_rules.MAX_CHARS
        - min(project_rules.MAX_GLOBAL_CHARS, project_rules.MAX_CHARS // 4)
        - min(project_rules.MEMORY_BUDGET_CHARS, project_rules.MAX_CHARS // 4)
    )
    assert bootstrap.MAX_OUTPUT_CHARS <= disponible


def test_un_repo_enano_tambien_sale_bien(tmp_path):
    repo = _repo(tmp_path)
    done = bootstrap.init_project(str(repo), today="2026-11-04")
    assert done["status"] == "success"
    texto = _text(repo)
    assert "sin código detectado" in texto
    assert "# Proyecto" in texto


# ── no pisar lo del usuario ──────────────────────────────────────────


def test_no_reescribe_un_agents_que_ya_existe(tmp_path):
    repo = _repo(tmp_path, **{"AGENTS.md": "mis reglas escritas a mano\n", "app.py": "x"})
    primero = bootstrap.init_project(str(repo))
    assert primero["status"] == "ya_existe"
    assert "bytes" in primero["error"] or "AGENTS.md" in primero["error"]
    assert _text(repo) == "mis reglas escritas a mano\n"


def test_con_fuerza_si_lo_regenera(tmp_path):
    repo = _repo(tmp_path, **{"AGENTS.md": "viejo\n", "pyproject.toml": "[tool.pytest]\n"})
    assert bootstrap.init_project(str(repo), force=True)["status"] == "success"
    assert "python -m pytest" in _text(repo) and "viejo" not in _text(repo)


def test_avisa_si_ya_habia_reglas_en_otro_nombre(tmp_path):
    repo = _repo(tmp_path, **{"NOVA.md": "reglas\n", "app.py": "x"})
    done = bootstrap.init_project(str(repo), today="2026-11-04")
    assert done["status"] == "success"
    assert done["reglas_previas"] == ["NOVA.md"]
    assert "NOVA.md" in done["mensaje"] and "prioridad" in done["mensaje"]


def test_no_escribe_a_traves_de_un_enlace(tmp_path):
    afuera = tmp_path / "afuera.txt"
    afuera.write_text("intocable\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", **{"app.py": "x"})
    _symlink(afuera, repo / "AGENTS.md")
    done = bootstrap.init_project(str(repo))
    assert done["status"] == "error" and "enlace" in done["error"]
    assert afuera.read_text(encoding="utf-8") == "intocable\n"
    assert (repo / "AGENTS.md").is_symlink()


def test_una_carpeta_que_no_existe_da_error(tmp_path):
    falta = tmp_path / "no-existe"
    assert bootstrap.init_project(str(falta))["status"] == "error"


def test_la_negativa_al_enlace_se_puede_probar_sin_privilegios(tmp_path, monkeypatch):
    """Sin permisos no hay `os.symlink`, pero la guardia se comprueba mintiendo por `islink`."""
    repo = _repo(tmp_path, **{"app.py": "x", "AGENTS.md": "manual\n"})
    real = bootstrap.os.path.islink
    monkeypatch.setattr(
        bootstrap.os.path,
        "islink",
        lambda path: path.endswith("AGENTS.md") or real(path),
    )
    done = bootstrap.init_project(str(repo))
    assert done["status"] == "error" and "enlace" in done["error"]
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "manual\n"


def test_no_deja_archivos_temporales_cuando_escribe(tmp_path):
    repo = _repo(tmp_path, **{"app.py": "x"})
    bootstrap.init_project(str(repo))
    sobrantes = [name for name in os.listdir(repo) if name.startswith(".fathom-init-")]
    assert sobrantes == []


# ── el orquestador y las superficies ─────────────────────────────────


@pytest.fixture
def proyecto(tmp_path, monkeypatch):
    """Orquestador real apuntando a un proyecto de juguete, sin tocar logs/ ni data/ del repo."""
    carpeta = _repo(
        tmp_path
        / "proyecto",
        **{"pyproject.toml": "[tool.pytest.ini_options]\n", "tests/test_a.py": "def test_a():\n    pass\n"},
    )
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {"llm": {"backend": "groq", "model": "x"}, "policy": {"workspace_root": str(carpeta)}}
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
        yield orchestrator, carpeta
    finally:
        orchestrator.shutdown()


def test_init_escribe_en_la_carpeta_activa_y_el_prompt_lo_recoge(proyecto):
    orchestrator, carpeta = proyecto
    assert "<project_rules>" not in orchestrator.loop.system
    done = orchestrator.init_project()
    assert done["status"] == "success"
    assert (carpeta / "AGENTS.md").is_file()
    assert "[AGENTS.md]" in orchestrator.loop.system
    assert "python -m pytest" in orchestrator.loop.system


def test_init_se_muda_con_la_carpeta_nueva(proyecto):
    orchestrator, _ = proyecto
    otra = orchestrator.set_workspace(str(orchestrator.workspace) + "-otra")
    assert otra["status"] == "success"
    done = orchestrator.init_project()
    assert done["status"] == "success"
    assert os.path.isfile(os.path.join(orchestrator.workspace, "AGENTS.md"))


def test_un_repique_no_duplica_ni_pisa(proyecto):
    orchestrator, carpeta = proyecto
    primera = orchestrator.init_project()
    guardado = (carpeta / "AGENTS.md").read_text(encoding="utf-8")
    (carpeta / "AGENTS.md").write_text("editado a mano\n", encoding="utf-8")
    segunda = orchestrator.init_project()
    assert primera["status"] == "success" and segunda["status"] == "ya_existe"
    assert (carpeta / "AGENTS.md").read_text(encoding="utf-8") == "editado a mano\n"
    assert guardado != "editado a mano\n"


class _SpyOrchestrator:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.closed = False

    def init_project(self, force=False):
        self.calls.append(force)
        return dict(self.answer)

    def shutdown(self):
        self.closed = True


def _spy(monkeypatch, answer):
    spy = _SpyOrchestrator(answer)
    monkeypatch.setattr(nova, "Orchestrator", lambda **kwargs: spy)
    return spy


def test_la_repl_informa_de_lo_medido(tmp_path):
    repo = _repo(tmp_path, **{"pyproject.toml": "[tool.pytest.ini_options]\n"})
    orquestador = _SpyOrchestrator(bootstrap.init_project(str(repo), today="2026-11-04"))
    lineas = nova.repl_init_project(orquestador, "")
    assert orquestador.calls == [False]
    assert any("AGENTS.md" in linea for linea in lineas)
    assert any("python -m pytest" in linea for linea in lineas)


@pytest.mark.parametrize("palabra", ["-f", "--force", "forzar", "SI"])
def test_la_repl_entiende_la_fuerza(palabra):
    orquestador = _SpyOrchestrator({"status": "success", "mensaje": "ok"})
    nova.repl_init_project(orquestador, palabra)
    assert orquestador.calls == [True]


def test_la_repl_pide_fuerza_solo_cuando_se_la_dicen():
    """Sin `-f` la orden llega con force=False: es la que evita pisar un AGENTS.md ajeno."""
    orquestador = _SpyOrchestrator({"status": "ya_existe", "error": "ya tiene 40 bytes"})
    nova.repl_init_project(orquestador, "")
    nova.repl_init_project(orquestador, "  ")
    assert orquestador.calls == [False, False]


def test_la_repl_no_pisa_en_voz_baja():
    orquestador = _SpyOrchestrator({"status": "ya_existe", "error": "ya tiene 40 bytes"})
    lineas = nova.repl_init_project(orquestador, "")
    assert any("/init -f" in linea for linea in lineas)
    assert orquestador.calls == [False]


def test_la_repl_dice_cuando_no_ha_medido_nada():
    orquestador = _SpyOrchestrator({"status": "error", "error": "no existe"})
    assert any(linea.startswith("[no se pudo") for linea in nova.repl_init_project(orquestador, ""))

    vacio = _SpyOrchestrator({"status": "success", "mensaje": "sin comandos", "comandos": []})
    assert any("no declaré ningún comando" in linea for linea in nova.repl_init_project(vacio, ""))


def test_la_bandera_de_la_cli_escribe_y_sale(tmp_path, monkeypatch, capsys):
    spy = _spy(
        monkeypatch,
        {"status": "success", "mensaje": "AGENTS.md escrito", "comandos": ["python -m pytest"]},
    )
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--init"])
    assert nova.main() == 0
    salida = capsys.readouterr().out
    assert "AGENTS.md" in salida and "python -m pytest" in salida
    assert spy.calls == [False] and spy.closed


def test_la_bandera_de_fuerzo_llega_al_orquestador(monkeypatch):
    spy = _spy(monkeypatch, {"status": "success", "mensaje": "ok"})
    monkeypatch.setattr(sys, "argv", ["fathom.py", "--iniciar", "--init-force"])
    assert nova.main() == 0
    assert spy.calls == [True]


def test_el_bucle_de_la_REPL_reconoce_el_comando(proyecto, monkeypatch, capsys):
    """Lo que se prueba aquí es el despacho, no la helper: teclear `/init` tiene que escribir."""
    orchestrator, carpeta = proyecto
    monkeypatch.setattr(
        type(orchestrator),
        "process_request",
        lambda self, *args, **kwargs: {"status": "success", "text": "turno de mentira", "steps": []},
    )
    entradas = iter(["/init", "/iniciar -f"])

    def fake_input(prompt=""):
        try:
            return next(entradas)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(nova, "Orchestrator", lambda **kwargs: orchestrator)
    monkeypatch.setattr(sys, "argv", ["fathom.py"])

    assert nova.main() == 0
    salida = capsys.readouterr().out
    assert salida.count("comando: python -m pytest") == 2
    assert (carpeta / "AGENTS.md").is_file()


@pytest.mark.parametrize("bandera", ["--init", "--iniciar"])
def test_la_cli_puede_lectura_maquina(monkeypatch, capsys, bandera):
    _spy(monkeypatch, {"status": "ya_existe", "error": "ya existe"})
    monkeypatch.setattr(sys, "argv", ["fathom.py", bandera, "--json"])
    assert nova.main() == 1
    cuerpo = json.loads(capsys.readouterr().out)
    assert cuerpo["status"] == "ya_existe"


def test_el_commando_se_anuncia_donde_los_usuarios_miran():
    assert "/init" in nova.REPL_HELP
    with io.open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
        readme = handle.read()
    for promesa in ("--init", "/init", "AGENTS.md"):
        assert promesa in readme, promesa


class _ApiOrchestrator:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def init_project(self, force=False):
        self.calls.append(force)
        return self.answers.pop(0)


class _SinInit:
    """Un orquestador viejo: la API no puede prometerle un `/init` que no tiene."""


@pytest.fixture
def api():
    servers = []

    def _build(answers, has_method=True):
        orchestrator = _ApiOrchestrator(answers) if has_method else _SinInit()
        server, token = build_server(orchestrator, host="127.0.0.1", port=0, token="t0ken")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        host, port = server.server_address[:2]
        return orchestrator, host, port, token

    yield _build
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _post(host, port, path, token, payload=None, raw=None):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    headers = {"Authorization": f"Bearer {token}"}
    body = raw
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request("POST", path, body=body, headers=headers)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    try:
        return response.status, json.loads(data.decode("utf-8"))
    except ValueError:
        return response.status, None


def test_la_api_inicia_sin_cuerpo(api):
    orquestador, host, port, token = api([{"status": "success", "archivo": "AGENTS.md"}])
    status, cuerpo = _post(host, port, "/init", token)
    assert status == 200 and cuerpo["status"] == "success"
    assert orquestador.calls == [False]


def test_la_api_pide_fuerza_y_devuelve_conflicto(api):
    orquestador, host, port, token = api(
        [{"status": "ya_existe", "error": "ya tiene 10 bytes"}, {"status": "success"}]
    )
    conflicto = _post(host, port, "/init", token)
    assert conflicto[0] == 409
    forzado = _post(host, port, "/init", token, {"force": True})
    assert forzado[0] == 200
    assert orquestador.calls == [False, True]


def test_la_api_rechaza_un_cuerpo_roto_y_un_token_malo(api):
    _, host, port, token = api([{"status": "success"}])
    assert _post(host, port, "/init", token, raw=b"esto no es json")[0] == 400
    assert _post(host, port, "/init", "otro", {"force": True})[0] in (401, 403)


def test_la_api_no_promete_lo_que_el_orquestador_no_tiene(api):
    _, host, port, token = api([], has_method=False)
    assert _post(host, port, "/init", token)[0] == 501
