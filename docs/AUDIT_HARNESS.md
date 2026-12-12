# Auditoría de arneses: qué tienen Codex, Claude Code y OpenCode

Fecha: 2026-10-29. Versiones observadas: Codex CLI 0.165.0, Claude Code 2.1.312,
OpenCode 2.2.1. Esto envejece: lo que importa es la **forma de la decisión**, no el
número de versión.

Objetivo de Fathom: paridad de **arnés** en una laptop de 4 GB, con modelo local.
No se copia lo que exige nube, GPU o un modelo frontera.

## 1. Lo que Fathom ya tiene

Antes de hablar de huecos, lo que no falta:

- Bucle ReAct con pasos acotados, guardas de repetición, presupuesto de herramientas
  y parada por denegaciones repetidas. **Todas** las acciones que pida una respuesta se
  ejecutan sin gastar otra generación (`agent.max_calls_per_step`, 1-4), cada una por sus
  propias puertas y con su propio bloque en la transcripción.
- Tres modos de permiso (`strict`, `balanced`, `autonomous`) con aprobaciones de un
  solo uso, TTL de 300 s y memoria de 10 min solo en `balanced`.
- Muros duros que no dependen del modo: claves privadas, comandos destructivos,
  búsqueda dentro de `.env`, salida del workspace sin token de ruta.
- Entorno depurado para comandos y MCP; `.env` nunca se exporta ni se imprime.
- Herramientas: leer/listar/buscar, `glob`, escribir/editar, `apply_patch` multiarchivo,
  ejecutar, red con guardia SSRF, variables de entorno, matemáticas, `run_diagnostics`,
  `lsp` opcional, subagentes y MCP por stdio o Streamable HTTP.
- Subagentes con roles, evidencia y presupuesto; reglas de proyecto `AGENTS.md`/`FATHOM.md`.
- RAG local, memoria dinámica, sesiones persistentes y streaming con aborto inmediato.
- Dirección en caliente: el mensaje escrito mientras el turno ya trabaja entra en **ese mismo
  turno** (cola `steer` por ejecución, `POST /steer`, Enter en la GUI ocupada) en vez de obligar a
  abortar y perder los pasos hechos; los `/comandos` del arnés se rechazan a mitad de turno.
- GUI nativa sin CDN, aprobaciones en línea, cambio de modelo en caliente, consola de
  hardware y visor de archivos.

## 2. Comparativa honesta

| Capacidad | Claude Code | Codex CLI | OpenCode | Fathom hoy | ¿Copiar? |
|---|---|---|---|---|---|
| Sandbox de SO | Seatbelt + bubblewrap | Seatbelt, bubblewrap/WSL2 y sandbox nativo de Windows | **no** | **cárcel de recursos del SO**: Job Object (tope de memoria + kill-on-close) en Windows, `RLIMIT_AS` en POSIX, techo por perfil de hardware y un chequeo `sandbox` en `--doctor` que **mide** que el tope mordiera (hijo que pide 200 MB bajo 64 MB); sin usuarios sin permisos ni red isolada | Parcial y medido: recursos sí, aislamiento de filesystem/red sigue política de aprobaciones |

| Política de red | dominios permitidos, proxy | proxy con allowlist, deny gana | variables de proxy | aprobación + guardia SSRF + **allowlist por proyecto** | Hecho: allowlist por proyecto |
| Resiliencia del backend de nube | reintenta 5xx y errores de red con backoff | reintento con backoff y `Retry-After` | reintento de peticiones | **reintenta 5xx, cortes de conexión y 429 con backoff** (2 s → 4 s, tope de 20 s, presupuesto de 60 s por petición, hasta 3 intentos) respetando el `Retry-After` del proveedor; los 4xx de configuración y los certificados rotos se reportan a la primera, y el fallo final cuenta los intentos gastados | Hecho: igual en lo transitorio, y sin fingir que un segundo intento arregla una clave mal puesta |
| Resiliencia de los servidores MCP | transporte HTTP con sesión renovable (no verificado el reintento) | no verificado | no verificado | **reintenta el saludo y las lecturas (429/5xx, cortes y tiempos límite) con backoff dentro del `timeout_sec` declarado; renueva la sesión tras un 404 y repite esa llamada una vez; nunca reenvía una `tools/call` y acata el `Retry-After` del servidor mientras quepa en su propio reloj** | Hecho sin verificar los detalles de ellos: la promesa propia está medida con doce mutaciones; no se duplican efectos porque repetir una orden remota ejecuta dos veces |
| Modelos que el motor de Python no carga (LFM3) | no aplica: nube | no aplica: nube | `--` | **saca el GGUF por el `llama-server` de llama.cpp** (v0.9.0 trae la arquitectura) hablando por `http://127.0.0.1:8080/v1` con el backend compatible con OpenAI, sin clave y sin ritmo ni timeout de nube | Hecho: la rueda `llama-cpp-python` se queda en 0.3.36 y no hay más; fingir que carga LFM3 sería peor que decir «usa el servidor» |
| Reglas de permiso | `Bash(npm run *)`, `Read(//ruta)`, precedencia deny→ask→allow | modos + `approval_policy` + perfiles | glob, **gana la última regla**, `external_directory` | reglas glob con última-gana, `external_directory` y **evaluación por objeto real**: la cadena `npm run test && curl ...` se juzga tramo a tramo, `apply_patch` archivo por archivo y `spawn_subagent` tarea por tarea; `allow` exige cubrirlos todos (deny gana y alcanza también lo que va entre comillas o dentro de `$(...)`) y el parche lo leen política y ejecutor con un único parser | Hecho: igual que OpenCode y sin heredar permisos al vecino |
| Revisor automático | clasificador de modo auto | `auto_review` con LLM, falla cerrado | no | **`policy.auto_review` opt-in** (ALLOW explícito, tope por turno, falla cerrado) | Hecho: opt-in; duplica latencia |
| Hooks | ~30 eventos, 5 tipos de handler | 12 eventos, `hooks.json`, hash-pinned | plugins JS/TS | `hooks.json` con 9 eventos (`PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, `SubagentStop`, `SessionStart`, `PreCompact`, `SessionEnd`, `Notification`), fail-closed en los tres bloqueantes | Hecho: llega a compactar y cerrar sesión; el JSON del hook viaja en UTF-8 por stdin y su salida se decodifica en UTF-8 con el codepage de la consola como red, así que el idioma del sistema ya no cambia el veredicto;  falta el tipo prompt/agent, a propósito: costaría una llamada al modelo por acción |
| Skills | `SKILL.md` + frontmatter | `SKILL.md`, listado ~2 % del contexto | `SKILL.md` | `SKILL.md` + `load_skill` (divulgación progresiva) | Hecho |
| Comandos propios | `.claude/commands/*.md` | prompts guardados | `.opencode/commands/*.md` con `$ARGUMENTS` | `.fathom/commands/*.md` con `$ARGUMENTS`, `$1`..`$9`, `@ruta`, sin shell | Hecho |
| Menciones `@archivo` | `@ruta` en el prompt | `@` en la TUI | `@` en la TUI | **`@ruta` en cualquier mensaje** (máx. 3, 6000 caracteres, secretos y rutas externas excluidos, tolerante con correos y rutas inexistentes) | Hecho |
| Autocompletado al escribir | `/` y `@` con desplegable en la TUI | `/` comandos y rutas con completion | completion de comandos y archivos | **desplegable sobre el compositor de la GUI**: `/` al inicio de línea ofrece el catálogo vivo del momento (`.fathom/commands/`, prompts MCP y `help`) y `@` dentro de cualquier palabra busca con la herramienta `glob`, así que hereda sus podas (`venv/`, `node_modules/`) y su exclusión de secretos; flechas y `Tab` recorren y completan, `Enter` completa y —si lo escrito ya es exacto— envía, `Escape` cierra el desplegable antes de plantearse detener el turno, y una respuesta que llega tarde se descarta si el usuario ya escribió otra cosa | Hecho en la GUI, y solo con lo que `_prepare_input` de verdad expande; la REPL sigue siendo de texto corrido, sin desplegable |
| Agentes propios | `.claude/agents/*.md` | perfiles TOML | `.opencode/agents/*.md` | `.fathom/agents/*.md` como roles de subagente | Hecho: rol de solo lectura |
| Subagentes | fondo, 20 concurrentes, profundidad 3, worktree | paralelos, `/subagents` | primario/subagente | **lote de hasta 4 con `tasks`, solapados con backend de nube (`agent.max_parallel_subagents`, defecto 2)**; en local siguen en serie porque el motor tiene un único contexto; consentimiento único que lista todas las tareas; el hijo no recibe callback humana y su muro de solo lectura se mide por nombre canónico, así que un alias no le abre la escritura | Hecho dentro del presupuesto de 4 GB: paralelo solo donde no cuesta RAM |
| Plugins | marketplaces | plugins con hooks/skills | plugins npm/Bun | no | Posponer: sin ecosistema |
| Memoria de proyecto | `CLAUDE.md` jerárquico | `AGENTS.md` + memoria v2 | `AGENTS.md` | `AGENTS.md`/`FATHOM.md` de raíz + **misma convención en subcarpetas al leer** + `~/.fathom/AGENTS.md` + RAG | Hecho: raíz, subcarpetas y global |
| Arranque de proyecto (`/init`) | `/init`: el modelo analiza el repo y escribe `CLAUDE.md` | `codex init`: genera la plantilla de `AGENTS.md` | no verificado | **`--init`/`--iniciar`, `/init [-f]` y `POST /init` escriben `AGENTS.md` midiendo el disco, sin pedirle una palabra al modelo**: lenguaje por extensión, carpetas por peso y solo los comandos que el proyecto declara (`pyproject.toml`/`pytest.ini`/`requirements.txt`, `scripts` de `package.json` con el gestor real según el lockfile, `Makefile`, `Cargo.toml`, `go.mod`, `pom.xml`, `compose.yaml`). Recorrido con las mismas podas que `glob` (sin `node_modules`/`.git`/venv, sin seguir enlaces, corte a 4000 archivos avisado), nunca copia el contenido de un archivo, no pisa un `AGENTS.md` existente salvo `-f`, avisa si convivía con `FATHOM.md`/`CLAUDE.md`, escribe atómico y el resultado cabe entero en los 800 caracteres que el lector de reglas concede a la raíz | Hecho, y adaptado al modelo pequeño: donde ellos piden un resumen a un modelo grande, Fathom mide; con motor de nube seguiría faltando el resumen narrativo |
| Compactación de contexto | `/compact` y auto-compact al llenar la ventana | no verificado | no verificado | **manual** (`--compact`, `/compact [N]`, `POST /sessions/<id>/compact`, botón Compactar): el modelo resume los turnos viejos, se guardan en `summary` y quedan los N últimos (6 por defecto); **automática en mitad de turno** (`agent.autocompact`): cuando el prompt llena la ventana el arnés dobla el principio del turno en un `[RESUMEN PREVIO]` en vez de borrar los pasos viejos, con tope de dobles (`autocompact_folds`, 0-4; 0 lo apaga), doble determinista gratis por defecto (`autocompact_model` para usar el modelo), veto de `PreCompact` con `matcher: auto` y recuento visible en la línea del turno y en `/context` | Hecho: manual y automática, con el dígito de dobles (`autocompacts`) en la traza |
| Editar y reintentar | volver a un punto de la conversación | no verificado | `/undo` de turno | **botón Editar y reenviar por mensaje + `POST /sessions/<id>/edit`**: revierte archivos y transcripción hasta ese punto y devuelve el texto al compositor; si el turno ya no tiene snapshot lo dice en vez de fingir | Hecho: reutiliza el rebobinado por turnos |
| Reanudar / bifurcar | `--fork-session` | `codex fork` | `--fork` | `--continue`/`--session`, `/sessions`, `--fork`, `--export`, fork/export/delete/patch por API | Hecho: CLI, API y GUI comparten archivo |
| Carpeta del proyecto | se arranca en el `cwd`; `--add-dir` abre rutas hermanas | `-C`/`--cd` antes de arrancar | se arranca desde el directorio | **`--carpeta`/`--workspace` al lanzar y `/proyecto` en la REPL (la carpeta se crea sola)**: re-engancha en caliente la cárcel de rutas, el bloque `<entorno>` del prompt, los hooks, los comandos y los roles del proyecto; caducan las capabilities y los permisos fuera-del-workspace ya concedidos y un turno escrito en la carpeta anterior no se rebobina desde la nueva. Los nombres que el arnés se protege (`config.yaml`, `data/`, `logs/`) solo están cerrados mientras la carpeta activa **sea** el repo de Fathom. **Sección Proyectos en la barra lateral de la GUI**: una fila por carpeta donde hay conversaciones (cada chat guarda la suya en su JSON de `data/`), clic para re-enganchan la sesión, **+** abre el selector nativo de carpetas de Windows y crear una que no existe, cancelar no mueve nada y abrir un chat de otra carpeta lleva la sesión allí sin recrear carpetas borradas | Hecho en CLI, REPL y GUI: un usuario normal monta su proyecto sin tocar ajustes |
| Checkpoint / rewind | `/rewind`, 100 snapshots | worktrees, sin rewind verificado | `/undo` vía git | **listado de 12 turnos por sesión + rebobinar a cualquiera** (`--checkpoints`/`--rewind`/`--diff`, REPL, API y **panel Historial de la GUI** con alcance `code`/`conversation`/`both` y botón **Cambios** por turno); los turnos sin escritura quedan en un registro `turns.json`, que además guarda el recuento de líneas cambiadas (`+N −M`) | Hecho sin git: rebobina también turnos de pura charla, muestra el recuento de líneas y el diff del turno antes de rebobinar y **copia cada archivo de un `apply_patch`**, no solo los `write_file`/`edit_file`; se mide contra las copias del snapshot, no con un repositorio de seguimiento; y al rebobinar avisa al registro de herramientas, así que lo que el disco devolvió deja de darse por leído (fila de `write_file` en §4) |
| Plan mode / todos | plan + Ctrl+T | `/plan`, Shift+Tab | agente Plan + `todowrite` | **modo plan + `todo_write` + panel y pill** | Hecho: read-only + todo |
| Varias herramientas por respuesta | varias `tool_use` en un mismo mensaje y las **ejecuta concurrentes** | la Responses API devuelve varias `tool_calls` por turno y el CLI **las ejecuta todas**, en serie | no verificado | **`agent.max_calls_per_step` (1-4, defecto 3): el bucle ejecuta toda la respuesta sin gastar otra generación.** Cada llamada del lote pasa por las mismas puertas que sola (canonicalización, cancelación, plan mode, guarda de repetición, hooks, política, aprobación con `resume` que drena el resto, revisor y presupuesto), se guarda como su propio `<action>` canónico y las duplicadas exactas se colapsan; un bloque ilegible no tapa al siguiente y las llamadas nativas se deduplican por firma | Hecho, medido y ya en paralelo. En disco el solape es neutro: un lote mixto de seis lecturas (read + glob + search + list) cuesta 389 ms en este portátil con los cuatro núcleos al 100 % (read_file 6 ms de media, list_directory 35 ms, search_text 85 ms, glob 250 ms) frente a ~30 s de generación local. La ganancia está donde el tiempo es de esperar: cuatro `fetch_url` costaban **3,98 s en serie y 1,33 s compartidos**. Desde esta pasada `_run_call` + `_drain_parallel` solapan el I/O sólo de las lecturas puras del conjunto seguro y cada puerta sigue decidiéndose de una en una y en el orden que pidió el modelo (detalle en §4). |
| Varias sesiones a la vez | Ctrl+B, equipos | worktrees/cola | agentes en fondo | **comandos en segundo plano (`background`, `shell_output` con cursor, `shell_kill`)** con 4 shells, búfer circular, muro de 30 min y cierre sin huérfanos; una ejecución por sesión, **con panel Comandos (ver y parar los vivos) y `GET /shells` / `POST /shells/kill`** | Hecho para el caso real (gate larga); seguirían equipos de sesiones |

| Dirección a mitad de turno | el mensaje tecleado durante un turno se **encola y se entrega dentro del mismo turno**, en cuanto terminan las llamadas en vuelo | *steering*: igual, el turno en curso lee la instrucción nueva sin reiniciar | no verificado | **cola `steer` por ejecución + `steer_active`**: el bucle registra el turno en marcha, lo saca del registro aunque el modelo reviente, y el mensaje entra como `<nuevo_mensaje>` **después** de las acciones que el modelo ya pidió (el orden se comprueba en la transcripción) | Hecho: same-turn como ellos; `/comandos` se rechazan a mitad de turno porque reescribirían estado del arnés (modo, sesión, checkpoints) mientras el bucle va por el paso 3 |

| Visibilidad de contexto | `/context` (mapa de la ventana) | `/status` | no verificado | **`--context`, `/context`, `GET /context` y botón Contexto**: desglose medido del último prompt por secciones, con tokens, porcentaje del presupuesto y margen | Hecho: se mide el pico real del turno, no una estimación a ojo |
| Headless / API | `claude -p`, SDK | `codex exec`, app-server | `opencode run`, `opencode serve` | **`--json` y `--serve`** (HTTP loopback con token) | Hecho: chat, aprobaciones diferidas por `POST /approve`, profile, comandos y sesiones |
| Diagnóstico de instalación | `/doctor` | `codex debug` | `opencode debug` | **`--doctor`** (13 chequeos sin modelo ni red, `--json`, código 1 si hay `fail` y `GET /doctor`) | Hecho |
| Modelo local | **no** | `--oss` (Ollama, LM Studio, llama.cpp) | 75+ proveedores | **GGUF propio** | Ventaja de Fathom |
| Proveedores cloud | SDK Anthropic/Vertex/Bedrock | OpenAI + `--oss` | 75+ proveedores | Gemini, Groq, **Anthropic (Messages API)** y cualquier `/chat/completions` | Hecho: cliente propio por proveedor; Vertex/Bedrock pendientes |
| LSP / diagnósticos | MCP de IDE | extensión IDE (no verificado) | LSP nativo | **`run_diagnostics` + `lsp` opt-in** (hover, definición, referencias, símbolos y diagnósticos pull/push para Python, TS/JS, Go, Rust y C/C++) | Hecho: arranque perezoso y apagado por inactividad |
| Imágenes | pegar en terminal | `--image` | arrastrar | **`--image` repetible + botón Imagen y arrastrar y soltar en la GUI** (máx. 4, 5 MB, validación por bytes mágicos; solo visión en la nube) | Hecho |

Fuentes principales:

- Codex: <https://learn.chatgpt.com/docs/sandboxing>, `/agent-approvals-security`,
  `/hooks`, `/build-skills`, `/agent-configuration/subagents`, `/changelog`.
- Claude Code: <https://code.claude.com/docs/en/permissions>, `/sandboxing`, `/hooks`,
  `/sub-agents`, `/checkpointing`, `/interactive-mode`, `/model-config`.
- OpenCode: <https://opencode.ai/docs/permissions/>, `/agents/`, `/plugins/`,
  `/skills/`, `/lsp/`, `/policies/`, <https://opencode.ai/changelog>.

No verificado y por tanto no afirmado: semántica interna del plan mode de Codex,
diagnósticos LSP de Codex, fecha exacta de OpenCode 2.0 y semántica de su Code Mode.

## 3. Prioridades para Fathom (4 GB primero)

### P0 — implementado en esta pasada

1. **`SKILL.md` cableado.** El prompt lista solo `name` + `description`; el cuerpo
   se carga con `load_skill`, validado y acotado. Hecho en
   `core/skills/loader.py`, `core/tools/registry.py` y `core/agent/loop.py`.
2. **Hooks `PreToolUse`/`PostToolUse`.** `.fathom/hooks.json` opt-in, JSON por stdin,
   `allow`/`ask`/`deny`, reescritura de argumentos, `deny` gana también en
   `autonomous` y fail-closed ante error. Dos tipos de handler: comando y **HTTP**
   (webhook que responde allow/ask/deny, con SSRF, allowlist previa al DNS y payload redactado). Ampliado después con
   `UserPromptSubmit`, `Stop`, `SubagentStop`, `SessionStart` y, después, `PreCompact` (semáforo de `/compact`: puede vetarla y su contexto se guarda con el resumen), `SessionEnd` y `Notification`. Hecho en
   `core/security/hooks.py`.
3. **Reglas de permiso con "gana la última"** y `external_directory` configurable.
   Hecho en `core/security/policy.py` y `core/config.py`.
4. **Checkpoint por turno + "Deshacer turno"** en la UI, sin git. Ampliado después
   con listado de turnos y `--rewind <id>`/`/rewind <id>` (CLI, REPL, API y el
   panel **Historial** de la GUI, con su selector de alcance) para
   volver a cualquier turno anterior, descartando los posteriores, y con alcance
   `code`/`conversation`/`both`: cada manifiesto guarda `history_len`, la longitud de
   la transcripción antes del turno, así que el rebobinado también puede recortar
   los mensajes guardados y re-sembrar la memoria dinámica. Como un turno que no
   toca archivos no deja manifest, cada turno se anota además en
   `data/checkpoints/<sesión>/turns.json` (id, hora, largo de la charla, prompt
   redactado y las líneas cambiadas del turno), así que la pura charla también es rebobinable y el
   listado puede titular cada fila con lo que se pidió. `CheckpointStore.turn_diff` compara cada
   copia con el archivo actual y devuelve el diff unificado (tope de 12 archivos y 400 líneas,
   secretos redactados y nota explícita cuando un archivo es binario o excesivo), que la CLI imprime
   con `--diff`, la REPL con `/diff`, la API con `POST /diff` y la GUI en el bloque **Cambios** de
   cada fila. Las copias se toman también por `apply_patch`: cada sección `Add`/`Update`/`Delete`
   entra en el manifiesto, leída con el mismo parser que la política y que el ejecutor, así que un
   turno de parche se rebobina entero (el archivo creado se borra, el borrado vuelve a existir, el
   actual recupera sus bytes). Antes `WRITE_TOOLS` solo nombraba `write_file`/`edit_file`, y un
   turno que había escrito tres archivos se listaba como «no tocó archivos»: diff vacío, diffstat
   sin medir y un rebobinado que dejaba el parche puesto. En la GUI recargar la
   transcripción tras el recorte es obligatorio: `saveSession()` reescribe la copia
   local y sin esa recarga resucitaría los mensajes borrados. Hecho en
   `core/security/checkpoints.py`, `core/memory/session_manager.py`,
   `ui/app_modern.py`, `ui/index.html` y `orchestrator.py`.
5. **Fork de sesión** con id nuevo desde la UI. Hecho en
   `core/memory/session_manager.py` y `ui/app_modern.py`.

### P1 — valioso, pero con coste o dependencia

6. **Plan mode / lista de tareas.** *Hecho.* `todo_write` normaliza listas,
   `[x]`/`[ ]`/`[>]` y objetos; el plan se inyecta en el prompt y se guarda en la
   sesión. En modo plan el catálogo oculta escritura, comandos, carpetas, subagentes
   y MCP; si el modelo insiste, el bucle devuelve `denied` sin gastar el cupo de
   denegaciones de política. La UI tiene pill, panel de pasos y borrado.
7. **Diagnósticos LSP.** *Hecho.* `run_diagnostics` usa `pyright --outputjson` si
   está instalado e importable; si no, verifica sintaxis con `compile()` en proceso.
   Límites: 24 archivos, 400 KB por archivo, 25 diagnósticos y 25 s. Bloquea claves
   privadas y `.env`. La herramienta `lsp` añade hover, definición, referencias,
   símbolos y `diagnostics` (pull `textDocument/diagnostic` con 12 s o
   `publishDiagnostics` con 6 s) sobre el servidor instalado, opt-in y con revalidación
   del documento antes de responder.
8. **Allowlist de red por proyecto.** *Hecho.* `policy.network_allow` acepta hosts y
   `*.dominio`; vacío = desactivada. En `strict` lo no listado se deniega, en
   `balanced` pide aprobación por llamada (sin permitir "recordar 10 min") y en
   `autonomous` se permite. Las redirecciones también pasan por la lista en estricto
   y equilibrado; `search_web` queda fuera porque usa un proveedor fijo.
9. **Revisor automático local.** *Hecho, opt-in.* `policy.auto_review` envía una
   generación corta por cada acción de escritura, ejecución o red que correría sin
   aprobación humana; solo un `ALLOW` explícito la deja pasar. Duda, respuesta vacía,
   timeout, error del backend o tope de revisiones (`agent.max_reviews`, 12 por turno)
   bloquean la acción y, tras dos bloqueos, el turno termina `review_denied`. Subagentes
   y MCP ya exigen aprobación humana siempre, así que no pasan por el revisor. El payload
   va redactado y etiquetado como datos para que el contenido del archivo no inyecte
   órdenes. Coste: duplica la latencia de esas acciones; apagado por defecto.

### P2 — no encaja en el objetivo actual

10. **Sandbox de kernel en Windows.** *Parcial, con evidencia.* Ya hay Job Object con tope
    de memoria y kill-on-close (y `RLIMIT_AS` en POSIX), así que ningún comando puede inflar la
    máquina ni quedar huérfano. Sigue sin haber usuario sin permisos ni red aislada: eso pide
    AppContainer/WSL y no se finge. El tope de procesos activos no se usa porque en este Windows
    rompe la asignación (error 1816).
11. **Marketplaces de plugins y proveedores cloud.** Añaden superficie y no mejoran
    el caso local.
12. **Agentes en paralelo.** *Resuelto dentro del presupuesto.* Con backend de nube los
    subagentes se solapan (`agent.max_parallel_subagents`, 1-4, defecto 2) porque allí cada
    llamada es una petición HTTP y no coste de RAM; con motor local el tope se fuerza a 1 —
    un solo contexto del mismo modelo — y la alternativa sigue siendo el worktree cuando
    haya más memoria. El limitador de la API (`_Throttle`) se blindó con candado y reserva de
    ranura, que es lo que hacía posible solapar sin romper el ritmo que pide el proveedor.

## 4. Adoptado en esta pasada

- **Compatibilidad de motor antes de descargar.** `core/llm/engine_compat.py` lee el
  binario nativo de `llama-cpp-python` y detecta si conoce la arquitectura. LFM3
  (`lfm3`) requiere llama.cpp **b11960+**; el motor incluido (0.3.36) no la trae, así
  que la UI la marca *Motor no compatible* y el puente rechaza la descarga. No se
  baja 1 GB para descubrir que no carga.
- **Catálogo LFM2.5 1.2B y 2.6B**, verificados contra la API de Hugging Face
  (730 895 168 y 1 593 894 912 bytes) y soportados por el motor actual.
- **Descarga desde la UI** con progreso real (% y MB), estado por fila y recarga del
  catálogo al terminar.
- **Markdown seguro completo**: código, tablas GFM con alineación, listas de tareas,
  citas, separadores, tachado y enlaces saneados.
- **Cambio de pestaña durante una ejecución**: la ejecución sigue en su sesión; la
  respuesta y las aprobaciones pendientes se guardan y se reenganchan al volver.
- **Corrección documental**: Codex sí tiene sandbox nativo en Windows (PowerShell) y
  bubblewrap en WSL2; la política de Fathom ya no afirma lo contrario.
- **Skills con divulgación progresiva**: catálogo de nombre+descripción en el
  prompt y `load_skill` para el cuerpo; nada de cargar todos los `SKILL.md`.
- **Hooks deterministas** (`.fathom/hooks.json`, opt-in): nueve eventos con handlers de
  comando. `PreToolUse` puede reescribir argumentos, pedir aprobación o denegar; un
  fallo bloquea. `UserPromptSubmit` corre antes del modelo y su stdout entra como
  `<hook_context>` (deny/exit 2 rechaza el turno sin gastar tokens; un fallo también
  bloquea). `Stop` puede forzar un turno más una sola vez, así que un hook que
  siempre deniega no hace bucle. `SubagentStop` (matcher = rol) marca el resultado
  del subagente como bloqueado. `SessionStart` corre una vez por sesión y aporta
  contexto acotado a los 2000 caracteres. `deny` gana siempre; un fallo en
  `Stop`, `SubagentStop`, `SessionStart`, `SessionEnd` o `Notification` se registra sin matar el
  turno. `PreCompact` sí es bloqueante: un hook roto deja la conversación intacta en vez de
  recortarla a ciegas, y su `matcher` es el disparador (`manual`/`auto`). `Notification` avisa
  cuando un turno queda esperando aprobación; `SessionEnd` corre en `shutdown()`.
- **Memoria durable del proyecto** (`# nota`, `/recordar`, `--recordar`, `POST /memory`): una línea por nota en `.fathom/MEMORY.md`, deduplicada, con tope por nota (400), por archivo (60 notas / 32 KB), redacción de credenciales antes de escribir y presupuesto propio en el prompt. El modelo no puede escribir ahí, a propósito.
- **Reglas de permiso por proyecto** con última-gana y `external_directory`;
  los muros de secretos y comandos destructivos siguen por encima de las reglas.
- **Reglas por pieza ejecutable**: una regla `allow` sobre `npm run *` autorizaba también el
  `curl http://169.254.169.254/latest/meta-data/` encadenado detrás (exploit reproducido en
  `tests/test_rule_chain.py`). Ahora `&&`, `||`, `;`, `|`, `&`, salto de línea, `$(...)`,
  contrabarras y el payload de `cmd /c "..."` son piezas independientes, y `allow` solo gana si
  están cubiertas todas; `deny` gana siempre y mira además cualquier texto entre comillas.
- **Reglas por objeto real, no por argumento volcado**: `apply_patch` se mide archivo por archivo,
  `spawn_subagent` tarea por tarea, `fetch_url` por URL y host, `set_env_var` por nombre y
  `glob`/`lsp` por ruta. Antes todos ellos se comparaban contra el JSON del argumento, así que
  `apply_patch:*api*->allow` autorizaba a tocar cualquier archivo por mencionar `api` en una línea
  añadida —y con `external_directory: ask` llegaba a escribir fuera del workspace sin preguntar—,
  mientras un `deny apply_patch:notas.md` era inoperante (la misma regla en `write_file` sí negaba).
  Reproducido y cubierto en `tests/test_patch_rules.py` y en el flujo de evaluación
  `reglas_de_permiso_por_objetivo`, que además comprueba que el parche permitido se escribe de verdad.
- **Política y ejecutor leen el mismo parche**: `patch_lines`/`patch_header` son un solo criterio
  compartido por `core/security/policy.py` y `core/tools/registry.py`. Antes el ejecutor normalizaba
  `\r` sueltos y la política no, así que `*** Add File: src/a.py\r*** Add File: secreto.py` era una
  ruta para las reglas y dos para el disco: `apply_patch:src/*->allow` autorizaba sin preguntar y un
  `deny` exacto sobre la segunda ruta no disparaba (en POSIX se escribe; en Windows lo frena el muro
  colateral de ADS). También se corta en `*** End Patch`, así que ya no se pide permiso por archivos
  que nadie va a aplicar. Diferencial en `tests/test_patch_parser_agreement.py` y en el mismo flujo.
- **El muro de solo lectura se mide por nombre canónico**: `MUTATING_TOOLS` define una vez lo que
  está bloqueado en modo plan y dentro de un subagente delegado, y el catálogo del hijo se filtra
  con el mismo set. Antes el hijo filtraba por literales y le faltaban `apply_patch`,
  `create_directory` y `set_env_var`, así que `{"tool":"write"}` le escribía en el workspace,
  `{"tool":"patch"}` le aplicaba un parche y `{"tool":"shell"}` le lanzaba PowerShell: el alias
  resolvía a la herramienta bloqueada dentro del ejecutor del padre, que sí la acepta, y el hijo no
  tiene aprobación humana que la frene. Cubierto en `tests/test_readonly_subagent.py` (el set
  esperado está escrito literal en el test, no derivado de la constante de producción) y en el flujo
  `el_hijo_de_solo_lectura_no_escribe_siquiera_por_alias`, que comprueba en disco que ni `write` ni
  `patch` crean archivo.
- **Cárcel de recursos del SO**: Job Object (memoria + kill-on-close) / `RLIMIT_AS` por comando, techo según el perfil de hardware, informe honesto en `--doctor` y tests que fallan si se quitan las banderas.
- **Comandos en segundo plano**: `run_command` con `background` + `shell_output`/`shell_kill`, reutilizando el endurecimiento del runner; lanzar y matar piden aprobación, leer la salida no.
- **Editar desde un mensaje**: la UI y la API vuelven a cualquier posición del transcript, revierten los archivos del caso y devuelven el prompt al compositor, con recarga obligatoria de la transcripción desde el disco.
- **Checkpoints por turno y deshacer** sin git; nunca copian `.env` ni claves. Las copias se
  toman por `write_file`, `edit_file` **y cada archivo de un `apply_patch`**, leídos con el mismo
  parser que la política y el ejecutor: el turno se rebobina entero (el `Add` se borra, el `Delete`
  vuelve). Con `run_command` no hay promesa: Fathom no puede leer de antemano lo que un comando toca.
- **Compactación de conversación** (`/compact`): resumen del modelo en el campo `summary` de la sesión, recorte a los últimos N turnos, siembra en la memoria de trabajo, tope de 4000 caracteres, redacción de secretos y extracto literal etiquetado cuando el modelo no responde.
- **Auto-compact a mitad de turno** (`agent.autocompact`, activo por defecto): cuando el prompt
  llena la ventana, el arnés dobla el principio del turno en un bloque `[RESUMEN PREVIO]` antes de
  llamar al modelo. Antes de esto `fit()` respondía al desbordamiento borrando los pares
  acción/observación más viejos, y el turno perdía lo que ya había hecho: releía archivos o
  respondía otra pregunta. El doble por defecto es determinista y gratis (una llamada a 1,5 tok/s
  cuesta ~1 minuto, así que `agent.autocompact_model` queda para backends de nube y se apaga si no
  queda tiempo de sobra); `agent.autocompact_folds` (0-4; 0 lo apaga) topea los dobles por turno y, si aun así
  se llena, `fit()` sigue recortando como última red. Reglas del doble: la petición del usuario
  nunca se come (los resúmenes no cuentan como petición ni en `_goal_index` ni en `fit()`), se
  redactan secretos, `PreCompact` con `matcher: auto` puede vetarla con hook roto cerrando en
  seguro, y el recuento sale en la línea del turno, en `/context` como "resumen de charla" y en la
  traza `request_end` (`autocompacts`).
- **Fork de conversación** con id nuevo, desde la barra de trabajo de la UI.
- **Copia por mensaje, por selección y completa** en la UI, con respaldo de
  portapapeles para WebView sobre `file://`.
- **Ingesta RAG desde la UI**: archivos (texto, código, PDF/DOCX opcionales) y la
  conversación abierta, con chunking, deduplicación, fuentes borrables y bloqueo
  de secretos. El tamaño aceptado (2–32 MB) y el presupuesto de fragmentos escalan
  con el perfil de hardware, y el usuario puede subirlo (1–256 MB) bajo su riesgo
  desde Ajustes. Un pegado largo conserva inicio y final en el prompt y se indexa
  completo para no perder el hilo cuando el contexto se recorta.
- **Modo plan con lista de tareas** (`todo_write`): el plan vive en la sesión, se
  inyecta como `<plan>` en el prompt y se ve en la UI; en modo plan las herramientas
  mutantes desaparecen del catálogo y el bucle rechaza las que el modelo invente.
  Si la petición pide un plan y el modelo termina sin `todo_write`, el bucle le
  empuja una vez y luego marca `incomplete_plan`; tampoco acepta que afirme haber
  hecho cambios en modo plan.
- **Final honesto con modelos pequeños**: si el modelo responde con prosa o con el
  contenido del archivo cuando la tarea pedía una escritura, se le empuja una vez a
  usar `write_file`/`edit_file`; si insiste, el turno termina `incomplete_task` en
  vez de fingir éxito. Crear una carpeta solo cuenta cuando la petición era esa.
- **Diagnósticos reales** (`run_diagnostics`): pyright si está, sintaxis siempre; el
  agente corrige con `archivo:línea` en vez de adivinar.
- **Navegación semántica** (`lsp`, opt-in): arranca pyright-langserver, pylsp o
  typescript-language-server solo al pedir hover/definición/referencias/símbolos o
  diagnósticos; se apaga tras 180 s sin uso y solo opera dentro del workspace.
  Los diagnósticos usan el modelo pull (`textDocument/diagnostic`, 12 s) si el
  servidor lo anuncia y si no esperan `publishDiagnostics` (6 s), revalidando el
  documento con didChange para no devolver errores viejos. Apagado por defecto
  porque un servidor de lenguaje cuesta RAM en 4 GB.
- **Cancelación de turno** (`threading.Event` por ejecución): el bucle comprueba la
  marca antes de cada generación, al terminar de generar y antes de ejecutar una
  acción, de modo que parar no deja correr la herramienta siguiente. Una aprobación
  pendiente se resuelve como `cancelled` al reanudar, no se ejecuta. El turno
  termina con `stop_reason=user_cancelled` y texto explícito; `POST /abort` no
  espera el cerrojo del turno y la UI/REPL comparten la misma vía.
- **Comandos y agentes propios**: `.fathom/commands/*.md` se leen de la carpeta del proyecto y de
  la del usuario (hasta 200 archivos por carpeta, `description` en el frontmatter y reescaneo
  cuando la carpeta cambia, así que un comando recién escrito vale desde el mensaje siguiente) y se
  invocan con `/nombre argumentos`; la plantilla admite `$ARGUMENTS` y `$1`..`$9` (con o sin
  llaves, con comillas respetadas por `shlex`)
  y `@ruta` (sin shell, sin `.env`, sin rutas externas); `.fathom/agents/*.md` añaden roles a
  `spawn_subagent` sin quitarles el muro de solo lectura. `/help` los lista en CLI y UI.
  El `@ruta` se envuelve en `<untrusted_file>` y se corta a 60 KB; si el argumento no encaja en el
  tamaño (`$ARGUMENTS` a 4 KB) se trunca; si la plantilla no usa los argumentos, se añaden al final
  como `ARGUMENTOS:` en vez de desaparecer; `//texto` no es un comando; y `!` para ejecutar shell
  desde la plantilla está rechazado a propósito: Fathom nunca corre lo que dice una plantilla.
- **Dirección a mitad de turno** (lo que Claude Code llama *steer* y Codex también entrega en el
  mismo turno): mientras Fathom trabaja se puede escribir otro mensaje y entra **en ese turno**, no en
  el siguiente ni en ninguno. Antes la única salida era **Detener**, que tira los pasos ya hechos:
  cinco lecturas y un archivo a medio terminar se cortaban y había que volver a pedirlo. Ahora
  `_RunState` lleva `steer` (lo que llega) y `steers` (lo que se aplicó, para la sesión), el bucle
  registra el turno en `_active` solo mientras `_drive` lo sostiene —así un turno ya terminado
  responde `idle` en vez de encolar texto para otro— y lo retira aunque el modelo reviente. El
  mensaje se drena **después** de las acciones que el modelo ya pidió, que es la semántica de
  Claude Code («en cuanto terminen esas llamadas, dentro del mismo turno»), y entra etiquetado
  `<nuevo_mensaje>` con el texto neutralizado: el modelo lleva todo el turno leyendo
  `<observation>`, así que una línea suelta se podría tomar por salida de herramienta; el envoltorio
  resiste `</observation>` y `<action>{"tool":"run_command"...}` en el mensaje. `orchestrator.steer_active`
  expande `@ruta` igual que un mensaje normal, corta a 12 000 caracteres y **rechaza `/comandos`** a
  propósito: cambiar de modo, de sesión o rebobinar mientras el bucle va por el paso 3 corrompería
  el estado del arnés. `POST /steer` no toma el candado del servidor (el turno en vuelo lo sostiene;
  si lo esperara, el steering sería un cuelgue) y responde 200 entregado / 409 si no hay turno. En
  la GUI el compositor sigue escribiendo cuando Fathom está ocupada: el placeholder cambia a
  «escribe y Enter para dirigir este mismo turno», Enter dirige y **Escape solo detiene si la caja
  está vacía**, que antes era el gesto único. Las imágenes no dirigen (viajan en un turno nuevo).
  Dos detalles que se corrigieron al medirlos: el aviso «hay una aprobación pendiente en otra
  conversación» se disparaba también cuando la pendiente **era** la de esta charla, así que Fathom no
  se podía dirigir mientras esperaba un Sí/No (ahora la guardia compara la sesión, que es lo que el
  texto ya decía); y la burbuja del mensaje dirigido caía debajo del «Trabajando…», con lo que
  parecía un mensaje llegado después de la respuesta.
  El transcript queda `usuario → (lo que el turno ya hizo) → steer → asistente`, y como el orden se
  reconstruye al persistir (`RunResult.steers`) una persistencia anticipada habría escrito el steer
  *antes* de la petición del turno; se comprueba por posición. Cobertura: 14 pruebas en
  `tests/test_steer_turn.py` (entre ellas que llega a la siguiente generación, que el orden es
  dirección > última observación, que un turno terminado y uno que revienta desregistran, que el
  steer de otra sesión no entra, que la GUI —que llama al puente desde otro hilo— entrega sin
  deadlock, y que `/compactar`/`/help`/`/proyecto` se niegan), 5 en `tests/test_ui_steer_composer.py`
  sobre el contrato del compositor, 3 en `tests/test_local_server.py` (la ruta real mientras el chat
  sostiene el candado) y un flujo de evals (`dirigir_un_turno_que_ya_trabaja`) que dirige desde el
  propio gateway a mitad de turno y comprueba `steers: 1`, que el bloque `<nuevo_mensaje>` llega al
  prompt de la generación siguiente, que la sesión guarda los tres mensajes en orden y que un steer
  sin turno en marcha responde `idle` sin crecer la sesión ni colarse en el turno siguiente. Batería
  de mutación: 9 sobre bucle, protocolo, orquestador y servidor local y 3 sobre el compositor de la
  GUI, todas rotas por código de salida.
- **Formateo tras escritura**: `policy.auto_format` ejecuta ruff/black, prettier, gofmt,
  rustfmt o clang-format ya instalados, sin shell, con timeout de 10 s y solo dentro del
  workspace; el resultado incluye `formatted` y un fallo nunca invalida la escritura.
- **Revisor automático opt-in** (`policy.auto_review`): una segunda generación corta debe
  responder `ALLOW` antes de cada acción de escritura, ejecución o red que no pasa por
  aprobación humana (subagentes y MCP ya la exigen siempre). `DENY`, una respuesta no
  concluyente, un timeout, un fallo del backend o agotar `agent.max_reviews` bloquean la
  acción; dos bloqueos terminan el turno con `review_denied`. Los argumentos se redactan y se
  marcan como datos para resistir inyección desde el contenido del archivo. Apagado por defecto.
- **Imágenes en la CLI/REPL** (`--image`, repetible): hasta 4 PNG/JPEG/WEBP/GIF de 5 MB, validados
  por extensión, tamaño y bytes mágicos antes de salir del equipo. En la nube viajan como
  `image_url` (OpenAI-compatible) o `inline_data` (Gemini) solo en la primera generación, fuera
  del historial de texto; el backend GGUF local las rechaza con un error explícito porque no tiene
  proyector multimodal. La GUI usa el mismo validador en su botón **Imagen** (selector nativo,
  chips quitables, aviso si el backend no tiene visión) y en el arrastre sobre la ventana: un
  listener DOM en Python obtiene la ruta completa (WebView2 solo la entrega si pywebview registra
  el `drop`), valida cada archivo por separado, descarta los que no son imágenes y entrega los
  aceptados a los chips; la REPL añade `/imagen ruta`, `/imagen` y `/imagen limpiar`, y
  `POST /chat` acepta `"images": [rutas]`.
- **Modo headless y API local**: `--json` imprime el resultado del turno y devuelve código 0 solo
  en `success`; sin TTY las aprobaciones se deniegan. `--serve` levanta un `ThreadingHTTPServer`
  en loopback con `/chat`, `/approve`, `/undo`, `/health`, `/profile`, `/commands` y `/sessions`
  (`GET`, `PATCH`, `DELETE`, `POST …/fork`, `GET …/export`), token obligatorio fuera de loopback,
  cuerpo de 64 KB y turnos serializados. No añade RAM residente si no se usa. `--undo` y `/undo`
  revierten el último checkpoint desde la CLI; `--sessions` lista, `--fork <id>` bifurca y
  `--export <id>` imprime la transcripción redactada en Markdown sin abrir el modelo. La REPL
  repite esas operaciones sin salir: `/sesiones`, `/cargar <id>`, `/bifurcar [título]` y `/exportar`.
  La REPL además imprime cada paso (herramienta, estado y duración) en cuanto termina mediante el
  callback `on_step` de `process_request`, que reenvía el bucle y nunca aborta el turno si el
  renderer falla; `--events` emite ese mismo progreso como NDJSON para scripts y `--json` sigue
  devolviendo un único objeto sin ruido.
- **Menciones `@ruta` en mensajes normales** (`core/context/mentions.py`): el mismo mensaje que
  llega por CLI, REPL, GUI, `--json` o `POST /chat` inserta hasta 3 archivos como
  `<untrusted_file>`, con 6000 caracteres por archivo y 10 000 en total, recorte visible y
  `</untrusted_file>` neutralizado. Una ruta inexistente, una carpeta, un binario, un secreto o
  algo fuera del workspace deja el texto como estaba, así que `@usuario` y los correos no se
  rompen. Ayuda sobre todo al modelo pequeño: no necesita acertar el JSON de `read_file` para
  recibir el archivo.
- **Diagnóstico de instalación** (`--doctor`): 13 chequeos deterministas que no cargan el modelo ni
  llaman a la red — intérprete, dependencias del backend y `pywebview`, backend reconocido, GGUF
  presente/no vacío o modelo de API, credencial presente en `.env` (nunca su valor, sin probarla
  contra el servidor), workspace, carpeta de sesiones, hooks, servidores LSP, MCP (comando en `PATH`,
  URL https o loopback) y espacio libre. Cada línea es `[ok]`, `[warn]` o `[fail]` con pista; un
  `fail` devuelve código 1 y `--doctor --json` / `GET /doctor` entregan el mismo informe a scripts.
- **Reglas globales de usuario**: `~/.fathom/AGENTS.md` (o `FATHOM.md`) acompaña a las del proyecto
  con menor prioridad y un tope de 600 caracteres; el proyecto conserva la mayor parte del
  presupuesto y ambos archivos están enjaulados y neutralizados.
- **Memoria jerárquica de proyecto**: las reglas de la raíz entran en el prompt de sistema; al leer
  un archivo, el arnés sube desde su carpeta hasta la raíz y entrega las de cada nivel como
  `<project_rules path="…">` (la más cercana primero), con 500 caracteres por archivo, 900 por turno
  y sin repetir un archivo ya visto en la ejecución. Mismo criterio que Claude Code con
  `CLAUDE.md` anidados, sin cargar de golpe todo el árbol ni gastar contexto en carpetas que el
  turno no toca.
- **Arranque de proyecto determinista** (`/init`, la paridad con Codex y Claude Code): `--init` /
  `--iniciar`, `/init [-f]` en la REPL y `POST /init` (cuerpo opcional; `{"force": true}` para
  regenerar) escriben `AGENTS.md` **sin una sola generación**: `_scan` recorre el árbol una vez con
  las podas de `glob` (21 carpetas de herramienta fuera), `_commands` solo devuelve lo que el
  repo declara y `render` ensambla bloques hasta 780 caracteres porque `project_rules.load` deja
  800 a la raíz (1600 de presupuesto menos 400 reservados a `~/.fathom` y 400 a las notas), así que el
  archivo llega entero al modelo y no recortado a mitad de frase. No copia el contenido de ningún
  archivo, no pisa un `AGENTS.md` que ya exista (lo dice con sus bytes y manda a `-f`), no escribe a
  través de un enlace, avisa si convivía con `FATHOM.md`/`CLAUDE.md`, y lo hace con temporal +
  `os.replace`. Tras escribir, `Orchestrator.init_project` refresca el prompt: `/context` y el
  siguiente turno ya ven las reglas sin reiniciar la sesión. Cobertura: 53 pruebas en
  `tests/test_init_bootstrap.py` (dos de enlaces reales se saltan sin privilegios en Windows y se
  sustituyen mintiendo por `islink`), un flujo de evals
  (`el_init_mide_el_proyecto_y_el_modelo_lo_lee`) que termina preguntándole al modelo el comando de
  pruebas y comprueba que la respuesta lleva el `AGENTS.md` medido y que el contenido del test no
  se filtró, y una batería de 18 mutaciones sobre el medidor, las tres superficies y el flow.
- **Cliente LSP que no puede atascar un turno**: el arnés habla con el servidor de lenguaje por
  tuberías y tenía dos agujeros que lo dejaban a su merced. `Popen(..., bufsize=0)` regresa un
  `FileIO` cuyo `read(n)` trae lo que haya (medido: 50 bytes de 100 pedidos), así que un cuerpo
  grande se partía, el JSON reventaba y el hilo lector moría sin avisar; desde ahí cada petición
  aguantaba sus 25 segundos completos y el `shutdown` del cierre se escribía por una tubería que ya
  nadie leía, sin reloj alguno. Ahora `read_message` reensambla el cuerpo hasta completarlo, la
  muerte del lector se anuncia y corta el siguiente envío, la escritura va en un hilo con plazo de
  3 segundos, y un `request` que expira cierra al servidor en vez de arrastrarlo al turno siguiente.
  Lo que se evita es caro de ver en un portátil de 4 GB: un turno parado 25 segundos y un servidor
  huérfano de 100 a 300 MB. Cobertura: 15 pruebas en `tests/test_lsp.py` (seis nuevas: dos de
  reensamblado contra una tubería simulada, una de servidor que manda el cuerpo a trozos, una de
  servidor mudo, una de servidor que suelta basura y una del servidor caído) más una batería de 4
  mutaciones (leer de una sola pasada, no descartar al que expira, seguir escribiendo al que ya
  murió, no anunciar la muerte del lector), con las cuatro rotas por código de salida. Dos detalles
  que la batería enseñó: cerrar el stdout por el lado del hijo no produce EOF en el padre de Windows
  porque el padre conserva su copia del asa, y el test que antes creaba un cliente para probar un
  error sin cerrarlo dejaba un servidor infinito por corrida.
- **Sesiones en headless**: cada turno de `--json`, REPL, `--serve` y `/approve` se guarda en
  `data/sessions` (mismos archivos que la GUI), con título del primer mensaje y secretos
  redactados; antes de responder se siembra la memoria desde el archivo. `--continue` retoma la
  más reciente y `--session <id>` una concreta. `POST /chat` sin id genera `api_…`; los ids fuera
  de `[A-Za-z0-9_-]{1,64}` se rechazan con 400. Guardar es best-effort: un fallo de disco no
  convierte un turno bueno en error.
- **Proveedor compatible con OpenAI**: el mismo cliente de Groq sirve cualquier endpoint
  `/chat/completions` fijando `llm.api.base_url`, `model` y `key_env` (OpenRouter, DeepSeek, xAI,
  LM Studio, vLLM). `https` obligatorio salvo loopback; el modelo es obligatorio; alias
  `openrouter`/`custom`/`compatible`; la clave sigue saliendo de `.env` y nunca de `config.yaml`.
- **MCP remoto (Streamable HTTP)**: mismo flujo JSON-RPC que stdio, pero por `POST` con respuestas
  JSON o SSE, `Mcp-Session-Id` y cierre `DELETE`. El token viaja como `Bearer` desde una clave
  `NOVA_*` de `.env` (`auth_env`), nunca desde `config.yaml`; las cabeceras con nombre de
  credencial se descartan al cargar; `http` sin TLS solo se permite en loopback; el cuerpo de
  error del servidor no se reenvía para no reflejar secretos. Repite el saludo y las lecturas hasta
  tres veces con 0,2 s y 0,4 s de espera cuando el servidor devuelve 429/5xx, corta la conexión o se
  pasa del reloj, siempre dentro del mismo `timeout_sec` (los intentos se reparten el presupuesto, no
  lo multiplican). Si el servidor acompaña el aviso con `Retry-After`, se espera su número en vez del
  backoff propio; si ese número no cabe en el reloj restante no se duerme, se rinde y se dice cuánto
  pidió. Una `tools/call` no se reenvía nunca; la única repetición admitida es tras un 404,
  donde el servidor tiró la sesión antes de ejecutar nada: se vuelve a hacer `initialize`, se toma la
  cabecera nueva y se repite una vez, con tope de tres rondas.
- **Prompts MCP como comandos**: `prompts/list` indexa hasta 20 prompts por servidor como
  `/mcp__<servidor>__<prompt>`; `prompts/get` se expande antes del bucle con un argumento = texto
  completo, varios = `shlex`, y el resultado se redacta y se corta a 8000 caracteres. `/help` los
  lista con sus argumentos; un servidor caído devuelve un error legible sin romper el turno.
- **Recursos MCP**: `resources/list` añade una herramienta `mcp__<servidor>__read_resource` cuyo
  esquema enumera las URIs; `resources/read` devuelve solo texto, redactado y limitado a 12 000
  caracteres, y pasa por la aprobación normal de MCP. Los recursos binarios se rechazan.
- **Parches multiarchivo** (`apply_patch`): formato `*** Add/Update/Delete File:`
  con hunks `@@`; valida rutas, secretos, sintaxis y tamaño de *todos* los archivos
  antes de escribir, escribe atómico y revierte todo si una escritura falla.
- **Allowlist de red por proyecto** (`policy.network_allow`): hosts y `*.dominio`,
  aplicada también a redirecciones; vacía por defecto para no romper la web.
- **Presupuesto de prompt realista**: con contexto ≤2048 se usa el prompt compacto
  (~400 tokens en vez de ~920) y las reglas del prompt completo se recortaron sin
  perder secretos, datos no confiables ni corrección de errores.
- **RAM que se devuelve**: el GGUF se libera tras 5 min (micro/lite) o 15 min
  (balanced+) sin uso, sin interrumpir generaciones; WebView2 arranca con límite de
  renderer y heap. El Python de la app arranca en ~34 MB; el resto del consumo es
  WebView2 y el modelo. El modelo se recarga solo al siguiente mensaje y la carga
  está serializada: dos turnos concurrentes no duplican el GGUF en RAM. Cambiar de
  modelo se rechaza mientras hay una generación en curso, y un cambio de contexto
  espera a que termine en vez de recargar en paralelo.
- **Aprobaciones con sesión propia**: al reanudar, el resultado lleva el
  `session_id` de la ejecución que pidió el permiso, no la última pestaña usada;
  así los todos y el estado no se mezclan entre conversaciones.
- **Batería con modelo real** (`venv/Scripts/python.exe evals/run_real.py`): seis
  tareas contra el GGUF verdadero, con piso de RAM y memoria de conversación
  reiniciada por tarea (el arnés no debe medir arrastre entre tareas); deja el
  detalle en `logs/real_model_eval.json`. Los evals con gateway guionizado siguen
  midiendo el arnés, no al modelo.
- **Evals multi-turno (`evals/flows.jsonl`)**: doce historias contra el `Orchestrator` real con workspace, sesiones, traces, memoria y snapshots redirigidos a un directorio temporal: rebobinar archivos y charla con su diffstat y su diff, `/compact` con el resumen llegando al prompt del turno siguiente y el recorte ya no, **auto-compact a mitad de turno** (ventana prestada de 1200 tokens para desbordar en cinco lecturas: el doble deja `f1.txt` y su `MARCA1` en el prompt final, la petición sigue ahí, `/context` lo lista como "resumen de charla" y `calls: 6` prueba que el doble extractivo no cuesta ni una generación extra), lote de subagentes en paralelo con API frente a serie con motor local, nota durable, comando en segundo plano, reglas de permiso por pieza y por objeto (incluido el parche que intenta esconder un segundo archivo tras un `\r`), el muro de solo lectura de un hijo que prueba a escribir por alias, el turno de `apply_patch` que se rebobina: tras el parche el manifiesto trae los tres archivos (`file_count: 3`, `+2 −2`) y al volver atrás el `Update` recupera su texto, el `Delete` vuelve a existir y el `Add` desaparece, y el **cambio de carpeta desde dentro** (`proyecto_nueva_carpeta`): dos turnos escribiendo en la raíz, `/proyecto nueva` (creada por el arnés), el rebobinado del turno anterior se niega con "otra carpeta" y deja `primero.txt`/`segundo.txt` intactos, el turno siguiente escribe `tercero.txt` y acaba en `nueva/tercero.txt` sin dejar nada en la vieja, y el manifiesto del turno nuevo no trae `otra_carpeta` marcada. Cada flujo trae sus reglas y su modo de permiso por el camino real (`config.yaml` → `Settings` → `PolicyEngine`), no construidas a mano: el modo se escribía bajo `agent:` en el config temporal, que es una sección que `Settings` no lee, así que un flujo marcado `autonomous` corría en `balanced` y sus pasos `permission` medían otro modo. Se verificó por mutación que los flujos fallan cuando se rompe cada una de esas piezas; el de auto-compact se comprobó apagando `agent.autocompact` (falla por `autocompacts=0` y por las marcas que faltan) y encendiendo `agent.autocompact_model` (falla por `calls=7 != 6`), y el de cambio de carpeta dejando `PolicyEngine.set_root` sin efecto (no aparece `nueva/tercero.txt` y `tercero.txt` se queda en la raíz vieja) y anulando `CheckpointStore._foreign_root` (el rebobinado ajeno daría éxito).
- **El run de evals es hermético con el estado real**: `python evals/run_evals.py` no deja ni una línea en `data/` ni en `logs/` del repo. Antes sí: el `Tracer` y la `MemoryEngine` se abren en `Orchestrator.__init__` con las rutas del repo y el bucle conserva sus propias referencias, así que reasignarlos después no cortaba nada — cada corrida de CI añadía ~15 KB de trazas y ~1.3 KB de auditoría (con eventos falsos de `write_file success`) al historial del usuario y reescribía su memoria de largo plazo. Ahora las rutas de observabilidad van en el `config.yaml` temporal del flujo y se reasigna también la memoria del bucle; `test_toda_la_bateria_de_evals_deja_el_repo_intacto` congela el hash de cada archivo de `data/`, `logs/` y `.fathom/` alrededor de la batería completa.
- **Evals offline ampliadas**: la batería guionizada cubre `apply_patch` multiarchivo
  (añadir, actualizar y borrar con `files_absent`), `glob` y la recuperación de una
  edición fallida reescribiendo el archivo. Fue lo que destapó que `apply_patch` no
  contaba como mutación y un turno correcto se marcaba `incomplete_task`.
- **Persistencia a prueba de cortes**: sesiones y ajustes se escriben con archivo
  temporal + `os.replace`, se conserva la versión anterior en `.bak` y, si el JSON
  principal se corrompe, se recupera la copia; las copias y temporales no aparecen
  como conversaciones en la barra lateral.
- **Edición tolerante para modelos pequeños**: `edit_file` acepta una coincidencia
  única ignorando espacios e indentación (marcada como `matched: loose`); si falla
  dos veces, el bucle empuja a reescribir el archivo completo con `write_file`, y
  los argumentos faltantes se explican con un ejemplo en vez de un `TypeError`.
- **Lectura truncada visible**: al cortar un archivo por `max_lines`, la
  observación dice cuántas líneas se mostraron y con qué `offset` continuar, para
  que el modelo no reescriba un archivo que solo leyó a medias.
- **Parseo tolerante**: se aceptan dicts estilo Python (comillas simples, comas
  finales) y, si una acción no se puede leer, se pide una sola vez el formato
  exacto en lugar de tratarla como respuesta final. Si el bloque ilegible va
  delante de uno válido, se ejecuta el válido en vez de reñir al modelo.
- **El bucle ejecuta la respuesta entera** (`agent.max_calls_per_step`, 1-4, defecto 3).
  Antes `loop.py` tomaba la primera acción y **borraba el resto** de la respuesta, mientras
  el propio `system_prompt` enseñaba tres bloques `<action>` seguidos: prompt y arnés se
  contradecían, y con proveedores nativos (`tool_calls`) se tiraban llamadas ya pagadas. Ahora
  el resto se encola en `_RunState.call_queue` y se drena al principio del bucle **sin una
  generación extra**, que en un motor local de 2 núcleos es el coste grande. Las puertas no se
  relajan: cada llamada pasa por canonicalización, cancelación, `supports`, plan mode, guarda de
  repetición, hooks, política, aprobación (si una se aparca, `resume` drena lo que quedaba) y
  revisor; la transcripción guarda un `<action>` canónico por llamada ejecutada, así que nunca
  queda escrito trabajo que no corrió; las duplicadas exactas se colapsan por firma y el lote se
  recorta por tope. El prompt dice ahora el tope real del usuario, en su versión completa y en la
  compacta. Traza `action_batch`. Cubierto por `tests/test_multi_actions.py` (31 tests), un flow
  de evals y una batería de mutación: vaciar la cola hace fallar el flujo en cuatro afirmaciones
  y matar el recorte, el dedupe o el rescate rompe su test.
- **Las lecturas de un lote comparten el I/O.** Codex y Qoder lanzan a la vez los
  `tool_call` de lectura de una respuesta; Fathom los corría de uno en uno. `_run_call`
  mide el lote con `_batch_length` y `_drain_parallel` ejecuta juntas sólo las lecturas
  puras del conjunto seguro (`read_file`, `list_directory`, `glob`, `search_text`,
  `calculate_math`, `load_skill`, `fetch_url`, `search_web`). `lsp` y `run_diagnostics`
  quedan fuera a propósito: el primero comparte un servidor y el segundo levanta uno por
  llamada, así que solaparlos es RAM en una máquina de 4 GB, no tiempo. Medido con
  cuatro `fetch_url`: 3,98 s en serie contra 1,33 s solapadas; en disco es neutro (389 ms
  de lote frente a ~30 s de generación). Las puertas no se mueven: `_deferrable` copia
  cada gate —conjunto seguro, `supports`, plan mode, guarda de repetición, hooks,
  política y revisor— y sólo se aplaza lo que demostrablemente los pasa todos,
  canonicalizando antes porque un alias puede ser una escritura (`cat` es lectura,
  `save_file` no); el punto de aplazamiento vuelve a comprobar el conjunto, de modo que
  una escritura jamás comparte hilo aunque el prescout prometiera de más; y la rama de
  aprobación vacía el lote antes de escribir su `<action>`, para que ninguna acción
  quede sin su observación cuando la respuesta se va fuera con una aprobación pendiente.
  Una lectura que no termina en `PARALLEL_CALL_TIMEOUT_SECONDS` (90 s) se devuelve en
  español como error y se abandona con `pool.shutdown(wait=False)`: un extremo lento no
  cuelga el turno, y el hilo rezagado no toca ya la transcripción. El presupuesto, los
  pasos, los hooks `PostToolUse` y el orden de la transcripción se replayen de uno en
  uno dentro del drenaje, así que el lote no gasta una generación extra ni esconde
  llamadas. Traza `batch_parallel` (`calls`, `duration_ms`, `serial_ms`) y
  `parallel_call_timeout`. Cubierto por `tests/test_batch_overlap.py` (25 tests: barrera
  que sólo se supera si tres lecturas están a la vez, orden de transcripción, escritura
  en medio del lote, política que niega, herramienta que el registro perdió, repetición,
  veto del revisor, alias, presupuesto, hooks encendidos y aprobación a medias) y por una
  batería de 19 mutaciones byte a byte sobre `core/agent/loop.py`: mueren las 19 y siete
  de ellas obligaron a escribir antes el test que las mata.
- **Observaciones recortadas por el medio**: se conservan el inicio y el final
  (donde suelen estar el contexto y el error) en vez de cortar solo la cola.
- **Telemetría en pausa con la ventana oculta**: el sondeo de 4 s se detiene con
  `document.hidden` y se refresca al volver, sin gastar CPU en segundo plano.
- **Un fallo de HTTPS se explica solo.** Codex y Qoder no sueltan un volcado de OpenSSL;
  Fathom tampoco. `core/security/tls.py` reconoce las frases reales de OpenSSL
  (`certificate has expired`, `unable to get local issuer certificate`, `self-signed`,
  `hostname mismatch`, `certificate verify failed`) caminando la cadena de causas —es
  lo único que queda visible cuando `requests` envuelve el `SSLError` dentro de un
  `ConnectionError`— y devuelve una acción en español: qué certificado falla y qué tocar
  (`SSL_CERT_FILE`, `certifi`, la hora del reloj). Está cableado en los tres caminos de
  red que tenía el proyecto: `fetch_url` y `search_web` en `core/tools/web.py`, el único
  `requests.post` de los cuatro backends de nube (`core/llm/api_client.py`) y el `POST`
  HTTP de MCP (`core/mcp/client.py`). El chequeo `tls` de `--doctor` mide el almacén en
  vez de suponerlo: cuenta las autoridades que el intérprete ve con y sin `certifi` y lo
  dice en números (medido en esta máquina: 33 del almacén de Windows con el Python del
  sistema frente a 136 con el `venv`). La promesa de seguridad es la parte dura y está
  cubierta por tests, no por buena voluntad: ningún aviso puede contener `CERT_NONE`,
  `verify_mode`, `check_hostname`, `insecure` ni `--no-verify`, los dos contextos que
  Fathom construye siguen con `check_hostname` activo y `verify_mode = CERT_REQUIRED`, y un
  test recorre el fuente de los cuatro módulos buscando `CERT_NONE`. `tests/test_tls_diagnostics.py`
  (36 tests) más una batería de 15 mutaciones byte a byte sobre los cinco archivos
  implicados: mueren las 15, y tres obligaron a escribir antes su test. Quitar la marca
  concreta de emisor sobrevivía porque la frase genérica `certificate verify failed` la
  tapaba; ahora cada frase de OpenSSL se declara sola, sin la genérica, y una que no
  habla de certificados no se inventa. El informe de `--doctor` aceptaba cualquier
  cuenta: `tienda` tiene que igualar el recuento medido en el mismo instante y `bundle`
  vale `tienda + 1` con una CA de juguete inyectada como `certifi`, mientras que un
  `certifi` ilegible sigue anunciándose roto. La marca nueva
  `unable to get issuer certificate` (OpenSSL error 20, sin la palabra `local`) entró
  porque el test la pidió, no al revés.
- **Los relojes declarados del cliente LSP ahora mandan de verdad.** `LSPClient` aceptaba
  `request_timeout` y lo ignoraba: `request()` usaba el valor de módulo (25 s) como
  valor por defecto del parámetro, así que un servidor colgado le comía 25 s al turno
  *por petición*, y el ajuste seguía siendo decorativo. No era un test lento, era un
  defecto del arnés; se corrigió el cliente en vez de aflojar el test y el camino
  silencioso bajó de 25,14 s a 2,14 s con el mismo mensaje (`…no respondió a
  textDocument/hover en 2 s`). Para que cada reloj tenga que ganarse su línea de código,
  `tests/fake_lsp_server.py` ganó dos modos más —`mudo_ini` (no contesta ni al apretón de
  manos, solo lo saca el reloj de inicio) y `pozo` (traga el apretón de manos y deja de
  leer: la escritura grande siguiente se estrella contra un pipe lleno)— y `tests/test_lsp.py`
  pasó de 16 a 18 tests, ahora 18 midiendo solapamientos de arranque y el descarte del
  cliente. La batería mató las 8 mutaciones (reloj de inicio usado en peticiones, tope
  de `remaining`, `join` sin timeout, `_dead` saltado…); una de ellas muere por
  colgada, que también es una forma honesta de fallar. La suite de LSP bajó de 31 s a
  15 s.
- **El compositor de la GUI sugiere mientras se escribe**, como en Qoder y Codex. Antes
  había que saberse los comandos de memoria y escribir la ruta del archivo a mano; ahora
  `/` al principio de línea despliega los comandos y `@` despliega archivos, con desplegable
  anclado sobre la caja, teclado completo (flechas, `Tab`, `Enter`, `Escape`) y ratón. Dos
  decisiones le dan forma. **La primera es de honestidad:** el desplegable solo ofrece lo que
  `_prepare_input` de verdad expande en la GUI, así que `/compact` y `/modo` —que solo entiende
  la REPL— no aparecen, y un test lo vigila leyendo el fuente del puente (`get_command_catalog`
  no puede mencionar esas dos palabras). El catálogo de comandos viene vacío por defecto, así
  que `/help` se sembró a propósito en vez de fingir un listado. **La segunda es de alcance:**
  `@` no tiene su propio explorador, llama a la herramienta `glob` y hereda sus reglas de la
  cárcel (poda de `venv`/`node_modules`/`.git`, límite de 20 000 entradas, y el muro de
  secretos: `.env` nunca se ofrece aunque sea lo único que encaja, y hay un test que lo pide).
  Completar solo reescribe el fragmento bajo el cursor, así que `revisa @core/se y explica`
  con el cursor en la palabra a mitad de frase queda `revisa @core/security/policy.py y
  explica`, sin el doble espacio que el primer borrador dejaba —bug de producto, lo encontró
  el test, no el usuario—. Con el desplegable abierto, `Enter` completa y solo envía si lo
  escrito ya es exacto; `Escape` cierra el desplegable antes de plantearse detener el turno.
- **Las respuestas de fondo que llegan tarde no ganan.** El `@` consulta al puente y el
  usuario puede seguir borrando mientras tanto; sin dos guardas la lista vieja pintaría sobre
  lo escrito ahora. La primera es un contador de secuencia: solo vale la última búsqueda pedida.
  La segunda relee el token bajo el cursor cuando llega la respuesta y la descarta si ya no es
  el mismo. La tercera protege el repintado: si el token no cambió, no se repinta, porque si
  no el `keyup` que sigue a la flecha devolvía la selección a la primera fila y las flechas no
  servían. Ninguna de las tres existía antes de que la batería las pidiera.
- **Nueva forma de testear la GUI: ejecutar el JS que se envía, no buscarle cadenas.**
  `tests/test_ui_composer_autocomplete.py` corta las once funciones del compositor del
  `<script>` de `ui/index.html`, las corre con node contra un DOM de juguete y evalúa 22
  comportamientos reales (token activo, ranking, pintado accesible con `role="option"` y
  `aria-selected`, inyección HTML desde el puente, selección con flechas, carreras de
  respuestas, puente ausente). Además `node --check` valida que la consola entera sigue
  siendo sintaxis válida —esa prueba no existía y el archivo tiene ~4 000 líneas de JS—.
  El resto (26 tests en total) cubre el puente Python con un orquestador de verdad en un
  directorio temporal. 27 mutaciones byte a byte sobre `ui/index.html` y `ui/app_modern.py`:
  en la primera ronda murieron 20 y **sobrevivieron dos, que no eran tests flojos sino dos
  promesas sin cubrir** (la respuesta vieja que pisa a la fresca con la misma consulta, y la
  selección que el keyup se comía); se escribieron sus checks y la segunda ronda las mató a
  las 27 con los dos ficheros limpios al terminar.
- **Un proveedor que se cae tres segundos no puede costar un turno.** `_post_with_retry`
  reintentaba HTTP 429 una única vez, y solo si el `Retry-After` cabía en 90 s. Todo lo demás
  era la muerte inmediata del turno: un `502` de Cloudflare, un `503` del plan gratuito o un
  `ConnectionReset` a media generación lanzaban `LLMUnavailable` al primer golpe, cuando el
  proveedor estaba bien tres segundos después y Fathom ya había ejecutado herramientas. Ahora
  `core/llm/api_client.py` distingue por clase: `TransientTransport` (subclase de
  `LLMUnavailable`, para que el bucle del orquestador siga capturándola igual) para timeouts y
  para los nombres de excepción de transporte que `requests` usa realmente, backoff 2 s → 4 s
  con tope de 20 s y jitter, tres intentos como mucho y **un presupuesto de 60 s por petición**
  para que un corte de DNS no deje la GUI colgada minutos. Cada intento vuelve a pasar por el
  `throttle` de tokens por minuto, así que reintentar no es colarse el presupuesto. Si el
  proveedor dice `Retry-After`, manda su número por encima del backoff propio —en 5xx solo
  cuando es razonable—, y si dice una barbaridad (600 s) Fathom no se duerme: lo reporta. Lo
  contrario también es política: 400, 401, 403, 404 y un certificado roto **no** reciben un
  segundo intento, porque sería pagar latencia por el mismo mensaje, y el fallo final dice
  cuántos intentos se gastaron (`Tras 3 intentos`) salvo cuando se gastó uno, para no tocar el
  texto que ya leían los usuarios. La clase nueva y las palabras viejas: el primer intento de
  este parche convirtió el corte de conexión en `Se cortó la conexión con Groq` y un test ya
  escrito lo rechazó —un fallo de red corriente no debe disfrazarse de certificado—, así que
  se cambió la clasificación y se conservó el mensaje `No se pudo conectar con Groq: <detalle>`
  con el `[Errno 104]` intacto. `tests/test_api_retry.py` (20 tests) fija el jitter a cero y
  sustituye `time.sleep` por una lista, de modo que cada promesa se comprueba como número de
  peticiones reales y segundos dormidos, no como texto suelto. La batería contra ese archivo
  (21 mutaciones byte a byte) mató 19 en la primera ronda; **la superviviente era una promesa
  sin test**: cambiar `intentos > 1` por `intentos > 0` no rompía nada porque nadie había
  exigido que un solo intento no hable de intentos, así que se escribió esa comprobación en
  los 4xx en lugar de aflojar la mutación.
- **Un respaldo tomado durante una mutación es una mutación.** Al reiniciar la batería, el
  `respaldo_api_client.py` que se había copiado con el fichero ya mutado dejó `MAX_ATTEMPTS = 1`
  en el repositorio al restaurarlo: ocho tests se pusieron rojos y la diferencia de `sha256` no
  explicó nada. La salida fue cruzar las 21 anclas contra los bytes reales (una mutación
  reconocida por tener la cadena nueva y no la vieja), revertirla y volver a medir; el código
  final quedó en 85 tests verdes de reintento, API y TLS.
- **LFM3 no lo carga el motor de esta casa, y eso se dice en cristiano.** La rueda
  `llama-cpp-python` se queda en 0.3.36 —la última que existe en PyPI, comprobado con
  `pip index versions`— y esa versión no conoce la arquitectura; llama.cpp v0.9.0 sí. La
  compatibilidad real pasa por el `llama-server` local y el backend compatible con OpenAI que
  Fathom ya tenía, pero había un muro: `OpenAICompatibleClient` exigía clave **antes** de mirar la
  URL, así que un servidor del propio equipo era imposible sin inventar un texto falso para
  `.env`. Ahora la base se resuelve primero, `127.0.0.1`/`localhost`/`::1` valen sin clave, no
  viaja `Authorization`, `--doctor` lo reporta como backend listo y la config local no se
  autoimpone el ritmo de 4 s ni los 60 s de timeout de la nube (un modelo a ~10 tok/s necesita
  los 300 s). Lo que se mantiene a propósito: `http://` hacia otra máquina sigue rechazándose y
  los proveedores de nube siguen exigiendo su clave. La batería dejó 14 mutaciones y **13
  muertas en la primera ronda**; las dos supervivientes no eran tests flojos sino dos promesas
  sin cubrir: ningún test pedía clave a Gemini, Groq o Anthropic (hueco anterior a este parche,
  ahora parametrizado) y tratar como local una config **sin** `base_url` salía gratis. Segunda
  ronda: 14/14 muertas, `archivos manchados: ninguno`, código de salida 0.
- **El HTTPS roto de esta casa tiene nombre y no es un bug.** `curl` del sistema, `certifi` y el
  almacén de Windows fallan contra `api.github.com` con `unable to get local issuer certificate`;
  la cadena la saca `openssl s_client` y sale un `CN=FGT60FTK2209H1PT, O=Fortinet`, mientras
  Groq, HuggingFace, Google y Anthropic vienen firmados por Google Trust Services y Amazon. Es
  inspección SSL del router sobre un dominio concreto, y la CA de inspección no está en ningún
  almacén local (`Root`, `CA` y `TrustedPeople`, comprobado en las dos ramas del registro). El
  aviso de Fathom mentía en esa máquina: mandaba instalar `certifi` cuando ya cargaba 136
  autoridades. Ahora la rama de «emisor» se escribe con lo que `trust_store()` mide de verdad, y
  dice dónde leer el firmante (el candado del navegador, «Emitido por») en vez de adivinarlo:
  nombrarlo uno mismo exige una conexión sin comprobar, y Python además borra el certificado
  cuando el apretón de manos falla (`getpeercert()` devuelve `handshake not done yet`), así que
  no hay ruta limpia. Batería: 8 mutaciones, **M06 sobrevivió** y no por flojera del test —el
  aviso de almacén vacío no lo comprobaba nadie desde que existe—, así que se escribieron dos
  tests nuevos (uno exige que el almacén vacío gane aunque OpenSSL culpe al certificado caducado)
  y las tres que quedaban sin medir, M06/M07/M08, murieron a la segunda: 11/11 en total.
- **Un turno cortado por el reloj ya no tira lo que el modelo terminó.** La prueba real del
  usuario con Qwen2.5-Coder 1.5B y el encargo del gestor de gastos dejó en pantalla
  `<action>{"tool":"create_directory"...}` en texto plano, dos acciones completas sin ejecutar y
  el cartel «Generación detenida: el modelo superó el tiempo límite». El `loop` devolvía el texto
  crudo en cuanto `result.aborted`, sin pasar por `protocol.parse_actions`, así que un modelo
  lento que se queda a mitad de un `write_file` largo perdía también todo lo de antes. Ahora, si
  el corte es por tiempo, se rescatan los bloques bien formados (el truncado se ignora porque
  `ACTION_RE` exige la etiqueta de cierre), se ejecutan en el mismo turno, el aviso llega al
  mensaje final una sola vez y la traza cuenta `rescued=N`. Parar con el botón no rescata nada:
  ahí el corte es una orden, no un accidente. Siete mutaciones sobre las siete promesas (rescatar
  siempre, rescatar al cancelar, seguir sin nada completo, perder el aviso, no registrarlo,
  contar cero) y **7/7 muertas**, código de salida 0.
- **Y cuando el corte no deja ni una acción completa, ya no se ve el protocolo.** La misma prueba
  del tesoro tiene otra cara: si el reloj pilla al modelo dentro de la *primera* orden no hay nada
  que rescatar, y el bucle devolvía el texto crudo del modelo tal cual. En pantalla quedaba
  `<action>{"tool":"write_file","args":{"path":"x.md","content":"sin cerrar`, que no es un mensaje
  para nadie y tampoco decía si algo se había ejecutado. Ahora `protocol.clean_cut()` corta por la
  primera `<action>` que no se cierra —contando aperturas contra cierres, para no tirar lo que venía
  detrás de un bloque completo—, el `loop` enseña la prosa que sí alcanzó a salir y, si no queda
  nada, suelta el aviso: «El modelo se quedó a mitad de la orden y no se ejecutó nada. Pide una
  sola cosa cada vez (primero el plan, luego un archivo) para que le dé tiempo a terminar.». El
  control del duplicado sigue haciendo falta: el motor local añade su propio
  `*[Respuesta detenida por el usuario]*` (`core/llm/embedded_engine.py`) y sin él el usuario lee
  dos avisos del mismo corte. Once tests nuevos (cuatro en `tests/test_agent_loop.py`, siete casos
  de `protocol.clean_cut` en `tests/test_multi_actions.py`) contra ocho mutaciones
  (`nova_corte_markup_155.py`: dejar de cortar, cortar siempre en la primera apertura, perder
  `re.IGNORECASE`, saltarse `clean_final`, mostrar el texto crudo, quedarse sin aviso, duplicarlo y
  quitar el aviso del reloj). Sobrevivió una: cortar siempre en la **primera** apertura borraba
  también la prosa que el modelo escribió *después* de un bloque completo, y ningún caso lo medía
  porque los dos bloques de prueba terminaban en vacío igual. El caso que sí distingue
  (`<action>…</action>ya está.` + una orden truncada) está ahora escrito y **8/8 muertas**, código
  de salida 0.
- **El transporte HTTP de MCP ya no se rinde a la primera.** Antes, un 502 del servidor, un corte
  de conexión o un `Mcp-Session-Id` caducado tiraban la llamada y el turno entero, mientras el
  backend de nube sí reintentaba desde la tarea #145. Ahora `initialize`, `tools/list`, `prompts/*`
  y `resources/*` vuelven hasta tres veces con 0,2 s y 0,4 s de espera y **dentro del mismo
  `timeout_sec`**; `tools/call` no se reenvía jamás porque repetir una orden remota podría ejecutar
  dos veces el mismo comando, salvo tras un 404 (el servidor cerró la sesión antes de correr nada):
  se hace `initialize` otra vez, se toma la cabecera nueva y se repite una sola vez, con tope de
  tres rondas para no loopear contra un servidor que borra todas las sesiones. Once tests nuevos
  sobre el servidor HTTP falso (corte y recuperación, orden que no se repite, sesión caducada,
  tope de intentos, espera entre intentos, reloj compartido, tope de re-presentaciones y cuatro de
  `Retry-After`) y **12/12 mutaciones muertas**, código de salida 0. La quinta mutación —dar a cada
  intento el reloj completo declarado en vez del restante— sobrevivió a la primera versión del test:
  el guardia del bucle cortaba igual cuando no quedaba presupuesto, así que hacía falta un fallo
  *lento* que consumiera parte del reloj y un servidor que tardara más que el restante pero menos que
  el declarado. Mutación que sobrevive = promesa sin cubrir; se escribió el test, no se aflojó la
  mutación.
- **Un servidor MCP que pide pausa manda su número, hasta donde quepa.** La tarea #145 ya acataba
  `Retry-After` en el backend de nube y el transporte HTTP de MCP no: un 429 de un servidor con límite
  de golpe se reintentaba a los 0,2 s, cuando el propio servidor había dicho «vuelve en 30». Ahora
  `MCPTransitorio` carga el número leído de la cabecera y `_request` lo usa en lugar de su backoff;
  si el número no cabe en el `timeout_sec` restante **no se duerme a la fuerza**, se corta y el error
  dice cuánto pidió y cuánto quedaba —dormir una hora pedida por un servidor sería tragarse el turno
  en silencio—. Una cabecera ilegible (`Retry-After: el martes que viene`, una fecha HTTP que exigiría
  el reloj del servidor) o negativa vuelve al backoff propio: adivinar horarios ajenos no es reintentar.
  Tres de las doce mutaciones caen aquí: ignorar el número del servidor, dormirlo aunque desborde el
  reloj y tratar un negativo como orden de no esperar nada.
- **`--serve` aprobaba por la consola, o sea: nunca.** Al armar el `Orchestrator` desde la CLI se
  elegía el callback con `deny_all if args.json and not tty else confirm`, y `--serve` caía en
  `confirm`, que lee `input()` de una terminal que no mira nadie. Sin consola eso es un `ValueError`
  o un EOF que el bucle traga en silencio y lo apunta como un «no»; a la segunda negativa el turno
  muere como `denied`. Ningún cliente HTTP podía aprobar una acción, así que el modo servidor escribía
  archivos sólo por accidente. Ahora `pick_approver(args)` devuelve `None` cuando se pidió `--serve`
  (con eso el bucle difiere el turno y el cliente responde en `POST /approve {approval_id, approved,
  remember}`), `deny_all` en JSON sin terminal y `confirm` en una terminal de verdad. Cuatro tests en
  `tests/test_serve_approvals.py`, uno de ellos lanzando `nova.main()` de verdad y mirando el callback
  que llega al `Orchestrator`. La batería de cuatro mutaciones está pendiente: el equipo está ocupado
  con los entrenamientos de él y una batería no se solapa con nada.
- **Sobrescribir sin leer dejó de ser posible.** Claude Code y Codex se niegan a escribir un
  archivo existente que el modelo no leyó en la conversación; Fathom lo sobrescribía a ciegas aunque
  su propio aviso de lectura cortada ya dijera «no reescribas el archivo sin haberlo leído
  completo». El registro de herramientas lleva ahora un conjunto de rutas por conversación: lo
  llenan la lectura completa (`offset` 0 y sin truncar), la edición que acertó el bloque y la
  escritura que hizo el propio Fathom; `write_file` sobre un existente con contenido rechaza la
  acción y devuelve el remedio. Un `.env` leído enmascarado no entra —el contenido jamás llegó al
  modelo, así que no puede reescribirlo— y el remedio que se le ofrece es `set_env_var`. Al
  rebobinar, `rewind_checkpoint` llama a `forget_reads` porque el disco volvió a un estado que el
  modelo no vio. Doce tests en `tests/test_read_before_write.py`, más los cuatro sitios que
  asumían la sobrescritura ciega (`test_secret_write_requires_approval`, el bucle de
  `test_p0_features` y dos guiones de los evals: `edit_fallback_write` en `evals/tasks.jsonl` y
  `rewind_archivo_y_charla` en `evals/flows.jsonl`, que escribían sobre un archivo del `setup`
  que el modelo nunca leía), y **10/10 mutaciones muertas** (el guardado quitado, contar una
  lectura cortada, contar sólo el final, no marcar lo escrito por `write_file` ni por `edit_file`,
  bloquear el archivo vacío, compartir lecturas entre conversaciones, `forget_reads` que no olvida
  y un rebobinado que no avisa al registro), código de salida 0.
- **El guardado es para `write_file`, no para `edit_file`, y es a propósito.** Claude Code exige
  la lectura antes de *ambas*, pero su Edit falla igual que el `apply_patch` de Codex si el
  bloque literal no está: no puede destruir a ciegas porque el objetivo tiene que casar palabra
  por palabra. Fathom copia esa frontera —el riesgo real de sobrescribir sin leer es el
  reemplazo completo del archivo— y por eso `edit_file` sigue dejando escribir su bloque sin
  lectura previa, aunque sí anota el archivo como leído. Bajar la guardia al `edit_file` le
  costaría a los modelos pequeños un paso de lectura extra en la tarea que justamente van a
  fallar por torpeza, no por desconocimiento del disco.
- **El idioma de la tubería dejó de depender del modo del padre.** `core/security/runner.py`
  lanzaba a los hijos con `text=True, errors="replace"` sin `encoding`: la codificación la elegía
  `locale.getpreferredencoding()` del proceso que llama, así que un hook que imprime UTF-8 —el
  idioma del JSON de hooks— salía como `decisi?n firme` en esta máquina, y correr la suite con
  `-X utf8` rompía al revés al comando que imprime cp1252 (pasó de verdad: puso rojo
  `test_pre_compact_context_reaches_the_stored_summary` sin que nadie tocara Fathom). Ahora
  `_execute` trabaja en bytes: el stdin va en UTF-8 (y el hijo de Python recibe
  `PYTHONIOENCODING=utf-8` para que ese contrato se pueda leer), la salida se decodifica como
  UTF-8 estricto y sólo si esos bytes no son UTF-8 válido cae al codepage de la consola con
  `errors="replace"`. Ocho tests en `tests/test_runner_encoding.py`, incluyendo el caso real por
  PowerShell y uno que compara el mismo hijo con y sin `-X utf8` en el padre; la suite de hooks
  pasa en los dos modos. Queda fuera a propósito: la lectura incremental de los shells en segundo
  plano (`core/tools/shells.py`) sigue decodificando con el locale, porque meter un decodificador
  por partes en ese hilo es exactamente la clase de cambio que ya tumbó al cliente LSP (#141).
  La batería de cinco mutaciones ya está corrida (`nova_runner_encoding_mutaciones.py`): invertir
  el orden UTF-8/locale tumba cuatro tests, quitar `errors="replace"` uno, escribir el stdin en
  el locale del padre dos, soltar `PYTHONIOENCODING` uno y descartar `stderr` uno; las cinco
  rompieron y el fuente volvió a su sha256 de partida en cada iteración.
- **Las promesas del documento ya tienen mordiente donde no lo tenía.** La auditoría de esta
  pasada buscó, frase por frase, qué promesa no rompía nada si se rompía el código. Siete quedaban
  desnudas y ahora están cubiertas, y las nueve mutaciones que lo comprueban rompieron su test
  (seis de `nova_mordiente_promesas_153.py` y tres de `nova_mordiente_env_153.py`):
  **entorno de los hijos** —`tests/test_adversarial.py` lanza tres hijos reales (`run_argv`,
  `run_command` y un shell en segundo plano) y les pide la lista de sus variables: con
  `NOVA_TEST_TOKEN`/`GITHUB_TOKEN`/`AWS_SECRET_ACCESS_KEY` plantadas en el padre no deben llegarle
  y `PATH` sí; antes sólo se probaba `_scrubbed_env()` sobre un diccionario, así que heredar todo
  el entorno no rompía nada;
  **código de salida de `--json`** —`tests/test_cli_json_codes.py` recorre diez banderas
  (`--undo`, `--checkpoints`, `--rewind`, `--diff`, `--shells`, `--matar-shell`, `--recordar`,
  `--init`, `--context`, `--compact`) y exige 0 con `status: success` y 1 con `status: error`; con
  `render_json` devolviendo 0 siempre se caen once;
  **`autocompact_folds`** —además del techo ya probado, `0` y `-3` quedan en 0 y `0` apaga los
  pliegues de verdad (el turno termina sin `[RESUMEN PREVIO]`); el documento decía «1-4» y el
  código admitía 0: ahora los tres sitios dicen 0-4;
  **tope del aviso dirigido** —los 12 000 caracteres de `steer_active` se miden entregando 30 000 y
  viendo llegar un cuerpo recrecido con la marca de recorte, cabecera y cola intactas;
  **presupuesto común de las menciones** —los 10 000 caracteres de `MAX_TOTAL_CHARS` se comprueban
  con tres ficheros de 5 000: entran dos y el tercero se queda literal;
  **candado del turno HTTP** —dos `POST /chat` simultáneos: el contador de solape tiene que marcar
  1, y quita el `with self.lock` del handler y marca 2;
  **`!` en las plantillas** —el loader no ejecuta shell a propósito y el test lo exige por dos
  vías: el `!whoami` sigue literal en el prompt y el fuente del módulo no contiene ninguna puerta
  (`subprocess`, `run_command`, `os.system`, `Popen`, `exec(`).
  Dos hallazgos del sondeo eran falsos: el `render_json` descartado de `fathom.py:656` sí devuelve
  su código (la rama de `--carpeta` inválida termina en `return 2`, probado ya en
  `tests/test_project_folder.py`) y el alias implícito `www.` de `host_allowed` ya tenía test; lo
  que faltaba era la frase en `docs/POLICY.md` §5, que ahora dice que `example.com` autoriza
  `www.example.com` pero no `cdn.example.com`.
- **#150 dejó de ser una promesa de cableado y es un viaje completo.** `tests/test_serve_approvals.py`
  monta el orquestador real —bucle real, servidor real, `permission_mode: strict` y
  `approval_callback` nulo, que es lo que produce `--serve`— sobre una carpeta temporal con las
  sesiones, la memoria, las trazas y los snapshots redirigidos: `POST /chat` contesta
  `needs_approval` con su `preview`, `nota.txt` aún no existe, y `POST /approve` con esa cadena
  escribe el archivo en disco; un `approval_id` inventado no mueve nada. Dos mutaciones le dan
  mordiente (`nova_serve_aprobaciones_150.py`): borrar la rama de aparcamiento del bucle y forzar
  `approved=False` en la ruta rompen un test cada una, y el fuente vuelve a su sha256.
- **La guardia de leer antes de escribir (#151) se llevaba por delante un guion de evals y la gate
  lo pilló.** `tests/test_eval_flows.py::test_the_flow_harness_keeps_the_repo_outside_its_workspace`
  escribía `nota.txt` —que el `setup` deja con contenido— sin haberlo leído: con la guardia puesta
  el `write_file` responde `error`, el turno cierra en `incomplete_task` porque ninguna escritura se
  completó y el flujo se ponía rojo sin que nadie tocara el arnés. El guion ya hace un `read_file`
  antes del `write_file`, que es justo lo que hace un modelo de verdad y lo que la propia promesa
  manda. Lección para los guiones fijos: donde el arnés devuelve un `error` recuperable, un transcript
  que no puede reaccionar necesita llevar el paso extra escrito.
- **Baterías corridas y gate completa verde.** Las cinco mutaciones de #152
  (`nova_runner_encoding_mutaciones.py`: invertir el orden UTF-8/locale, quitar `errors="replace"`,
  escribir el stdin del hook en el locale, soltar `PYTHONIOENCODING` y descartar `stderr`), las dos
  del rescate por corte de #147 (`nova_rescate_corte_147.py`) y las ocho del aviso limpio de #155
  (`nova_corte_markup_155.py`) rompieron su test y restauraron el fuente byte a byte. La de #155
  además estrenó `preflight()`: si al arrancar encuentra la cadena nueva de una mutación dentro y
  la vieja fuera, es que una corrida anterior se paró a media mutación —revertir esos bytes y
  avisar en el diario antes de medir nada, porque una batería abortada deja el repo rojo sin que
  nadie lo haya tocado. La gate de esta pasada: `ruff` y `compileall` limpios, **1230 tests pasan y 3
  se saltan en 166 s**, y `evals/run_evals.py` cierra pass@1 al 100 % con 13/13 tareas de herramienta,
  6/6 inyecciones y 15/15 flujos multi-turno. El recuento del README ya no dice 1137.
- **La batería de MCP empezó con cuatro promesas sin test.** `nova_mcp_retry_mutaciones.py` mutó
  doce cosas del reintento de `core/mcp/client.py` (matar el reintento de los métodos repetibles,
  reintentar también una `tools/call`, dejar de renovar la sesión tras un 404, presentarse sin
  limpiar el id, quitar el backoff, tragar el tope del reloj, dormir cero en vez del `Retry-After`,
  pasarse del presupuesto y los cuatro de abajo). Ocho rompieron su test; **sobrevivieron cuatro**:
  que un 500 esté en la lista de códigos reintentables, que un timeout de transporte se clasifique
  como transitorio, que un corte de conexión (`URLError`) se reintente hasta el tope y que un
  certificado roto se explique como certificado en vez de reintentarse. Esos cuatro casos ya están
  en `tests/test_mcp_http.py` (el de `URLError` y el del certificado con un `_opener` de juguete que
  nunca llega al servidor, para que la prueba sea del clasificación y no del servidor simulado) y la
  batería quedó 12/12 ROMPIO con el fuente restaurado. Lección: la lista de códigos y los tipos de
  error son justo lo que un test de «503 y Retry-After» no toca.
- **El registro viejo de #145 mentía por un ancla sin CRLF y la batería nueva lo arregló.**
  `nova_retry_mutaciones.log` anotaba «T18 VIVA» y «T19 ANCLA NO ENCONTRADA», y las dos cosas eran
  del arañón, no del arnés: `core/llm/api_client.py` está en CRLF y el ancla de T19 llevaba un
  `\n` por dentro (`if status == 429:` + la línea de `_retry_after_seconds`) que nunca se convirtió,
  así que esa mutación no llegó a correrse jamás; T18 comparaba `intentos > 1` con `intentos > 0`
  sobre un mensaje que ningún test miraba. Con las anclas adaptadas (`_aje` convierte también los
  saltos internos) la batería `nova_api_retry_429_145.py` quedó 3/3 ROMPIO: quitar la espera del 429,
  hablar de intentos que no se gastaron y perder la cuenta `_nova_intentos` rompen 1, 1 y 2 tests, y
  la base sin mutar cierra 20 passed. Lección: un «VIVA» o un «ancla no encontrada» en un log es
  primero un defecto de la batería; hay que comprobar el recuento del ancla en el formato real del
  archivo antes de dar por buena cualquier veredicto.
- **Una batería de mutaciones matada en segundo plano deja el fuente mutado.** La de TLS,
  interrumpida a mitad de M07, dejó `("certificate verify failed", "emisor")` colado al principio
  de `_MARCAS`: con eso «caducado» y «nombre» respondían con el aviso del emisor y tres tests se
  pusieron rojos sin que nadie tocara nada. Lección operativa: las baterías se corren en primer
  plano, y antes de dar crédito a un fallo se compara el archivo contra las anclas (hash estable
  durante tres segundos, recuento de cada marca).

### 4.1 Auditoria de punta a punta con un modelo real (2026-11-05)

Los tests y las evals son señales indirectas: un guion scripted prueba el arnés, no que un modelo
de verdad lo use. Esta pasada cerró la cuenta con una corrida real (`nova_auditoria_final.py`, en el
scratch, con `ventas.csv` sembrado con filas sucias a propósito y el backend `groq` de verdad):

- **Turno A, de prompt a artefacto:** el modelo pidió `list_directory`, `read_file`, `write_file`,
  `run_command` y, ya con el comando ejecutado, un segundo `read_file` antes de cerrar. El arnés
  corrió `python resumen.py` dentro de la cárcel de recursos y `resumen.json` quedó en disco con los
  cuatro totales exactos (norte 125, sur 75, este 40, oeste 4) y el texto de cierre dijo **244.0**,
  que es lo que da releer el CSV y descartar lo basura. Quien verifica es el script, no el modelo:
  los números se recalculan por fuera y se comparan.
- **Turno B, continuidad real:** «escribe la región ganadora en top.txt usando resumen.json, no
  vuelvas a leer el CSV». Lo escribió y no tocó el CSV; el disco dice `norte / 125.0`.
- **Rebobinado verificado en disco, no en el ledger:** con dos checkpoints en la sesión, rebobinar el
  último con `scope=code` borró `top.txt` y dejó `resumen.py` y `resumen.json` intactos. Es la
  promesa de Claude Code/Codex probada con archivos de verdad.
- **Dos fallos del propio sondeo, que también dicen cosas del arnés.** La primera corrida terminó
  `stop: denied` en los dos turnos porque el callback de aprobación buscaba rutas mirando *todo* el
  texto de los argumentos, y los dos puntos de un diccionario Python o de un `print` se leerían como
  camino absoluto: el callback solo debe juzgar `path`/`file`/`patch`/`command`. La segunda filtró al
  repo: `Orchestrator` construye el bucle con su propia referencia a `checkpoints` y `memory`, así que
  cambiar solo `orchestrator.checkpoints` deja la captura de snapshots y las unidades de memoria
  escribiendo en `data/` de Fathom. `evals/run_evals.py` ya apunta los cuatro (`orchestrator.*` y
  `orchestrator.loop.*`); quien escriba un sondeo nuevo tiene que hacer lo mismo, y la limpieza quedó
  probada: 91 unidades de memoria y las tres sesiones de checkpoints de siempre, ninguna entrada con
  «ventas.csv» ni «top.txt». Lección general: un sondeo aisladado se comprueba listando el `data/`
  del repo **después**, no dando por hecho que el `config.yaml` temporal basta.

## 5. Lo que NO se copia (y por qué)

- **Nube y marketplaces**: Fathom es local; cada proveedor añade claves y superficie.
- **Revisor automático por defecto**: en 4 GB duplica el tiempo por turno.
- **Paralelismo masivo**: la RAM manda; una ejecución + pestañas libres es el techo
  honesto de esta máquina.
- **Sandbox de kernel simulado**: o se implementa de verdad o se declara el límite.

La regla sigue siendo la misma: se copia el **arnés**, nunca se finge la capacidad
del modelo ni la del sistema operativo.
