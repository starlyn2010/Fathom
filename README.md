![Fathom](docs/banner.svg)

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Backends](https://img.shields.io/badge/backends-Groq%20%7C%20Gemini%20%7C%20GGUF%20local-ff6b00.svg)](#backends)
[![Stars](https://img.shields.io/github/stars/starlyn2010/Fathom?style=flat-square)](https://github.com/starlyn2010/Fathom/stargazers)

**Fathom** es un arnés de agentes de IA local-first: un bucle ReAct real (leer → actuar → observar → corregir) sobre modelos GGUF locales o APIs, con permisos deny-by-default, aprobaciones humanas y presupuestos duros de pasos, tokens y tiempo. Corre en una laptop de 4 GB.

> **Estado honesto.** Fathom no supera a Claude Code en capacidad de modelo. Lo que consigue es **paridad de arnés**: política determinista, HITL, presupuestos, errores tipados, MCP y evals bloqueantes en CI. Cuando el modelo falla, el arnés lo declara (`error`, `incomplete`, `unverified_claim`); nunca inventa una respuesta exitosa.

![Fathom en acción](docs/demo.gif)

## Empieza en 30 segundos

```bash
git clone https://github.com/starlyn2010/Fathom.git
cd Fathom
setup_nova.bat
```

1. Pega una clave **gratis** en `.env`: `NOVA_GROQ_API_KEY` ([console.groq.com](https://console.groq.com)) o `NOVA_GEMINI_API_KEY` ([aistudio.google.com](https://aistudio.google.com))
2. GUI: `start.bat` · CLI: `python fathom.py "hola"` · diagnóstico: `python fathom.py --doctor`
3. ¿Sin nube? Pon tus `.gguf` en `models/` y `backend: llama_cpp` en `config.yaml`

## Qué hace

- **Permisos deterministas** — `exec`, `write`, `network`, `agent` y `mcp` exigen aprobación humana; leer fuera del workspace se deniega y el agente no insiste ni se salta la denegación ([docs/POLICY.md](docs/POLICY.md))
- **HITL de dos fases** — aprobar la acción y luego ejecutar; todo queda en el registro de la sesión
- **Presupuestos duros** — `max_steps`, `max_tool_calls`, `max_wall_seconds`, `max_total_tokens`: el turno acaba declarado, no colgado
- **Memoria persistente** — sesiones, RAG y perfil de usuario entre turnos; `--compact` resume lo viejo sin tirar lo hecho
- **Subagentes** — `explorer`, `verifier`, `summarizer` devuelven `summary`, `evidence` (archivos realmente leídos) y `confidence`
- **MCP** — cliente JSON-RPC 2.0 sobre stdio, con aprobación obligatoria en cada llamada
- **Checkpoints** — `--diff` enseña el cambio exacto, `--rewind` rebobina código, charla o ambos, `--undo` deshace el último turno
- **Evals offline** en CI: el arnés se mide, no se opina sobre él

## Backends

| Backend | Uso | Requisito |
|---|---|---|
| `llama_cpp` | 100% offline | GGUF en `models/` |
| `ollama` | offline alternativo | Ollama corriendo |
| `groq` | gratis y rápido | `NOVA_GROQ_API_KEY` |
| `gemini` | gratis | `NOVA_GEMINI_API_KEY` |
| `openai` / `api` | cualquier `/chat/completions` | clave propia |

## CLI esencial

```
python fathom.py "tarea"            ejecuta una tarea
python fathom.py                    abre el REPL
python fathom.py --doctor           revisa hardware, backend, clave y workspace
python fathom.py --json --events    salida JSON + NDJSON por paso (aprobaciones se deniegan)
python fathom.py --serve            servidor local para la GUI
python fathom.py --checkpoints      lista checkpoints · --diff ID · --rewind ID
python fathom.py --sessions         sesiones guardadas · --fork · --export
```

## Arquitectura

`core/` (agente, memoria, seguridad, MCP, contexto…) · `ui/` (GUI de escritorio) · `connectors/` · `tests/` · `evals/`. El detalle técnico está en [docs/AUDIT_HARNESS.md](docs/AUDIT_HARNESS.md) y [docs/POLICY.md](docs/POLICY.md); el README completo de la versión 3.2 quedó archivado en [docs/ARCHIVE-README-3.2.md](docs/ARCHIVE-README-3.2.md).

## Referencia rápida

**CLI** (`python fathom.py ...`):

```
--api-model --backend --carpeta --checkpoints --compact --context --diff --doctor --events --export --fork --hive --host --image --init --init-force --json --matar-shell --name --no-color --nota-global --phrase --port --recordar --rewind --rewind-scope --serve --serve-now --session --sessions --shells --title --token --undo
```

`--init` mide la carpeta y escribe `AGENTS.md` con lo que hay de verdad (`--init-force` lo regenera).

### Comandos de la REPL

`/ayuda` · `/bifurcar` · `/cargar` · `/carpeta` · `/checkpoints` · `/comandos` · `/compact` · `/context` · `/contexto` · `/deshacer` · `/diff` · `/exit` · `/export` · `/exportar` · `/help` · `/imagen` · `/iniciar` · `/init` · `/nueva` · `/parar` · `/perfil` · `/proyecto` · `/quit` · `/recordar` · `/rewind` · `/salir` · `/sesion` · `/sesiones` · `/sessions` · `/shells` · `/undo`

### API local (`--serve`)

`/abort` · `/approve` · `/chat` · `/checkpoints` · `/commands` · `/diff` · `/doctor` · `/health` · `/init` · `/memory` · `/profile` · `/shells` · `/shells/kill` · `/steer` · `/undo`

**Fathom Hive** (tus PCs como flota, sin servicios ajenos):

`--hive connect` registra esta m?quina como nodo (manifiesto `.fathom/node.json` con la frase de la flota cifrada con tu token) · `--hive serve` levanta el servidor · `--hive status` muestra id, capacidad y huella · `--hive nodes` lista nodos · `--hive run <nodo> <tarea>` ejecuta trabajo remoto · `--hive send <archivo>` env?a un archivo cifrado con la frase de la flota.

`--name` nombra el nodo, `--phrase` fija la frase compartida y `--serve-now` conecta y sirve.

**MCP**: cada llamada exige aprobaci?n humana; los prompts del servidor se usan como /mcp__<servidor>__<prompt>.

## Licencia

MIT · © 2026 Antigravity (Fathom Core) · ver [LICENSE](LICENSE) y [CITATION.cff](CITATION.cff)
