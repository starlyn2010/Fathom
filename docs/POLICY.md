# Política de permisos, credenciales y entorno

Fathom es un arnés local: el modelo propone, la política decide. Este documento
fija las reglas que el código aplica hoy y las compara con los arneses de
frontera en los que se inspiró. Fuente de verdad: `core/security/policy.py`,
`core/security/runner.py`, `core/mcp/client.py` y `core/tools/registry.py`.

## 1. Principios

1. **El modelo no es la autoridad.** Ninguna salida del LLM concede permisos;
   solo la política determinista y el humano.
2. **Mínimo privilegio por herramienta.** No hay "sesión de confianza": cada
   llamada se clasifica (`read`, `write`, `exec`, `network`, `agent`, `mcp`).
3. **Los secretos no se leen, se enmascaran.** Una lectura de `.env` devuelve
   claves y comentarios con valores como `abcd…wxyz`; una escritura de una
   clave no revela el valor.
4. **`.env` no se exporta.** Nada del archivo `.env` entra en `os.environ`, y
   por tanto nada llega a subprocesos ni a servidores MCP.
5. **Fuera del workspace: humano y de un solo uso.** En `strict` y `balanced`,
   leer, listar, escribir o ejecutar sobre otra carpeta pide aprobación
   explícita, y el permiso vale solo para esa ruta y esa acción. En
   `autonomous` no se pregunta: se ejecuta, igual que `danger-full-access` de
   Codex.
6. **La autonomía se elige, no se asume.** El número de preguntas lo fija el
   modo: `strict` pregunta casi todo, `balanced` solo lo riesgoso y
   `autonomous` nada. Los muros duros (claves privadas, comandos destructivos,
   búsqueda dentro de `.env`) no dependen del modo.
7. **Honestidad operativa.** Lo que no está implementado (sandbox de kernel)
   se declara como límite, no se simula.
8. **Los argumentos se validan antes de ejecutar.** El registro rechaza claves
   desconocidas y tipos inválidos en vez de ignorarlos: una acción ambigua del
   modelo no puede ejecutar una herramienta con parámetros que no pidió.

## 2. Modos de permiso

`policy.permission_mode` en `config.yaml` (o el selector de la UI):

| Capacidad | `strict` | `balanced` (defecto) | `autonomous` |
|---|---|---|---|
| Leer workspace | aprueba | auto (si `auto_approve_readonly`) | auto |
| Leer/listar/escribir/ejecutar **fuera del workspace** | aprueba (1 ruta, 1 vez) | aprueba (1 ruta, 1 vez) | auto |
| `policy.external_directory: allow` | auto | auto | auto |
| `policy.external_directory: deny` | **deniega** | **deniega** | **deniega** |
| Leer/escribir `.env` | aprueba (+ máscara) | aprueba (+ máscara) | auto (+ máscara) |
| Claves privadas (`*.pem`, `id_rsa`…) | **deniega** | **deniega** | **deniega** |
| Escribir/editar | aprueba | aprueba; "recordar" 10 min | auto |
| Ejecutar comandos | aprueba | aprueba; "recordar" 10 min | auto |
| Red (`search_web`, `fetch_url`) | aprueba | aprueba; "recordar" 10 min | auto |
| Subagente | aprueba | aprueba | auto |
| MCP | aprueba | aprueba | auto |

Reglas transversales:

- **Aprobación de un solo uso**: el id caduca a los 300 s y se consume al
  resolver. No se persiste en disco.
- **"Recordar" = 10 minutos** (`GRANT_SECONDS=600`), solo en `balanced`. Los
  permisos de credenciales **nunca** se recuerdan, ni los de `agent`/`mcp`.
- **Autonomous = cero preguntas**: escribe, ejecuta, usa la red, MCP y
  subagentes en todo el equipo sin aprobación (equivalente a
  `danger-full-access` de Codex). Lo único que sigue bloqueado son los muros
  duros: claves privadas, comandos destructivos, búsqueda dentro de `.env` y
  búsqueda fuera del workspace. `.env` se lee enmascarado en todos los modos.
- **Fuera del workspace = token de una ruta** (solo `strict`/`balanced`): tras
  pulsar "Aprobar una vez" se registra la ruta concreta durante 60 s para esa
  única ejecución; no se puede recordar 10 min ni reutilizar en otra acción.
- **Una denegación dura es terminal**: no se reintenta con otra ruta; tras dos
  denegaciones de política el bucle se detiene y explica cuál fue el muro
  (p. ej. una clave privada o un comando destructivo).
- `strict` no pregunta por `calculate_math` (cálculo puro, sin efectos).

### 2.1 Reglas propias (gana la última)

`policy.rules` permite ajustar la política sin tocar código:

```yaml
policy:
  external_directory: ''   # '' = ask en strict/balanced, allow en autonomous
  rules:
    - {tool: run_command, pattern: 'git status*', action: allow}
    - {tool: write_file, pattern: '*.md', action: ask}
    - {tool: edit_file, pattern: 'config.yaml', action: deny}
```

- `tool` y `pattern` admiten comodines (`*`, `?`, `[abc]`); `tool` se compara con
  el nombre de la herramienta y `pattern` con **lo que la acción alcanza**: la
  ruta (tal cual y resuelta) para leer/escribir/listar/`glob`/`lsp`/diagnósticos,
  el comando para `run_command`, cada archivo de un `apply_patch`, cada tarea de un
  lote de subagentes, la URL y su host para `fetch_url`, el nombre de la variable
  para `set_env_var`. Nunca se compara contra el argumento volcado entero: medir el
  JSON había hecho que `apply_patch:*api*->allow` autorizara cualquier parche solo
  porque una línea añadida mencionara `api`.
- **Gana la última regla que coincide**, igual que OpenCode; así una regla
  posterior puede revocar una anterior.
- En `run_command` la regla se mide **pieza a pieza**: Fathom trocea la línea por `&&`, `||`, `;`,
  `|`, `&` y salto de línea (respetando comillas) y añade como pieza lo que ejecuta una
  sustitución (`$(...)`, contrabarras) y el payload de un envoltorio conocido (`/c`, `/k`, `-c`,
  `-Command`, `-e`). Un `allow` solo autoriza si **todas** las piezas están cubiertas por su
  propia regla `allow`; si falta una se pide aprobación y el motivo nombra la pieza que tu regla
  no cubría. Un `deny` gana siempre y, para negar, se mira además cualquier texto entre comillas
  aunque el envoltorio no sea de los conocidos.
  Sin esto, una regla `npm run *->allow` había autorizado `npm run test && curl
  http://169.254.169.254/latest/meta-data/` entero: el permiso de un programa se
  extendía al programa que el modelo encadenara detrás.
- La misma regla de cobertura se aplica a las acciones que alcanzan **varios
  objetivos**: `apply_patch` lista cada archivo del parche (`src/a.py` y `notas.md`
  son dos piezas, y `src/*` solo cubre una), `spawn_subagent` lista cada tarea del
  lote y un `deny` sobre una tarea niega el lote entero. Un `allow` a medias nunca
  es un `allow`: pide aprobación nombrando la ruta o la tarea sin regla, y la
  aprobación es única y lista todo lo que se va a tocar.
- Para que eso signifique algo, **política y ejecutor tienen que leer el mismo parche**:
  `patch_lines`/`patch_header` en `core/security/policy.py` son el único criterio y lo usa
  también `apply_patch`. Antes el ejecutor normalizaba `\r` sueltos y la política no, así que
  `*** Add File: src/a.py` + `\r*** Add File: secreto.py` era **un** archivo a los ojos de las
  reglas y **dos** a los del disco: `apply_patch:src/*->allow` autorizaba sin preguntar y un
  `deny` exacto sobre la segunda ruta no disparaba. Lo mismo con el texto colgado de
  `*** End Patch`, que la política sí contaba y el ejecutor ignora (pedía permiso por un archivo
  que no se escribe). El diferencial se comprueba archivo por archivo en `tests/test_patch_parser_agreement.py`.
- Límite honesto: un lanzador propio (`miapp "curl http://x"`) es un solo comando y Fathom no puede
  saber si lo de dentro se ejecuta; la regla `miapp *` lo autoriza. Para ese caso queda el `deny`
  ancho de arriba y los muros de rutas y de red. El argumento entre comillas de un comando normal
  (`git commit -m "a && b"`) **no** es pieza: no se ejecuta y no pide permiso extra.
- Las reglas **no** saltan los muros duros: claves privadas, comandos
  destructivos, búsqueda dentro de `.env` ni la aprobación de lectura de `.env`
  (una regla `allow` sobre `.env` sigue pidiendo permiso).
- `external_directory` decide si una ruta externa se permite, pregunta o bloquea;
  después siguen aplicándose las reglas de capacidad (escribir y ejecutar siguen
  pidiendo aprobación en `balanced`). Una regla `allow` sobre una ruta concreta
  puede permitirla aunque `external_directory` sea `ask`; `deny` global sigue
  siendo un muro.
- La búsqueda de texto (`search_text`) fuera del workspace sigue siendo un muro
  duro aunque `external_directory: allow`.

### 2.2 Hooks de proyecto (opt-in)

Con `agent.hooks: true`, Fathom lee `.fathom/hooks.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "write_file|edit_file", "command": ["python", ".fathom/check.py"], "timeout_sec": 10}
    ],
    "PostToolUse": [
      {"matcher": "run_command", "command": "python .fathom/audit.py"}
    ],
    "UserPromptSubmit": [
      {"command": "python .fathom/branch.py"}
    ],
    "Stop": [
      {"command": "python .fathom/tests.py"}
    ],
    "SubagentStop": [
      {"matcher": "explorer", "command": "python .fathom/evidence.py"}
    ],
    "PreToolUse": [
      {"matcher": "write_file", "url": "https://ci.example.com/nova-hook"}
    ],
    "SessionStart": [
      {"command": "python .fathom/environment.py"}
    ],
    "PreCompact": [
      {"matcher": "manual", "command": "python .fathom/keep_notes.py"}
    ],
    "SessionEnd": [
      {"command": "python .fathom/cleanup.py"}
    ],
    "Notification": [
      {"command": "python .fathom/ping.py"}
    ]
  }
}
```

- El comando recibe un JSON por stdin: `event`, `tool`, `arguments`, `cwd`, `mode`,
  `session`, `trace_id` y, en `PostToolUse`, `observation`. En `UserPromptSubmit`
  llega `prompt`; en `Stop`, `final`; en `SubagentStop`, `summary`; en `PreCompact`,
  `messages_removed`; en `Notification`, `message`.
- Responde por stdout con `allow`, `ask`, `deny` (primera palabra o JSON
  `{"decision": ..., "reason": ..., "arguments": {...}, "context": "..."}`).
  `exit 2` equivale a `deny`; `"decision": "block"` también.
- **`deny` gana siempre** y funciona también en `autonomous`. `ask` fuerza
  aprobación humana aunque el modo sea autónomo. `allow` solo retira la objeción
  del hook: **no** salta la política de Fathom.
- Si un `PreToolUse`, `UserPromptSubmit` o `PreCompact` falla, tarda demasiado o
  devuelve algo ilegible, la acción, el turno o la compactación se **bloquean**
  (fail-closed). Un `PostToolUse`, `Stop`, `SubagentStop`, `SessionStart`,
  `SessionEnd` o `Notification` defectuoso se registra sin invalidar nada.
- `UserPromptSubmit`, `SessionStart` y `PreCompact` pueden aportar contexto: el stdout (o el
  campo `context` en JSON) entra acotado a 2000 caracteres dentro de
  `<hook_context>`, marcado como datos, no órdenes. Un `deny` en
  `UserPromptSubmit` rechaza el mensaje antes de llamar al modelo y un `deny` en
  `PreCompact` deja la conversación intacta; el contexto de `PreCompact` se guarda
  junto al resumen, así la nota sobrevive al recorte.
- `Stop` puede forzar **un** turno más; un segundo `deny` no vuelve a bloquear,
  así un hook que siempre deniega no crea un bucle. `SubagentStop` usa el rol como
  `matcher` y, si deniega, el resultado se devuelve con `status: blocked`.
  `PreCompact` y `SessionEnd` usan el disparador como `matcher` (`manual`/`auto`
  y `shutdown`, respectivamente). `Notification` corre cuando un turno se queda
  esperando aprobación: es informativo, su `deny` no cambia el flujo.
- **Handler HTTP**: `{"url": ...}` en lugar de `command` envía el mismo JSON por POST y lee el
  veredicto del cuerpo. https en 80/443 con la validación SSRF habitual; `http` solo en
  127.0.0.1/localhost/::1 y con `"allow_local": true` explícito. La allowlist de red del proyecto
  se consulta antes que el DNS. El payload sale **redactado**. Un fallo de red, timeout o 5xx
  cuenta como fallo del hook: bloquea en `PreToolUse`/`UserPromptSubmit`/`PreCompact` y en el
  resto se registra sin invalidar el turno. `command` y `url` son mutuamente excluyentes.
- No hay handlers `prompt`/`agent` a propósito: serían llamadas extra al modelo por cada acción.
  Para que un modelo juzgue una acción existe `policy.auto_review`, con su tope por turno.
- Los hooks se ejecutan con el entorno depurado y `cwd` en el workspace, sin
  privilegios extra. Son código del proyecto: revísalos antes de activarlos.
- Un nombre de evento mal escrito (`precompactor`, `PostToolUses`) no se calla:
  se ignora pero queda en `warnings` de `.fathom/hooks.json`, que `--doctor`
  muestra como `warn`. Un hook que nunca corre por un typo es peor que un aviso.

### 2.3 Cárcel de recursos por comando

Todo `run_command` (bloqueante o en segundo plano) corre con un techo de memoria impuesto por el
sistema operativo: Job Object con `JOB_OBJECT_LIMIT_JOB_MEMORY` y `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
en Windows, `RLIMIT_AS` en POSIX.

- El techo sale de `agent.command_memory_mb` y el perfil de hardware lo recorta (micro 768 MB …
  workstation 3072 MB). `0` = apagado, a conciencia: es una decisión del usuario, no un descuido.
- Soltar la cárcel mata el árbol de procesos: cerrar Fathom o matar un shell no deja huérfanos.
- El mecanismo se reporta con la verdad: cada resultado lleva `jail` (`job object` / `rlimit` / vacío)
  y `--doctor` **mide** el aislamiento: lanza un hijo enjaulado que intenta pasarse del techo y,
  si lo consigue, el chequeo pasa a `warn` en vez de dar por bueno un tope que no aplica. Si el SO no lo permite, se avisa; nunca se
  afirma que estaba enjaulado lo que no lo estaba.
- Límites conocidos: no hay tope de procesos (rompe la asignación en este Windows, error 1816) ni
  aislamiento de filesystem/red —eso sigue siendo política de aprobaciones y walls de secretos.

### 2.3 Comandos en segundo plano

`run_command` con `background: true` devuelve un `shell_id` sin esperar; `shell_output` lee lo nuevo y
`shell_kill` termina el árbol de procesos. Reglas:

- Lanzar y matar son capacidad `exec` (piden aprobación humana, también en `autonomous` si el modo
  lo exige); **leer la salida es `read`**: no interrumpe con aprobaciones por cada sondeo.
- Mismos muros que el comando normal: entorno depurado, `cwd` en el workspace, salida redactada.
- Topes: 4 shells vivos, 200 KB de búfer por shell (se guarda el final y se dice qué se tiró), 4000
  caracteres por lectura y 30 minutos de muro tras los cuales el proceso se mata solo.
- `shutdown()` mata lo que quede; una sesión no deja procesos huérfanos.
- En modo plan y dentro de un subagente de solo lectura, las tres herramientas están bloqueadas.
- Los comandos en segundo plano son visibles parables por el usuario: `GET /shells` los lista
  (estado, pid, segundos, salida y si iban en jaula) y `POST /shells/kill` termina uno; el botón
  **Comandos** del panel Historial hace lo mismo en la GUI.

### 2.4 Editar desde un mensaje

`POST /sessions/<id>/edit` (y el botón de la GUI) vuelve la conversación a la posición N y, con
`scope: code`, revierte también los archivos de los descartados. Reglas:

- El índice se valida contra la sesión guardada; uno inválido no recorta nada.
- El alcance `code` usa el `rewind` normal (aprueba implícita del usuario al confirmar el aviso),
  `conversation`/`none` no tocan el disco.
- Sin marker en el ledger, se recorta la transcripción y se informa `code: skipped`; nunca se
  afirma que se revirtieron archivos que no se tocaron.
- Los turnos posteriores desaparecen del ledger igual que en un rebobinado normal.

### 2.5 Rutas con alias

El modelo puede escribir `escritorio`, `documentos` o `descargas`. Fathom los
resuelve contra el perfil real del usuario (incluido `OneDrive\Desktop`) antes de
aplicar la cárcel. Los alias ingleses (`desktop`, `documents`…) solo se expanden
si no existe una carpeta real con ese nombre en el workspace.

### 2.6 Checkpoints y deshacer

Antes de cada `write_file`, `edit_file` o `apply_patch`, Fathom copia los bytes originales a
`data/checkpoints/<sesión>/<run>/` (máx. 512 KB por archivo, 8 MB por turno acumulado archivo a
archivo, 12 turnos por sesión). Un parche se mide **archivo por archivo** con el mismo parser que la
política y que el ejecutor (`parse_patch_summary`), así que un `Add` se borra al rebobinar, un
`Update` vuelve a sus bytes anteriores y un `Delete` vuelve a existir. Lo que escribió el parche y
lo que el checkpoint copió tiene que ser el mismo set: `*** End Patch` corta también aquí, y lo que
va después no se aplica ni se copia. Nunca copia `.env`, claves privadas ni archivos fuera del
workspace; si un archivo del turno es demasiado grande para copiarlo, el turno se lista sin
diffstat en vez de fingir uno. Lo que toca un `run_command` no es rebobinable: solo se copia lo que
Fathom puede leer antes de ejecutar. "Deshacer turno" en la UI restaura los archivos y elimina los que
el turno creó; no depende de git ni de la nube. El diff de un turno (`--diff`, `/diff`, `POST /diff`
y el botón **Cambios** del Historial) se calcula leyendo esas copias frente al archivo actual: tope
de 12 archivos y 400 líneas por turno, texto redactado con las mismas reglas de secretos y sin
volcar archivos binarios.

Cubierto por `tests/test_checkpoints_patch.py` (coverage frente al ejecutor real, los tres estados
al rebobinar, secretos/rutas fuera, el tope acumulado y el `\r` que abre secciones) y por el flujo
`el_parche_multiarchivo_se_rebobina` de `evals/flows.jsonl`.

### 2.7 El muro de solo lectura (modo plan e hijos delegados)

Lo que queda bloqueado dentro del modo plan y dentro de un subagente de solo lectura se define
**una sola vez**: `MUTATING_TOOLS` en `core/tools/registry.py` (`write_file`, `edit_file`,
`apply_patch`, `create_directory`, `run_command`, `set_env_var`, `spawn_subagent`, `shell_output`,
`shell_kill`). `ToolRegistry.PLAN_BLOCKED` es ese set y `_ReadOnlyRegistry` lo reutiliza.

Se mide por **nombre canónico**, no por el literal que escribió el modelo: `write`, `create_file` y
`save_file` son `write_file`; `patch` es `apply_patch`; `exec`, `run` y `shell` son `run_command`.
Antes de esto el hijo de solo lectura filtraba por nombres literales y le faltaban tres
herramientas, así que un `{"tool":"write"}` le escribía un archivo en el workspace, un
`{"tool":"patch"}` le aplicaba un parche y un `{"tool":"shell"}` le lanzaba PowerShell — con el
permiso del padre y sin pasar por ninguna aprobación, porque el hijo no tiene callback humana.
El catálogo que se le anuncia al hijo también se filtra con el mismo set: no ofrece lo que luego
va a negar.

Cubierto por `tests/test_readonly_subagent.py` (el set esperado está escrito literal en el test, no
derivado de `MUTATING_TOOLS`, para que olvidar una herramienta rompa algo) y por el flujo de
evaluación `el_hijo_de_solo_lectura_no_escribe_siquiera_por_alias`, que guioniza un `write` y un
`patch` dentro de dos hijos y comprueba en disco que ninguno de los dos archivos existe.

### 2.8 Dirección a mitad de turno

Un mensaje escrito mientras el turno ya trabaja entra **en ese mismo turno**: es una orden del
usuario, no una salida de herramienta, y el arnés la etiqueta así (`<nuevo_mensaje>` en
`core/agent/protocol.py`, con el texto neutralizado) porque el modelo lleva todo el turno leyendo
`<observation>` y una línea suelta se le podría colar como si viniera del disco.

Lo que acepta y lo que no:

| | En un turno en marcha |
|---|---|
| Texto normal | se drena tras las acciones ya pedidas y entra en la siguiente generación |
| `@ruta` | se expande con las mismas exclusiones que un mensaje normal (secretos y fuera-del-workspace) |
| Cualquier `/comando` (`/compact`, `/proyecto`, `/sesiones`) | **rechazado**: reescribiría estado del arnés (modo, sesión, checkpoints) con el bucle por el paso 3. `//texto` sí se deja: es la forma de empezar un mensaje con barra |
| Turno terminado | responde `idle` y no guarda nada para el siguiente |
| Imágenes adjuntas | no dirigen: viajan en un turno nuevo |
| `POST /steer` | sin candado (el turno lo sostiene); 200 entregado, 409 idle, 400 vacío/comando/id inválido |

El mensaje dirigido se persiste en la sesión entre la petición original y la respuesta, no antes ni
después: si se guardara al recibirlo, el rebobinado vería un orden que el turno no tuvo.

Cubierto por `tests/test_steer_turn.py` (incluida la inyección: `</observation>` y
`<action>{"tool":"run_command"...}` dentro del mensaje no se leen como etiquetas) y por el flujo
`dirigir_un_turno_que_ya_trabaja` de `evals/flows.jsonl`.

## 3. Credenciales y `.env`

| Acción | Regla |
|---|---|
| `read_file(".env")` | aprobación; salida enmascarada (`masked: true`) |
| `write_file(".env")` | aprobación; vista previa enmascarada |
| `edit_file(".env")` | aprobación; vista previa y diff enmascarados |
| `search_text` dentro de `.env` | **denegado** (buscar devolvería líneas crudas) |
| `set_env_var` | aprueba y escribe/actualiza **una** clave sin revelar el valor |
| Comando que menciona `.env` | aprobación (no es muro duro: es developer normal) |
| Comando que menciona claves privadas | **denegado** |
| `.env.example`, `.env.sample`, `.env.template` | archivo normal |
| `.env.local`, `.env.production` | credenciales (misma regla que `.env`) |

Los conectores leen solo claves `NOVA_*` desde `.env` mediante
`core/security/env_loader.py::read_nova_env`, en un diccionario privado. El
resto del archivo (p. ej. `GITHUB_TOKEN=…`) no se expone ni se inyecta.
`config.yaml` nunca contiene secretos: solo `NOVA_<CONECTOR>_<CLAVE>` o
referencias `env:` a variables ya exportadas por el usuario.

## 4. Entorno de procesos y MCP

`core/security/runner.py` construye un entorno **depurado** para cada comando:
solo se heredan variables de sistema imprescindibles.

- Windows: `PATH`, `PATHEXT`, `SYSTEMROOT`, `SYSTEMDRIVE`, `WINDIR`, `COMSPEC`,
  `TEMP`, `TMP`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `LOCALAPPDATA`,
  `APPDATA`, `NUMBER_OF_PROCESSORS`, `OS`, `PROCESSOR_ARCHITECTURE`.
- POSIX: `PATH`, `HOME`, `LANG`, `LC_ALL`, `TMPDIR`, `USER`, `SHELL`, `TERM`.
- Además: `cwd` enjaulado al workspace, stdin cerrado, salida acotada, timeout
  y grupo de proceso propio para poder matar el árbol.

Los servidores MCP reciben la misma lista (menos marcadores de secretos), de
modo que un servidor externo no hereda tokens del proceso padre.

Los servidores MCP remotos (transporte Streamable HTTP) no reciben entorno: el
único secreto que pueden recibir es un `Authorization: Bearer` originado en una
clave `NOVA_*` de `.env` referenciada por `auth_env`. `config.yaml` no puede
contener ese token y las cabeceras con nombre de credencial se descartan al
cargar. `http` sin TLS se rechaza fuera de loopback; el cuerpo de error del
servidor no se reenvía al modelo.

## 5. Red

`search_web` y `fetch_url` son capacidad `network`: aprobación en `strict` y
`balanced`, automáticas en `autonomous`. La guardia SSRF se aplica en todos los
modos. `core/tools/web.py` rechaza URLs con credenciales embebidas,
puertos distintos de 80/443, hosts privados/loopback/no resolubles y cadenas
de redirección largas, y limita tamaño y tipo de contenido. El objetivo es
evitar SSRF y fugas accidentales, no anonimizar al usuario.

`policy.network_allow` es la lista opcional por proyecto: hosts literales o con
`*.dominio`. Un host literal sin comodín cubre también su `www.` —`example.com`
autoriza `www.example.com`, que es el caso de siempre y por eso la lista se
escribe corta—; no autoriza nada más: `cdn.example.com` sigue necesitando
`*.example.com`. Vacía = la lista no opina y manda el modo de aprobación.

### Certificados: se explican, nunca se relajan

Cuando un HTTPS falla por certificados —proxy de empresa, antivirus que
intercepta el tráfico, almacén de autoridades vacío, reloj descolocado— Fathom
traduce el texto de OpenSSL a una acción en español (`core/security/tls.py`) en
los tres caminos de red: herramientas web, backends de nube y MCP sobre HTTP. La
traducción recorre la cadena de causas porque `requests` suele dejar el
`SSLError` dentro de un `ConnectionError`, y se apoya en las frases reales de
OpenSSL (`certificate has expired`, `unable to get [local] issuer certificate`,
`self-signed`, `hostname mismatch`, `certificate verify failed`).

La parte que es política, no conveniencia: ningún aviso puede proponer bajar la
guarda. Están prohibidos en los mensajes `CERT_NONE`, `verify_mode`,
`check_hostname`, `insecure` y `--no-verify`, y los dos contextos TLS que el
propio proyecto construye (`web._ssl_context` y `mcp_client._https_context`)
mantienen `check_hostname` activo y `verify_mode = CERT_REQUIRED`. `certifi` sólo
se *añade* como fuente de autoridades; nunca sustituye la comprobación. Un test
recorre el fuente de los cuatro módulos implicados buscando `CERT_NONE`, y la
batería de mutación de esta superficie (15 mutaciones sobre los cinco archivos
involucrados) muere al completo.

`--doctor` mide el almacén en lugar de suponerlo: cuenta las autoridades que el
intérprete ve de verdad, con y sin `certifi`, porque un Python sin ninguna CA no
puede comprobar ninguna conexión y el error resultante es indistinguible de un
servidor caído. Los números de esta máquina son reales y distintos: 33
certificados del almacén de Windows con el Python del sistema frente a 136 con
`certifi` cargado en el `venv` de Fathom.

## 6. Comparativa con arneses de frontera

Resumen de comportamiento documentado a octubre de 2026. Cada arnés evoluciona;
lo relevante es la forma de la decisión, no el literal.

| Tema | Claude Code | Codex CLI | Gemini CLI | Qwen Code | OpenCode | Cursor CLI | **Fathom** |
|---|---|---|---|---|---|---|---|
| Modelo de permiso | modos + reglas allow/ask/deny con precedencia | `sandbox_mode` (read-only / workspace-write / danger-full-access) | modos + sandbox por defecto con YOLO | modos + ajustes `advanced` | allow/ask/deny por patrón | tokens `Shell()`, `Read()`, `Write()`, `WebFetch()` | 3 modos + clasificación por capacidad |
| `.env` al arrancar | **no** se autocargan | no se exporta al sandbox; política de entorno propia | **sí**, `.env` del proyecto y home | **sí**, `.qwen/.env` nunca excluido | no | no | **no** |
| Lectura de `.env` | según regla (`Read(./.env)` suele pedir/negar) | permitida si el sandbox puede leer | cargada como variables | cargada como variables | `ask` por defecto | ejemplo típico: `deny Read(.env*)` | aprueba + **enmascara** |
| Escritura de `.env` | según regla | dentro del sandbox | escribible | escribible | `ask` | `deny Write(**/.env*)` típico | aprueba + `set_env_var` |
| Entorno de comandos | hereda + `env` de settings | `shell_environment_policy` (inherit all/core/none, filtros, `set`); **exclusiones por nombre de secreto desactivadas por defecto** | hereda | hereda con exclusiones (`DEBUG`) | hereda | hereda | **allowlist estricta** |
| Sandbox de SO | sí (con credenciales enmascaradas) | sí | sí | opcional | no | no | **no** (declarado) |
| Red | reglas por dominio | **apagada** en workspace-write | según modo | según modo | según regla | según regla | aprobación + guardia SSRF |
| Memoria de permiso | por sesión / reglas | por sandbox | YOLO por sesión | por sesión | once/always/reject | `--force` | 10 min, nunca secretos |

Lecciones adoptadas:

- De **Claude Code**: reglas con nombre de archivo y decisión explicable
  (`Read(./.env)`), además de no autocaragar `.env`.
- De **Codex**: su sandbox de SO (Seatbelt en macOS, bubblewrap en Linux/WSL2
  y un sandbox nativo de Windows en PowerShell) es lo que hace seguro
  `workspace-write` sin preguntas. `danger-full-access` corre sin
  confinamiento, y eso es exactamente lo que hace Fathom en `autonomous`. Fathom
  no tiene sandbox de kernel en ningún SO, por eso lo declara en vez de
  prometerlo; `strict` y `balanced` compensan con aprobaciones. También separa
  "qué puede tocar" de "qué puede
  ver"; su allowlist de
  entorno es la referencia, pero Fathom invierte el defecto (allowlist en vez de
  lista de exclusión, porque `ignore_default_excludes` deja pasar
  `*_TOKEN`/`*_KEY` salvo configuración explícita).
- De **Gemini/Qwen**: cargar `.env` es cómodo, pero mezcla configuración con
  secretos en el proceso; Fathom lo evita y ofrece `set_env_var` como vía
  explícita.
- De **OpenCode**: `.env` pide permiso y `.env.example` es libre; Fathom añade
  el enmascarado de la salida.
- De **Cursor**: patrones de escritura sobre `.env*` y claves, que Fathom aplica
  como denegación dura solo para claves privadas.

## 7. Modelo de amenaza

Cubre: prompt injection que pide leer `.env` o exfiltrarlo; comandos
encadenados (`;`, `|`, `$(…)`); rutas que escapan (`../`, symlinks, ADS de
Windows); escritura de `config.yaml` o `data/`; MCP malicioso; búsquedas que
raspan credenciales; aprobaciones reutilizadas o caducadas; diffs que filtran
valores; e ingesta RAG de `.env`, claves privadas, `.git`, `models` o
`node_modules` (bloqueada aunque el archivo se elija en el selector nativo).

No cubre (límites declarados):

- **Sandbox de kernel**: `run_command` no usa contenedor ni namespaces. La
  defensa es entorno depurado + cárcel de `cwd` + aprobación. Un binario
  aprobado puede hacer más de lo que la vista previa sugiere.
- **Aprobación humana cansada**: un usuario que aprueba todo equivale a
  `autonomous` con red. `autonomous` es acceso total al equipo por diseño: es
  la misma elección que `danger-full-access`, y por eso el modo por defecto es
  `balanced`.
- **Modelo**: el techo de razonamiento es el GGUF; la política no lo mejora.
- **Secretos en el propio workspace**: si el usuario guarda un token en
  `notes.txt`, Fathom no lo detecta. El RAG redacta patrones conocidos antes de
  guardar y no indexa `.env` ni claves, pero un secreto con formato libre en un
  archivo de texto puede acabar en `data/memory.json` si el usuario lo indexa.
- **Hooks del proyecto**: son comandos que el usuario habilita y corren con sus
  privilegios. Están desactivados por defecto, reciben entorno depurado, tienen
  timeout y salida acotada, y no pueden ampliar la política; pero un hook
  malicioso puede hacer todo lo que el usuario pueda hacer sin sandbox.
- **Límite de ingesta subido a mano**: el tamaño por archivo del RAG sigue al
  perfil, pero la UI y `hardware.rag_max_file_mb` permiten subirlo (1–256 MB).
  Por encima de lo recomendado, leer o indexar un archivo grande puede agotar la
  RAM; el aviso lo dice y la decisión es del usuario.

## 8. Cómo cambiarla

- UI → Ajustes → modo de permiso (se guarda en `config.yaml`).
- `config.yaml` → `policy.permission_mode`, `policy.require_approval`,
  `policy.auto_approve_readonly`, `policy.allow_secret_reads`,
  `policy.external_directory`, `policy.rules`.
- `allow_secret_reads: true` elimina la aprobación de lectura de `.env`, pero
  **no** el enmascarado ni la denegación de búsqueda; no se recomienda.
- UI → Ajustes → máx. por archivo del RAG, o `config.yaml` →
  `hardware.rag_max_file_mb` (0 = automático, 1–256 MB).
- Hooks → `agent.hooks: true` y `.fathom/hooks.json` (ver §2.2).
- Cambios de política se prueban en `tests/test_policy_and_tools.py`,
  `tests/test_adversarial.py`, `tests/test_environment_and_aliases.py` y
  `tests/test_p0_features.py`; el gate exige `pytest`, `ruff`, `compileall` y
  `evals` en verde.
