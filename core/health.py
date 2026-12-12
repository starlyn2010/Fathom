"""Installation checks for `nova --doctor`.

Everything here is deterministic and cheap: no model load, no network call,
no subprocess. A check never echoes a credential; when a key is present it is
reported as "present" only.
"""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

from core.config import (
    BACKEND_CHOICES,
    Settings,
    effective_context_window,
    effective_output_tokens,
    uses_cloud_api,
)
from core.llm.api_client import normalize_provider, provider_spec
from core.llm.types import LLMUnavailable
from core.memory import session_manager
from core.security.hooks import HookRunner

MIN_PYTHON = (3, 10)
MIN_FREE_GB = 1.0
LOCAL_BACKENDS = frozenset({"llama_cpp", "local", "auto", "ollama"})
LSP_SERVERS = ("pyright-langserver", "pylsp", "typescript-language-server")
STATUS_ORDER = {"ok": 0, "warn": 1, "fail": 2}


@dataclass(frozen=True)
class Check:
    key: str
    status: str
    detail: str
    hint: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {"key": self.key, "status": self.status, "detail": self.detail, "hint": self.hint}


def _ok(key: str, detail: str, hint: str = "") -> Check:
    return Check(key, "ok", detail, hint)


def _warn(key: str, detail: str, hint: str = "") -> Check:
    return Check(key, "warn", detail, hint)


def _fail(key: str, detail: str, hint: str = "") -> Check:
    return Check(key, "fail", detail, hint)


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _is_loopback(url: str) -> bool:
    try:
        host = str(urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "::1", "localhost"}


def check_python() -> Check:
    version = platform.python_version()
    if sys.version_info[:2] < MIN_PYTHON:
        return _fail(
            "python",
            f"{version} en {sys.executable}",
            f"hace falta Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} o superior.",
        )
    return _ok("python", f"{version} en {sys.executable}")


def check_deps(backend: str) -> Check:
    cloud = uses_cloud_api(backend)
    required = [] if not cloud else ["requests"]
    if str(backend or "").lower() in {"llama_cpp", "local", "auto"}:
        required.append("llama_cpp")
    missing = [name for name in required if not _module_available(name)]
    if missing:
        return _fail(
            "deps",
            "faltan " + ", ".join(missing),
            f"pip install {' '.join(missing)}",
        )
    detail = "requeridas ok" + (f" ({', '.join(required)})" if required else " (backend sin dependencias extra)")
    if not _module_available("webview"):
        return _warn("deps", detail + "; falta pywebview para la GUI", "pip install pywebview")
    return _ok("deps", detail + "; pywebview ok")


def check_backend(settings: Settings) -> Check:
    llm = settings.llm
    backend = str(llm.backend or "").strip().lower()
    known = LOCAL_BACKENDS | frozenset(BACKEND_CHOICES)
    if backend not in known:
        return _fail(
            "backend",
            f"desconocido: {backend or '(vacío)'}",
            "usa llama_cpp, ollama, gemini, groq, anthropic, openai o api en llm.backend.",
        )
    context = effective_context_window(llm)
    output = effective_output_tokens(llm)
    detail = f"{backend} | contexto {context} | salida {output}"
    if output >= context:
        return _warn(
            "backend",
            detail,
            "max_tokens no debería igualar o superar el contexto; deja espacio para el prompt.",
        )
    return _ok("backend", detail)


def _discover_model(models_dir: str) -> str:
    try:
        names = sorted(name for name in os.listdir(models_dir) if name.endswith(".gguf"))
    except OSError:
        return ""
    return os.path.join(models_dir, names[0]) if names else ""


def check_model(settings: Settings, project_root: str) -> Check:
    llm = settings.llm
    backend = str(llm.backend or "").strip().lower()
    if uses_cloud_api(backend):
        provider = normalize_provider(backend) if backend != "api" else normalize_provider(llm.api_provider)
        provider = provider or ("" if backend == "api" else backend)
        model = str(llm.api_model or "").strip()
        if not model and provider:
            try:
                model = str(provider_spec(provider)["default_model"])
            except LLMUnavailable:
                model = ""
        if not model:
            return _fail(
                "model",
                "sin modelo de API",
                "fija llm.api_model (por ejemplo gemini-2.5-flash o deepseek-chat).",
            )
        return _ok("model", f"{provider or 'api'}: {model}")
    if backend == "ollama":
        return _ok("model", f"{llm.model} en {llm.host}")
    path = str(llm.model_path or "").strip()
    if path and not os.path.isabs(path):
        path = os.path.join(project_root, path)
    path = path or _discover_model(os.path.join(project_root, "models"))
    if not path:
        return _fail(
            "model",
            "sin GGUF en models/ ni llm.model_path",
            "descarga un modelo desde la GUI o fija llm.model_path.",
        )
    if not os.path.isfile(path):
        return _fail("model", f"no existe: {path}", "revisa llm.model_path o vuelve a descargar el GGUF.")
    size_mb = os.path.getsize(path) / (1024 * 1024)
    if size_mb <= 0:
        return _fail("model", f"vacío: {os.path.basename(path)}", "el archivo GGUF está corrupto; descárgalo de nuevo.")
    return _ok("model", f"{os.path.basename(path)} ({size_mb:.0f} MB)")


def _credential_provider(settings: Settings, project_root: str, env: Dict[str, str] | None) -> str:
    backend = str(settings.llm.backend or "").strip().lower()
    if backend != "api":
        return normalize_provider(backend) or backend
    hinted = normalize_provider(settings.llm.api_provider)
    if hinted:
        return hinted
    from core.llm.api_client import uses_local_server

    if uses_local_server(settings.llm.api_base_url):
        # Un servidor local habla el dialecto de OpenAI y no tiene clave: adivinar por claves
        # fallaría siempre, así que aquí el proveedor es el que marca la propia URL.
        return "openai"
    for candidate in ("gemini", "groq", "openai", "anthropic"):
        try:
            _resolve_key(candidate, project_root, env)
            return candidate
        except LLMUnavailable:
            continue
    return ""


def _resolve_key(provider: str, project_root: str, env: Dict[str, str] | None, key_env: str = "") -> str:
    from core.llm.api_client import resolve_api_key

    return resolve_api_key(provider, project_root, env=env, key_env=key_env)


def check_credentials(settings: Settings, project_root: str, env: Dict[str, str] | None) -> Check:
    backend = str(settings.llm.backend or "").strip().lower()
    if not uses_cloud_api(backend):
        return _ok("credentials", "el backend local no usa claves")
    provider = _credential_provider(settings, project_root, env)
    if not provider:
        return _fail(
            "credentials",
            "backend 'api' sin proveedor ni clave "
            "(NOVA_GEMINI_API_KEY, NOVA_GROQ_API_KEY, NOVA_ANTHROPIC_API_KEY, NOVA_OPENAI_API_KEY)",
            "añade una de esas claves a .env.",
        )
    try:
        spec = provider_spec(provider)
    except LLMUnavailable as exc:
        return _fail("credentials", str(exc))
    key_env = settings.llm.api_key_env if provider == normalize_provider(backend) else ""
    from core.llm.api_client import uses_local_server

    if uses_local_server(settings.llm.api_base_url):
        return _ok(
            "credentials",
            f"{provider} apunta a {settings.llm.api_base_url}, servidor local sin clave",
        )
    try:
        _resolve_key(provider, project_root, env, key_env=key_env)
    except LLMUnavailable as exc:
        return _fail("credentials", str(exc))
    name = key_env or str(spec["key_env"])
    return _ok(
        "credentials",
        f"{name} presente (sin probar contra el servidor)",
        "el primer turno confirmará la clave; no se gasta cuota en --doctor.",
    )


def check_workspace(settings: Settings) -> Check:
    root = str(settings.policy.workspace_root or "").strip()
    if not root or not os.path.isdir(root):
        return _fail("workspace", f"no existe: {root or '(vacío)'}", "revisa policy.workspace_root.")
    if not os.access(root, os.R_OK | os.W_OK):
        return _warn("workspace", f"sin permisos de lectura/escritura: {root}", "elige una carpeta propia del usuario.")
    return _ok("workspace", root)


def _writable_ancestor(target: str) -> bool:
    current = os.path.abspath(target)
    while True:
        if os.path.exists(current):
            return os.path.isdir(current) and os.access(current, os.W_OK)
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def check_sessions(session_dir: str = "") -> Check:
    target = session_dir or session_manager.DATA_DIR
    if os.path.exists(target) and not os.path.isdir(target):
        return _warn("sessions", f"no es una carpeta: {target}", "borra o renombra ese archivo.")
    if os.path.isdir(target):
        if os.access(target, os.W_OK):
            return _ok("sessions", target)
        return _warn("sessions", f"sin permiso de escritura: {target}", "las sesiones no se guardarán.")
    if _writable_ancestor(os.path.dirname(target) or "."):
        return _ok("sessions", f"{target} (se creará al guardar)")
    return _warn("sessions", f"no se puede crear {target}", "revisa permisos de data/")


def check_hooks(settings: Settings) -> Check:
    if not settings.hooks_enabled:
        return _ok("hooks", "desactivados")
    runner = HookRunner(settings.policy.workspace_root, enabled=True)
    if runner.load_error:
        return _fail("hooks", runner.load_error, "corrige .fathom/hooks.json o desactiva agent.hooks.")
    if runner.errors:
        return _warn("hooks", "; ".join(runner.errors[:3]), "revisa las entradas de .fathom/hooks.json.")
    total = sum(len(items) for items in runner.hooks.values())
    if total == 0:
        return _warn("hooks", "activados sin hooks en .fathom/hooks.json", "añade un hook o desactiva agent.hooks.")
    http = sum(1 for items in runner.hooks.values() for hook in items if getattr(hook, "url", ""))
    return _ok(
        "hooks",
        f"{total} hook(s) cargados"
        + (f", {http} por HTTP" if http else ""),
    )


def check_lsp(settings: Settings, which: Callable[[str], str | None] = shutil.which) -> Check:
    if not settings.policy.lsp_enabled:
        return _ok("lsp", "desactivado (opt-in)")
    found = [name for name in LSP_SERVERS if which(name)]
    if not found:
        return _warn(
            "lsp",
            "activado pero sin servidor de lenguaje instalado",
            "instala pyright/pylsp/typescript-language-server o desactiva policy.lsp_enabled.",
        )
    return _ok("lsp", "servidores: " + ", ".join(found))


def check_mcp(settings: Settings, which: Callable[[str], str | None] = shutil.which) -> Check:
    if not settings.mcp.enabled:
        return _ok("mcp", "desactivado")
    servers = [server for server in settings.mcp.servers if getattr(server, "enabled", True)]
    if not servers:
        return _warn("mcp", "activado sin servidores configurados", "añade mcp.servers o desactívalo.")
    missing: List[str] = []
    invalid: List[str] = []
    for server in servers:
        transport = str(getattr(server, "transport", "stdio") or "stdio").lower()
        if transport == "http":
            url = str(getattr(server, "url", "") or "").strip()
            if not url.startswith("https://") and not (url.startswith("http://") and _is_loopback(url)):
                invalid.append(server.name)
            continue
        command = str(getattr(server, "command", "") or "").strip()
        if not command or not which(command):
            missing.append(server.name)
    if invalid:
        return _fail("mcp", "URL no válida en: " + ", ".join(invalid), "usa https o http solo en loopback.")
    if missing:
        return _warn("mcp", "comando no encontrado en PATH: " + ", ".join(missing), "revisa mcp.servers[].command.")
    return _ok("mcp", f"{len(servers)} servidor(es) configurados")


def check_tls(informe: Dict[str, Any] | None = None) -> Check:
    """De dónde saca este Python las autoridades de certificación, medido y no supuesto."""
    from core.security.tls import trust_store

    datos = informe or trust_store()
    tienda = int(datos.get("tienda") or 0)
    bundle = int(datos.get("bundle") or 0)
    certifi = str(datos.get("certifi") or "")
    if tienda == 0 and bundle == 0:
        return _fail(
            "tls",
            "sin ninguna autoridad de certificación en este Python",
            "ejecuta Nova con venv\\Scripts\\python.exe o instala certifi: sin CA no hay HTTPS.",
        )
    if not certifi:
        return _warn(
            "tls",
            f"{tienda} certificados del almacén del sistema y ningún certifi",
            "un almacén corto falla con proxies de empresa o antivirus que interceptan HTTPS; "
            "instala certifi en el entorno de Nova (venv\\Scripts\\python -m pip install certifi).",
        )
    if bundle == 0:
        return _warn(
            "tls",
            f"certifi está pero su paquete no cargó ({tienda} certificados del sistema)",
            "reinstala certifi: el archivo de su paquete no se pudo leer.",
        )
    return _ok("tls", f"{tienda} del sistema, {bundle} cargando certifi ({certifi})")


def check_sandbox(settings: Settings, probe: Callable[[int], Dict[str, Any]] | None = None) -> Check:
    """Whether commands really run inside an OS resource jail -- measured, not assumed."""
    from core.security.job import MIN_MEMORY_MB, describe_platform, verify_enforcement

    configured = int(settings.limits.command_memory_mb or 0)
    platform = describe_platform(configured)
    if configured <= 0:
        return _warn(
            "sandbox",
            "apagado (agent.command_memory_mb = 0)",
            "un comando desbocado puede tumbarte la máquina; sube el tope si puedes.",
        )
    if not platform["soporte"]:
        return _warn("sandbox", platform["mecanismo"], "sin mecanismo del SO, los topes no aplican.")
    measure = probe or (lambda ceiling: verify_enforcement(ceiling_mb=ceiling))
    try:
        result = measure(min(configured, MIN_MEMORY_MB))
    except Exception as exc:
        return _warn("sandbox", f"la prueba de la cárcel no corrió: {type(exc).__name__}")
    detail = f"{platform['mecanismo']} | {platform['memoria_mb']} MB por comando"
    if result.get("aplicada") is True:
        return _ok(
            "sandbox",
            detail + f" | verificado: {result.get('pidio_mb')} MB rechazados bajo {result.get('techo_mb')} MB",
        )
    if result.get("aplicada") is None:
        return _warn("sandbox", detail, result.get("motivo") or "no se pudo medir la cárcel.")
    return _warn(
        "sandbox",
        detail + " | LA PRUEBA ASIGNÓ MEMORIA: el tope no se está aplicando",
        "este proceso puede estar dentro de otro job del SO o la asignación falló;"
        " mientras tanto no confíes en el techo para aislar comandos.",
    )


def check_disk(project_root: str) -> Check:
    try:
        usage = shutil.disk_usage(project_root)
    except OSError:
        return _warn("disk", "no se pudo medir el espacio libre")
    free_gb = usage.free / (1024 ** 3)
    if free_gb < MIN_FREE_GB:
        return _warn("disk", f"{free_gb:.1f} GB libres", "libera espacio: los modelos GGUF pesan ~1 GB.")
    return _ok("disk", f"{free_gb:.1f} GB libres")


def run_checks(
    settings: Settings,
    *,
    project_root: str = "",
    env: Dict[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    session_dir: str = "",
) -> List[Check]:
    root = os.path.abspath(project_root or settings.base_path or ".")
    backend = str(settings.llm.backend or "").strip().lower()
    return [
        check_python(),
        check_deps(backend),
        check_tls(),
        check_backend(settings),
        check_model(settings, root),
        check_credentials(settings, root, env),
        check_workspace(settings),
        check_sessions(session_dir),
        check_hooks(settings),
        check_sandbox(settings),
        check_lsp(settings, which),
        check_mcp(settings, which),
        check_disk(root),
    ]


def overall_status(checks: List[Check]) -> str:
    worst = "ok"
    for check in checks:
        if STATUS_ORDER.get(check.status, 0) > STATUS_ORDER[worst]:
            worst = check.status
    return worst


def to_payload(checks: List[Check]) -> Dict[str, Any]:
    return {"status": overall_status(checks), "checks": [check.to_dict() for check in checks]}


def format_check(check: Check) -> str:
    line = f"[{check.status}] {check.key}: {check.detail}"
    return f"{line} -> {check.hint}" if check.hint else line
