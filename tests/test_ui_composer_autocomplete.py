"""El autocompletado del compositor hace lo que dice, y sólo lo que el motor entiende.

Dos capas, porque fallan distinto:

* El puente de Python (`get_command_catalog` / `search_workspace_files`) se ejercita
  contra un orquestador real: es el que puede mentir si filtra mal o deja escapar un
  secreto del workspace.
* La lógica del desplegable se *ejecuta* en Node sobre un DOM de juguete, con las
  funciones extraídas de `ui/index.html`. Leer el HTML y buscar cadenas no prueba que
  Enter complete antes de enviar ni que una respuesta tardía se ignore; ejecutarla sí.
  Sin Node disponible se salta el bloque JS; el resto sigue cubriendo el cableado.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

UI_HTML = Path(ROOT) / "ui" / "index.html"
NODE = shutil.which("node")

FUNCIONES_JS = [
    "tokenActivo",
    "cerrarSugerencias",
    "ranquear",
    "pintarSugerencias",
    "resaltarSugerencia",
    "moverSugerencia",
    "aceptarSugerencia",
    "buscarArchivos",
    "actualizarSugerencias",
    "sugerenciaExactaEscrita",
    "loadComandos",
]


def _html() -> str:
    return UI_HTML.read_text(encoding="utf-8")


def _declaracion(html: str, nombre: str) -> str:
    """La declaración completa de `function nombre(...)`, con sus llaves balanceadas.

    Se conserva el `async` delante de la firma: sin él, el cuerpo con `await` dejaría
    de ser el mismo código que ejecuta la consola.
    """
    firma = f"function {nombre}("
    inicio = html.index(firma)
    delante = html[:inicio].rstrip()
    if delante.endswith("async"):
        inicio = len(delante) - len("async")
    abierto = html.index("{", inicio)
    saldo = 0
    for posicion in range(abierto, len(html)):
        if html[posicion] == "{":
            saldo += 1
        elif html[posicion] == "}":
            saldo -= 1
            if saldo == 0:
                return html[inicio:posicion + 1]
    raise AssertionError(f"{nombre} no cierra su llave")


def _codigo_js() -> str:
    html = _html()
    cabeza = "const sugeridor = {"
    inicio = html.index(cabeza)
    estado = html[inicio:html.index("\n", inicio)]
    cuerpo = "\n".join(_declaracion(html, nombre) for nombre in FUNCIONES_JS)
    return estado + "\n" + cuerpo


# ── El puente: lo que el compositor puede ofrecer ─────────────────────
def _app_module(monkeypatch):
    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    return app_module


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Orquestador real con un comando de proyecto y un `venv/` que el motor excluye."""
    carpeta = tmp_path / "proyecto"
    (carpeta / "core" / "security").mkdir(parents=True)
    (carpeta / "core" / "security" / "policy.py").write_text("x = 1\n", encoding="utf-8")
    (carpeta / "README.md").write_text("hola\n", encoding="utf-8")
    (carpeta / ".env").write_text("CLAVE=secreta\n", encoding="utf-8")
    (carpeta / "venv").mkdir()
    (carpeta / "venv" / "policy.py").write_text("falsa\n", encoding="utf-8")
    mando = carpeta / ".fathom" / "commands"
    mando.mkdir(parents=True)
    (mando / "revisa.md").write_text(
        "---\ndescription: repasa el diff del turno\n---\nMira el diff.\n", encoding="utf-8"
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
    from orchestrator import Orchestrator

    orq = Orchestrator(config_path=str(config), backend="groq")
    try:
        yield orq, carpeta
    finally:
        orq.shutdown()


@pytest.fixture
def puente(workspace, monkeypatch):
    app_module = _app_module(monkeypatch)
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = workspace[0]
    bridge.session_id = ""
    bridge.window = None
    return bridge


def test_el_catalogo_ofrece_el_comando_del_proyecto(puente):
    catalogo = puente.get_command_catalog()
    nombres = [item["name"] for item in catalogo]
    assert "revisa" in nombres, nombres
    assert nombres.count("revisa") == 1
    revisa = next(item for item in catalogo if item["name"] == "revisa")
    assert revisa["description"] == "repasa el diff del turno", revisa


def test_help_siempre_esta_ahi_aunque_el_proyecto_no_tenga_nada(puente):
    catalogo = puente.get_command_catalog()
    assert sum(1 for item in catalogo if item["name"] == "help") == 1


def test_un_comando_sin_descripcion_llega_a_un_texto_del_prima(puente, workspace):
    orq, carpeta = workspace
    (carpeta / ".fathom" / "commands" / "roto.md").write_text("sin frontmatter\n", encoding="utf-8")
    orq.commands.load_all()
    catalogo = puente.get_command_catalog()
    assert any(item["name"] == "revisa" for item in catalogo), catalogo
    assert all(item["description"] for item in catalogo), catalogo


def test_sin_mcp_no_hay_prompts_y_no_explode(puente, workspace):
    orq, _carpeta = workspace
    assert orq.mcp is None
    assert isinstance(puente.get_command_catalog(), list)


def test_los_prompts_mcp_entran_como_comandos_con_sus_argumentos(puente, workspace):
    orq, _carpeta = workspace

    class _Mcp:
        def prompt_specs(self):
            return [{"name": "revision", "arguments": ["archivo"], "description": "", "server": "codeia"}]

    orq.mcp = _Mcp()
    try:
        prompt = next(item for item in puente.get_command_catalog() if item["name"] == "revision")
        assert prompt["description"].startswith("prompt MCP"), prompt
        assert "codeia" in prompt["description"], prompt
        assert prompt["arguments"] == ["archivo"]
    finally:
        orq.mcp = None


def test_un_mcp_que_responde_mal_no_deja_el_catalogo_vacio(puente, workspace):
    orq, _carpeta = workspace

    class _Mcp:
        def prompt_specs(self):
            raise RuntimeError("servidor caído")

    orq.mcp = _Mcp()
    try:
        catalogo = puente.get_command_catalog()
        assert any(item["name"] == "revisa" for item in catalogo), catalogo
    finally:
        orq.mcp = None


def test_un_catalogo_de_comandos_roto_deja_al_menos_help(puente, workspace):
    orq, _carpeta = workspace
    real = orq.commands.catalog

    def roto():
        raise RuntimeError("comandos ilegibles")

    orq.commands.catalog = roto
    try:
        assert puente.get_command_catalog() == [{"name": "help", "description": "lista de comandos"}]
    finally:
        orq.commands.catalog = real


# ── El puente: las rutas que ofrece para `@` ──────────────────────────
def test_la_busqueda_devuelve_rutas_relativas_del_workspace(puente):
    rutas = puente.search_workspace_files("poli")
    assert any(ruta.endswith("policy.py") for ruta in rutas), rutas
    assert all(not os.path.isabs(ruta) for ruta in rutas), rutas
    assert all("\\" not in ruta for ruta in rutas), rutas


def test_los_directorios_que_el_motor_excluye_no_se_ofrecen(puente):
    rutas = puente.search_workspace_files("policy")
    assert not any(ruta.startswith("venv/") for ruta in rutas), rutas


def test_los_secretos_del_workspace_no_se_ofrecen(puente):
    assert ".env" not in [Path(ruta).name for ruta in puente.search_workspace_files(".env")]
    assert not any(Path(ruta).name == ".env" for ruta in puente.search_workspace_files("env"))


def test_el_tope_se_recorta_antes_de_llegar_al_motor(puente, workspace):
    orq, _carpeta = workspace
    pedidos = []
    real = orq.tools.execute

    def espiar(herramienta, argumentos):
        pedidos.append((herramienta, dict(argumentos)))
        return real(herramienta, argumentos)

    orq.tools.execute = espiar
    try:
        assert len(puente.search_workspace_files("c", 9999)) <= 50
        assert len(puente.search_workspace_files("c", 3)) <= 3
        assert len(puente.search_workspace_files("c", 0)) <= 30
        assert len(puente.search_workspace_files("c", -5)) <= 30
        assert len(puente.search_workspace_files("c", "muchas")) <= 30
    finally:
        orq.tools.execute = real
    topes = [argumentos.get("max_results") for _herr, argumentos in pedidos]
    assert topes, pedidos
    assert topes[0] == 50, topes
    assert topes[1] == 3, topes
    assert all(1 <= tope <= 50 for tope in topes), topes


def test_todas_las_peticiones_usan_la_herramienta_glob(puente, workspace):
    orq, _carpeta = workspace
    llamadas = []
    real = orq.tools.execute

    def espiar(herramienta, argumentos):
        llamadas.append((herramienta, dict(argumentos)))
        return real(herramienta, argumentos)

    orq.tools.execute = espiar
    try:
        puente.search_workspace_files("poli")
        puente.search_workspace_files("core\\security")
    finally:
        orq.tools.execute = real
    assert [nombre for nombre, _ in llamadas] == ["glob", "glob"], llamadas
    assert llamadas[0][1]["pattern"] == "*poli*", llamadas
    assert llamadas[0][1]["path"] == ".", llamadas
    # Las barras invertidas del usuario se vuelven las del workspace y nada de
    # rutas absolutas: el patrón se queda dentro de la cárcel.
    assert llamadas[1][1]["pattern"] == "*core/security*", llamadas
    assert all(not str(a.get("pattern", "")).startswith(("/", "\\")) for _, a in llamadas), llamadas
    assert all(".." not in str(a.get("pattern", "")) for _, a in llamadas), llamadas


def test_una_respuesta_mala_del_motor_no_se_cuela_en_el_compositor(puente, workspace):
    orq, _carpeta = workspace
    real = orq.tools.execute
    try:
        for basura in [
            {"status": "error", "message": "no puedo leer"},
            {"status": "success"},
            {"status": "success", "matches": None},
            [],
            "texto",
            None,
        ]:
            orq.tools.execute = lambda herramienta, argumentos, _b=basura: _b
            assert puente.search_workspace_files("poli") == [], basura

        def explosion(herramienta, argumentos):
            raise RuntimeError("motor caído")

        orq.tools.execute = explosion
        assert puente.search_workspace_files("poli") == []
    finally:
        orq.tools.execute = real


@pytest.mark.parametrize("basura", [None, 0, "   ", "\\core\\", "../", "/absoluta"])
def test_una_entrada_rara_no_es_un_fallo_ni_una_salida(puente, basura):
    rutas = puente.search_workspace_files(basura)
    assert isinstance(rutas, list)
    assert all(os.path.isabs(ruta) is False for ruta in rutas), rutas
    assert all(".." not in ruta for ruta in rutas), rutas


def test_un_limite_estropeado_vuelve_al_por_defecto(puente):
    assert isinstance(puente.search_workspace_files("c", "muchas"), list)


# ── El JavaScript: ejecutado, no leído ────────────────────────────────
ESTUBS_JS = r"""
const caja = { hidden: true, _html: "", _opciones: [], scroll: 0 };
Object.defineProperty(caja, "innerHTML", {
  get() { return this._html; },
  set(valor) {
    this._html = String(valor);
    this._opciones = this._html.split('<div class="suggestion').slice(1).map((trozo, i) => {
      const opcion = {
        _activa: trozo.startsWith(" is-active"),
        _aria: (/aria-selected="(true|false)"/.exec(trozo) || [null, "?"])[1],
        dataset: { index: String(i) },
        classList: { toggle: (nombre, activo) => { if (nombre === "is-active") opcion._activa = !!activo; } },
        setAttribute: (nombre, valor) => { if (nombre === "aria-selected") opcion._aria = String(valor); },
        scrollIntoView: () => { caja.scroll += 1; },
      };
      return opcion;
    });
  },
});

const cuadro = {
  value: "", _sel: 0, _auto: 0, _foco: 0,
  get selectionStart() { return this._sel; },
  setSelectionRange(desde, hasta) { this._sel = hasta; },
  focus() { cuadro._foco += 1; },
};

function $(selector) {
  if (selector === "#suggestions") return caja;
  if (selector === "#prompt") return cuadro;
  if (selector === "#suggestions .suggestion.is-active") {
    return caja._opciones.filter((opcion) => opcion._activa)[0] || null;
  }
  throw new Error("selector no previsto: " + selector);
}
function $$(selector) {
  if (selector === "#suggestions .suggestion") return caja._opciones;
  throw new Error("selector no previsto: " + selector);
}
function esc(valor) {
  return String(valor == null ? "" : valor).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function ic(nombre) { return "<svg data-icon='" + nombre + "'></svg>"; }
const state = { comandos: [] };
let puenteActivo = null;
function api() { return puenteActivo; }
function autoGrow() { cuadro._auto += 1; }
function updateSend() {}
const espera = (ms) => new Promise((resolver) => setTimeout(resolver, ms));
const window = {
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (id) => clearTimeout(id),
};

let aprobadas = 0;
function ok(nombre) { aprobadas += 1; console.log("OK " + nombre); }
function igual(a, b, mensaje) {
  const x = JSON.stringify(a), y = JSON.stringify(b);
  if (x !== y) throw new Error(mensaje + " -> " + x + " != " + y);
}
"""

PRUEBAS_JS = r"""
// 1. Detección del token bajo el cursor.
cuadro.value = "/rev"; cuadro._sel = 4;
igual(tokenActivo(cuadro.value, 4), { tipo: "comando", busqueda: "rev", inicio: 0 }, "comando al principio");
ok("comando_al_principio");

cuadro.value = "arregla /rev"; cuadro._sel = 12;
if (tokenActivo(cuadro.value, 12)) throw new Error("completó un / en medio de la frase");
ok("comando_en_medio_no_se_completa");

igual(tokenActivo("@core/sec", 9), { tipo: "archivo", busqueda: "core/sec", inicio: 0 }, "ruta parcial");
igual(tokenActivo("mira @core/sec ahora", 14), { tipo: "archivo", busqueda: "core/sec", inicio: 5 }, "ruta a mitad");
ok("archivo_con_barra_incluida");

if (tokenActivo("correo@nova.com", 15)) throw new Error("rompió un correo");
if (tokenActivo("hola", 4)) throw new Error("inventó sugerencias sin arroba");
ok("arroba_dentro_de_una_palabra_no");

igual(tokenActivo("primera linea\n@po", 17), { tipo: "archivo", busqueda: "po", inicio: 14 }, "segunda linea");
igual(tokenActivo("una linea\n/rev", 14), { tipo: "comando", busqueda: "rev", inicio: 10 }, "comando en linea nueva");
ok("la_linea_nueva_reabre_el_comando");

// 2. Ranqueo: lo que empieza igual va primero y lo más corto antes.
state.comandos = [
  { name: "revisa", description: "repasa el diff" },
  { name: "revista-prensa", description: "otra" },
  { name: "haz-revisa", description: "contiene pero no empieza" },
  { name: "compact", description: "sin relacion" },
];
igual(ranquear(state.comandos.filter((c) => c.name.includes("rev")), "rev").map((c) => c.name),
  ["revisa", "revista-prensa", "haz-revisa"], "orden de comandos");
ok("el_prefijo_manda_sobre_el_contenido");

igual(ranquear([{ name: "core/a.py", description: "" }, { name: "README.md", description: "" },
  { name: "core/security/policy.py", description: "" }], "poli").map((r) => r.name),
  ["core/security/policy.py", "core/a.py", "README.md"], "orden de rutas");
ok("el_nombre_de_archivo_manda_sobre_la_ruta");

// 3. Pintar: prefijo, icono y rol de opción.
sugeridor.tipo = "comando"; sugeridor.busqueda = "rev";
pintarSugerencias(ranquear(state.comandos.filter((c) => c.name.includes("rev")), "rev"), "");
if (caja.hidden) throw new Error("el desplegable sigue oculto");
if (!/\/revisa</.test(caja.innerHTML)) throw new Error("no se muestra la barra del comando");
if (caja.innerHTML.indexOf("data-icon='terminal'") < 0) throw new Error("icono de comando equivocado");
if (caja._opciones.length !== 3) throw new Error("opciones mal marcadas");
if ((caja.innerHTML.match(/role="option"/g) || []).length !== 3) throw new Error("faltan los roles de opción");
igual(caja._opciones.map((o) => o._activa), [true, false, false], "arranca en la primera");
if (caja._opciones.map((o) => o._aria).join() !== "true,false,false") throw new Error("aria-selected mentiroso");
ok("pinta_comandos_como_opciones");

sugeridor.tipo = "archivo";
pintarSugerencias([{ name: "core/policy.py", description: "" }], "");
if (caja.innerHTML.indexOf("data-icon='file'") < 0) throw new Error("icono de archivo equivocado");
if (!/@core\/policy\.py</.test(caja.innerHTML)) throw new Error("no se muestra la arroba");
ok("pinta_rutas_con_arroba");

// 3b. El texto viene del puente (markdown del proyecto, servidores MCP): no es HTML.
sugeridor.tipo = "comando"; sugeridor.busqueda = "";
pintarSugerencias([{ name: "<img src=x onerror=pwn>", description: "</script><b>grave</b>" }], "");
if (caja.innerHTML.indexOf("<img") >= 0) throw new Error("el nombre se inyecta como HTML");
if (caja.innerHTML.indexOf("<b>grave") >= 0) throw new Error("la descripción se inyecta como HTML");
if (caja.innerHTML.indexOf("&lt;b&gt;") < 0) throw new Error("el escape no llega a la vista");
ok("el_texto_del_puente_no_es_html");

// 4. Vacío honesto: un comando inexistente lo dice en voz alta.
cerrarSugerencias();
cuadro.value = "/zzz"; cuadro._sel = 4;
actualizarSugerencias();
if (!/suggestion-empty/.test(caja.innerHTML)) throw new Error("no avisa de que no hay coincidencias");
igual(sugeridor.items, [], "sin coincidencias no hay items");
ok("avisa_cuando_nada_encaja");

// 5. Aceptar reemplaza sólo el token y deja el resto intacto.
cerrarSugerencias();
sugeridor.tipo = "archivo"; sugeridor.busqueda = "core/se";
cuadro.value = "revisa @core/se y explica"; cuadro._sel = 15;
sugeridor.items = [{ name: "core/security/policy.py", description: "" }];
if (!aceptarSugerencia()) throw new Error("no aceptó la ruta");
igual(cuadro.value, "revisa @core/security/policy.py y explica", "texto tras aceptar");
igual(cuadro._sel, 31, "cursor tras la inserción");
if (!caja.hidden) throw new Error("el desplegable no se cerró al aceptar");
if (cuadro._auto < 1) throw new Error("no se reajustó el alto tras completar");
ok("completar_toca_solo_el_token");

cerrarSugerencias();
sugeridor.tipo = "comando"; sugeridor.busqueda = "rev";
cuadro.value = "/rev"; cuadro._sel = 4;
sugeridor.items = [{ name: "revisa", description: "repasa el diff" }];
aceptarSugerencia();
igual(cuadro.value, "/revisa ", "comando completado");
ok("el_comando_aceptado_deja_escribir_argumentos");

// 6. Flechas: envuelven y no repintan el mismo token.
cerrarSugerencias();
sugeridor.tipo = ""; sugeridor.busqueda = "";
cuadro.value = "/rev"; cuadro._sel = 4;
actualizarSugerencias();
igual(sugeridor.items.map((i) => i.name), ["revisa", "revista-prensa", "haz-revisa"], "filtro vivo del catálogo");
const primeras = caja.innerHTML;
actualizarSugerencias();
if (caja.innerHTML !== primeras) throw new Error("el mismo token repintó y perdió la selección");
moverSugerencia(-1);
igual(sugeridor.activo, 2, "ArrowUp desde la primera va a la última");
// El keyup que sigue a la flecha vuelve a pasar por actualizarSugerencias: si
// repintara, la selección volvería a la primera y las flechas no servirían.
actualizarSugerencias();
igual(sugeridor.activo, 2, "el keyup tras la flecha conservó la selección");
igual(caja.innerHTML, primeras, "el keyup tras la flecha no repintó");
igual(caja._opciones.map((o) => o._activa), [false, false, true], "resaltado tras la vuelta");
if (caja.scroll < 1) throw new Error("no se trajo a la vista la opción activa");
moverSugerencia(1);
igual(sugeridor.activo, 0, "ArrowDown envuelve de nuevo");
ok("las_flechas_navegan_sin_repeintar");

// 7. Enter con la palabra ya escrita es para enviar, no para reescribirla.
igual(sugerenciaExactaEscrita(), false, "aún falta texto");
sugeridor.busqueda = "revisa";
igual(sugerenciaExactaEscrita(), true, "ya está escrito completo");
ok("enter_puede_enviar_un_comando_ya_escrito");

// 8. Cerrar deja el estado limpio (Escape, blur, envío).
cerrarSugerencias();
igual([caja.hidden, sugeridor.items.length, sugeridor.tipo, caja.innerHTML], [true, 0, "", ""], "estado tras cerrar");
ok("cerrar_deja_el_estado_limpio");

// 9. Las respuestas de rutas que llegan tarde no pintan nada.
const respuestas = [];
puenteActivo = {
  search_workspace_files: (consulta, tope) =>
    new Promise((resolver) => respuestas.push({ consulta, tope, resolver })),
};
cerrarSugerencias();
cuadro.value = "@po"; cuadro._sel = 3;
actualizarSugerencias();
await espera(240);
igual(respuestas.length, 1, "una búsqueda pedida");
igual(respuestas[0].consulta, "po", "la búsqueda va al puente");
igual(respuestas[0].tope, 30, "el tope viajó");
cuadro.value = "@pol"; cuadro._sel = 4;
actualizarSugerencias();
await espera(240);
igual(respuestas.length, 2, "segunda búsqueda pedida");
respuestas[0].resolver(["core/security/policy.py"]);
await espera(0);
igual(sugeridor.items, [], "la respuesta vieja no pintó");
respuestas[1].resolver(["core/security/policy.py", "core/policy.py"]);
await espera(0);
igual(sugeridor.items.map((i) => i.name), ["core/policy.py", "core/security/policy.py"], "vale la última");
ok("la_respuesta_fuera_de_orden_se_ignora");

// 9b. Cursor movido con el ratón mientras la última búsqueda sigue en vuelo:
//     sólo vale si el token sigue debajo del cursor.
cuadro.value = "@po"; cuadro._sel = 3;
actualizarSugerencias();
await espera(240);
const enVuelo = respuestas[respuestas.length - 1];
igual([enVuelo.consulta, sugeridor.busqueda], ["po", "po"], "búsqueda en vuelo");
cuadro.value = "@po otra cosa"; cuadro._sel = 6;
igual(tokenActivo(cuadro.value, 6), null, "cursor fuera del token");
actualizarSugerencias();
enVuelo.resolver(["core/policy.py"]);
await espera(0);
igual(sugeridor.items, [], "el token abandonado no pinta");
if (!caja.hidden) throw new Error("pintó sobre un token que ya no existe");
ok("la_respuesta_sin_token_bajo_el_cursor_se_ignora");

// 9c. La misma consulta pedida dos veces (borrar y volver a escribir): aunque la
//     vieja llegue después y coincida con lo escrito, no pisa a la fresca.
cerrarSugerencias();
cuadro.value = "@po"; cuadro._sel = 3;
actualizarSugerencias();
await espera(240);
const gemelaVieja = respuestas[respuestas.length - 1];
cuadro.value = "@poc"; cuadro._sel = 4;
actualizarSugerencias();
cuadro.value = "@po"; cuadro._sel = 3;
actualizarSugerencias();
await espera(240);
const gemelaNueva = respuestas[respuestas.length - 1];
igual([gemelaVieja.consulta, gemelaNueva.consulta], ["po", "po"], "misma consulta, dos pedidos");
igual(respuestas.length, 5, 'el intermedio "@poc" ni se pidió');
gemelaNueva.resolver(["nuevo.py"]);
await espera(0);
igual(sugeridor.items.map((i) => i.name), ["nuevo.py"], "pinta la respuesta fresca");
gemelaVieja.resolver(["viejo.py"]);
await espera(0);
igual(sugeridor.items.map((i) => i.name), ["nuevo.py"], "la vieja no pisa la fresca");
ok("dos_busquedas_iguales_gana_la_ultima");

// 10. El puente no está: ni inventa rutas ni lanza.
cerrarSugerencias();
puenteActivo = null;
cuadro.value = "@co"; cuadro._sel = 3;
actualizarSugerencias();
await espera(240);
igual([caja.hidden, sugeridor.items.length], [true, 0], "sin puente no hay desplegable");
ok("sin_conexion_al_motor_no_inventa_archivos");

// 11. loadComandos tolera la basura del puente sin romper el arranque.
state.comandos = [{ name: "semilla", description: "" }];
puenteActivo = {
  get_command_catalog: async () => [{ name: "revisa", description: "repasa" }, { name: "" }, null, "texto"],
};
await loadComandos();
igual(state.comandos, [{ name: "revisa", description: "repasa" }], "catálogo saneado");
ok("un_catalogo_con_basura_no_deja_entradas_raras");

puenteActivo = { get_command_catalog: () => { throw new Error("puente caído"); } };
await loadComandos();
igual(state.comandos, [], "el fallo deja el catálogo vacío, no viejo");
ok("un_puente_que_explode_no_rompe_el_arranque");

console.log("TOTAL " + aprobadas);
"""


def _node(args: list, tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [NODE] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


@pytest.mark.skipif(NODE is None, reason="hace falta Node para ejecutar el compositor")
def test_el_javascript_del_compositor_hace_lo_que_promete(tmp_path):
    archivo = tmp_path / "compositor.js"
    archivo.write_text(
        "\n".join([
            '"use strict";',
            ESTUBS_JS,
            _codigo_js(),
            "(async () => {",
            PRUEBAS_JS,
            "})().catch((error) => { console.error('FALLO: ' + (error && error.message)); process.exit(1); });",
        ]),
        encoding="utf-8",
    )
    proceso = _node([str(archivo)], tmp_path)
    salida = proceso.stdout + proceso.stderr
    assert proceso.returncode == 0, salida
    assert "FALLO" not in salida, salida
    total = int(salida.strip().splitlines()[-1].split()[1])
    assert total >= 21, salida
    assert "OK completar_toca_solo_el_token" in salida
    assert "OK la_respuesta_fuera_de_orden_se_ignora" in salida


@pytest.mark.skipif(NODE is None, reason="hace falta Node para leer la consola")
def test_la_sintaxis_de_la_consola_sigue_entera(tmp_path):
    html = _html()
    desde = 0
    ultimo = ""
    while True:
        inicio = html.find("<script", desde)
        if inicio < 0:
            break
        abierto = html.index(">", inicio) + 1
        cierre = html.index("</script>", abierto)
        ultimo = html[abierto:cierre]
        desde = cierre
    archivo = tmp_path / "consola.js"
    archivo.write_text(ultimo, encoding="utf-8")
    proceso = _node(["--check", str(archivo)], tmp_path)
    assert proceso.returncode == 0, proceso.stderr


def test_el_desplegable_existe_y_esta_anclado_a_la_caja():
    html = _html()
    assert 'id="suggestions"' in html
    assert 'role="listbox"' in html
    assert ".suggestions {" in html
    assert ".suggestion.is-active" in html
    css = html[html.index(".suggestions {"):html.index(".suggestions {") + 420]
    assert "bottom: calc(100% + 6px)" in css
    caja = html[html.index(".composer-box {"):html.index(".composer-box {") + 300]
    assert "position: relative;" in caja


def test_el_teclado_prioriza_completar_sobre_enviar():
    html = _html()
    inicio = html.index('$("#prompt").addEventListener("keydown"')
    cuerpo = html[inicio:html.index("});", html.index("sendMessage();", inicio)) + 3]
    assert cuerpo.index("ArrowDown") < cuerpo.index("sendMessage()")
    assert 'moverSugerencia(event.key === "ArrowDown" ? 1 : -1)' in cuerpo
    assert cuerpo.index('"Tab"') < cuerpo.index("sendMessage()")
    assert cuerpo.index("sugerenciaExactaEscrita()") < cuerpo.index("sendMessage()")
    assert cuerpo.index("cerrarSugerencias();") < cuerpo.index("sendMessage()")
    assert 'event.key === "Enter"' in cuerpo
    assert "event.stopPropagation()" in cuerpo


def test_el_compositor_refresca_cierra_y_carga_el_catalogo():
    html = _html()
    entrada = html[html.index('$("#prompt").addEventListener("input"'):html.index('$("#prompt").addEventListener("keyup"')]
    assert "actualizarSugerencias();" in entrada
    assert '$("#prompt").addEventListener("blur", cerrarSugerencias);' in html
    assert '$("#prompt").addEventListener("click", actualizarSugerencias);' in html
    pulsado = html[html.index('"mousedown"'):html.index('"mousedown"') + 400]
    assert "event.preventDefault();" in pulsado
    assert "aceptarSugerencia(Number(opcion.dataset.index));" in pulsado
    assert "loadComandos()," in html
    arranque = html[html.index("function applyProjectSwitch"):html.index("async function switchProject")]
    assert "loadComandos();" in arranque
    assert "cerrarSugerencias();" in _declaracion(html, "sendMessage")


def test_el_catalogo_del_puente_no_promete_lo_que_el_motor_no_entiende():
    """Sólo lo que `_prepare_input` de verdad expande: catálogo, prompts MCP y /help."""
    html = _html()
    assert "get_command_catalog" in html and "search_workspace_files" in html
    app = (Path(ROOT) / "ui" / "app_modern.py").read_text(encoding="utf-8")
    cuerpo = app[app.index("def get_command_catalog"):app.index("def search_workspace_files")]
    assert "self.orchestrator.commands.catalog()" in cuerpo
    assert "mcp.prompt_specs()" in cuerpo
    assert '"help"' in cuerpo
    for solo_repl in ("compact", "modo"):
        assert f'"{solo_repl}"' not in cuerpo
