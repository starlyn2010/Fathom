"""Fathom CLI — same agent harness as the GUI, zero browser/WebView overhead.

Usage:
    python fathom.py "lee a.txt y resume"
    python fathom.py                 # sesión interactiva
    python fathom.py --backend gemini --api-model gemini-2.5-flash "tarea"
    python fathom.py --carpeta ~/Desktop/mi-web   # trabajar en esa carpeta
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading

import uuid

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import cli_style
from core.security.checkpoints import REWIND_SCOPES
from orchestrator import Orchestrator


def confirm(preview: str, tool: str, args: dict) -> bool:
    _ = args
    print(cli_style.paint("\n  " + "=" * 58, "yellow"))
    print(cli_style.paint(f"  [!] Aprobacion requerida: {tool}", "yellow", bold=True))
    print(cli_style.paint(f"  {preview[:900]}", "muted"), flush=True)
    print(cli_style.paint("  " + "=" * 58, "yellow"))
    try:
        answer = input(cli_style.paint("  ¿Autorizar? [s/N] ", "yellow")).strip().lower()
    except EOFError:
        return False
    return answer in {"s", "si", "sí", "y", "yes"}


def deny_all(preview: str, tool: str, args: dict) -> bool:
    _ = (preview, tool, args)
    return False


def pick_approver(args):
    """Quién contesta a una aprobación según cómo se llamó a Fathom."""
    if getattr(args, "serve", False):
        # El cliente HTTP responde en /approve. Dejar `confirm` aquí bloquea el
        # hilo del servidor esperando una consola que no mira nadie, y sin
        # consola el bucle lo lee como un «no»: ninguna acción se aprobaría.
        return None
    if getattr(args, "json", False) and not sys.stdin.isatty():
        return deny_all
    return confirm


_live: dict = {}
BOX_WIDTH = 73


def _pt_session(orchestrator):
    """Sesion de entrada con historial y estilos (prompt_toolkit), o None."""
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.styles import Style
    except ImportError:
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    history_dir = os.path.join(orchestrator.base_path, ".fathom")
    try:
        os.makedirs(history_dir, exist_ok=True)
    except OSError:
        return None
    style = Style.from_dict(
        {
            "prompt": "#9d2f22 bold",
            "box": "#8b8578",
            "hint": "#6f6a5f",
        }
    )
    return PromptSession(
        history=FileHistory(os.path.join(history_dir, "cli_history")), style=style
    )


def _session(orchestrator):
    if "session" not in _live:
        _live["session"] = _pt_session(orchestrator) or False
    return _live["session"] or None


def _status_text(orchestrator) -> str:
    """Lo que la barra inferior dice del motor: modelo, contexto y modo."""
    if "status" not in _live:
        try:
            api = orchestrator.gateway.api_status()
        except Exception:
            api = {}
        if api.get("enabled"):
            engine = f"{api.get('provider')} - {api.get('model')}"
        else:
            engine = "modelo local"
        _live["status"] = f"{engine} - ctx {orchestrator.context_window}"
    return _live["status"]


def _box_top(label: str) -> str:
    head = f"\u250c\u2500 {label} "
    return head + "\u2500" * max(0, BOX_WIDTH - len(head)) + "\u2510"


def _box_bottom() -> str:
    return "\u2514" + "\u2500" * BOX_WIDTH + "\u2518"


def _prompt_message():
    from prompt_toolkit.formatted_text import HTML

    return HTML(f"<box>{_box_top('Tu')}</box>\n<box>\u2502</box> <prompt>&gt;</prompt> ")


def _toolbar(orchestrator, hint: str):
    from prompt_toolkit.formatted_text import HTML

    return HTML(
        f"<box>{_box_bottom()}</box>  <hint>{hint}  |  {_status_text(orchestrator)}</hint>"
    )


def read_task(orchestrator, hint: str = "") -> str:
    """Una linea del usuario dentro de la caja, con historial si hay terminal real."""
    session = _session(orchestrator)
    if session is None:
        return cli_style.read_input("Tu")
    return session.prompt(
        _prompt_message(),
        bottom_toolbar=lambda: _toolbar(
            orchestrator, hint or "\u2191 historial - /ayuda comandos - /salir"
        ),
    )


def _welcome_box(orchestrator) -> None:
    """La tarjeta de bienvenida estilo Claude Code, con los datos de esta sesion."""
    try:
        api = orchestrator.gateway.api_status()
    except Exception:
        api = {}
    engine = (
        f"{api.get('provider')} - {api.get('model')}" if api.get("enabled") else "modelo local"
    )
    rows = [
        " Welcome back!",
        "",
        " Tips for getting started",
        "  1. Pide, edita archivos o ejecuta comandos.",
        "  2. Sé específico para mejores resultados.",
        "  3. /ayuda muestra comandos - /salir termina.",
        "",
        " Recent activity",
        "  /sesiones lista tus conversaciones guardadas.",
    ]
    inner = BOX_WIDTH
    print(
        cli_style.paint(f"Fathom {orchestrator.version}", "accent", bold=True)
        + cli_style.paint(f"  {engine}", "muted")
    )
    border = cli_style.paint("\u250c" + "\u2500" * inner + "\u2510", "muted")
    side = cli_style.paint("\u2502", "muted")
    print(border)
    for row in rows:
        print(side + cli_style.safe(row.ljust(inner)[:inner]) + side)
    print(cli_style.paint("\u2514" + "\u2500" * inner + "\u2518", "muted"))
    print(cli_style.paint(f" proyecto {orchestrator.workspace}", "muted"))
    print()


def _live_run(orchestrator, action, session_id: str = ""):
    """Corre action() en un hilo dejando la entrada viva: Enter guia, Esc interrumpe.

    La aprobacion NO se pide desde el hilo del agente (competiria por la
    terminal con el prompt): en modo vivo el turno devuelve needs_approval y el
    bucle del REPL la pregunta y llama a orchestrator.resume().
    """
    import threading

    box: dict = {}

    def work():
        try:
            box["result"] = action()
        except BaseException as exc:  # noqa: BLE001 - se re-lanza en el hilo principal
            box["error"] = exc

    session = _session(orchestrator)
    previous = None
    if session is not None:
        previous = getattr(orchestrator.loop, "approval_callback", None)
        orchestrator.set_approval_callback(None)
    worker = threading.Thread(target=work, daemon=True)
    try:
        worker.start()
        if session is None:
            worker.join()
        else:
            from prompt_toolkit.key_binding import KeyBindings
            from prompt_toolkit.patch_stdout import patch_stdout

            state = {"abort": False}
            keys = KeyBindings()

            @keys.add("escape")
            def _(event):
                state["abort"] = True
                orchestrator.abort_active()
                event.app.exit(result=None)

            @keys.add("c-c")
            def _(event):
                state["abort"] = True
                orchestrator.abort_active()
                event.app.exit(exception=KeyboardInterrupt)

            def wake():
                worker.join()
                try:
                    session.app.exit(result=None)
                except Exception:
                    pass

            threading.Thread(target=wake, daemon=True).start()
            try:
                with patch_stdout(raw=True):
                    while worker.is_alive():
                        text = session.prompt(
                            _prompt_message(),
                            bottom_toolbar=lambda: _toolbar(
                                orchestrator,
                                "agente trabajando - Enter envia al vuelo - Esc interrumpe",
                            ),
                            key_bindings=keys,
                        )
                        if state["abort"]:
                            break
                        if not worker.is_alive() and text is None:
                            break
                        if text and text.strip():
                            sent = orchestrator.steer_active(text.strip(), session_id)
                            mark = (
                                "enviado"
                                if sent.get("status") == "delivered"
                                else "sin turno activo"
                            )
                            print(
                                cli_style.paint(
                                    f"  [{mark}: {text.strip()[:60]}]", "cyan"
                                ),
                                flush=True,
                            )
            except KeyboardInterrupt:
                state["abort"] = True
                orchestrator.abort_active()
    finally:
        worker.join()
        if session is not None:
            orchestrator.set_approval_callback(previous)
    if "error" in box:
        raise box["error"]
    return box.get("result")


# ── Fathom Hive: tus PCs como una sola flota ─────────────────────────


def _hive_node_args(args):
    """Argumentos del subcomando hive, o None si no se usó."""
    hive = getattr(args, "hive", None) or []
    if not hive:
        return None
    return list(hive)


def _hive_connect(orchestrator, args) -> int:
    """Registra ESTA máquina como nodo y arranca su servidor Hive."""
    from core.hive import HiveNode, load_node, save_node
    from core.hive.crypto import HiveCrypto, new_phrase
    from core.hive.node import capabilities, fingerprint, phrase_of

    existing = load_node(orchestrator.base_path)
    phrase = (
        getattr(args, "phrase", "") or (phrase_of(existing) if existing else "") or new_phrase()
    )
    if existing is None:
        from core.hive.node import new_node

        existing = new_node(
            getattr(args, "name", "") or "fathom-node",
            getattr(args, "host", "0.0.0.0"),
            int(getattr(args, "port", 4096)),
            phrase,
        )
    existing.capabilities = capabilities(orchestrator)
    path = save_node(orchestrator.base_path, existing, phrase=phrase)
    print()
    print(cli_style.paint("Nodo Hive", "accent", bold=True) + f"  {existing.name}")
    print(f"  servidor  {existing.base_url}  (token: {len(existing.token)} chars)")
    print(f"  frase     {phrase}")
    print(f"  huella    {fingerprint(phrase)}  (copia la frase en el otro PC)")
    print(f"  manifiesto {path}")
    if getattr(args, "serve_now", False):
        from core.server.local import serve

        print(cli_style.paint("  arrancando servidor... (Ctrl+C para parar)", "muted"))
        try:
            return serve(orchestrator, existing.host, existing.port, existing.token or None)
        finally:
            orchestrator.shutdown()
    print("  Para servir: fathom.py hive serve   (o levanta el servidor tú mismo)")
    return 0


def _hive_client_for(orchestrator, name: str = ""):
    """Cliente para el nodo guardado en esta máquina (o el primero que haya)."""
    from core.hive import HiveClient, load_node
    from core.hive.node import phrase_of

    node = load_node(orchestrator.base_path)
    if node is None:
        raise SystemExit(
            "Esta máquina aún no es nodo Hive. Corre primero: fathom.py hive connect"
        )
    phrase = phrase_of(node) or ""
    return HiveClient(node, phrase=phrase)


def _hive_command(orchestrator, args, rest) -> int:
    verb = rest[0] if rest else "status"
    if verb == "connect":
        return _hive_connect(orchestrator, args)
    if verb == "serve":
        from core.hive import load_node
        from core.server.local import serve

        node = load_node(orchestrator.base_path)
        if node is None:
            print("Esta máquina aún no es nodo Hive. Corre: fathom.py hive connect")
            return 1
        print(
            cli_style.paint("Hive sirviendo", "accent", bold=True)
            + f"  {node.name}@{node.base_url}"
        )
        try:
            return serve(orchestrator, node.host, node.port, node.token or None)
        finally:
            orchestrator.shutdown()
    if verb == "status":
        from core.hive import load_node
        from core.hive.node import phrase_of, fingerprint

        node = load_node(orchestrator.base_path)
        if node is None:
            print("Esta máquina aún no es nodo Hive.")
            return 1
        phrase = phrase_of(node) or ""
        print(f"nodo     {node.name}")
        print(f"servidor {node.base_url}")
        print(f"frase    {'configurada' if phrase else 'sin configurar'} ({fingerprint(phrase)})")
        print(f"capacidades: {', '.join(node.capabilities or [])}")
        return 0
    if verb == "run":
        if len(rest) < 3:
            print('uso: fathom.py hive run <nodo> "tarea"')
            return 2
        client = _hive_client_for(orchestrator, rest[1])
        result = client.chat(" ".join(rest[2:]))
        text = str(result.get("text") or "")
        print(f"Fathom@{rest[1]}> {text}" if text else f"[sin respuesta: {result}]")
        return 0
    if verb == "send":
        if len(rest) < 2:
            print("uso: fathom.py hive send <archivo>")
            return 2
        client = _hive_client_for(orchestrator)
        result = client.send_file(rest[1])
        print(f"enviado cifrado a {client.node.name}: {result.get('status')}")
        return 0
    if verb == "nodes":
        client = _hive_client_for(orchestrator)
        info = client.describe()
        print(f"{info['name']}  {info['base_url']}  ({', '.join(info['capabilities'])})")
        return 0
    print("uso: fathom.py hive connect|serve|status|nodes|run <nodo> <tarea>|send <archivo>")
    return 2


def render_checkpoint_line(item: dict) -> str:
    """One checkpoint row: id, what it touches, the lines it changed, the chat."""
    prompt = str(item.get("prompt") or "").strip()
    label = prompt[:52] if prompt else ""
    files = item.get("files") or []
    count = int(item.get("file_count") or len(files))
    if count == 1:
        only = str(files[0] if files else "")
        label = label or (only[:40] if only else "")
    elif count > 1:
        first = str(files[0] if files else "archivos")
        label = f"{label or first[:30]} +{count - 1}"
    if not label:
        label = "turno de conversación"
    bits = [f"{count} archivo(s)"]
    if item.get("otra_carpeta"):
        bits.append("escrito en otra carpeta del proyecto")
    history = item.get("history_len")
    bits.append(f"charla: {int(history)} msg" if history is not None else "charla sin marca")
    added = item.get("added")
    removed = item.get("removed")
    if added is not None and removed is not None:
        bits.append(f"+{int(added)} −{int(removed)} líneas")
    return f"{item.get('run_id')}: {label}  [{' · '.join(bits)}]"


def render_json(result: dict) -> int:
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("status") == "success" else 1


def render_rewind_lines(result: dict) -> list[str]:
    """Human-readable summary of a rewind: files restored and transcript cut."""
    lines = [str(result.get("message") or "Rebobinado completado.")]
    for path in result.get("restored") or []:
        lines.append(f"  - restaurado: {path}")
    for path in result.get("deleted") or []:
        lines.append(f"  - eliminado: {path}")
    conversation = result.get("conversation")
    if isinstance(conversation, dict):
        if conversation.get("status") == "success":
            lines.append(f"  - conversación: {conversation.get('removed')} mensaje(s) quitados")
        else:
            reason = conversation.get("reason") or conversation.get("status") or "sin aplicar"
            lines.append(f"  - conversación: {reason}")
    return lines


def render_diff_lines(result: dict) -> list[str]:
    """A turn's diff, ready to print: one header per file then its unified text."""
    rows: list[str] = []
    for item in result.get("files") or []:
        added = item.get("added")
        removed = item.get("removed")
        mark = f"  +{int(added)} −{int(removed)}" if added is not None and removed is not None else ""
        rows.append(f"{item.get('path', '')}{mark}")
        note = str(item.get("note") or "").strip()
        if note:
            rows.append(f"  ({note})")
        for line in str(item.get("diff") or "").split("\n"):
            if line.strip():
                rows.append(f"  {line}")
    if result.get("truncated"):
        rows.append("  (recortado: este turno dejó más cambios de los que caben)")
    return rows


def render_context_lines(report: dict) -> list[str]:
    """The measured prompt: which section ate how much of the window."""
    budget = max(1, int(report.get("presupuesto_entrada") or 1))
    rows = [
        f"modelo: {report.get('modelo') or 'sin modelo'} (backend {report.get('backend')})",
        f"ventana {report.get('ventana')} tok · salida reservada {report.get('reserva_salida')} tok"
        f" · presupuesto de entrada {report.get('presupuesto_entrada')} tok",
    ]
    sections = report.get("secciones") or []
    if not sections:
        rows.append("  sin prompt medido todavía: haz una petición y vuelve a preguntar")
    for item in sections:
        share = int(item.get("tokens_est") or 0) / budget
        rows.append(
            f"  {str(item.get('parte')):<28} {int(item.get('caracteres') or 0):>8} car"
            f" · {int(item.get('tokens_est') or 0):>6} tok · {share:>5.1%}"
        )
    rows.append(
        f"  medido: {report.get('tokens_estimados')} tok ({float(report.get('uso_ratio') or 0):.0%}"
        f" del presupuesto, margen {report.get('sobran')} tok)"
    )
    rows.append(
        f"sesión {report.get('sesion') or '-'}: {report.get('mensajes_guardados')} mensajes"
        f" · resumen {report.get('resumen_caracteres')} car · plan {report.get('pasos_del_plan')} pasos"
        f" · rebobinables {report.get('rebobinables')}"
    )
    if report.get("memoria_unicos"):
        rows.append(f"memoria de largo plazo: {report['memoria_unicos']} unidades")
    return rows


def repl_help_lines(catalog: list) -> list[str]:
    """Project commands and MCP prompts, for `/help` in the REPL."""
    if not catalog:
        return ["[sin comandos de proyecto: crea .fathom/commands/<nombre>.md]"]
    lines = []
    for item in catalog:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        description = " ".join(str(item.get("description") or "").split())[:90]
        lines.append(f"  /{name}  {description or '(sin descripción)'}")
    return lines or ["[sin comandos de proyecto: crea .fathom/commands/<nombre>.md]"]


def render_shell_lines(report: dict) -> list[str]:
    """Background commands, as text for the terminal."""
    rows = report.get("shells") or []
    vivos = int(report.get("vivos") or 0)
    if not rows:
        return ["No hay comandos en segundo plano."]
    lines = [
        f"{vivos} de {int(report.get('maximos') or 4)} plazas en uso "
        "(al cerrar Fathom mueren con sus hijos):"
    ]
    for item in rows:
        jaila = "en jaula" if item.get("jail") else "sin jaula"
        lines.append(
            f"  {item.get('shell_id')}  {item.get('estado')}  {item.get('segundos')}s  "
            f"pid {item.get('pid')}  {int(item.get('caracteres') or 0)} car  {jaila}"
        )
        lines.append(f"      {item.get('command')}")
    if vivos:
        lines.append("  para terminar uno: --matar-shell <id>  (en la REPL, /parar <id>)")
    return lines


def step_line(step: dict) -> str:
    return cli_style.step_line(step)


def print_step(step: dict) -> None:
    tool = str(step.get("tool") or "?")
    status = str(step.get("status") or "")
    ms = step.get("duration_ms")
    timing = f" ({float(ms):.0f}ms)" if isinstance(ms, (int, float)) else ""
    good = status in {"success", "ok"}
    bullet = cli_style.glyph("\u23fa", "*")
    mark = cli_style.paint(
        bullet, "clay" if good else ("yellow" if status == "denied" else "red")
    )
    name = tool if good else f"{tool} [{status or 'error'}]"
    print(
        "  " + mark + " " + cli_style.paint(name, bold=good) + cli_style.paint(timing, "muted"),
        flush=True,
    )
    preview = str(step.get("preview") or "").strip().split("\n")[0][:90]
    if preview and preview.lower() not in tool.lower():
        gutter = cli_style.glyph("\u23bf", "\\")
        print(cli_style.paint(f"    {gutter} {preview}", "muted"), flush=True)


def json_step(step: dict) -> str:
    return json.dumps({"type": "step", **step}, ensure_ascii=False, default=str)


def emit_step_json(step: dict) -> None:
    print(json_step(step), flush=True)


def render(result: dict, show_steps: bool = True) -> None:
    if show_steps:
        for step in result.get("steps") or []:
            print(step_line(step))
    text = (result.get("text") or "").strip()
    if len(text) > 3000:
        # Un volcado enorme no es una respuesta: se enseña el principio y el final.
        text = text[:1500] + "\n...[recortado]...\n" + text[-1200:]
    if text:
        print("\n" + cli_style.prompt("Fathom> ", "green") + cli_style.markdown_lite(cli_style.safe(text)) + "\n")
    if result.get("status") in {"error", "incomplete"}:
        print(
            cli_style.paint(
                f"[{result.get('status')}] {result.get('stop_reason', '')}", "yellow"
            )
        )
    summary = cli_style.status_line(result)
    folds = int(result.get("autocompacts") or 0)
    if folds:
        summary += cli_style.paint(f" | {folds} compactado(s) del contexto", "muted")
    print(summary)
    print(cli_style.paint("-" * 56, "muted") + "\n")


REPL_HELP = """Comandos de la REPL:
  /ayuda               esta lista
  /proyecto [ruta]     muestra o cambia la carpeta donde se trabaja (la crea si no existe)
  /init [-f]           mide la carpeta y escribe AGENTS.md con lo que hay de verdad (-f: regenera)
  /nueva               empieza una conversación nueva
  /sesiones            lista las conversaciones guardadas
  /cargar <id>         carga una conversación guardada en esta sesión
  /bifurcar [título]   copia la conversación actual y cambia a la copia
  /exportar            imprime la conversación actual en Markdown
  /compact [N]         resume la conversación y deja solo los N últimos mensajes (defecto 6)
  /context             qué partes del prompt ocupan la ventana de contexto
  /comandos            lista los comandos en segundo plano
  /parar <id>          termina uno de esos comandos y sus hijos
  /recordar <nota>     guarda una nota durable en .fathom/MEMORY.md (-g: en ~/.fathom)
  /undo                deshace el último turno
  /checkpoints         lista los checkpoints de la sesión
  /diff <id>           muestra en texto lo que ese turno cambió
  /rewind <id> [alcance] rebobina archivos, conversación o ambos (por defecto ambos)
  /imagen [ruta|limpiar] adjunta, lista o quita imágenes del próximo turno
  /perfil              hardware, modelo y contexto
  /help                comandos del proyecto y prompts MCP
  /salir               termina
"""


def repl_project_folder(orchestrator, argument: str) -> list[str]:
    """Show or move the project folder, in plain words for the terminal.

    A normal user starts a project by naming a folder, not by opening config.yaml:
    Fathom creates it when it is missing and moves the jail, the prompt, the hooks and
    the project commands there.
    """
    target = str(argument or "").strip()
    if not target:
        return [
            f"[carpeta del proyecto: {orchestrator.workspace}]",
            "[para cambiarla: /proyecto RUTA  (vale ~ y se crea si no existe)]",
        ]
    moved = orchestrator.set_workspace(target)
    if moved.get("status") != "success":
        return [f"[no se pudo abrir la carpeta: {moved.get('error')}]"]
    lines = [f"[proyecto: {moved['workspace']}]"]
    if moved.get("creada"):
        lines.append("[no existía; la he creado]")
    if str(moved.get("anterior") or "") != str(moved.get("workspace") or ""):
        lines.append("[lo que ya hiciste en la otra carpeta no se rebobina desde aquí]")
        lines.append("[esta conversación sigue; usa /nueva para empezar limpia]")
    return lines


def init_report_lines(result: dict) -> list[str]:
    """Plain words for what `/init` measured; used by the CLI and the REPL alike."""
    status = str(result.get("status") or "")
    if status == "ya_existe":
        return [
            "[AGENTS.md ya existe y no lo toco]",
            "[usa /init -f solo si quieres regenerarlo y perder tus ediciones]",
        ]
    if status != "success":
        return [f"[no se pudo generar AGENTS.md: {result.get('error') or status}]"]
    lines = [f"[{result.get('mensaje') or 'AGENTS.md escrito'}]"]
    for command in result.get("comandos") or []:
        lines.append(f"  comando: {command}")
    if not result.get("comandos"):
        lines.append("  no declaré ningún comando: añade un pyproject, un package.json o un Makefile")
    if result.get("reglas_previas"):
        lines.append(
            "  ojo: " + ", ".join(result["reglas_previas"]) + " también existe y AGENTS.md manda ahora"
        )
    return lines


def repl_init_project(orchestrator, argument: str) -> list[str]:
    """Measure the folder and write AGENTS.md from it, with no model involved.

    Codex and Claude Code have `/init` for exactly this.  Here it is deterministic on
    purpose: a 1.5 B local engine would invent the commands.
    """
    force = str(argument or "").strip().lower() in {"-f", "--force", "forzar", "si"}
    return init_report_lines(orchestrator.init_project(force=force))


def repl_attach_image(current: list[str], argument: str, backend: str) -> tuple[list[str], str]:
    """Add/list/clear pending images; validate before the turn reaches the network."""
    from core.config import uses_cloud_api
    from core.llm.images import MAX_IMAGES, ImageError, load_image

    arg = str(argument or "").strip()
    if arg.lower() in {"limpiar", "clear", "borrar"}:
        return [], "[imágenes pendientes borradas]"
    if not arg:
        if not current:
            return [], "[no hay imágenes pendientes; usa /imagen RUTA]"
        names = ", ".join(os.path.basename(path) for path in current)
        return list(current), f"[pendientes: {names}]"
    if not uses_cloud_api(backend):
        return (
            list(current),
            "[el backend local no procesa imágenes; usa gemini, groq, anthropic u openai con visión]",
        )
    if len(current) >= MAX_IMAGES:
        return list(current), f"[máximo {MAX_IMAGES} imágenes por turno]"
    path = arg.strip('"').strip("'")
    try:
        load_image(path)
    except ImageError as exc:
        return list(current), f"[no se adjuntó: {exc}]"
    updated = [*current, path]
    return updated, f"[imagen adjunta: {os.path.basename(path)} ({len(updated)}/{MAX_IMAGES})]"


def repl_session_rows(current: str) -> list[str]:
    from core.memory.session_manager import SessionManager

    rows: list[str] = []
    for item in SessionManager.list_sessions():
        mark = "*" if str(item.get("id")) == current else " "
        count = int(item.get("message_count") or 0)
        rows.append(
            f"{mark} {item['id']}  {item.get('title') or 'Conversación'}  ({count} mensajes)"
        )
    return rows


def repl_load_session(orchestrator, raw_id: str) -> tuple[bool, str]:
    from core.memory.session_manager import SessionManager

    try:
        session_id = SessionManager.validate_session_id(str(raw_id or "").strip())
    except ValueError:
        return False, "identificador inválido"
    if not SessionManager.session_exists(session_id):
        return False, "la conversación no existe"
    payload = SessionManager.load_session(session_id)
    orchestrator.set_session_history(payload.get("messages") or [])
    return True, session_id


def repl_fork_session(orchestrator, current: str, title: str = "") -> tuple[bool, str]:
    result = orchestrator.fork_session(current, title.strip())
    if not isinstance(result, dict) or result.get("status") != "success":
        error = result.get("error") if isinstance(result, dict) else ""
        return False, str(error or "no se pudo bifurcar")
    copy = result.get("session") or {}
    new_id = str(copy.get("id") or "")
    orchestrator.set_session_history(copy.get("messages") or [])
    return True, new_id


def repl_export_session(current: str) -> tuple[bool, str]:
    from core.memory.session_manager import SessionManager

    result = SessionManager.export_markdown(current)
    if result.get("status") != "success":
        return False, str(result.get("error") or "no se pudo exportar")
    return True, str(result.get("text") or "")


def render_profile(data: dict) -> None:
    from core.hardware.profile import _ascii, summary_lines

    workspace = str(data.get("workspace") or "").strip()
    if workspace:
        print(f"  Proyecto: {_ascii(workspace)}")
    for line in summary_lines(data):
        print(f"  {_ascii(line)}")
    settings = data.get("settings") or {}
    print(
        f"  Activo: ctx {settings.get('context_window')} | "
        f"{settings.get('max_tokens')} tokens de salida | "
        f"{settings.get('memory_units')} unidades RAG | {settings.get('n_threads')} hilos"
    )
    fit_labels = {
        "fluido": "fluido",
        "usable": "usable",
        "lento": "lento",
        "no_recomendado": "no recomendado",
        "no_cabe": "no cabe",
    }
    print("\n  Catalogo oficial (Hugging Face):")
    for model in data.get("catalog") or []:
        if model.get("is_downloaded"):
            status = "instalado"
        elif model.get("gated"):
            status = "requiere licencia + HF_TOKEN"
        else:
            status = "no instalado"
        fit = fit_labels.get(str(model.get("fit") or ""), model.get("fit") or "-")
        print(
            f"    - {_ascii(model.get('name') or '')} [{model.get('architecture') or '?'}] | "
            f"~{model.get('ram_required_gb')} GB RAM | ~{model.get('est_tps')} t/s | "
            f"{fit} | {model.get('license')} | {status}"
        )
    llm = data.get("llm") or {}
    if llm.get("enabled"):
        state = "clave lista" if llm.get("configured") else f"falta {llm.get('key_env') or 'la clave'}"
        print(
            f"\n  LLM nube: {llm.get('provider') or '?'} | {llm.get('model') or '?'} | {state}"
        )
        if llm.get("error"):
            print(f"    {llm['error']}")
    mcp = data.get("mcp") or {}
    if mcp.get("enabled"):
        servers = mcp.get("servers") or []
        total = sum(len(server.get("tools") or []) for server in servers)
        print(f"\n  MCP: activo | {len(servers)} servidores | {total} herramientas")
        for server in servers:
            print(f"    - {server.get('name')} | {len(server.get('tools') or [])} tools")
        for name, error in (mcp.get("errors") or {}).items():
            print(f"    - {name} FALLO: {error}")
    else:
        print("\n  MCP: desactivado (config.yaml -> mcp.enabled)")
    extras = [m for m in data.get("available_models") or [] if not m.get("url")]
    if extras:
        print("\n  GGUF locales fuera del catalogo (cualquier arquitectura de llama.cpp):")
        for model in extras:
            print(
                f"    - {model.get('filename')} [{model.get('architecture') or '?'}] | "
                f"{model.get('size_mb')} MB"
            )
    print()


def main() -> int:
    from core.config import BACKEND_CHOICES

    parser = argparse.ArgumentParser(description="Fathom agent CLI")
    parser.add_argument("prompt", nargs="*", help="solicitud única; sin esto abre un REPL")
    parser.add_argument(
        "--carpeta",
        "--workspace",
        dest="carpeta",
        default="",
        metavar="RUTA",
        help="usa esa carpeta como proyecto de esta sesión; la crea si no existe "
        "y no hace falta tocar config.yaml",
    )
    parser.add_argument("--session", default="", help="id de sesión para continuidad")
    parser.add_argument(
        "-c",
        "--continue",
        dest="continue_session",
        action="store_true",
        help="continúa la conversación más reciente guardada",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="revisa hardware, backend, modelo, clave, workspace y servidores sin cargar el modelo; "
        "sale con código 1 si algo está roto (con --json imprime los chequeos)",
    )
    parser.add_argument(
        "--backend",
        default="",
        choices=list(BACKEND_CHOICES),
        help="fuerza el backend de inferencia para esta sesión",
    )
    parser.add_argument(
        "--api-model",
        default="",
        help="modelo de la API (por ejemplo gemini-2.5-flash)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="salida JSON de una sola petición (aprobaciones se deniegan; usa --serve)",
    )
    parser.add_argument(
        "--events",
        action="store_true",
        help="emite una línea JSON por paso (NDJSON) antes del resultado",
    )
    parser.add_argument(
        "--image",
        action="append",
        default=[],
        metavar="RUTA",
        help="adjunta una imagen (PNG/JPEG/WEBP/GIF, máx. 5 MB) al primer turno; "
        "requiere un backend de visión en la nube",
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="deshace el último turno de la sesión (checkpoint)",
    )
    parser.add_argument(
        "--checkpoints",
        action="store_true",
        help="lista los checkpoints de la sesión y sale",
    )
    parser.add_argument(
        "--rewind",
        default="",
        metavar="ID",
        help="rebobina al estado anterior a ese checkpoint y sale",
    )
    parser.add_argument(
        "--rewind-scope",
        default="both",
        choices=list(REWIND_SCOPES),
        help="qué restaura --rewind: archivos, conversación guardada o ambos (por defecto ambos)",
    )
    parser.add_argument(
        "--diff",
        default="",
        metavar="ID",
        help="muestra los cambios de ese checkpoint y sale",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="resume la conversación guardada y reemplaza los turnos viejos por ese resumen",
    )
    parser.add_argument(
        "--context",
        action="store_true",
        help="mide qué partes del prompt se comen la ventana de contexto y sale",
    )
    parser.add_argument(
        "--shells",
        action="store_true",
        help="lista los comandos en segundo plano y sale",
    )
    parser.add_argument(
        "--matar-shell",
        "--kill-shell",
        default="",
        dest="kill_shell",
        metavar="ID",
        help="termina un comando en segundo plano y sus procesos hijos",
    )
    parser.add_argument(
        "--recordar",
        default="",
        metavar="NOTA",
        help="guarda una nota durable en .fathom/MEMORY.md y sale",
    )
    parser.add_argument(
        "--nota-global",
        action="store_true",
        help="con --recordar, guarda la nota en ~/.fathom/MEMORY.md en vez del proyecto",
    )
    parser.add_argument(
        "--init",
        "--iniciar",
        action="store_true",
        dest="init",
        help="mide la carpeta y escribe AGENTS.md con lo que hay de verdad: comandos, carpetas y lenguaje",
    )
    parser.add_argument(
        "--init-force",
        action="store_true",
        help="con --init, regenera un AGENTS.md que ya existe",
    )
    parser.add_argument(
        "--sessions",
        action="store_true",
        help="lista las conversaciones guardadas y sale",
    )
    parser.add_argument(
        "--fork",
        dest="fork_session",
        default="",
        help="bifurca una sesión guardada en otra nueva y sale",
    )
    parser.add_argument(
        "--export",
        dest="export_session",
        default="",
        help="exporta una sesión guardada como Markdown y sale",
    )
    parser.add_argument("--title", default="", help="título de la sesión bifurcada")
    parser.add_argument("--serve", action="store_true", help="arranca la API HTTP local")
    parser.add_argument("--host", default="127.0.0.1", help="host de la API (loopback por defecto)")
    parser.add_argument("--port", type=int, default=4096, help="puerto de la API")
    parser.add_argument("--token", default="", help="token de la API (o NOVA_SERVER_TOKEN)")
    parser.add_argument("--hive", nargs="+", default=None, help="Hive: connect | serve | status | nodes | run <nodo> <tarea> | send <archivo>")
    parser.add_argument("--name", default="", help="nombre de este nodo Hive")
    parser.add_argument("--phrase", default="", help="frase de la flota Hive (se copia en ambos PCs)")
    parser.add_argument("--serve-now", action="store_true", help="al conectar, arranca el servidor Hive")
    parser.add_argument("--no-color", action="store_true", help="sin colores ANSI en la CLI")
    args = parser.parse_args()
    if getattr(args, "no_color", False):
        cli_style.disable()

    if args.sessions:
        from core.memory.session_manager import SessionManager

        sessions = SessionManager.list_sessions()
        if args.json:
            print(json.dumps({"status": "ok", "sessions": sessions}, ensure_ascii=False))
        else:
            if not sessions:
                print("No hay conversaciones guardadas.")
            for item in sessions:
                count = int(item.get("message_count") or 0)
                print(f"{item['id']}  {item.get('title') or 'Conversación'}  ({count} mensajes)")
        return 0
    if args.fork_session:
        from core.memory.session_manager import SessionManager

        result = SessionManager.fork_session(args.fork_session, args.title)
        if args.json:
            return render_json(result)
        if result.get("status") == "success":
            session = result.get("session") or {}
            print(f"Bifurcada {result.get('source')} -> {session.get('id')}")
            return 0
        print(f"No se pudo bifurcar: {result.get('error') or result.get('status')}")
        return 1
    if args.export_session:
        from core.memory.session_manager import SessionManager

        result = SessionManager.export_markdown(args.export_session)
        if args.json:
            return render_json(result)
        if result.get("status") == "success":
            print(result.get("text") or "", end="")
            return 0
        print(f"No se pudo exportar: {result.get('error') or result.get('status')}")
        return 1

    session_id = args.session
    if args.continue_session and not session_id:
        from core.memory.session_manager import SessionManager

        session_id = SessionManager.latest_session_id()
        if not session_id:
            print("No hay conversaciones guardadas para continuar.", file=sys.stderr)
            return 2
    session_id = session_id or f"cli_{uuid.uuid4().hex[:8]}"
    quiet = bool(args.json) or bool(args.serve)
    orchestrator = Orchestrator(
        approval_callback=pick_approver(args),
        backend=args.backend,
        api_model=args.api_model,
    )
    if args.carpeta:
        moved = orchestrator.set_workspace(args.carpeta)
        if moved.get("status") != "success":
            if args.json:
                render_json({"status": "error", "error": moved.get("error")})
            else:
                print(f"No se pudo abrir la carpeta: {moved.get('error')}", file=sys.stderr)
            orchestrator.shutdown()
            return 2
    if args.undo:
        result = orchestrator.undo_last(session_id)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        if result.get("status") == "success":
            restored = result.get("restored") or []
            print(f"Deshecho: {len(restored)} archivo(s) restaurado(s).")
            for path in restored:
                print(f"  - {path}")
            return 0
        print(f"No se pudo deshacer: {result.get('error') or result.get('status')}")
        return 1

    if args.checkpoints:
        listing = orchestrator.list_checkpoints(session_id)
        orchestrator.shutdown()
        if args.json:
            return render_json(listing)
        checkpoints = listing.get("checkpoints") or []
        if not checkpoints:
            print("No hay checkpoints en esta sesión.")
            return 0
        for item in checkpoints:
            print(render_checkpoint_line(item))
        return 0

    if args.rewind:
        result = orchestrator.rewind_checkpoint(session_id, args.rewind, args.rewind_scope)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        if result.get("status") in {"success", "incomplete"}:
            print("\n".join(render_rewind_lines(result)))
            return 0 if result.get("status") == "success" else 1
        print(f"No se pudo rebobinar: {result.get('error') or result.get('status')}")
        return 1

    if args.diff:
        result = orchestrator.checkpoint_diff(session_id, args.diff)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        if result.get("status") != "success":
            print(f"No se pudo leer el turno: {result.get('error') or result.get('status')}")
            return 1
        rows = render_diff_lines(result)
        print("\n".join(rows) if rows else result.get("message", "Sin cambios."))
        return 0

    if args.kill_shell:
        done = orchestrator.kill_shell(args.kill_shell)
        orchestrator.shutdown()
        if args.json:
            return render_json(done)
        if done.get("status") != "success":
            print(f"No se pudo terminar: {done.get('error') or done.get('status')}")
            return 1
        print(done.get("output") or "Comando terminado.")
        return 0

    if args.shells:
        report = orchestrator.shells_report()
        orchestrator.shutdown()
        if args.json:
            return render_json(report)
        if report.get("status") != "success":
            print(f"No se pudieron listar: {report.get('error')}")
            return 1
        print("\n".join(render_shell_lines(report)))
        return 0

    if args.recordar:
        result = orchestrator.remember_note(args.recordar, "global" if args.nota_global else "project")
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        if result.get("status") not in {"success", "duplicada"}:
            print(f"No se pudo guardar la nota: {result.get('error') or result.get('status')}")
            return 1
        print(result.get("message") or "Nota guardada.")
        print(f"  archivo: {result.get('archivo')} · entradas: {result.get('entradas')}")
        if result.get("oculta"):
            print("  (se ha redactado lo que parecía una credencial)")
        if result.get("recortada"):
            print("  (la nota se ha recortado al máximo de 400 caracteres)")
        return 0

    if args.init:
        result = orchestrator.init_project(force=args.init_force)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        for row in init_report_lines(result):
            print(row)
        return 0 if result.get("status") == "success" else 1

    if args.context:
        result = orchestrator.context_report(session_id)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        print("\n".join(render_context_lines(result)))
        return 0

    if args.compact:
        result = orchestrator.compact_session(session_id)
        orchestrator.shutdown()
        if args.json:
            return render_json(result)
        if result.get("status") != "success":
            print(f"No se pudo compactar: {result.get('error') or result.get('status')}")
            return 1
        print(result.get("message") or "Conversación compactada.")
        print(
            f"  resumen por {result.get('mode')}: {result.get('removed')} mensaje(s) reemplazados, "
            f"~{result.get('tokens_ahorrados', 0)} tokens ahorrados"
        )
        return 0

    hive_rest = _hive_node_args(args)
    if hive_rest is not None:
        code = _hive_command(orchestrator, args, hive_rest)
        orchestrator.shutdown()
        return code

    if args.serve:
        from core.server.local import serve

        try:
            return serve(orchestrator, args.host, args.port, args.token or None)
        finally:
            orchestrator.shutdown()

    backend = orchestrator.settings.llm.backend
    profile = orchestrator.hardware
    if (args.json or args.events) and args.prompt:
        result = orchestrator.process_request(
            " ".join(args.prompt),
            session_id=session_id,
            persist=True,
            on_step=emit_step_json if args.events else None,
            images=args.image,
        )
        orchestrator.shutdown()
        return render_json(result)
    if not quiet:
        print()
        print(cli_style.paint("F A T H O M", "accent", bold=True) + cli_style.paint(f"  {orchestrator.version}", "muted"))
        print(cli_style.paint("local-first agent harness", "muted"))
        print(cli_style.paint("-" * 56, "muted"))
        print(f"  backend  {cli_style.paint(backend, 'green')}")
        print(f"  perfil   {profile.get('tier')} · ctx {orchestrator.context_window} · "
              f"RAG {orchestrator.settings.memory_max_units} · subagentes {'on' if orchestrator.subagents_enabled else 'off'}")
        print(f"  proyecto {orchestrator.workspace}")
        print(f"  sesion   {session_id}")
        print(cli_style.paint("-" * 56, "muted"))
    api = orchestrator.gateway.api_status()
    if api.get("enabled") and not quiet:
        key_env = api.get("key_env") or "la clave"
        state = "lista" if api.get("configured") else f"falta {key_env} en .env"
        print(f"  api      {cli_style.paint(api.get('provider') or '?', 'green')} · {api.get('model') or '?'} · {state}")
        if api.get("error"):
            print(f"     {api['error']}")

    if args.doctor:
        from core.health import format_check, overall_status, run_checks

        checks = run_checks(orchestrator.settings, project_root=orchestrator.base_path)
        status = overall_status(checks)
        if args.json:
            print(json.dumps({"status": status, "checks": [c.to_dict() for c in checks]}, ensure_ascii=False))
        else:
            print()
            render_profile(orchestrator.profile())
            print("\nChequeos de instalación:")
            for check in checks:
                print(format_check(check))
            print(f"\nEstado: {status}")
        orchestrator.shutdown()
        return 0 if status != "fail" else 1

    if args.prompt:
        result = orchestrator.process_request(
            " ".join(args.prompt), session_id=session_id, persist=True, images=args.image
        )
        if args.json:
            orchestrator.shutdown()
            return render_json(result)
        render(result)
        orchestrator.shutdown()
        return 0

    if quiet:
        print("Escribe tu tarea. /ayuda comandos - /salir")
    else:
        _welcome_box(orchestrator)
    repl_images = list(args.image)
    if repl_images:
        print(f"[{len(repl_images)} imagen(es) se adjuntarán al primer turno]\n")
    repl_on_step = emit_step_json if args.events else print_step
    if _session(orchestrator) is not None:
        # La aprobacion pasa al bucle del REPL: el hilo del agente no puede
        # leer la terminal mientras prompt_toolkit la tiene tomada.
        orchestrator.set_approval_callback(None)
    while True:
        try:
            line = read_task(orchestrator).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in {"/salir", "/exit", "/quit"}:
            break
        if line in {"/nueva"}:
            session_id = f"cli_{uuid.uuid4().hex[:8]}"
            orchestrator.set_session_history([])
            print(f"[nueva sesion {session_id}]")
            continue
        if line in {"/proyecto", "/carpeta"} or line.startswith(("/proyecto ", "/carpeta ")):
            argument = line.partition(" ")[2]
            for row in repl_project_folder(orchestrator, argument):
                print(row)
            continue
        if line == "/help":
            # El texto anunciado en /ayuda prometía esto: comandos del proyecto y
            # prompts MCP. Sin manejador, "/help" se iba al modelo como prompt.
            catalog = orchestrator.commands.catalog() if orchestrator.commands is not None else []
            print("\n".join(repl_help_lines(catalog)))
            continue
        if line == "/perfil":
            render_profile(orchestrator.profile())
            continue
        if line in {"/undo", "/deshacer"}:
            undone = orchestrator.undo_last(session_id)
            if undone.get("status") == "success":
                print(f"[deshecho: {len(undone.get('restored') or [])} archivo(s)]")
            else:
                print(f"[no se pudo deshacer: {undone.get('error') or undone.get('status')}]")
            continue
        if line in {"/checkpoints"}:
            listing = orchestrator.list_checkpoints(session_id)
            rows = [render_checkpoint_line(item) for item in (listing.get("checkpoints") or [])]
            print("\n".join(rows) if rows else "[no hay checkpoints en esta sesión]")
            continue
        if line in {"/comandos", "/shells"}:
            report = orchestrator.shells_report()
            print("\n".join(render_shell_lines(report)))
            continue
        if line.startswith("/parar"):
            target = line[len("/parar"):].strip()
            if not target:
                print("[usa /parar <id>  (mira los ids con /comandos)]")
                continue
            done = orchestrator.kill_shell(target)
            if done.get("status") != "success":
                print(f"[no se pudo terminar: {done.get('error') or done.get('status')}]")
                continue
            print(f"[{done.get('output') or 'comando terminado'}]")
            continue
        if line.startswith("/recordar") or line.startswith("#"):
            if line.startswith("#"):
                note, scope = line[1:].strip(), "project"
            else:
                note, scope = line[len("/recordar"):].strip(), "project"
                if note.lower().endswith(" -g"):
                    note, scope = note[:-3].strip(), "global"
                elif note.startswith("-g "):
                    note, scope = note[3:].strip(), "global"
            if not note:
                print("[usa /recordar <nota>  |  /recordar -g <nota>  |  # <nota>]")
                continue
            saved = orchestrator.remember_note(note, scope)
            if saved.get("status") not in {"success", "duplicada"}:
                print(f"[no se pudo guardar: {saved.get('error') or saved.get('status')}]")
                continue
            print(f"[{saved.get('message') or 'nota guardada'}]")
            if saved.get("oculta"):
                print("[se ha redactado lo que parecía una credencial]")
            continue
        if line == "/init" or line.startswith(("/init ", "/iniciar")):
            word = "/iniciar" if line.startswith("/iniciar") else "/init"
            for row in repl_init_project(orchestrator, line[len(word):]):
                print(row)
            continue
        if line in {"/context", "/contexto"}:
            report = orchestrator.context_report(session_id)
            print("\n".join(render_context_lines(report)))
            continue
        if line.startswith("/compact"):
            tail = line[len("/compact"):].strip()
            keep = 6
            if tail:
                try:
                    keep = max(0, int(tail))
                except ValueError:
                    print("[usa /compact [N], con N mensajes finales que se conservan]")
                    continue
            done = orchestrator.compact_session(session_id, keep)
            if done.get("status") != "success":
                print(f"[no se pudo compactar: {done.get('error') or done.get('status')}]")
                continue
            print(f"[{done.get('message') or 'Conversación compactada.'}]")
            print(
                f"[resumen por {done.get('mode')}: {done.get('removed')} mensaje(s) reemplazados, "
                f"~{done.get('tokens_ahorrados', 0)} tokens ahorrados]"
            )
            continue
        if line.startswith("/diff"):
            target = line[len("/diff"):].strip()
            if not target:
                print("[usa /diff ID; /checkpoints muestra los ids]")
                continue
            changes = orchestrator.checkpoint_diff(session_id, target)
            if changes.get("status") != "success":
                print(f"[no se pudo leer el turno: {changes.get('error') or changes.get('status')}]")
                continue
            rows = render_diff_lines(changes)
            print("\n".join(rows) if rows else f"[{changes.get('message') or 'sin cambios'}]")
            continue
        if line.startswith("/rewind"):
            parts = line[len("/rewind"):].strip().split()
            if not parts:
                print("[usa /rewind ID [code|conversation|both]; /checkpoints muestra los ids]")
                continue
            target = parts[0]
            scope = parts[1].lower() if len(parts) > 1 else "both"
            if scope not in REWIND_SCOPES:
                print("[alcance inválido: usa code, conversation o both]")
                continue
            rewound = orchestrator.rewind_checkpoint(session_id, target, scope)
            if rewound.get("status") in {"success", "incomplete"}:
                print("\n".join(f"[{item}]" for item in render_rewind_lines(rewound)))
            else:
                print(f"[no se pudo rebobinar: {rewound.get('error') or rewound.get('status')}]")
            continue
        if line == "/imagen" or line.startswith("/imagen "):
            repl_images, message = repl_attach_image(
                repl_images, line[len("/imagen"):], backend
            )
            print(message)
            continue
        if line in {"/ayuda", "/?"}:
            print(REPL_HELP)
            continue
        if line in {"/sesiones", "/sessions"} or line.startswith(("/sesiones ", "/sessions ")):
            # /sesiones texto filtra por titulo o id: buscar entre lo guardado.
            term = line.partition(" ")[2].strip().lower()
            rows = repl_session_rows(session_id)
            if term:
                rows = [row for row in rows if term in row.lower()]
            print("\n".join(rows) if rows else "[no hay conversaciones guardadas]")
            continue
        if line.startswith("/cargar ") or line.startswith("/sesion "):
            ok, detail = repl_load_session(orchestrator, line.split(" ", 1)[1])
            if ok:
                session_id = detail
                print(f"[cargada {detail}]")
            else:
                print(f"[no se pudo cargar: {detail}]")
            continue
        if line == "/bifurcar" or line.startswith("/bifurcar "):
            ok, detail = repl_fork_session(
                orchestrator, session_id, line[len("/bifurcar"):]
            )
            if ok:
                session_id = detail
                print(f"[bifurcada a {detail}]")
            else:
                print(f"[no se pudo bifurcar: {detail}]")
            continue
        if line in {"/exportar", "/export"}:
            ok, text = repl_export_session(session_id)
            if ok:
                print(text, end="")
            else:
                print(f"[no se pudo exportar: {text}]")
            continue
        cancel = threading.Event()
        try:
            result = _live_run(
                orchestrator,
                lambda: orchestrator.process_request(
                    line,
                    session_id=session_id,
                    persist=True,
                    on_step=repl_on_step,
                    cancel=cancel,
                    images=repl_images,
                ),
                session_id,
            )
            # En modo vivo la aprobacion la pregunta el REPL, no el hilo del agente.
            while isinstance(result, dict) and result.get("status") == "needs_approval":
                approval = result.get("approval") or {}
                print()
                print(
                    cli_style.paint(
                        f"  [!] Aprobacion requerida: {approval.get('tool')}",
                        "yellow",
                        bold=True,
                    )
                )
                print(
                    cli_style.paint(
                        f"  {str(approval.get('preview') or '')[:900]}", "muted"
                    )
                )
                answer = read_task(orchestrator, "aprobacion pendiente - s autoriza / n deniega")
                allowed = answer.strip().lower() in {"s", "si", "sí", "y", "yes"}
                result = _live_run(
                    orchestrator,
                    lambda ap_id=str(approval.get("id") or ""), ok=allowed: orchestrator.resume(
                        ap_id, ok
                    ),
                    session_id,
                )
        except KeyboardInterrupt:
            cancel.set()
            orchestrator.abort_active()
            print("\n[turno cancelado]")
            continue
        repl_images = []
        render(result, show_steps=False)
    orchestrator.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
