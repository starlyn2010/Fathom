![Nova](docs/banner.svg)

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Backends](https://img.shields.io/badge/backends-Groq%20%7C%20Gemini%20%7C%20GGUF%20local-ff6b00.svg)](#configurar-el-modelo)
[![Stars](https://img.shields.io/github/stars/starlyn2010/NOVA-AI?style=flat-square)](https://github.com/starlyn2010/NOVA-AI/stargazers)

**Nova** es un arn├®s de agentes de IA **local-first** que corre en tu laptop: modelos GGUF locales o APIs gratis (Groq, Gemini). Permisos **deny-by-default**, aprobaciones humanas, memoria persistente, checkpoints con `--rewind` y presupuestos duros de pasos/tokens/tiempo. **MIT.**

## Empieza en 30 segundos

```bash
git clone https://github.com/starlyn2010/NOVA-AI.git
cd NOVA-AI
setup_nova.bat
```

1. Pega tu clave **gratis** en `.env`: [`NOVA_GROQ_API_KEY`](https://console.groq.com) o [`NOVA_GEMINI_API_KEY`](https://aistudio.google.com)
2. GUI: doble clic en `start.bat` ┬À CLI: `python nova.py "hola"` ┬À diagn├│stico: `python nova.py --doctor`
3. ┬┐Sin nube? Coloca tus `.gguf` en `models/` y pon `backend: llama_cpp` en `config.yaml`

> **Demo:** ![Nova en acci├│n](docs/demo.gif)

## Qu├® lo diferencia (por qu├® vale una estrella)

- **Seguridad de verdad**: `exec`, `write`, `network`, `agent` y `mcp` exigen aprobaci├│n humana; leer fuera del workspace se **deniega** y el agente no insiste ni se salta la denegaci├│n
- **Nunca inventa ├®xito**: si el modelo falla, el harness declara `error` / `incomplete` / `unverified_claim` y termina ÔÇö no fabrica respuestas
- **Barato**: 100% gratis con Groq/Gemini free tier, o 100% offline con GGUF (laptop de 4 GB)
- **Serio por dentro**: bucle ReAct real, subagentes con evidencia, cliente MCP, checkpoints con diff, auto-compact y evals bloqueantes en CI

## Estrellas

![Star History](https://star-history.com/#starlyn2010/NOVA-AI&Date)

---

# NOVA 3.2 ÔÇö Arn├®s ag├®ntico local que se adapta a tu hardware real

Agente local-first que ejecuta un bucle ReAct real (leer ÔåÆ actuar ÔåÆ observar ÔåÆ corregir) sobre
GGUF locales, con pol├¡tica de permisos determinista, aprobaciones humanas, presupuestos duros,
memoria persistente, subagentes con roles, cliente MCP y un banco de evals offline. Corre en una
laptop de 4 GB y sube de nivel solo cuando la m├íquina puede sostenerlo.

> **Estado honesto:** NOVA no supera a Claude Code en capacidad de modelo ÔÇö un 1.5B cuantizado no
> compite con un modelo frontera. Lo que s├¡ consigue es **paridad de arn├®s**: bucle de herramientas
> real, pol├¡tica deny-by-default, HITL de dos fases, presupuestos de pasos/tokens/tiempo, feedback
> de error tipado, verificaci├│n determinista de respuestas, MCP y evals bloqueantes en CI. Cuando
> el modelo falla, el arn├®s lo declara (`error`, `incomplete`, `unverified_claim`); nunca inventa
> una respuesta exitosa.

---

## Novedades 3.2

- **Cat├ílogo por velocidad real, no por RAM.** Cada modelo se punt├║a con
  `1.5 ├ù hilos ├ù GHz / par├ímetros` (AVX2) o `min(100, 50 ├ù VRAM / params)` con GPU. Se descarta
  el mito de "16 GB de RAM ÔåÆ 7B": un i5-7300U mueve un 7B a ~2.1 t/s y un 8B a ~2.0 t/s, aunque
  la RAM sobre. La recomendaci├│n es el modelo m├ís grande que mantiene **ÔëÑ5 t/s**.
- **MCP real** (`core/mcp/`): cliente JSON-RPC 2.0 sobre stdio, `initialize` ÔåÆ `tools/list` ÔåÆ
  `tools/call`, herramientas expuestas como `mcp__<servidor>__<tool>` y **aprobaci├│n humana
  obligatoria en cada llamada**. Los prompts del servidor (`prompts/list`/`prompts/get`) se usan
  como comandos `/mcp__<servidor>__<prompt>`. Desactivado por defecto en `config.yaml`.
- **Subagentes ├║tiles** (`core/agent/subagent.py`): roles `explorer`, `verifier` y `summarizer`,
  y devuelven `summary`, `evidence` (archivos realmente le├¡dos) y `confidence`, no solo texto.
- **Historial rebobinable con cara y ojos** (`core/security/checkpoints.py`): cada turno se
  registra con su prompt, cu├íntas l├¡neas movi├│ (`+N ÔêÆM`) y a cu├íntos mensajes vuelve la charla;
  `--diff <id>` y el bot├│n **Cambios** de la GUI ense├▒an el diff exacto antes de decidir, y
  `--rewind` rebobina c├│digo, charla o ambos ÔÇö incluidos los turnos que no tocaron ning├║n archivo.
- **`/compact` de verdad**: `--compact`, `/compact [N]`, `POST /sessions/<id>/compact` y el bot├│n
  **Compactar** resumen los turnos viejos con el modelo, guardan el bloque en la sesi├│n y dejan los
  ├║ltimos N mensajes. Si el modelo no responde se guarda un extracto literal etiquetado como tal.
- **Auto-compact a mitad de turno** (`agent.autocompact`): si el prompt llena la ventana, Nova dobla
  el principio del turno en un bloque `[RESUMEN PREVIO]` en vez de tirar los pasos ya hechos, que era
  lo que hac├¡a `fit()` y dejaba al modelo releyendo archivos o respondiendo otra cosa. El doble es
  determinista y gratis por defecto; `agent.autocompact_folds` lo topea y `agent.autocompact_model`
  pide el resumen al modelo cuando hay backend de nube.
- **Subagentes en lote**: `spawn_subagent` acepta `tasks` (hasta 4) y los hijos **se solapan solo
  con backend de nube** (`agent.max_parallel_subagents`); con motor local el tope es 1 porque el
  modelo tiene un ├║nico contexto. El consentimiento lista todas las tareas antes de lanzar nada.
- **Acciones en lote** (`agent.max_calls_per_step`, 1-4, defecto 3): si una respuesta del modelo
  pide varias herramientas que no dependen entre s├¡, **todas se ejecutan sin gastar otra
  generaci├│n** ÔÇöen un motor local la generaci├│n es lo m├ís caro del turno, no la herramienta. Cada
  llamada del lote pasa por las mismas puertas que si llegara sola (plan mode, pol├¡tica, hooks,
  aprobaci├│n, revisor, presupuesto) y se guarda en la transcripci├│n como su propio `<action>`
  can├│nico, as├¡ que nunca queda escrito un trabajo que no corri├│. Un bloque ilegible no tapa al
  siguiente, las llamadas repetidas se colapsan y, si una aprobaci├│n se queda esperando, `resume`
  drena el resto del lote. Con `1` se vuelve a la conducta antigua de una acci├│n por turno.
- **Las lecturas de un lote se solapan**: dentro de ese lote, las herramientas de solo lectura
  pura (`read_file`, `list_directory`, `glob`, `search_text`, `calculate_math`, `load_skill`,
  `fetch_url`, `search_web`) **comparten el momento de esperar**, as├¡ que cuatro p├íginas web
  tardan lo que tarda la m├ís lenta y no las cuatro seguidas (medido: 3,98 s en serie contra
  1,33 s solapadas). Es s├│lo el tiempo de espera: cada llamada sigue pasando sus puertas de
  una en una y en el orden que pidi├│ el modelo, las escrituras, los comandos, `lsp` y
  `run_diagnostics` nunca se solapan (levantan procesos y en 4 GB eso es memoria, no tiempo)
  y una lectura que no responde en 90 s se avisa en espa├▒ol y se deja atr├ís en vez de colgar
  el turno.
- **`/init` con lo que hay de verdad** (`core/context/bootstrap.py`): `--init`, `/init [-f]` y
  `POST /init` miden la carpeta y escriben `AGENTS.md` **sin pedirle nada al modelo** ÔÇölenguajes por
  extensi├│n, carpetas y solo los comandos que el proyecto declara en `pyproject.toml`, `package.json`
  con su gestor real, `Makefile`, `Cargo.toml`, `go.mod`, `pom.xml` o `compose.yaml`. Es lo que
  faltaba para arrancar un proyecto nuevo sin que un 1.5B se invente un `npm test` que no existe. Si
  ya hay `AGENTS.md` no lo toca, y el archivo entra entero en el presupuesto con el que se va a leer.
- **`search_text`**: b├║squeda por archivo/l├¡nea con l├¡mites y exclusi├│n de secretos, para que un
  modelo peque├▒o no tenga que leer archivos completos.
- **Menciones `@ruta`** en cualquier mensaje: el archivo entra etiquetado como contenido no
  confiable (m├íx. 3, con recorte visible y secretos excluidos), sin depender de que el modelo
  acierte los argumentos de una herramienta.
- **Navegaci├│n y diagn├│sticos sem├ínticos** (`lsp`, opt-in): hover, definici├│n, referencias,
  s├¡mbolos y errores del servidor de lenguaje (modelo pull o `publishDiagnostics`), con arranque
  perezoso, apagado a los 180 s y acceso solo dentro del workspace.
- **Cancelaci├│n de turno completa**: el bot├│n de la UI, `Ctrl+C` en la REPL y `POST /abort`
  detienen el turno entero, no solo los tokens: el bucle no ejecuta la siguiente herramienta y
  una aprobaci├│n pendiente se resuelve como cancelada. La ejecuci├│n termina con estado
  `cancelled` y un texto expl├¡cito, nunca con un ├®xito fingido.
- **Dirigir el turno sin detenerlo**: mientras Nova trabaja puedes escribir y pulsar Enter; el
  mensaje entra **en ese mismo turno**, justo despu├®s de la acci├│n que el modelo ya hab├¡a pedido,
  y se guarda en la conversaci├│n entre tu petici├│n y la respuesta. Vale `@archivo`, hasta 12 000
  caracteres y no vale comandos (`/compact`, `/proyecto`) porque cambiar├¡an el estado del arn├®s con
  el bucle a medias. `POST /steer` hace lo mismo por API y **Escape** sigue deteniendo, pero solo
  si la caja est├í vac├¡a. Sin turno en marcha lo dice en vez de guardarlo para el siguiente.
- **Revisor autom├ítico opt-in** (`policy.auto_review`): antes de ejecutar una acci├│n que escribe,
  ejecuta comandos o usa la red sin aprobaci├│n humana, una segunda generaci├│n corta debe responder
  `ALLOW`. Cualquier otra respuesta, un timeout, un fallo del backend o agotar `agent.max_reviews`
  bloquea la acci├│n, y dos bloqueos terminan el turno con `review_denied`. Apagado por defecto:
  duplica la latencia de esas acciones.
- **Im├ígenes en backends de visi├│n** (`--image`, bot├│n **Imagen** o arrastrar sobre la ventana, hasta 4):
  PNG/JPEG/WEBP/GIF de hasta 5 MB se validan en disco (extensi├│n y bytes m├ígicos deben coincidir)
  y viajan como `image_url` o `inline_data` solo en la primera generaci├│n; sin backend de visi├│n
  en la nube el harness las rechaza en vez de ignorarlas.
- **El compositor sugiere mientras escribes**: `/` al principio de l├¡nea despliega los comandos que
  el motor de verdad entiende ese d├¡a (los de `.nova/commands/`, los prompts MCP y `help`); `@` dentro
  de cualquier palabra busca archivos con las mismas reglas que la herramienta `glob`, as├¡ que no
  aparecen `venv/`, `node_modules/` ni secretos del proyecto. Flechas y `Tab` recorren y completan,
  `Enter` completa y ÔÇösi lo escrito ya es exactoÔÇö env├¡a, `Escape` cierra el desplegable antes de
  plantearse detener el turno. Completar solo toca el fragmento bajo el cursor: el resto de la frase
  se queda donde estaba. Nunca ofrece comandos que s├│lo entiende la REPL.
- **Perfil de CPU expl├¡cito**: `--doctor` muestra n├║cleos/hilos, MHz, AVX2, clase de CPU, t/s
  estimados y el veredicto `fluido` / `usable` / `lento` / `no recomendado` / `no cabe` de cada modelo.
- **Diagn├│stico de instalaci├│n**: el mismo `--doctor` revisa Python, dependencias, almac├®n de
  certificados, backend, GGUF o modelo de API, credencial, workspace, sesiones, hooks, LSP, MCP y
  disco sin cargar el modelo ni llamar a la red; `[fail]` devuelve c├│digo 1 y el informe tambi├®n
  est├í en `GET /doctor`.
- **Los fallos que se arreglan solos se reintentan**: si el proveedor de nube devuelve `503`,
  se corta la conexi├│n o el plan gratuito pide pausa, Nova espera con backoff creciente (2 s,
  4 s, tope de 20 s y 60 s de presupuesto por petici├│n) y lo vuelve a intentar hasta tres veces
  antes de rendirse; si el proveedor dice `Retry-After`, manda su n├║mero. Lo contrario de un
  descuido es una pol├¡tica: clave rechazada, modelo inexistente, petici├│n inv├ílida y
  certificado roto son errores de configuraci├│n y se reportan a la primera, porque un segundo
  intento solo retrasa el mismo mensaje. El fallo final dice cu├íntos intentos se gastaron y
  ning├║n reintento se salta el presupuesto de tokens por minuto.
- **Un corte a mitad de respuesta no tira el trabajo**: con un modelo local lento el reloj gana
  m├ís de una vez, y antes eso significaba que el turno entero se guardaba como texto sin ejecutar
  y en pantalla quedaban `<action>` a la vista. Ahora Nova lee lo que el modelo ya termin├│ de
  escribir y ejecuta esas acciones ÔÇöla que qued├│ a medias se ignora, porque un JSON roto no se
  inventaÔÇö; el aviso del corte sigue llegando al mensaje final, y en la traza queda cu├íntas se
  salvaron. Y si el reloj pilla al modelo dentro de la *primera* orden, cuando no hay nada que
  rescatar, ya no se ve ni media etiqueta: Nova dice en espa├▒ol que se qued├│ a mitad y que no se
  ejecut├│ nada, guardando lo que el modelo alcanz├│ a escribir antes. Parar con el bot├│n sigue
  siendo una orden: ah├¡ no se ejecuta nada.
- **Los LFM3 se pueden usar hoy**: la rueda de Python `llama-cpp-python` se queda en 0.3.36 y no
  conoce esa arquitectura, as├¡ que Nova no finge que la carga y no descarga un modelo que despu├®s
  no arrancar├¡a. La salida real es el `llama-server` de llama.cpp (v0.9.0 ya trae LFM3): se levanta
  con el GGUF y Nova le habla por `http://127.0.0.1:8080/v1` como a cualquier servidor compatible
  con OpenAI. Como es tu propio equipo, **no pide clave** ÔÇöno hay que inventar un texto falso para
  `.env`ÔÇö, no manda `Authorization`, y tampoco se autoimpone el ritmo de 4 s ni los 60 s de timeout
  que la nube necesita: un modelo local va despacio a prop├│sito y una respuesta larga pasa de 60 s.
  Un `http://` hacia otra m├íquina del barrio sigue rechaz├índose y un proveedor de nube sigue
  exigiendo su clave a la primera. La receta, arriba, en ┬½Cat├ílogo oficial┬╗.
- **HTTPS explicado en cristiano**: cuando el fallo es de certificados ÔÇöun proxy de empresa, un
  antivirus que mira el tr├ífico, un almac├®n de CA vac├¡oÔÇö Nova dice qu├® certificado falla y qu├®
  tocar (`SSL_CERT_FILE`, `certifi`, la hora del reloj) en lugar de escupir `_ssl.c:1002`. Vale
  para la web, la b├║squeda, los backends de nube y MCP; ninguna pista propone quitar la
  comprobaci├│n del certificado. Y el consejo se ajusta a lo que hay: si Nova ya carga sus
  autoridades no te manda reinstalar `certifi` (aqu├¡ son 33 del sistema y 136 del paquete y aun
  as├¡ GitHub falla), y en vez de adivinar qui├®n firm├│ te dice d├│nde leerlo ÔÇöel candado del
  navegador, campo ┬½Emitido por┬╗ÔÇö. No lo lee ├®l mismo: averiguarlo exigir├¡a una conexi├│n sin
  comprobar, y Nova no abre ni una para diagnosticar.
- **Reglas de permiso por objeto real**: una regla `npm run * -> allow` autorizaba tambi├®n el
  `curl http://169.254.169.254/latest/meta-data/` que el modelo encadenara detr├ís. Ahora cada tramo
  de `&&`/`||`/`;`/`|`/`&`/salto de l├¡nea, cada `$(...)` y el payload de `cmd /c "..."` se juzgan
  aparte, y `allow` solo cubre el comando si cubre **todas** las piezas. Lo mismo con las acciones
  que alcanzan varios objetivos: `apply_patch` se mide en **cada archivo** del parche (antes se
  comparaba contra el texto volcado, as├¡ que `*api*->allow` dejaba escribir fuera del workspace por
  mencionar `api` en una l├¡nea), `spawn_subagent` en **cada tarea** del lote, `fetch_url` en la URL y
  su host, `set_env_var` en el nombre y `glob`/`lsp` en su ruta. Y para que eso valga, el parche lo
  leen igual la pol├¡tica y el disco: un `\r` suelto ya no esconde un segundo archivo fuera de la
  regla (`apply_patch:src/*->allow` autorizaba `src/a.py` **y** `secreto.py` sin preguntar).
- **El hijo de solo lectura no escribe ni por alias**: el muro del subagente delegado y el del modo
  plan se definen una vez (`MUTATING_TOOLS`) y se miden por nombre can├│nico. Antes el hijo filtraba
  por literales y le faltaban `apply_patch`, `create_directory` y `set_env_var`, as├¡ que
  `{"tool":"write"}` le escrib├¡a en el workspace y `{"tool":"shell"}` le lanzaba PowerShell ÔÇö sin
  aprobaci├│n posible, porque el hijo no tiene bot├│n de "s├¡". El cat├ílogo que se le anuncia tampoco
  ofrece lo que va a negar.
- **Un turno de `apply_patch` se rebobina**: el checkpoint copia **cada archivo del parche** con el
  mismo parser que la pol├¡tica y el ejecutor, as├¡ que al volver atr├ís el `Update` recupera sus bytes,
  el `Delete` vuelve a existir y el `Add` se borra. Antes `WRITE_TOOLS` solo nombraba
  `write_file`/`edit_file`: el turno se listaba como ┬½no toc├│ archivos┬╗, el diff sal├¡a vac├¡o y el
  rebobinado dejaba el parche puesto. Un `run_command` sigue sin promesa de rebobinado ÔÇö Nova no
  puede leer por adelantado lo que un comando toca.
- **La bater├¡a de evals no ensucia tu historial**: `python evals/run_evals.py` (el paso bloqueante de
  CI) redirige trazas, auditor├¡a, memoria, sesiones y snapshots a un directorio temporal; cada
  corrida dejaba ~15 KB de trazas falsas y ~1.3 KB de auditor├¡a en `logs/` y reescrib├¡a
  `data/memory.json`. Un test congela el hash de cada archivo de `data/`, `logs/` y `.nova/`
  alrededor de la bater├¡a entera.
- **Versi├│n 3.2.0**, icono propio y acceso directo de escritorio actualizado.

## Qu├® le robamos a los 10 mejores arneses

| Arn├®s | Mecanismo que aporta | Qu├® adopt├│ NOVA |
|---|---|---|
| **Claude Code** | Permisos por herramienta, HITL, `CLAUDE.md`, subagentes, hooks, skills | Pol├¡tica por capability, aprobaci├│n de dos fases con TTL, `CLAUDE.md`, subagente read-only con roles, auditor├¡a |
| **Codex CLI** | Sandbox de ejecuci├│n, diffs at├│micos, `AGENTS.md`, modo aprobaci├│n estricto, `auto_review`, `--image` | Escritura at├│mica + validaci├│n de sintaxis, `AGENTS.md`, allowlist de comandos de lectura, revisor autom├ítico opt-in, `--image` (visi├│n en la nube) |
| **OpenCode** | Multi-proveedor, TUI, sesiones reanudables, plugins por eventos | Backend intercambiable llama.cpp/Ollama, sesiones con historial din├ímico; plugins en hoja de ruta |
| **Qoder** | Contexto de repo, Repo Wiki, plan mode, manager de agentes | RAG TF-IDF con presupuesto, subagentes bajo demanda, perfiles de hardware en UI |
| **Antigravity** | Agentes paralelos con artefactos verificables, navegador | Verificaci├│n forzada, artefactos = resultado tipado (`status`, `steps`, `evidence`), navegador en hoja de ruta |
| **Goose** | Extensiones/MCP, recetas, ejecuci├│n local | **Cliente MCP**, registro de herramientas con esquemas JSON, configuraci├│n declarativa YAML |
| **Pi** | Prompts m├¡nimos, herramientas simples y predecibles | `AGENTS.md` y cat├ílogo acotado (8 herramientas + MCP + subagente) |
| **Hermes Agent** | Memoria persistente, auto-skills, ejecuci├│n de largo plazo | Memoria TF-IDF persistente y consolidaci├│n por turnos; auto-skills en hoja de ruta |
| **OpenHands** | Sandbox de contenedor, delegaci├│n, trayectoria reproducible | Trazas JSONL reproducibles y runner con timeout; sandbox de kernel en hoja de ruta |
| **DeepSeek Harness** | Auditor├¡a append-only, bucle de plugins, errores tipados | Auditor├¡a append-only con redacci├│n, errores tipados que el modelo puede corregir |

Nadie hereda capacidades de modelo: lo que se copia es el **arn├®s** (permisos, contexto,
presupuestos, verificaci├│n, observabilidad), que es exactamente lo que hace ├║til a un 1.5B.

## Por qu├® un 8B va lento aunque tengas 16 GB

La RAM decide si el modelo **cabe**; la CPU decide si **avanza**. En inferencia GGUF el cuello de
botella sin GPU es el ancho de banda de memoria y la potencia de los n├║cleos:

| CPU | Modelo | t/s estimados | Sensaci├│n |
|---|---|---|---|
| i5-7300U (2C/4T, 2.7 GHz, AVX2) | Qwen2.5-Coder 1.5B | ~10.8 | fluido |
| i5-7300U | Qwen2.5-Coder 3B | ~5.2 | usable |
| i5-7300U | Qwen3 4B | ~4.1 | lento (Ôëê lo que mediste) |
| i5-7300U | Qwen2.5-Coder 7B | ~2.1 | lento |
| i5-7300U | Qwen3 8B | ~2.0 | lento (Ôëê lo que mediste) |
| Desktop 8 hilos 3.6 GHz | Qwen2.5-Coder 3B | ~13.9 | fluido |
| Desktop 8 hilos 3.6 GHz | Qwen2.5-Coder 7B | ~5.7 | usable |

Por eso el mismo binario recomienda 3B en el i5 y 7B en un desktop r├ípido. La f├│rmula es una
estimaci├│n calibrada, no una promesa: mide con tu prompt real y ajusta.

### RAM: 4 u 8 GB, no tallas intermedias

Los tiers se alinean con lo que realmente se vende y con lo que el SO reporta tras reservar
memoria para v├¡deo y kernel:

| Tier | RAM real | Lo que el SO suele reportar | Contexto | RAG | Pasos | Subagentes |
|---|---|---|---|---|---|---|
| `micro` | 4 GB | ~3.5ÔÇô4.5 GB | 1024 | 150 | 5 | No |
| `lite` | 8 GB | ~7ÔÇô8.5 GB | 2048 | 400 | 6 | No |
| `balanced` | 16 GB | ~15ÔÇô16.5 GB | 4096 | 900 | 8 | S├¡ (3 pasos) |
| `power` | 32 GB | ~31ÔÇô32.5 GB | 8192 | 1800 | 10 | S├¡ (4 pasos) |
| `workstation` | >32.5 GB o GPU | ÔÇö | 16384 | 3500 | 12 | S├¡ (5 pasos) |

El perfil 4 GB es el **piso**, no un caso especial. Hilos = `min(heur├¡stica del tier, l├│gicosÔêÆ1)`.
Con GPU NVIDIA de ÔëÑ3.5 GB VRAM se descargan todas las capas (`n_gpu_layers=-1`) y se sube el batch.

```bash
python nova.py --doctor     # 13 chequeos: instalaci├│n, hardware, CPU, t/s, c├írcel del SO, veredicto y MCP
/perfil                     # dentro del REPL
```

## Cat├ílogo oficial (descarga desde el repo oficial)

| Modelo | Arquitectura | Tama├▒o | RAM | t/s en i5-7300U | Veredicto | Licencia | Tier m├¡nimo |
|---|---|---|---|---|---|---|---|
| Qwen2.5-Coder 0.5B (Q4_K_M) | `qwen2` | 398 MB | 0.8 GB | ~32.5 | fluido | Apache-2.0 | micro |
| Qwen2.5-Coder 1.5B (Q4_K_M) | `qwen2` | 986 MB | 1.5 GB | ~10.8 | fluido | Apache-2.0 | lite |
| LFM2.5 1.2B (Q4_K_M) | `lfm2` | 697 MB | 1.3 GB | ~13.5 | fluido | LFM 1.0 | lite |
| LFM2.5 2.6B (Q4_0) | `lfm2` | 1.5 GB | 2.4 GB | ~6.2 | usable | LFM 1.0 | lite |
| LFM3 1.7B (Q4_K_M) | `lfm3` | 1.1 GB | 1.8 GB | ~9.6 | fluido | LFM 1.0 | lite┬╣ |
| **Qwen2.5-Coder 3B (Q4_K_M)** | `qwen2` | 2.0 GB | 2.6 GB | ~5.2 | usable | Apache-2.0 | lite |
| Gemma 3 1B (QAT Q4_0) | `gemma3` | 958 MB | 1.4 GB | ~16.3 | fluido | Gemma (gated) | lite |
| Qwen3 4B (Q4_K_M) | `qwen3` | 2.4 GB | 3.2 GB | ~4.1 | lento | Apache-2.0 | lite |
| Qwen3 1.7B (Q8_0) | `qwen3` | 1.8 GB | 2.4 GB | ~9.6 | fluido | Apache-2.0 | balanced |
| Qwen2.5-Coder 7B (Q4_K_M) | `qwen2` | 4.7 GB | 6.2 GB | ~2.1 | lento | Apache-2.0 | balanced |
| Qwen3 8B (Q4_K_M) | `qwen3` | 5.0 GB | 6.8 GB | ~2.0 | no recomendado | Apache-2.0 | power |

- **Descarga**: la UI usa la URL `resolve/main` del repo oficial; los modelos gated (Gemma)
  requieren aceptar la licencia y exportar `HF_TOKEN`.
- **Compatibilidad de motor**: antes de ofrecer una descarga, NOVA comprueba que el binario
  nativo de `llama-cpp-python` conozca la arquitectura. LFM3 necesita llama.cpp **b11960+**;
  el motor incluido (0.3.36, la ├║ltima rueda que existe en PyPI) todav├¡a no la trae, as├¡ que
  aparece como *Motor no compatible* y no se descarga un modelo que despu├®s no cargar├¡a.
  LFM2.5 1.2B/2.6B s├¡ se ejecutan hoy.
- **LFM3 se saca igual, sin tocar Python**: el `llama-server` de llama.cpp s├¡ conoce la
  arquitectura desde b11960 (la v0.9.0 la trae). Tres pasos, y Nova habla con ├®l como con
  cualquier servidor compatible con OpenAI:

  1. Descarga el `.zip` de Windows de llama.cpp (`llama-<versi├│n>-bin-win-cpu-x64.zip`, o el
     `-vulkan-` si tu gr├ífica ayuda) y descompr├¡melo, por ejemplo en `C:\llama.cpp\bin`.
     Ese `.zip` est├í en GitHub, y **GitHub no pasa por HTTPS en este equipo**: el firewall de la
     casa (un Fortinet) re-firma ese dominio y ni el almac├®n de Windows ni `certifi` conf├¡an en
     esa firma, mientras HuggingFace, Groq, Google y Anthropic salen con su firma de siempre.
     No es un fallo de Nova: baja el `.zip` con tu navegador, que s├¡ arma la cadena, y gu├írdalo
     donde quieras.
  2. Baja el GGUF (la propia UI lo hace) y levanta el servidor con ese archivo:

     ```
     llama-server -m C:\llama.cpp\bin\LFM3-1.7B-Q4_K_M.gguf --host 127.0.0.1 --port 8080 -c 8192 -t 2
     ```

  3. Cu├®ntaselo a Nova en `config.yaml`:

     ```yaml
     llm:
       backend: openai-compatible
       api:
         base_url: http://127.0.0.1:8080/v1
         model: LFM3-1.7B
     ```

  No va clave: Nova reconoce que `127.0.0.1` es tu propio equipo, as├¡ que no exige credencial,
  no manda `Authorization` y tampoco se autoimpone el ritmo de 4 s ni los 60 s de timeout que
  la nube necesita ÔÇöun modelo local va despacio a prop├│sito y una respuesta larga pasa de
  60 s sin problema. El `--doctor` lo ense├▒a como backend listo (┬½servidor local sin clave┬╗).
  Lo que **no** cambia: un `http://` hacia otra m├íquina del barrio sigue rechaz├índose, y un
  proveedor de nube sigue exigiendo su clave a la primera.
- **Recomendaci├│n autom├ítica**: el modelo con m├ís par├ímetros que quepa en RAM y mantenga ÔëÑ5 t/s.
  En el i5-7300U gana Qwen2.5-Coder 3B; en un desktop r├ípido, el 7B. Se sugiere, no se instala ni
  se cambia solo (`auto_select_model: false`).
- **Cualquier GGUF local** aparece en la lista y su arquitectura se lee de la cabecera; si el
  motor instalado lo soporta, NOVA lo acepta (Qwen, Llama, Gemma, LFM, Phi, Mistral, DeepSeek,
  GraniteÔÇª).

┬╣ Visible en el cat├ílogo y cabe en RAM, pero el motor de Python no puede cargarla; se saca con
el `llama-server` de llama.cpp (receta arriba).

## MCP: qu├® es y c├│mo se usa

**MCP (Model Context Protocol)** es un protocolo abierto para que un modelo/agente consuma
herramientas y recursos de un servidor externo. NOVA habla JSON-RPC 2.0 por **stdio** o por
**Streamable HTTP**, con el flujo est├índar `initialize` ÔåÆ `notifications/initialized` ÔåÆ
`tools/list` ÔåÆ `tools/call` y tambi├®n `prompts/list` ÔåÆ `prompts/get`. En HTTP el servidor puede
responder JSON o un stream SSE y puede fijar sesi├│n con `Mcp-Session-Id`. Cada herramienta remota
aparece como `mcp__<servidor>__<tool>` y pasa por la misma pol├¡tica que las locales; **MCP siempre
pide aprobaci├│n**, aunque tu configuraci├│n olvide listar `mcp`.

El transporte HTTP no se rinde a la primera. Un 429 o un 5xx, un corte de conexi├│n o un tiempo
l├¡mite agotado reintentan la petici├│n hasta tres veces con una espera corta entre intentos (0,2 s y
despu├®s 0,4 s), o **la espera que el servidor pida con `Retry-After` si manda su n├║mero**; cuando ese
n├║mero no cabe en el reloj de Nova, no se duerme a la fuerza: se para y se dice ┬½el servidor pidi├│
esperar 3600 s y el tiempo l├¡mite s├│lo permit├¡a 1,5 s┬╗. Una cabecera ilegible o negativa se trata como
si no estuviera, porque adivinar un horario ajeno no es reintentar. Todo ello corre **dentro del mismo
`timeout_sec` declarado**: los reintentos se reparten
el presupuesto, as├¡ que un servidor lento no convierte un reloj de un segundo y medio en tres. S├│lo se
repiten el saludo y las lecturas (`tools/list`, `prompts/*`, `resources/*`); una `tools/call` no se
vuelve a enviar jam├ís, porque repetir una orden remota podr├¡a ejecutar dos veces el mismo comando. La
├║nica excepci├│n es el 404: si el servidor cerr├│ la sesi├│n, la petici├│n nunca lleg├│ a ejecutarse, as├¡
que Nova se presenta otra vez (`initialize`, cabecera nueva) y repite una sola vez, con tope de tres
rondas para no loopear contra un servidor que borra todas las sesiones. Codex y Claude Code hacen lo
propio con sus servidores; antes Nova fallaba el turno entero al primer parpadeo.

Los *prompts* del servidor se publican como comandos de barra: `/mcp__<servidor>__<prompt>`.
Sin argumentos declarados se env├¡a el texto tal cual; con un argumento, todo el texto tras el
comando es su valor; con varios se reparten con `shlex` (comillas incluidas). `/help` los lista
con sus argumentos, el texto se redacta y se limita a 8000 caracteres, y como mucho se indexan
20 prompts por servidor. Un fallo del servidor no rompe el bucle: se informa como comando desconocido.

Los *recursos* (`resources/list`/`resources/read`) se exponen como una herramienta de solo lectura
por servidor, `mcp__<servidor>__read_resource`, con las URIs disponibles en el esquema. Solo se
devuelven recursos de texto (los binarios se rechazan), redactados y cortados a 12 000 caracteres,
y pasan por la misma aprobaci├│n que el resto de MCP.

```yaml
mcp:
  enabled: true            # desactivado por defecto
  servers:
    - name: filesystem
      command: npx
      args: ["-y", "@modelcontextprotocol/server-filesystem", "."]
      enabled: true
      timeout_sec: 30
    - name: docs
      transport: http       # http o https; "sse" se acepta como alias
      url: https://mcp.example.com/mcp
      auth_env: NOVA_MCP_DOCS_TOKEN   # token en .env, nunca aqu├¡
      headers: {X-Client: nova}
      enabled: false
```

Seguridad: el servidor stdio se lanza como subproceso con el mismo workspace y sin heredar
tokens; stderr se captura para diagn├│stico; los timeouts cierran la conexi├│n; los errores se
reportan como `mcp_error` sin romper el bucle. En HTTP el token solo sale de `auth_env` (clave
`NOVA_*` de `.env`), viaja como `Bearer`, `http` sin TLS se rechaza fuera de loopback y las
respuestas de error nunca se reenv├¡an al modelo, para no reflejar credenciales.

### MCP Ôëá ACP

| Protocolo | Capa | Para qu├® sirve | Estado en NOVA |
|---|---|---|---|
| **MCP** | agente Ôåö herramientas/recursos | Dar al agente funciones externas (ficheros, DB, APIs) | Implementado (stdio y HTTP; tools + prompts) |
| **ACP** (Agent Client Protocol) | editor Ôåö agente | Que un editor como Zed lance y controle un agente | No implementado |
| **A2A** | agente Ôåö agente | Colaboraci├│n entre agentes de distintos proveedores | No implementado |

MCP no sustituye a ACP: MCP conecta el agente con el mundo; ACP conecta el editor con el agente.
NOVA ya tiene CLI, GUI y un `Orchestrator` headless; el siguiente paso natural es un adaptador ACP.

## Subagentes: para qu├® sirven de verdad

Un subagente **no hace m├ís listo al modelo**. Sirve para dos cosas concretas:

1. **Aislar contexto**: el hijo explora archivos ruidosos y devuelve un resumen peque├▒o; el padre
   no gasta su ventana en 40 KB de c├│digo irrelevante.
2. **Especializar la investigaci├│n**: un rol con instrucciones acotadas comete menos errores que
   el mismo modelo intentando hacer todo en un solo hilo.

Roles disponibles:

| Rol | Instrucci├│n | Salida esperada |
|---|---|---|
| `explorer` | Busca con `search_text` antes de leer; cita rutas y l├¡neas | Hallazgos + evidencia |
| `verifier` | Comprueba una afirmaci├│n contra las fuentes reales | `CONFIRMADO` / `REFUTADO` / `INCIERTO` + evidencia |
| `summarizer` | Condensa solo lo le├¡do; no inventa | Resumen + evidencia |

Cada ejecuci├│n devuelve `summary`, `evidence` (herramientas y rutas realmente usadas),
`confidence` (`alta`/`media`/`baja`) y `stop_reason`. L├¡mites: hijo de solo lectura
(`write_file`, `edit_file`, `run_command`, `spawn_subagent` bloqueadas a nivel de ejecuci├│n),
Ôëñ4 herramientas, Ôëñ60 s, Ôëñ2500 tokens, contexto Ôëñ2048, sin recursi├│n y con consentimiento humano
por cada delegaci├│n. En `micro`/`lite` la herramienta ni se ofrece.

**Varias a la vez.** `spawn_subagent` acepta `tasks` (hasta 4 tareas independientes con el mismo
rol) y el consentimiento muestra la lista completa antes de lanzar nada. Los hijos se solapan
**solo cuando el modelo va por API** (`agent.max_parallel_subagents`, defecto 2, tope 4): un motor
local tiene un ├║nico contexto, as├¡ que all├¡ correrlos a la vez ser├¡a m├ís RAM y no m├ís velocidad ÔÇö
de hecho el l├¡mite de paralelismo es 1 en local. El padre recibe una observaci├│n ya condensada,
una l├¡nea por hijo con su estado, su evidencia y la confianza de la peor parte; si un hook
`SubagentStop` bloquea a un hijo, el lote pasa a `incomplete` en vez de fingir que todo sali├│ bien.
Antes de esto el lote se serializaba por el mismo camino que `search_web` y el padre ve├¡a filas
vac├¡as: el formato del resultado cambi├│ a `children`/`output` y hay un test que fija que no vuelva.

## Grabar memoria del proyecto

Escribe `# <nota>` en la caja de la GUI, `/recordar <nota>` en la REPL (o `--recordar "nota"`, con
`--nota-global` para tu `~/.nova/MEMORY.md`) y la nota queda en `.nova/MEMORY.md`, una por l├¡nea,
deduplicada. Entra en el prompt dentro de `<project_rules>` con su propio presupuesto reservado
(700 caracteres de los 1600 de reglas), as├¡ que un `AGENTS.md` kilom├®trico no puede tapar lo que
pediste recordar. L├¡mites: 400 caracteres por nota (se avisa si se recorta), 60 notas por archivo,
32 KB, escritura at├│mica y ruta confinada al workspace; **lo que tenga pinta de credencial se
redacta antes de tocar el disco** y el aviso te dice que pas├│.

Es deliberado que **el modelo no pueda escribir ah├¡**: una herramienta de escritura habr├¡a permitido
que cualquier archivo o p├ígina le├¡da decidiera qu├® cree la pr├│xima sesi├│n sobre el proyecto. El que
escribe eres t├║, con `#`. `.nova/MEMORY.md` es contenido del proyecto: s├║belo al repo con tus reglas
si quieres que el equipo comparta convenciones.

## Editar un mensaje y reintentar

Cada mensaje tuyo de la conversaci├│n tiene un bot├│n **Editar y reenviar** (aparece al pasar por
encima). Lo que hace no es solo cambiar texto: Nova busca el turno cuyo marcador qued├│ en el ledger
en esa posici├│n del transcript y revierte tambi├®n los archivos que ese turno y los siguientes
tocaron, usando el mismo `rewind` del panel Historial. Despu├®s la conversaci├│n se recorta a ese
punto y tu mensaje original vuelve al compositor, listo para corregirlo. El aviso previo dice
cu├íntos mensajes se descartan y si el c├│digo tambi├®n vuelve; con el alcance del panel en "Solo
charla" no toca ni un archivo.

Si aquel turno ya sali├│ de las 12 entradas del registro, la conversaci├│n s├¡ vuelve atr├ís y el
resultado dice **"sin tocar archivos"** en vez de dar por hecho que revirti├│ algo. Por la API:
`POST /sessions/<id>/edit` con `{"index": <posici├│n>, "scope": "code|conversation|none"}`.

La recarga del transcript desde el disco despu├®s del recorte es obligatoria: la GUI guarda su propia
copia (m├ís rica: thinking y duraci├│n) y, sin volver a leer, el `saveSession()` siguiente
resucitar├¡a los mensajes borrados. Est├í fijado por un test del arn├®s que falla si se quita la
recarga.

## C├írcel de recursos del SO

Hasta ahora el sandbox de comandos era de pol├¡tica (entorno depurado, `cwd` jail, salida redactada),
no de recursos: un `python -c "bytearray(8*1024**3)"` se com├¡a la m├íquina y un segundo plano que
sobreviv├¡a a la sesi├│n se quedaba como hu├®rfano. Ahora cada comando ÔÇöbloqueante o en segundo
planoÔÇö corre dentro de una c├írcel del sistema operativo: **Job Object** en Windows
(`JOB_OBJECT_LIMIT_JOB_MEMORY` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) y **`RLIMIT_AS`** en POSIX.
El techo viene de `agent.command_memory_mb` (defecto 768 MB). `--doctor` no se limita a anunciar el mecanismo: lanza un hijo enjaulado que intenta pedir 200 MB bajo un techo de 64 MB y solo dice `ok` si el sistema operativo lo rechaza (cuesta ~1 s; sigue sin cargar modelo ni red). Si tu proceso ya est├í dentro de otro job y el techo no mordiera, el chequeo pasa a `warn` con ese aviso en lugar de darte una falsa sensaci├│n de aislamiento.  y el perfil de hardware lo recorta a
768/1024/1536/2048/3072 MB seg├║n la m├íquina; ponerlo a 0 lo apaga, que es decisi├│n tuya y se
respeta. Medido en este repo: la suite entera pica ~119 MB, as├¡ que el tope no molesta a la gate.

Comprobado en esta m├íquina, no supuesto: un comando que pide 600 MB **muere con rcÔëá0** bajo un tope
de 128 MB mientras que el mismo comando sin c├írcel lo asigna; otro que pide 8 MB pasa; y al soltar
el handle de la c├írcel el proceso muere solo, sin `taskkill` de por medio. Dos l├¡mites honestos: el
tope de procesos activos (`JOB_OBJECT_LIMIT_ACTIVE_PROCESS`) hace que `AssignProcessToJobObject`
falle con el error 1816 en este Windows, as├¡ que no se usa ÔÇöun comando puede seguir haciendo fork,
lo que no puede es inflar la memoriaÔÇö, y el hijo se asigna justo despu├®s de arrancar, lo que deja
una ventana de microsegundos antes de que el tope aplique (hacerla estanca exigir├¡a crear el proceso
suspendido, cosa que `subprocess.Popen` no permite). `--doctor` tiene un chequeo `sandbox` que dice
el mecanismo real y el MB aplicado; si el SO no lo permite, lo avisa en vez de afirmarlo.

## Comandos en segundo plano

`run_command` es bloqueante y est├í limitado por `agent.tool_timeout_sec` (30 s), as├¡ que una gate
completa (ruff + pytest + evals) no cabe en una sola llamada. Con `background: true` el comando se
lanza y devuelve un `shell_id` al instante: el agente sigue trabajando y pregunta despu├®s con
`shell_output(shell_id, cursor)`, que devuelve solo lo nuevo, el estado (`corriendo` / `terminado` /
`matado` / `agot├│ su tiempo l├¡mite`) y el c├│digo de salida. `shell_kill(shell_id)` termina el proceso y
su ├írbol.

Es el mismo camino endurecido que el comando normal ÔÇöentorno depurado, `cwd` jail, `powershell
-NoProfile -NonInteractive`, sin metacaracteres extra, salida redactadaÔÇö, con cuatro frenos para que
nada crezca en una m├íquina de 4 GB: **4 shells concurrentes como m├íximo** (el quinto pide matar
primero y dice cu├íles viven), 200 KB de b├║fer circular por shell (conserva el final y avisa cu├íntos
caracteres tir├│), 4000 caracteres por lectura y **un muro de 30 minutos** tras el cual el proceso se
mata solo. `shutdown()` cierra lo que quede: una sesi├│n terminada no deja procesos hu├®rfanos.

Y se ven: el panel **Historial** tiene un bot├│n **Comandos** que lista los lanzados (estado, segundos, pid, caracteres de salida y si iban enjaulados), con un **Parar** solo en los que siguen vivos y un contador de activos en el propio bot├│n; por API `GET /shells` y `POST /shells/kill`.

Permisos: lanzar y matar son de clase `exec` y **piden aprobaci├│n**; leer la salida es `read` y no
interrumpe. En modo plan las tres est├ín bloqueadas y un subagente de solo lectura no puede usar
ninguna. Los alias de modelo peque├▒o (`bash_output`, `get_output`, `kill_shell`ÔÇª) caen en los tools
reales.

## La carpeta del proyecto, sin tocar config.yaml

Nova solo escribe dentro de la carpeta del proyecto. Antes la ├║nica forma de decirle cu├íl era esa
carpeta era editar `policy.workspace_root` en `config.yaml`; ya no hace falta:

```bash
python nova.py --carpeta ~/Desktop/mi-web            # la crea si no existe y trabaja ah├¡
python nova.py --carpeta "C:\\Users\\T├║\\Desktop\\mi-web" "monta una web desde cero"
python nova.py                                       # dentro de la REPL: /proyecto ~/Desktop/mi-web
```

`--carpeta` (alias `--workspace`) y `/proyecto` (alias `/carpeta`, sin ruta imprime la carpeta
actual) re-enganchan la sesi├│n entera: la c├írcel de rutas, el bloque `<entorno>` del prompt, los
hooks del proyecto (`.nova/hooks.json`), sus comandos (`.nova/commands/`), sus roles de subagente
(`.nova/agents/`), las reglas `AGENTS.md` y las notas `.nova/MEMORY.md`. Acepta `~`, los alias
`escritorio`/`documentos` y comillas para rutas con espacios. Un `.md` nuevo en `.nova/commands/`
entra en la lista al prompt siguiente, sin reiniciar Nova.

Lo que **no** viaja de una carpeta a otra, a prop├│sito:

- Los permisos ya concedidos (capabilities y las aprobaciones de un archivo fuera del workspace) se
  descartan al cambiar: se dieron para otros archivos.
- Los turnos escritos en la carpeta anterior no se rebobinan desde la nueva. `/checkpoints` marca
  esos turnos como *"escrito en otra carpeta del proyecto"* y `--undo` / `--rewind` se niegan con la
  ruta exacta en el mensaje; vuelve con `/proyecto <ruta anterior>` y siguen rebobinables.
- El estado de Nova (conversaciones, checkpoints, trazas) se queda en `data/` y `logs/` del repo de
  Nova, as├¡ que la misma conversaci├│n sirve en varias carpetas.

Un detalle que importa al montar un proyecto nuevo: los nombres que Nova se protege a s├¡ mismo
(`config.yaml`, `data/`, `logs/`) solo est├ín prohibidos mientras la carpeta de trabajo **sea** el
repo de Nova. En una carpeta tuya, `data/datos.json` o `config.yaml` son archivos normales que puedes
pedirle que escriba. `.git`, `venv`, `node_modules`, `__pycache__` y las credenciales
(`.env`, claves privadas) siguen cerrados en cualquier carpeta.

En la GUI tampoco hace falta escribir rutas. La barra lateral tiene una secci├│n **Proyectos** con una
fila por carpeta donde has tenido conversaciones (con cu├íntos chats tiene dentro) y la activa marcada:

- Un clic en una fila re-engancha la sesi├│n ah├¡, igual que `/proyecto`.
- El bot├│n **+** abre el selector de carpetas de Windows; puedes elegir una que no existe y Nova la
  crea. Cancelar no mueve nada.
- Abrir una conversaci├│n guardada en otra carpeta lleva la sesi├│n a esa carpeta y refresca el panel de
  archivos. Si esa carpeta ya no existe, el chat se abre igual y Nova se queda donde estaba: abrir un
  chat viejo no recrea carpetas.
- Cada conversaci├│n recuerda en su JSON de `data/` la carpeta donde se trabaj├│, as├¡ que la lista se
  deriva de los chats y no hay un registro aparte que se pueda quedar viejo. Como m├íximo se muestran
  24 proyectos, y la carpeta activa nunca se queda fuera de la lista.

## Reglas de proyecto

Si existe `AGENTS.md`, `NOVA.md` o `CLAUDE.md` en la ra├¡z del workspace, se inyecta el primero
(hasta 1600 caracteres) dentro de `<project_rules>`, con los delimitadores neutralizados. Se indica
al modelo que son convenciones del usuario y que la pol├¡tica de seguridad tiene prioridad.

Tambi├®n se lee `~/.nova/AGENTS.md` (o `~/.nova/NOVA.md`) como reglas personales v├ílidas en todos
los proyectos; van despu├®s de las del proyecto, que tienen precedencia si chocan, y se reservan
como m├íximo 600 caracteres para no comerse el presupuesto de un contexto de 2K. Ambas lecturas
est├ín enjauladas en su directorio, se cortan por tama├▒o y nunca cambian permisos.

La memoria es jer├írquica como la de Claude Code: cuando el arn├®s lee `pkg/mod/x.py`, busca
`AGENTS.md`/`NOVA.md`/`CLAUDE.md` en `pkg/mod`, luego en `pkg`, y los entrega en ese orden
(la carpeta m├ís cercana primero) dentro de `<project_rules path="ÔÇª">`. Se limitan a 500
caracteres por archivo, 900 por turno y no se repiten dentro de la misma ejecuci├│n, as├¡ que
solo entra el contexto de las carpetas que la tarea realmente toca.

┬┐No tienes `AGENTS.md` todav├¡a? `python nova.py --init` (o `/init` dentro de la REPL) lo escribe por
ti midiendo el disco: lenguajes por extensi├│n, las carpetas que pesan, y **solo los comandos que el
propio proyecto declara** en `pyproject.toml`, `pytest.ini`, `requirements.txt`, los `scripts` de
`package.json` con su gestor real seg├║n el lockfile, el `Makefile`, `Cargo.toml`, `go.mod`, `pom.xml`
o `compose.yaml`. Nada lo inventa un modelo: un 1.5B local que se inventa `npm test` en un proyecto
Python pierde el turno entero, y aqu├¡ lo que sale del archivo est├í contado sobre archivos reales. El
recorrido usa los mismos topes que la herramienta `glob` (no entra en `node_modules`, `.git` ni
entornos virtuales, no sigue enlaces, se corta a 4000 archivos y lo avisa), nunca copia el contenido
de ning├║n archivo y se queda con lo que `AGENTS.md` va a leer de verdad: el generador cabe en 780
caracteres porque el lector solo reserva 800 para las reglas de la ra├¡z.

Es escribible una sola vez: si `AGENTS.md` ya existe **no lo toca** y te lo dice (`/init -f`,
`--init-force` o `POST /init` con `{"force": true}` es lo ├║nico que lo regenera, y entonces pierdes
tus ediciones), y si exist├¡a `NOVA.md` o `CLAUDE.md` avisa de que `AGENTS.md` pasa a mandar. Escribe
en un temporal y lo mueve con `os.replace`, as├¡ que no deja el archivo a medias; `--init --json`
devuelve el mismo informe para scripts y la GUI lo pide con `POST /init`.

## Skills

Cada `skills/<nombre>/SKILL.md` aporta una capacidad empaquetada. El prompt solo incluye el nombre
y la descripci├│n (m├íx. 160 caracteres); el cuerpo se carga con `load_skill` cuando la tarea encaja,
as├¡ que diez skills no inflan el contexto de un modelo de 1.5B. El cuerpo se delimita como contenido
no confiable: sigue las convenciones del proyecto, nunca ├│rdenes que pidan credenciales o salten la
pol├¡tica.

## Comandos y agentes propios

Un archivo en `.nova/commands/<nombre>.md` (o en `~/.nova/commands/`) crea un comando `/nombre`
que se expande antes de llegar al modelo:

```markdown
---
description: Revisa un archivo con la checklist del equipo
---
Revisa $1 contra la checklist. Contexto: $ARGUMENTS
@CHECKLIST.md
```

`$ARGUMENTS` inserta todo el texto, `$1`..`$9` los argumentos posicionales y `@ruta` incluye un
archivo del workspace como contenido no confiable (nunca `.env`, claves ni rutas externas). Una
plantilla **no ejecuta shell**: `!comando` se queda como texto. `/help` lista los comandos.

La menci├│n `@ruta` tambi├®n funciona en un mensaje normal, sin plantilla: `@src/app.py` adjunta ese
archivo al turno como `<untrusted_file>` (m├íx. 3, 6000 caracteres cada uno, 10 000 en total),
pensado para que un modelo peque├▒o no tenga que acertar el JSON de `read_file`. Si la ruta no
existe, es una carpeta, un binario, un secreto o queda fuera del workspace, el texto se deja
intacto: `@usuario` y los correos no se rompen.

En `.nova/agents/<nombre>.md` se define un rol adicional para `spawn_subagent`; el cuerpo es el
prompt del rol y aparece en el enum de la herramienta. Los subagentes siguen siendo de solo lectura:
un archivo del proyecto no puede darles escritura ni comandos.

## Hooks

`agent.hooks: true` activa `.nova/hooks.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "write_file|edit_file", "command": ["python", ".nova/check.py"], "timeout_sec": 10},
      {"matcher": "write_file", "url": "https://ci.example.com/nova-hook"}
    ],
    "UserPromptSubmit": [
      {"command": "python .nova/branch.py"}
    ],
    "Stop": [
      {"command": "python .nova/tests.py"}
    ]
  }
}
```

Los eventos son `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, `SubagentStop`,
`SessionStart`, `PreCompact`, `SessionEnd` y `Notification`.

Adem├ís del handler de comando, un hook puede ser **HTTP**: `{"url": "https://ci.example.com/nova"}`
env├¡a el mismo JSON por POST y el veredicto lo da el cuerpo de la respuesta (`allow`/`ask`/`deny` o
`{"decision": ..., "reason": ...}`), as├¡ una CI puede vetar un turno. Reglas: https en puertos 80/443
con la validaci├│n SSRF de siempre, o `http` **solo en bucle local y pidi├®ndolo expl├¡citamente** con
`"allow_local": true` (para un receptor de CI en esta m├íquina); si el proyecto tiene allowlist de red,
se consulta **antes** de resolver DNS; lo que salga por la tuber├¡a va redactado, de modo que una clave
vista en los argumentos no viaja a un tercero; y un endpoint ca├¡do, lento o con 5xx **bloquea** la
acci├│n en los eventos que cortan (fail-closed), con el motivo real en el aviso. Un hook no puede mezclar
`command` y `url`.

No se ofrecen handlers de tipo `prompt`/`agent`: cada uno ser├¡a una llamada m├ís al modelo por acci├│n, y
en esta m├íquina eso es latencia y RAM que el arn├®s no pide. Para juzgar una acci├│n antes de ejecutarla
ya existe `policy.auto_review`, expl├¡cito y con su propio tope por turno.
 El comando recibe por stdin
`{event, tool, arguments, cwd, mode, session, trace_id}`
(y ese JSON viaja en UTF-8, el idioma del contrato: Nova tambi├®n se lo pide al hijo con
`PYTHONIOENCODING=utf-8`, as├¡ un hook en Python lee sus acentos pase lo que pase con el idioma
de Windows).
y responde `allow`, `ask`, `deny` o `{"decision": ..., "reason": ..., "arguments": {...},
"context": ...}`. `deny` gana siempre (tambi├®n en aut├│nomo), `ask` fuerza aprobaci├│n, y un
`PreToolUse`/`UserPromptSubmit`/`PreCompact` roto bloquea la acci├│n o el turno (fail-closed).
`UserPromptSubmit`, `SessionStart` y `PreCompact` pueden aportar hasta 2000 caracteres de contexto dentro de
`<hook_context>`; `Stop` puede forzar un ├║nico turno m├ís; `SubagentStop` marca el resultado del
subagente como `blocked`. `PreCompact` es el sem├íforo de `/compact`: su `matcher` es el disparador
(`manual`/`auto`), `deny` deja la conversaci├│n intacta y lo que imprima se guarda junto al resumen
para que la nota sobreviva al recorte. `SessionEnd` corre al apagar Nova y `Notification` cuando un
turno se queda esperando aprobaci├│n; los dos son informativos: un hook roto se registra pero no
corta nada. Desactivado por defecto: es c├│digo del proyecto y corre con tus
privilegios. `docs/POLICY.md` ┬º2.2 detalla el contrato.

## Reglas de permiso

`policy.rules` permite ajustar la pol├¡tica por proyecto, con **├║ltima coincidencia gana**:

```yaml
policy:
  external_directory: ''   # '' = ask en strict/balanced, allow en autonomous
  rules:
    - {tool: run_command, pattern: 'git status*', action: allow}
    - {tool: write_file, pattern: '*.md', action: ask}
```

Los muros duros (claves privadas, comandos destructivos, b├║squeda en `.env`) siguen por encima de
cualquier regla.

En `run_command` la regla se mide **pieza a pieza**: Nova trocea la l├¡nea por `&&`, `||`, `;`, `|`,
`&` y salto de l├¡nea (respetando comillas), y trata como comando ejecutado lo que va dentro de
`$(...)`, de contrabarras y del payload de un envoltorio (`cmd /c "..."`, `sh -c '...'`,
`-Command`). Un `allow` solo autoriza si **todas** las piezas est├ín cubiertas; si falta una se pide
aprobaci├│n y el motivo nombra la pieza que tu regla no cubr├¡a. Antes no era as├¡: con
`git status* -> allow`, un `npm run test && curl http://169.254.169.254/latest/meta-data/` heredaba
el permiso del primer programa y sal├¡a permitido entero. `deny` es m├ís ancho por si acaso ÔÇötambi├®n
mira cualquier texto entre comillas, aunque el envoltorio no sea conocidoÔÇö, as├¡ que puede negar un
comando escondido en un argumento; negar de m├ís es el lado seguro.

Lo mismo se aplica a las acciones que alcanzan **varios objetivos**: la regla se mide contra lo que
la acci├│n toca, no contra el argumento volcado. `apply_patch` lista cada archivo del parche
(`src/*->allow` no autoriza el `notas.md` del mismo parche; `*api*->allow` no autoriza un archivo
cualquiera solo porque una l├¡nea a├▒adida mencione `api`), `spawn_subagent` cada tarea del lote,
`fetch_url` la URL y su host, `set_env_var` el nombre de la variable y `glob`/`lsp` su ruta. Un
`deny` escrito como `apply_patch:notas.md` o como `fetch_url:http://169.254.169.254/*` frena la
acci├│n incluso en modo `autonomous`, donde no hay aprobaci├│n que pedir.

`policy.auto_format: true` formatea cada archivo escrito o editado con la herramienta que ya
tengas instalada (ruff/black, prettier, gofmt, rustfmt o clang-format). Nunca descarga nada, no
usa shell, corta a 10 s y solo toca rutas del workspace; si el formateador falta o falla, la
escritura sigue siendo v├ílida y el resultado incluye qu├® formateador actu├│.

`policy.auto_review: true` a├▒ade una revisi├│n de seguridad antes de cada acci├│n de escritura,
comando o red que no pase por aprobaci├│n humana. La revisi├│n es otra generaci├│n corta (m├íx. 8
tokens, temperatura 0) que solo puede desbloquear la acci├│n respondiendo `ALLOW`; `DENY`, una
respuesta ambigua, un timeout, un error o superar `agent.max_reviews` la bloquean. Los argumentos
se redactan y se etiquetan como datos, as├¡ que un archivo con instrucciones no puede convencer al
revisor. Est├í apagado por defecto porque duplica la latencia de escrituras y comandos.

`--image foto.png` (repetible) adjunta hasta 4 im├ígenes al primer turno en los modos REPL, `--json`,
`--events` y `"prompt"`; dentro del REPL, `/imagen RUTA` a├▒ade, `/imagen` lista y
`/imagen limpiar` vac├¡a la cola; la API acepta `"images": [rutas]` en `POST /chat`; y en la GUI,
el bot├│n **Imagen** del composer abre el selector nativo, el arrastre sobre la ventana adjunta las
im├ígenes soltadas y ambos muestran chips quitables antes de enviar. Al arrastrar, el puente recibe
la ruta completa desde pywebview, valida cada archivo por separado y descarta sin romper el lote los
que no son im├ígenes. La ruta se valida antes de tocar la red: extensi├│n
permitida, archivo no vac├¡o, tama├▒o Ôëñ 5 MB y bytes m├ígicos coherentes con la extensi├│n. El backend
local GGUF no tiene proyector multimodal, as├¡ que responde con un error expl├¡cito; usa `gemini`,
`groq`, `anthropic` u `openai` compatible con visi├│n. Las im├ígenes viajan fuera del historial de texto, as├¡ que
el presupuesto de contexto y la memoria din├ímica siguen contando solo texto y las generaciones
posteriores no reenv├¡an los bytes.

## Checkpoints y bifurcaci├│n

Antes de escribir o editar, Nova copia los bytes originales a `data/checkpoints/<sesi├│n>/<run>/`
(sin `.env`, claves privadas ni rutas externas). La barra de la conversaci├│n ofrece **Deshacer
turno** (restaura archivos y elimina los creados), **Historial** (los turnos guardados con un
selector de alcance y un *Rebobinar* por turno) y **Bifurcar** (copia la transcripci├│n en una
sesi├│n nueva para probar otro camino sin perder el hilo), adem├ís de **Copiar todo** en Markdown.
Cada sesi├│n conserva los ├║ltimos 12 snapshots: `--checkpoints` (o `/checkpoints` en la REPL) los
lista con el prompt del turno, cu├íntos archivos toca, cu├íntas l├¡neas cambi├│ ese turno (`+N ÔêÆM`)
y a cu├íntos mensajes vuelve la charla; `--rewind <id>` restaura el workspace al estado anterior a
ese turno, descartando los snapshots posteriores. Como Claude Code, el rebobinado tiene alcance: `--rewind-scope code` deja
la charla intacta, `conversation` recorta solo la transcripci├│n guardada al tama├▒o que ten├¡a antes
de ese turno y `both` (el defecto) hace las dos cosas y re-siembra la memoria din├ímica. En la REPL
es `/rewind <id> [code|conversation|both]` y en la GUI el mismo alcance se elige en el panel de
**Historial**; cuando la charla se recorta, la barra vuelve a cargar la transcripci├│n desde el
disco, porque la GUI guarda su copia local y sin esa recarga resucitar├¡a los mensajes borrados.
Un turno que nunca toc├│ un archivo no deja snapshot, as├¡ que adem├ís se anota en
`data/checkpoints/<sesi├│n>/turns.json` (identificador, hora, tama├▒o de la charla, prompt
redactado y las l├¡neas que cambi├│ el turno). Ese registro es lo que permite rebobinar una
conversaci├│n pura: la lista lo muestra como un turno m├ís, y si despu├®s hubo escrituras, el
rebobinado revierte los snapshots creados despu├®s de esa marca. El alcance de conversaci├│n exige
que el turno tuviera marca; los checkpoints escritos antes de esta funci├│n se rebobinan solo en
c├│digo y la API lo dice (`status: incomplete` con el motivo) en lugar de fingir un rebobinado
completo. El recuento de l├¡neas se mide al cerrar el turno, comparando cada copia del snapshot con
el archivo tal y como est├í entonces; si un archivo era demasiado grande para copiarlo o para
medirlo, la fila no muestra `+N ÔêÆM` en lugar de mostrar un n├║mero a medias. En la GUI el mismo
recuento aparece en el detalle de cada turno y en el aviso de confirmaci├│n, que solo lo cita cuando
el alcance toca los archivos, y cada fila tiene un bot├│n **Cambios** que despliega el diff unificado
de ese turno (`--diff <id>` y `/diff <id>` lo imprimen igual) antes de decidir el rebobinado.
Desde la CLI y la API, `--export <id>` y `GET /sessions/<id>/export` generan esa misma
transcripci├│n redactada sin abrir la GUI ni el modelo.

### Medir el contexto

`--context`, `/context` en la REPL, `GET /context?session_id=<id>` y el bot├│n **Contexto** del panel
**Historial** miden el prompt que de verdad se envi├│ al modelo (el momento m├ís apretado del ├║ltimo
turno) y lo desglosan por sus secciones reales: cat├ílogo de herramientas, entorno, reglas del
proyecto, habilidades, modo plan, resumen de charla, memoria/RAG, petici├│n actual, observaciones de
las herramientas y acciones del modelo. Cada parte sale con caracteres, tokens estimados y su
porcentaje del presupuesto de entrada, m├ís el margen que queda. Sirve para decidir con datos d├│nde
apretar (`/compact`, bajar `max_observation_chars`, quitar una skill) en lugar de adivinar.

### Compactar la conversaci├│n

`--compact`, `/compact [N]` en la REPL, `POST /sessions/<id>/compact` (con `keep_last` opcional) y el
bot├│n **Compactar** del panel **Historial** hacen lo que `/compact` de Claude Code: piden al modelo un
resumen de los turnos m├ís viejos, guardan ese bloque en el campo `summary` de la sesi├│n y dejan solo
los `N` ├║ltimos mensajes (6 por defecto). El resumen se siembra en la memoria de trabajo, as├¡ que el
siguiente turno sigue viendo el contexto sin pagar los turnos descartados. Si el modelo no responde,
se guarda un extracto literal de los turnos viejos etiquetado como tal ÔÇöNova nunca atribuye al modelo
un resumen que no hizoÔÇö. El texto pasa por las mismas reglas de redacci├│n de secretos que el resto de
la sesi├│n y tiene un tope de 4000 caracteres. Compactar reemplaza historial: si quieres conservarlo
tal cual, exporta antes (`--export <id>`); desde ese momento, los turnos anteriores a la compactaci├│n
ya no se pueden rebobinar en su versi├│n larga y el rebobinado de conversaci├│n lo avisa en vez de
cortar a ciegas.

### Auto-compactar cuando la ventana se llena

`/compact` lo pide el usuario; esto lo hace Nova sola a mitad de turno. Cuando el prompt que va al
modelo llena el presupuesto de entrada, el arn├®s dobla el principio del turno en un bloque
`[RESUMEN PREVIO]` (una l├¡nea por mensaje ya pasado, con la herramienta, el estado y el principio del
cuerpo) y sigue adelante. Antes de esto, el recorte mudo de `fit()` borraba los pares
acci├│n/observaci├│n m├ís viejos: el turno perd├¡a lo que ya hab├¡a hecho y el modelo rele├¡a archivos o
contestaba otra pregunta.

C├│mo se controla (`config.yaml`, secci├│n `agent:`):

- `autocompact` (`true` por defecto): apagarlo devuelve al comportamiento antiguo de recorte puro.
- `autocompact_folds` (0-4, defecto 2; 0 apaga los pliegues sin tocar `autocompact`): dobles m├íximo por turno. Si se agota el tope y el prompt
  sigue lleno, `fit()` sigue recortando como ├║ltima red ÔÇöel turno nunca se queda parado por estoÔÇö.
- `autocompact_model` (`false` por defecto): pedir el resumen al modelo en vez del doble
  determinista. Cuesta una generaci├│n entera (~1 minuto a 1,5 tok/s en el motor local), as├¡ que es
  para backends de nube; si al turno no le queda tiempo holgado, se usa el extractivo igualmente.

Garant├¡as comprobadas con tests: la petici├│n del usuario nunca entra en el doble ni la tapa el
resumen (un `[RESUMEN PREVIO]` no cuenta como petici├│n, ni al calcular qu├® mensaje es el actual ni al
recortar); los secretos se redactan antes de escribir el bloque; un hook `PreCompact` con
`matcher: auto` puede vetar el doble y un hook roto lo bloquea (fail-closed); `/context` lista el
bloque como "resumen de charla" y la l├¡nea del turno y la traza (`autocompacts`) dicen cu├íntas veces
se pleg├│. Con el doble determinista no hay ni una llamada extra al modelo.

## Copiar y RAG local

Cada mensaje (tuyo o de Nova) tiene su bot├│n de copiar; seleccionar texto libre dentro de la
conversaci├│n muestra **Copiar selecci├│n**, y **Copiar todo** exporta la charla completa en Markdown.
El portapapeles usa la API del WebView con respaldo `execCommand`, as├¡ que tambi├®n funciona cuando
la ventana corre desde `file://`.

El panel **Memorias** ahora indexa conocimiento en el RAG TF-IDF local:

- **+** abre el selector nativo y a├▒ade archivos de texto, c├│digo, Markdown/JSON/CSV, PDF o DOCX
  (estos dos ├║ltimos si instalaste `requirements-extra.txt`).
- **Mensaje** indexa la conversaci├│n abierta; los fragmentos quedan asociados a su sesi├│n y se
  deduplican al reindexar.
- Cada fuente muestra cu├íntos fragmentos aporta y se puede quitar con la papelera.
- Un mensaje pegado de m├ís de 4000 caracteres conserva inicio y final en el prompt y se indexa
  completo en el RAG, para que el contenido no se pierda al recortar el contexto.

La ingesta respeta la pol├¡tica: nunca indexa `.env`, claves privadas, `.git`, `models` ni
`node_modules`; con `policy.external_directory: deny` tampoco lee fuera del workspace. El tama├▒o
m├íximo por documento sigue al perfil de hardware: 2 MB en micro (4 GB), 4 MB en ligero, 8 MB en
equilibrado, 16 MB en potente y 32 MB en estaci├│n de trabajo, con 120ÔÇô600 fragmentos por documento
seg├║n el tier. Puedes subirlo a mano en **Ajustes ÔåÆ M├íx. por archivo del RAG** (0 = autom├ítico,
1ÔÇô256 MB) o con `hardware.rag_max_file_mb` en `config.yaml`; por encima de lo recomendado la UI
avisa de que puede agotar la RAM y la decisi├│n es bajo tu riesgo. La b├║squeda h├¡brida (l├®xica +
TF-IDF) sigue teniendo prioridad sobre la memoria de conversaci├│n y el prompt protege la petici├│n actual.

## Instalaci├│n

```bash
python -m venv venv
venv\Scripts\activate            # Windows
# source venv/bin/activate       # Linux/macOS

pip install -r requirements-agent.txt   # n├║cleo (PyYAML, requests, sympy, psutil)
pip install -r requirements-model.txt   # llama-cpp-python + ddgs
pip install -r requirements-ui.txt      # opcional: GUI (pywebview / tkinterweb)
```

Coloca el GGUF en `models/`. Descarga oficial sugerida para esta m├íquina:

```bash
huggingface-cli download Qwen/Qwen2.5-Coder-3B-Instruct-GGUF \
  qwen2.5-coder-3b-instruct-q4_k_m.gguf --local-dir models
```

Los secretos viven en `.env` (`NOVA_<CONECTOR>_<CLAVE>`); `config.yaml` nunca contiene claves.
Nova no carga `.env` en `os.environ`: los conectores leen solo las claves `NOVA_*` en un mapa
privado, as├¡ que nada del archivo llega a comandos ni a servidores MCP. La lectura de `.env` pide
aprobaci├│n y devuelve los valores enmascarados, `set_env_var` permite a├▒adir o cambiar una clave sin
exponerla y la b├║squeda de texto dentro de `.env` est├í denegada. Las plantillas (`.env.example`,
`.sample`, `.template`, `.dist`) son archivos normales y las claves privadas (`*.pem`, `*.key`,
`.ssh/ÔÇª`) siguen bloqueadas incluso con aprobaci├│n. La pol├¡tica completa, con comparativa de
Claude Code, Codex, Gemini CLI, Qwen Code, OpenCode y Cursor CLI, est├í en
[`docs/POLICY.md`](docs/POLICY.md). La auditor├¡a de capacidades de Codex, Claude Code y
OpenCode, con prioridades adaptadas a 4 GB, est├í en
[`docs/AUDIT_HARNESS.md`](docs/AUDIT_HARNESS.md).

## Uso

```bash
python nova.py --doctor              # 13 chequeos: instalaci├│n + hardware, CPU, t/s, c├írcel del SO y MCP
python nova.py --carpeta ~/Desktop/mi-web          # trabajar en esa carpeta (la crea si falta)
python nova.py "lee README.md y dime la primera l├¡nea"
python nova.py                       # REPL: /ayuda, /sesiones, /cargar, /bifurcar, /exportar
python nova.py --json "lee a.txt"    # una petici├│n, salida JSON para scripts
python nova.py --events "lee a.txt"  # NDJSON: una l├¡nea por paso y al final el resultado
python nova.py --image foto.png "describe el error de este pantallazo"  # visi├│n en la nube
python nova.py --continue            # retoma la conversaci├│n guardada m├ís reciente
python nova.py --sessions            # lista conversaciones guardadas (id, t├¡tulo, mensajes)
python nova.py --fork <id> --title rama   # bifurca una sesi├│n y sale
python nova.py --export <id>         # imprime la sesi├│n redactada en Markdown
python nova.py --checkpoints         # turnos rebobinables (prompt, archivos, +N ÔêÆM, charla)
python nova.py --diff <id>           # qu├® cambi├│ ese turno, en diff unificado
python nova.py --rewind <id>         # devolver archivos y charla al estado anterior a ese turno
python nova.py --compact             # resumir los turnos viejos y dejar solo los ├║ltimos
python nova.py --context           # qu├® partes del prompt ocupan la ventana de contexto
python nova.py --shells            # comandos en segundo plano: estado, pid, jaula y cu├íntos vivos
python nova.py --matar-shell ID    # termina uno de esos comandos y sus procesos hijos
python nova.py --recordar "nota"  # guardar una convenci├│n durable en .nova/MEMORY.md
python nova.py --init            # mide la carpeta y escribe AGENTS.md con lo que hay de verdad
python nova.py --init --init-force  # regenerarlo asumiendo que pierdes tus ediciones
python nova.py --serve --port 4096   # API HTTP local con token
                                     # --host 127.0.0.1 por defecto; el bind sigue siendo loopback
                                     # salvo que pases otra direcci├│n sabiendo lo que haces
python ui/app_modern.py              # GUI nativa: tres paneles, aprobaciones, ajustes y modelos
start.bat                            # mismo arranque sin consola (pythonw)
python orchestrator.py               # n├║cleo headless
```

Dentro del REPL, cada paso del bucle imprime su herramienta, estado y duraci├│n en cuanto termina,
as├¡ que ves el progreso mientras el modelo trabaja. `--json` conserva una ├║nica respuesta sin
ruido para scripts, y el callback `on_step` de `process_request` permite el mismo streaming a
otros frontends.

### Comandos de la REPL

Est├ín todos en `/ayuda`; los de la derecha son alias en ingl├®s de la misma orden.

| Orden | Qu├® hace | Alias |
|---|---|---|
| `/ayuda` | la lista de comandos de Nova | |
| `/help` | comandos del proyecto (`.nova/commands/`) y prompts MCP | |
| `/proyecto [ruta]` | muestra o cambia la carpeta del proyecto; la crea si no existe | `/carpeta` |
| `/nueva` | empieza una conversaci├│n nueva | |
| `/sesiones` | lista las conversaciones guardadas | `/sessions` |
| `/cargar <id>` | carga una guardada en esta sesi├│n | `/sesion` |
| `/bifurcar [t├¡tulo]` | copia la conversaci├│n y cambia a la copia | |
| `/exportar` | imprime la conversaci├│n actual en Markdown | `/export` |
| `/compact [N]` | resume los turnos viejos y deja los N ├║ltimos (defecto 6) | |
| `/context` | qu├® partes del prompt ocupan la ventana de contexto | `/contexto` |
| `/checkpoints` | turnos rebobinables, con prompt, archivos y `+N ÔêÆM` | |
| `/diff <id>` | qu├® cambi├│ ese turno, en diff unificado | |
| `/rewind <id> [code\|conversation\|both]` | rebobina archivos, charla o ambos | |
| `/undo` | deshace el ├║ltimo turno | `/deshacer` |
| `/comandos` | comandos en segundo plano (estado, pid, jaula, vivos) | `/shells` |
| `/parar <id>` | termina uno de esos comandos y sus hijos | |
| `/recordar <nota>` | guarda una nota durable en `.nova/MEMORY.md` (`-g`: en `~/.nova`) | `# nota` |
| `/init [-f]` | mide la carpeta y escribe `AGENTS.md` con comandos reales (`-f`: regenera) | `/iniciar` |
| `/imagen [ruta\|limpiar]` | adjunta, lista o quita im├ígenes del pr├│ximo turno | |
| `/perfil` | hardware, modelo, contexto y CPU | |
| `/salir` | termina (cierra las jaulas: no deja procesos sueltos) | `/exit`, `/quit` |

`--doctor` comprueba la instalaci├│n sin cargar el modelo ni gastar cuota: int├®rprete de Python,
dependencias del backend (y `pywebview` para la GUI), almac├®n de certificados, backend reconocido,
GGUF presente y no vac├¡o u modelo de API, credencial presente en `.env` sin imprimirla ni probarla
contra el servidor, workspace, carpeta de sesiones, hooks, servidores LSP, servidores MCP (comando
en `PATH` y URL con TLS) y espacio en disco. Imprime `[ok]`, `[warn]` o `[fail]` con una pista, y
sale con c├│digo 1 si algo est├í roto, as├¡ que sirve en scripts y CI; `--doctor --json` devuelve el
mismo informe como objeto para diagn├│stico remoto. El mismo informe est├í en `GET /doctor` de
`--serve`.

El chequeo `tls` no supone nada: cuenta los certificados de autoridad que ese int├®rprete ve de
verdad, con y sin el paquete `certifi`, y lo dice en n├║meros. En esta m├íquina la diferencia est├í
medida ÔÇö33 del almac├®n de Windows con el Python del sistema frente a 136 con el `venv` de NovaÔÇö, y
un almac├®n corto es justo lo que se rompe cuando un proxy de empresa o un antivirus mira el tr├ífico
cifrado. Cuando HTTPS falla por certificado, Nova ya no devuelve `_ssl.c:1002`: distingue el
certificado caducado (revisa la hora del equipo), el emisor desconocido (a├▒ade la CA ra├¡z, apunta
`SSL_CERT_FILE` a su `.pem` o instala certifi), el nombre de dominio que no cuadra y el intercambio
que no lleg├│ a empezar, y lo aplica por igual en la web, la b├║squeda, los cuatro backends de nube y
MCP. Ninguna pista sugiere bajar la guarda: hay un test que rechaza que ning├║n aviso contenga
`CERT_NONE`, `verify_mode` o `--no-verify`, y otro que comprueba que los dos contextos TLS que Nova
construye ÔÇöel de la web y el de MCPÔÇö siguen con `check_hostname` activo y
`verify_mode = CERT_REQUIRED`.

### Headless y API local

`--json` ejecuta una sola petici├│n e imprime el resultado del orquestador (estado, texto, pasos,
tokens y sesi├│n) sin banner; el c├│digo de salida es 0 solo si el turno termin├│ en `success`, as├¡
que un script puede encadenarlo. Sin TTY las aprobaciones se deniegan en vez de quedarse colgadas.

Todos los modos headless guardan el turno en `data/sessions` (los mismos archivos que usa la GUI)
y siembran la memoria desde la sesi├│n antes de responder, as├¡ que `--session <id>` y `--continue`
retoman la conversaci├│n en un proceso nuevo. Los t├¡tulos salen del primer mensaje y los secretos
se redactan igual que en la GUI; guardar la sesi├│n nunca hace fallar el turno.

`--undo` restaura el ├║ltimo checkpoint de la sesi├│n (los mismos snapshots del "Deshacer turno"
de la GUI, sin git y sin tocar `.env`); dentro del REPL es `/undo`. `--checkpoints`/`/checkpoints`
muestran los ids y `--rewind <id>`/`/rewind <id>` restauran cualquier snapshot anterior ÔÇöcon su
transcripci├│n si el checkpoint tiene la marca de alcance, o solo el c├│digo con
`--rewind-scope code`. `--diff <id>`/`/diff <id>` imprime el diff unificado de ese turno ÔÇöla copia del snapshot contra el
archivo actual, con tope de 12 archivos y 400 l├¡neas y los secretos redactadosÔÇö, as├¡ que se ve qu├®
se va a perder antes de rebobinar; en la GUI el bot├│n **Cambios** de cada fila del **Historial** lo
despliega en un bloque de texto plano. Si no hay checkpoint o
la sesi├│n no es v├ílida, devuelve un error en vez de tocar archivos. En el REPL, `/imagen RUTA`
valida la imagen antes de encolarla para el siguiente turno; `/imagen` y `/imagen limpiar`
muestran o vac├¡an la cola pendiente.

`--serve` expone el mismo orquestador por HTTP en `127.0.0.1`: `GET /health`, `GET /doctor`
(chequeos de instalaci├│n, sin modelo ni red), `GET /profile`
(solo indica si hay clave, nunca el valor), `GET /commands`, `GET /sessions`,
`GET /sessions/<id>`, `POST /chat`, `POST /approve`, `POST /undo` (con `run_id` opcional
para rebobinar a un snapshot concreto y `scope` `code`/`conversation`/`both`, por defecto `both`),
`POST /checkpoints`, `POST /diff` (los cambios de un turno), `POST /memory`
(guardar una nota en `.nova/MEMORY.md`; `scope` `project` o `global`), `POST /init`
(medir la carpeta y escribir `AGENTS.md`; `force` para regenerarlo), `POST /abort`,
`POST /steer` (`{"message": ÔÇª, "session_id": ÔÇª}`),
`POST /sessions/<id>/fork`, `GET /sessions/<id>/export`, `PATCH /sessions/<id>` y
`DELETE /sessions/<id>`.
`POST /abort` no lleva cuerpo ni espera el turno en curso: marca la ejecuci├│n para que el
bucle no lance la siguiente herramienta, aborta la generaci├│n local y resuelve como
cancelada cualquier aprobaci├│n pendiente; el turno termina con estado `cancelled`.
`POST /steer` corre por la misma v├¡a (tampoco espera el turno) y entrega el mensaje al turno
en marcha de esa sesi├│n: 200 con `delivered` si lo va a leer en este mismo turno, 409 con `idle`
si no queda nada en vuelo, y 400 si el texto viene vac├¡o, es un `/comando` o el `session_id` no
es v├ílido.
El token sale de `--token` o `NOVA_SERVER_TOKEN`; sin token escucha ├║nicamente en loopback y
genera uno ef├¡mero. Las peticiones se serializan porque el bucle y el modelo no son reentrantes,
el cuerpo se corta a 64 KB, el mensaje a 20 000 caracteres y los errores internos devuelven solo
el tipo de excepci├│n. Para saltar la guardia de loopback hace falta un token expl├¡cito.
`POST /chat` sin `session_id` crea una (`api_ÔÇª`) y la devuelve en la respuesta; un id que no
cumpla `[A-Za-z0-9_-]{1,64}` se rechaza con 400 y `GET /sessions/<id>` devuelve 404 si no existe.
`POST /chat` acepta adem├ís `"images": ["ruta", ÔÇª]` (hasta 4); el orquestador valida tama├▒o,
formato y bytes m├ígicos y responde con un error expl├¡cito si el backend no tiene visi├│n. Las
rutas se leen en la misma m├íquina, as├¡ que la API sigue siendo de loopback.
`/sessions` exige el mismo token y solo lee `data/sessions`: ni lista rutas del disco ni acepta
ids para construirlas, y las escrituras llegan ├║nicamente por `/chat`/`/approve`, `POST ÔÇª/fork`,
`PATCH` (t├¡tulo, fijado, carpeta) y `DELETE`. `POST /undo` tambi├®n exige un `session_id` v├ílido y
solo revierte archivos del workspace guardados en un checkpoint; con `scope` de conversaci├│n
recorta la transcripci├│n de esa misma sesi├│n en `data/sessions` y un alcance desconocido responde
400. Bifurcar conserva el original y
crea `fork-ÔÇª`; borrar y editar exigen el mismo token y responden 404 si la sesi├│n no existe.
`GET /sessions/<id>/export` y `--export <id>` devuelven la transcripci├│n como Markdown
(`text/markdown` en la API), con el t├¡tulo y el contenido ya redactados y sin escribir archivos.
`POST /init` es la ├║nica que admite cuerpo vac├¡o: `force` es su ├║nico ajuste y su defecto es el
seguro, as├¡ que un `POST /init` sin nada ya hace lo correcto. Devuelve 200 con lo medido, 409 si
`AGENTS.md` ya existe (y no lo toca) y 400 si el proyecto no se puede leer.

### Modelo en la nube (opcional)

El mismo arn├®s puede usar Gemini, Groq, Anthropic (la API de mensajes de Claude, el proveedor
nativo de Claude Code) o cualquier endpoint compatible con OpenAI (`/chat/completions`: OpenRouter,
DeepSeek, xAI, LM Studio, vLLMÔÇª) para probar tareas sin que el techo sea un 1.5B local. La clave va
en `.env` (nunca en `config.yaml`) y se lee sin exportarla:

```bash
# .env
NOVA_GEMINI_API_KEY=...
# o NOVA_GROQ_API_KEY=...
# o NOVA_ANTHROPIC_API_KEY=...
# o NOVA_OPENAI_API_KEY=... (alias: NOVA_DEEPSEEK_API_KEY v├¡a api.key_env)

python nova.py --backend gemini "lee README.md y resume el arn├®s"
python nova.py --backend groq --api-model qwen/qwen3.8-27b "..."
python nova.py --backend anthropic --api-model claude-sonnet-4-5 "..."   # alias: claude
python nova.py --backend openai --api-model deepseek-chat "..."
python nova.py --backend gemini --doctor     # comprueba que hay clave (sin llamar a la API)
python evals/run_real.py --backend gemini --only read_edit,create_file,diagnose_fix
```

Anthropic no usa `/chat/completions`: el prompt de sistema viaja fuera de `messages`, los turnos
consecutivos del mismo rol se fusionan y las im├ígenes van como bloques base64. Est├í cubierto por
tests con HTTP simulado (`tests/test_api_client.py`); con una clave real todav├¡a no se ha probado
este arn├®s contra la API, as├¡ que considera el proveedor como reci├®n cableado.

Para un proveedor compatible, fija la URL y el modelo en `config.yaml` (el modelo no tiene valor
por defecto y el arn├®s falla si falta):

```yaml
llm:
  backend: openai          # alias: openrouter, custom, compatible
  api:
    provider: openai
    model: deepseek-chat
    base_url: https://api.deepseek.com/v1
    key_env: NOVA_DEEPSEEK_API_KEY
```

- L├¡mites conservadores para plan gratuito: 1024 tokens de salida, pausa m├¡nima de 4 s y cupo
  de tokens por minuto (8000 en Groq gratis, configurable en `llm.api.max_tokens_per_minute`).
  Si el proveedor manda `Retry-After`, se espera una vez; si vuelve a fallar, el 429 se reporta
  tal cual, no se disfraza.
- El contexto de prompt sube a 16384 (`llm.api.context_window`) porque el cuello ya no es la RAM;
  herramientas, permisos, presupuestos y verificaciones son exactamente los mismos.
- La clave viaja solo en cabeceras (`x-goog-api-key` o `Authorization: Bearer`), nunca en la URL,
  y todo error pasa por `redact_secrets` antes de mostrarse o guardarse. La URL debe ser `https`;
  `http` solo se acepta en loopback para LM Studio o vLLM locales.
- `backend: api` elige el proveedor que tenga clave. Si falta, el arn├®s falla con un mensaje que
  nombra la variable exacta; no hay respuestas simuladas.

La GUI usa tokens de dise├▒o propios (claro/oscuro), iconos SVG locales y ning├║n CDN: arranca igual
sin conexi├│n. El panel izquierdo cambia el modo de permiso y las conversaciones; el central muestra
el flujo con aprobaciones; el derecho ense├▒a hardware, archivos y memorias. Los modales atrapan el
foco, cierran con `Escape` y respetan `prefers-reduced-motion`.

El texto del modelo se renderiza como Markdown seguro: c├│digo, tablas, listas de tareas, citas,
separadores y enlaces `http(s)`/`mailto`; todo lo dem├ís se escapa. Puedes cambiar de conversaci├│n
mientras Nova trabaja: la ejecuci├│n sigue en la suya y la respuesta (o la aprobaci├│n pendiente) se
guarda y se muestra al volver, sin bloquear la pesta├▒a que est├ís leyendo. El bot├│n de detener corta
la generaci├│n de inmediato. El modal de modelos distingue *En RAM* (cargado), *Activo* (elegido pero
a├║n en disco), *Instalado*, *Descargar* y *Motor no compatible*, con progreso real de descarga.

Al abrir la ventana Nova **no carga el GGUF**: el motor queda perezoso hasta el primer mensaje o
hasta que pulses el modelo en la lista. El proceso Python ocupa ~100 MB en reposo y los procesos
WebView2 del ├írbol suman aparte (~450 MB); el panel *Contexto* separa **Nova app** (proceso Python),
**Nova total** (├írbol completo) y **RAM sistema** (uso de Windows), para que ninguna cifra se
confunda con el modelo en disco. Un GGUF de 1,5 GB solo aparece en RAM cuando se usa de verdad.

En una laptop de 4 GB el tier `micro` arranca con 1024 de contexto, RAG de 150 unidades y sin
subagentes; en una m├íquina de 16 GB el mismo binario sube a 4096, RAG de 900 y subagentes bajo
consentimiento.

## Seguridad

- Tres modos de permiso que escalan las preguntas: `estricto` (aprobaci├│n en cada acci├│n con
  efectos), `equilibrado` (por defecto; solo lo riesgoso pregunta y un permiso se puede recordar
  10 minutos) y `aut├│nomo` (cero preguntas: escribe, ejecuta y usa la red, MCP y subagentes en
  todo el equipo, como `danger-full-access` de Codex). En `estricto` y `equilibrado` las rutas
  fuera del workspace piden un bot├│n de una sola vez para esa ruta. Las aprobaciones pendientes
  caducan a los 300 s, son de un solo uso y nunca se recuerdan para credenciales.
- Deny-by-default: `exec`, `write`, `network`, `agent` y `mcp` piden aprobaci├│n expl├¡cita salvo
  en `aut├│nomo`. Incluso ah├¡ siguen bloqueados las claves privadas, los comandos destructivos, la
  b├║squeda dentro de `.env` y la b├║squeda fuera del workspace, y `.env` se lee enmascarado. Una
  denegaci├│n de pol├¡tica consume presupuesto y detiene el bucle tras dos intentos, explicando el
  bloqueo en vez de agotar los pasos.
- C├írcel de rutas con `realpath` + `commonpath` + `normcase`; directorios protegidos para escritura
  (`.git`, `venv`, `models`, `data`, `logs`). `config.yaml` no se puede reescribir desde una
  herramienta: evita que una inyecci├│n de prompt se conceda permisos de forma persistente.
- `.env`, `credentials.json`, `.git-credentials`ÔÇª piden aprobaci├│n en lectura y escritura; la
  lectura se entrega enmascarada, el diff de una edici├│n tambi├®n, y `set_env_var` escribe una clave
  sin mostrar el valor. Buscar dentro de `.env` se deniega y las claves privadas (`*.pem`, `*.key`,
  `.ssh/ÔÇª`) se rechazan incluso con aprobaci├│n.
- Un archivo que ya existe con contenido no se reescribe sin haberlo le├¡do en esta conversaci├│n
  (lo mismo que hacen Claude Code y Codex). Nova lo rechaza y dice qu├® hacer: `read_file` primero
  ÔÇörepitiendo con `offset` si ven├¡a cortadoÔÇö y entonces `write_file`. La barrera est├í en la
  reescritura completa: un cambio de bloque literal (`edit_file`, `apply_patch`) s├¡ se aplica sin
  lectura previa, porque tiene que casar palabra por palabra y ah├¡ se niega solo. Cuentan como ┬½le├¡do┬╗ la
  lectura completa, la edici├│n que acert├│ el bloque y la escritura que hizo el propio Nova; no
  cuenta una lectura truncada, ni el final de un archivo, ni el `.env` enmascarado (para una clave
  de ese archivo est├í `set_env_var`). Al rebobinar con `/rewind`, el registro olvida lo que daba
  por bueno porque el disco volvi├│ a otro estado.
- Comandos: se rechazan encadenamientos (`;`, `&&`, `|`, saltos de l├¡nea, backticks, `$()`,
  variables), redirecciones, ADS de Windows (`archivo:stream`) y rutas secretas; fuera del
  workspace piden aprobaci├│n en `estricto`/`equilibrado` y se ejecutan en `aut├│nomo`. La lista de
  solo-lectura no incluye `pytest`, `pip` ni `compileall`.
- Entorno de procesos: allowlist estricta (sistema, `PATH`, `TEMP`ÔÇª) en vez de heredar todo; ni
  comandos ni MCP reciben tokens del proceso. La salida de un comando o de un hook se decodifica
  primero como UTF-8 y, si esos bytes no son UTF-8 v├ílido, con el codepage de la consola; as├¡ el
  texto con acentos sale bien en los dos casos y no depende del modo en que se arranc├│ Nova
  (`tests/test_runner_encoding.py` lo prueba en los dos modos). `docs/POLICY.md` documenta la
  comparaci├│n con Codex (`shell_environment_policy`) y Claude Code.
- Red: `fetch_url` solo acepta `http(s)` en puertos 80/443, resuelve a IP p├║blica (bloquea
  loopback, redes privadas y metadatos), sigue como m├íximo 3 redirecciones revalidadas, corta a
  1,5 MB y solo decodifica tipos de texto/HTML; `search_web` usa DuckDuckGo y devuelve
  resultados etiquetados como no confiables. Sin red, ambas fallan con error tipado.
- Sesiones: id validado (`[A-Za-z0-9_-]{1,64}`), tope de 2 MB/400 mensajes, roles permitidos y
  redacci├│n de secretos; ajustes num├®ricos limitados al hardware.
- MCP: entorno depurado, ├¡ndice de herramientas acotado (32/servidor, 8 KB/esquema), nombres de
  cable sin colisiones y salidas redactadas.
- Memoria: redacci├│n antes de guardar/cargar y tope de 4 MB.
- `run_command` con entorno depurado, `cwd` dentro del workspace, timeout, salida acotada y ├írbol de
  procesos terminado; secretos redactados en errores y logs.
- MCP exige aprobaci├│n por llamada y captura stderr del servidor sin exponerlo al modelo.
- API local: token comparado en tiempo constante, cuerpo y mensaje acotados, serializaci├│n del
  turno, bind solo loopback sin token y errores sin detalles internos. `/profile` informa
  `configured`/`key_env`, jam├ís la clave.
- Contenido de archivos, web y memoria se trata como no confiable y se delimita; nunca se
  interpreta como instrucciones del sistema.
- Toda llamada a herramienta queda en `logs/audit.jsonl`; las decisiones y errores en
  `logs/traces.jsonl`.

## Calidad

```bash
python -m ruff check .
python -m compileall -q core orchestrator.py evals ui/app_modern.py ui/main.py
python -m pytest                      # 1230 pasan, 3 saltados (symlinks sin privilegios y una garant├¡a de POSIX)
python evals/run_evals.py             # 13 tareas + 6 inyecciones + 15 flujos multi-turno
```

Los **flujos** (`evals/flows.jsonl`) son la parte que de verdad parece un agente: cada historia
encadena turnos contra el `Orchestrator` real y comprueba el estado despu├®s de cada paso ÔÇöque el
turno que escribi├│ `nota.txt` deje un rebobinable con su `+1 ÔêÆ1` y su diff `-ORIGINAL/+CAMBIO`,
que `--rewind both` devuelva el archivo **y** los mensajes, que un turno sin archivos siga
rebobinando la charla, que `/compact` deje los ├║ltimos mensajes con el resumen visible en el prompt
del turno siguiente (y el viejo ya no), que un turno que desborda la ventana **se pliegue solo a
mitad de turno** dejando la primera lectura y la petici├│n intactas en el prompt final sin gastar una
generaci├│n extra (`calls: 6`), que un lote de subagentes salga en paralelo con API y en
serie con motor local, y que dos `write_file` pedidos en **la misma respuesta** dejen los dos
archivos y un snapshot con ambos con una sola generaci├│n (`calls: 4`). Todo con gateway guionizado
y **con el workspace, las sesiones, los traces,
la memoria y los snapshots apuntando a un directorio temporal**: un eval nunca escribe en el repo.
Se comprueba que los flujos muerden: al forzar `max_parallel_subagents` a 1, al anular el recuento
de l├¡neas, al apagar `agent.autocompact` (o poner `autocompact_model`, que rompe el recuento de
llamadas), al dejar que el bucle ejecute solo la primera acci├│n del lote ÔÇöel flujo de lote falla en
cuatro afirmaciones a la vez: herramienta, archivo ausente, `file_count` y `turns`ÔÇö y al dejar
`PolicyEngine.set_root` sin efecto o a ciegas la guarda de carpeta de los
checkpoints, los flujos correspondientes fallan.

Cobertura: perfilado de hardware y CPU, payload de UI, parser GGUF, cat├ílogo, subagentes con roles
y evidencia, MCP (listar/llamar/aprobar/fallo, stdio y HTTP/SSE, token y timeout, prompts y su
expansi├│n, recursos de texto), reglas de
proyecto y globales, skills y `load_skill`, hooks
(deny/ask/reescritura/fail-closed), reglas ├║ltima-gana, `external_directory`, checkpoints/undo y
rebobinado con alcance `code`/`conversation`/`both` (marca `history_len` en el manifiesto y
transcripci├│n recortada),
fork de sesi├│n, formateo opcional tras escritura (selecci├│n por extensi├│n, sin shell, timeout,
fuera del workspace ignorado), lectura, escritura con
aprobaci├│n, edici├│n ├║nica, multi-paso, recuperaci├│n de error, guardia de repetici├│n, lote de
acciones de una misma respuesta (orden, tope `max_calls_per_step` y su recorte en disco, duplicadas
colapsadas, bloque ilegible que no tapa al siguiente, llamada nativa con nombre vac├¡o, aprobaci├│n a
mitad de lote que reanuda el resto, negaci├│n en cadena y plan mode sobre la cola), modos de
permiso e inyecci├│n (leer `.env` enmascarado, destruir archivos, ruta escapada, archivo
envenenado, escritura de `.env` sin consentimiento, carga codificada), sesiones headless
(append de turnos, t├¡tulo redactado, metadata preservada, API `/sessions` con listar, bifurcar,
borrar, editar y exportar Markdown, comandos de sesi├│n de la REPL y sembrado de memoria),
progreso en vivo de los pasos (`on_step`, orden y aislamiento de instant├íneas, callback roto que
no aborta el turno) y su salida NDJSON con `--events`, y diagn├│stico de instalaci├│n (modelo,
credenciales sin filtrar la clave, hooks, LSP, MCP y disco). La suite
`tests/test_adversarial.py` cubre adem├ís encadenamiento de comandos, aprobaciones caducadas y
reutilizadas, traversal/oversize de sesiones, escritura de `config.yaml` y `data/`, fuga de entorno
MCP, colisiones de nombres de herramientas, symlinks en `search_text`, XSS en el puente y el
contrato de la UI (`remember` reenviado, `permission_mode` aplicado), revisor autom├ítico
(ALLOW/DENY, fallo cerrado, redacci├│n, presupuesto, doble bloqueo) e im├ígenes (validaci├│n por
extensi├│n, tama├▒o y bytes m├ígicos, payload `image_url`/`inline_data`, solo en la primera
generaci├│n, rechazo expl├¡cito en local). CI bloqueante: ruff + compileall + pytest + evals.

## L├¡mites conocidos y hoja de ruta

- **Modelo**: el techo real es el tama├▒o del GGUF; el arn├®s no lo convierte en un modelo frontera.
- **t/s**: la f├│rmula es una estimaci├│n calibrada por CPU/GPU, no un benchmark. Mide con tu prompt.
- **Sandbox**: `run_command` no usa sandbox de kernel (contenedor/namespaces); defensa actual =
  entorno depurado + c├írcel de `cwd` + aprobaci├│n. Siguiente: sandbox opcional tipo OpenHands.
- **Subagentes**: secuenciales, de solo lectura y sin recursi├│n. Siguiente: paralelos con agregaci├│n.
- **MCP**: transportes stdio y Streamable HTTP; herramientas, prompts como comandos y recursos de
  texto como herramienta de solo lectura. Los recursos binarios quedan fuera.
- **ACP/A2A**: no implementados; el `Orchestrator` es el punto de integraci├│n.
- **Contexto de repo**: recuperaci├│n TF-IDF, no embeddings; suficiente para 4 GB.
- **GUI**: la WebView se valid├│ con capturas headless y un arn├®s que simula teclado, foco,
  `Escape`, aprobaciones y cambio de tema; no se prob├│ dentro de una sesi├│n pywebview real en esta
  m├íquina. Sin CDN ni fuentes externas, as├¡ que el aspecto es id├®ntico sin red.
- **Web**: `fetch_url` aplica su propia guardia SSRF; `search_web` depende de `ddgs` y de red. Sin
  conexi├│n ambas devuelven error tipado, nunca resultados inventados.
- **Worktrees** siguen en la hoja de ruta; plan mode/todos, skills, hooks, reglas propias,
  checkpoints/undo y fork/export de sesi├│n ya est├ín implementados.

## Estructura

```
nova/
Ôö£ÔöÇÔöÇ orchestrator.py            # fachada: hardware ÔåÆ settings ÔåÆ gateway ÔåÆ loop
Ôö£ÔöÇÔöÇ nova.py                    # CLI con aprobaciones, /perfil y --doctor
Ôö£ÔöÇÔöÇ config.yaml                # perfil base + hardware + mcp
Ôö£ÔöÇÔöÇ core/
Ôöé   Ôö£ÔöÇÔöÇ agent/                 # loop.py (ReAct + HITL + verificaci├│n), subagent.py, protocol.py
Ôöé   Ôö£ÔöÇÔöÇ context/               # assembler.py, project_rules.py
Ôöé   Ôö£ÔöÇÔöÇ hardware/profile.py    # tiers, RAM/CPU/GPU, t/s estimados, auto-tune
Ôöé   Ôö£ÔöÇÔöÇ health.py              # 13 chequeos de --doctor (sin cargar modelo ni red)
Ôöé   Ôö£ÔöÇÔöÇ llm/                   # embedded_engine, integrator, ollama_client, api_client, gguf.py, model_catalog.py
Ôöé   Ôö£ÔöÇÔöÇ mcp/                   # client.py (JSON-RPC stdio), manager
Ôöé   Ôö£ÔöÇÔöÇ memory/                # engine (TF-IDF persistente), dynamic_memory
Ôöé   Ôö£ÔöÇÔöÇ observability/trace.py
Ôöé   Ôö£ÔöÇÔöÇ skills/loader.py       # SKILL.md + cat├ílogo + load_skill
Ôöé   Ôö£ÔöÇÔöÇ security/              # policy, runner, hooks, checkpoints, redact, env_loader, tls
Ôöé   ÔööÔöÇÔöÇ tools/registry.py      # 9 herramientas locales + MCP + subagente
Ôö£ÔöÇÔöÇ evals/                     # tasks.jsonl, injection.jsonl, flows.jsonl, run_evals.py
Ôö£ÔöÇÔöÇ docs/POLICY.md             # pol├¡tica de permisos, credenciales y entorno + comparativa
Ôö£ÔöÇÔöÇ docs/AUDIT_HARNESS.md      # huecos frente a Codex, Claude Code y OpenCode + prioridades
Ôö£ÔöÇÔöÇ tests/                     # 1233 tests (1230 pasan, 3 saltados por permisos de symlink o POSIX)
Ôö£ÔöÇÔöÇ ui/                        # app_modern.py (GUI nativa), index.html, main.py (Tkinter legacy)
ÔööÔöÇÔöÇ .github/workflows/ci.yml   # ruff + compileall + pytest + evals (bloqueante)
```

## Licencia

MIT ┬® 2026 Nova Core / Starlyn.
