"""Deterministic capability policy: path jail, command classification, approvals.

The policy is the single trust boundary between model output and the machine.
It never calls an LLM and must stay cheap enough for a 4 GB laptop.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from core.config import PermissionRule, PolicySettings


class Capability(str, Enum):
    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    NETWORK = "network"
    COMPUTE = "compute"
    AGENT = "agent"
    MCP = "mcp"


TOOL_CAPABILITIES: Dict[str, Capability] = {
    "read_file": Capability.READ,
    "list_directory": Capability.READ,
    "glob": Capability.READ,
    "create_directory": Capability.WRITE,
    "search_text": Capability.READ,
    "write_file": Capability.WRITE,
    "edit_file": Capability.WRITE,
    "apply_patch": Capability.WRITE,
    "run_command": Capability.EXEC,
    "shell_output": Capability.READ,
    "shell_kill": Capability.EXEC,
    "search_web": Capability.NETWORK,
    "fetch_url": Capability.NETWORK,
    "set_env_var": Capability.WRITE,
    "calculate_math": Capability.COMPUTE,
    "spawn_subagent": Capability.AGENT,
    "load_skill": Capability.READ,
    "todo_write": Capability.COMPUTE,
    "run_diagnostics": Capability.READ,
    "lsp": Capability.READ,
}

ACTION_ALLOW = "allow"
ACTION_DENY = "deny"
ACTION_APPROVAL = "approval"

ENV_SECRET_NAMES = {
    ".env",
    "credentials.json",
    "secrets.json",
    "user_settings.json",
    "token.json",
    "auth.json",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
}
ENV_SECRET_PREFIXES = (".env.",)
ENV_SECRET_SUFFIXES = (".env",)
ENV_TEMPLATE_NAMES = {".env.example", ".env.sample", ".env.template", ".env.dist"}

PRIVATE_KEY_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
PRIVATE_KEY_PREFIXES = ("id_rsa.", "id_rsa_", "id_ed25519.", "id_ed25519_", "id_ecdsa")
PRIVATE_KEY_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".keystore", ".kdbx", ".ppk")

# Kept for callers that only need "is this sensitive?".
SECRET_NAMES = ENV_SECRET_NAMES | PRIVATE_KEY_NAMES
SECRET_PREFIXES = ENV_SECRET_PREFIXES + PRIVATE_KEY_PREFIXES
SECRET_SUFFIXES = ENV_SECRET_SUFFIXES + PRIVATE_KEY_SUFFIXES
PROTECTED_DIRS = {".git", "venv", "models", "node_modules", "__pycache__", ".qoder", "data", "logs"}
PROTECTED_WRITE_NAMES = {"config.yaml", "config.yml"}
PROTECTED_READ_PARTS = {".git", "models", "node_modules"}
# These names are only off-limits while the workspace IS Nova's own repo: they hold
# its state and its config. In a project folder of the user's choosing, a `data/`
# directory or a `config.yaml` are ordinary files he asked Nova to build.
HARNESS_ONLY_DIRS = {"models", "data", "logs"}
HARNESS_ONLY_NAMES = {"config.yaml", "config.yml"}

# Spanish folder names the model writes naturally. They are not real paths on
# an English Windows install, so resolve them against the user profile instead
# of failing (the trace showed the model guessing "C:\Users\TuNombre\Desktop").
HOME_ALIASES = {
    "escritorio": "Desktop",
    "inicio": "",
    "documentos": "Documents",
    "descargas": "Downloads",
    "imagenes": "Pictures",
    "imágenes": "Pictures",
    "musica": "Music",
    "música": "Music",
    "videos": "Videos",
    "vídeos": "Videos",
    # English names only win when no real workspace folder has that name.
    "desktop": "Desktop",
    "home": "",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
}
CONDITIONAL_ALIASES = {
    "desktop",
    "home",
    "documents",
    "downloads",
    "pictures",
    "music",
    "videos",
}

# Models write "C:\Users\TuNombre\Desktop" or "C:\Users\Usuario\..." from
# templates. Only remapped when that exact path does not exist and the tail is
# a known shell folder, so a real user literally named "Usuario" is unaffected.
PLACEHOLDER_USERS = {
    "usuario",
    "usuario1",
    "user",
    "username",
    "tu_nombre",
    "tunombre",
    "your_name",
    "yourname",
    "nombre",
    "ejemplo",
    "example",
    "admin",
    "home",
}
PLACEHOLDER_TAILS = {
    "desktop",
    "escritorio",
    "documents",
    "documentos",
    "downloads",
    "descargas",
    "pictures",
    "imagenes",
    "imágenes",
    "music",
    "musica",
    "música",
    "videos",
    "vídeos",
}

PERMISSION_MODES = ("strict", "balanced", "autonomous")
DEFAULT_PERMISSION_MODE = "balanced"
GRANT_SECONDS = 600

# PowerShell/cmd chaining, substitution and redirection. Any of these means the
# command is no longer a single read-only inspection and must be human-approved.
SHELL_METACHARACTERS = re.compile(r"[;|&\n\r`<>]|\$\(|\$\{|\$env:|\$[A-Za-z_]|%[A-Za-z_][A-Za-z0-9_]*%")
WINDOWS_SWITCH = re.compile(r"^/[A-Za-z]{1,3}$")

# Textos que el shell ejecuta como comandos propios: sustituciones (`$(...)`,
# contrabarras) y el payload de un envoltorio entre comillas.
SUBSTITUTION_PAYLOAD = re.compile(r"\$\(([^()]*)\)|`([^`]+)`")
QUOTED_PAYLOAD = re.compile(r'"([^"]*)"|\'([^\']*)\'')
# Flags que convierten el siguiente texto entre comillas en un comando a ejecutar.
WRAPPER_FLAG = re.compile(r"(?:^|\s)(?:/[ck]\b|-c\b|--?c(?:ommand)?\b|-e\b)\s+[\"']", re.IGNORECASE)


def command_segments(raw: str) -> List[str]:
    """Trocea una línea de shell en los comandos que realmente se ejecutan.

    Los separadores son `&&`, `||`, `;`, `|`, el `&` de cmd y el cambio de
    línea, siempre respetando comillas: `npm run test && curl http://x` son dos
    tramos, pero `echo "a && b"` sigue siendo uno.
    """
    text = str(raw or "")
    segments: List[str] = []
    current: List[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'":
            quote = char
            current.append(char)
            index += 1
            continue
        if char in ";|&\n\r":
            if char in "&|" and text[index + 1 : index + 2] == char:
                index += 1
            segments.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    segments.append("".join(current))
    return [segment.strip() for segment in segments if segment.strip()]


def quoted_payloads(text: str) -> List[str]:
    return [value for groups in QUOTED_PAYLOAD.findall(text) for value in groups if value]


def executable_pieces(command: str, _depth: int = 0) -> List[str]:
    """Todos los comandos que el shell va a ejecutar, uno por pieza.

    Es el conjunto que una regla `allow` tiene que cubrir entero. Entran los
    tramos separados por `&&`/`;`/`|`, lo que sustituye `$(...)` o contrabarras,
    y el payload de un envoltorio (`cmd /c "..."`, `sh -c '...'`, `-Command`).
    El argumento entre comillas de un comando normal (`git commit -m "a && b"`)
    NO es una pieza: no se ejecuta.
    """
    pieces: List[str] = []
    for segment in command_segments(command):
        pieces.append(segment)
        if _depth >= 2:
            continue
        nested: List[str] = [
            value for groups in SUBSTITUTION_PAYLOAD.findall(segment) for value in groups if value
        ]
        if WRAPPER_FLAG.search(segment):
            nested.extend(quoted_payloads(segment))
        for payload in nested:
            pieces.extend(executable_pieces(payload, _depth + 1))
    return pieces


def rule_subjects(command: str) -> List[str]:
    """Textos contra los que puede casar una regla para este comando.

    Es un sobrecjunto deliberado de `executable_pieces`: también se miran las
    comillas sin envoltorio, para que un `deny` alcance lo que vaya escondido
    dentro de un envoltorio que el detector no conozca. Negar por si acaso es
    el lado seguro de equivocarse.
    """
    subjects: List[str] = []
    for piece in executable_pieces(command):
        subjects.append(piece)
        subjects.extend(quoted_payloads(piece))
    return subjects


DENY_COMMAND_PATTERNS = (
    r"\brm\s+-(?:rf|fr)\s+(?:/|~|\$home)",
    r"\bformat\s+[a-z]:",
    r"\bdel\s+/[sq]\b",
    r"\brmdir\s+/s\b",
    r"remove-item\b.*-recurse",
    r"\b(shutdown|stop-computer|restart-computer)\b",
    r"\b(diskpart|mkfs|dd\s+if=|bcdedit|vssadmin)\b",
    r"\breg\s+delete\b",
    r"\bnet\s+user\b.*\/add",
    r"\bnet\s+localgroup\b.*\/add",
    r"-encodedcommand\b|\s-enc\s",
    r"invoke-expression|\biex\b",
    r"downloadstring",
    r"invoke-webrequest.*\|\s*iex",
    r"\bcurl\b.*\|\s*(?:ba)?sh",
    r"\bschtasks\b",
    r"\bnetsh\b.*firewall",
    r"\bstart-process\b|\bstart-job\b|\binvoke-command\b",
    r"\bwmic\b.*\b(process|service)\b.*\bcall\b.*\bcreate\b",
    r"\bsc(?:\.exe)?\s+create\b",
    r"\breg\s+add\b",
    r"\b(?:add|set)-mppreference\b",
    r"\\start menu\\programs\\startup",
    r"shell:startup",
    r":\(\)\s*\{.*\};\s*:",
)

READONLY_COMMANDS = (
    "dir",
    "ls",
    "get-childitem",
    "gci",
    "cat",
    "type",
    "get-content",
    "gc",
    "where",
    "whoami",
    "pwd",
    "get-location",
    "echo",
    "select-string",
    "findstr",
    "tree",
    "fc",
    "git status",
    "git diff",
    "git log",
    "git show",
    "git rev-parse",
    "git --version",
    "python --version",
    "node --version",
    "npm --version",
)

NETWORK_PREFIXES = (
    "curl",
    "wget",
    "iwr",
    "invoke-webrequest",
    "invoke-restmethod",
    "ssh ",
    "scp ",
    "sftp ",
    "git push",
    "git pull",
    "git fetch",
    "git clone",
    "pip install",
    "pip3 install",
    "npm install",
    "npm i ",
    "pnpm add",
    "docker ",
    "ollama pull",
    "winget ",
    "choco ",
)


def _clean_component(part: str) -> str:
    """Normalize a path component the way Windows does (case, trailing dots/spaces)."""
    part = (part or "").strip()
    while part and part[-1] in ". ":
        part = part[:-1]
    return part.lower()


def _component_names(part: str):
    cleaned = _clean_component(part)
    if cleaned:
        yield cleaned
    if ":" in cleaned:
        for piece in cleaned.split(":"):
            piece = _clean_component(piece)
            if piece:
                yield piece


def _component_secret_level(part: str) -> str:
    """Return 'private', 'env' or '' for one path component."""
    for name in _component_names(part):
        if name in ENV_TEMPLATE_NAMES:
            continue
        if name in PRIVATE_KEY_NAMES:
            return "private"
        if any(name.startswith(prefix) for prefix in PRIVATE_KEY_PREFIXES):
            return "private"
        if name.endswith(PRIVATE_KEY_SUFFIXES):
            return "private"
        if name in ENV_SECRET_NAMES:
            return "env"
        if any(name.startswith(prefix) for prefix in ENV_SECRET_PREFIXES):
            return "env"
        if name.endswith(ENV_SECRET_SUFFIXES):
            return "env"
    return ""


def _is_secret_component(part: str) -> bool:
    return bool(_component_secret_level(part))


def mask_secret_value(value: str) -> str:
    text = str(value or "")
    if len(text) > 12:
        return f"{text[:4]}…{text[-4:]}"
    return "••••"


def mask_env_text(text: str) -> str:
    """Hide values while keeping keys and comments readable."""
    masked = []
    seen_assignment = False
    for line in str(text or "").splitlines():
        match = re.match(r"^(\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*)(.*)$", line)
        if match:
            seen_assignment = True
            masked.append(f"{match.group(1)}{mask_secret_value(match.group(2))}")
        else:
            masked.append(line)
    if not seen_assignment and text:
        return "••••••••"
    return "\n".join(masked)


_PATCH_HEADER_RE = re.compile(r"^\*\*\*\s*(Add|Update|Delete) File:\s*(.+?)\s*$")
_PATCH_BEGIN = {"*** Begin Patch", "***Begin Patch"}
_PATCH_END = {"*** End Patch", "***End Patch"}
PATCH_MARKERS = _PATCH_BEGIN | _PATCH_END


def patch_lines(text: str) -> List[str]:
    """Líneas de un parche Codex que el ejecutor va a aplicar, ni una más.

    Normaliza los tres finales de línea (un ``\\r`` suelto abre sección tanto en
    Windows como en POSIX) y corta en ``*** End Patch``: lo que venga después no
    se aplica, así que tampoco puede pedir permiso por él.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: List[str] = []
    for line in raw.split("\n"):
        if line.strip() in _PATCH_END:
            break
        lines.append(line)
    return lines


def patch_header(line: str) -> Optional[Tuple[str, str]]:
    """``(acción, ruta)`` si la línea abre una sección de archivo; ``None`` en otro caso.

    Mismo criterio que ``_parse_patch`` en el ejecutor: si aquí y allí se lee
    distinto, la política autoriza un set de archivos que no es el que se escribe.
    """
    stripped = line.strip()
    if stripped in _PATCH_BEGIN:
        return None
    match = _PATCH_HEADER_RE.match(stripped)
    if match is None:
        return None
    return match.group(1).lower(), match.group(2).strip().strip('"').strip("'")


def parse_patch_summary(text: str) -> List[Tuple[str, str]]:
    """Return ``(action, path)`` per file section without touching disk."""
    return [header for header in (patch_header(line) for line in patch_lines(text)) if header]


def subagent_tasks(args: Dict[str, Any]) -> List[str]:
    """Tasks one spawn_subagent call covers: ``task`` plus ``tasks``, deduplicated.

    The consent preview and the runner read this, so what the user approves is
    exactly what gets launched. A stray string in ``tasks`` counts as one item.
    """
    raw = args.get("tasks")
    if isinstance(raw, str):
        candidates: List[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        candidates = list(raw)
    else:
        candidates = []
    candidates.insert(0, args.get("task", ""))
    cleaned: List[str] = []
    for item in candidates:
        text = " ".join(str(item or "").split())
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def _tokenize(command: str) -> list:
    cleaned = command.replace('"', " ").replace("'", " ")
    return [token for token in re.split(r"\s+", cleaned) if token]


def _token_looks_like_path(token: str) -> bool:
    if token.startswith("--"):
        return "=" in token and _token_looks_like_path(token.split("=", 1)[1])
    if token.startswith("-"):
        return False
    if WINDOWS_SWITCH.match(token):
        return False
    if re.match(r"(?i)^hk(?:lm|cu|cr|u|cc):", token):
        return False
    return bool(re.match(r"^[.~$]|[/\\]|^[A-Za-z]:", token))


class PolicyError(Exception):
    pass


class OutsideWorkspace(PolicyError):
    """Raised when a path or command targets something outside the workspace."""

    def __init__(self, target: str, resolved: str = ""):
        self.target = str(target)
        self.resolved = str(resolved or target)
        super().__init__(f"Acceso fuera del workspace: {self.resolved}")


@dataclass(frozen=True)
class Decision:
    action: str
    capability: Capability
    reason: str
    preview: str
    secret: str = ""
    mode: str = ""
    outside: bool = False


@dataclass
class PendingApproval:
    id: str
    tool: str
    args: Dict[str, object]
    preview: str
    created_at: float = field(default_factory=time.time)

    def expired(self, ttl: float) -> bool:
        return (time.time() - self.created_at) > ttl


class PolicyEngine:
    def __init__(self, settings: PolicySettings):
        self.settings = settings
        self.root = os.path.realpath(os.path.abspath(settings.workspace_root))
        mode = str(getattr(settings, "permission_mode", DEFAULT_PERMISSION_MODE)).lower()
        self.mode = mode if mode in PERMISSION_MODES else DEFAULT_PERMISSION_MODE
        self._grants: Dict[Capability, float] = {}
        self._outside_tokens: Dict[str, float] = {}
        self._lock = threading.Lock()
        self._outside_lock = threading.Lock()
        # Which folder is Nova's own repo: only there are data/, logs/ and
        # config.yaml off-limits to the model.
        self.harness_root = self.root
        self.harness_guard = True

    @property
    def writable_guard_dirs(self) -> set:
        """Directory names the model may never write into, for this workspace."""
        if self.harness_guard:
            return PROTECTED_DIRS
        return PROTECTED_DIRS - HARNESS_ONLY_DIRS

    def set_harness_root(self, path: str) -> bool:
        """Mark Nova's own repo, so harness-only protections apply only there."""
        self.harness_root = os.path.realpath(os.path.abspath(str(path)))
        self.harness_guard = os.path.normcase(self.harness_root) == os.path.normcase(self.root)
        return self.harness_guard

    def external_action(self) -> str:
        """Allow/ask/deny for paths outside the workspace; "" follows the mode."""
        configured = str(getattr(self.settings, "external_directory", "") or "").lower()
        if configured in {"allow", "ask", "deny"}:
            return configured
        return "allow" if self.mode == "autonomous" else "ask"

    def set_mode(self, mode: str) -> str:
        candidate = str(mode or "").lower()
        self.mode = candidate if candidate in PERMISSION_MODES else DEFAULT_PERMISSION_MODE
        if self.mode == "strict":
            with self._lock:
                self._grants.clear()
        return self.mode

    def set_root(self, path: str) -> str:
        """Move the whole jail to another folder; only a human decision calls this.

        Capability grants and the one-shot outside-workspace tokens were given for
        the previous project, so they are dropped instead of travelling with it.
        """
        target = os.path.realpath(os.path.abspath(str(path)))
        self.settings = replace(self.settings, workspace_root=target)
        self.root = target
        self.harness_guard = os.path.normcase(target) == os.path.normcase(self.harness_root)
        with self._lock:
            self._grants.clear()
        with self._outside_lock:
            self._outside_tokens.clear()
        return self.root

    # ── Network allowlist ────────────────────────────────────────────
    def network_allowlist(self) -> Tuple[str, ...]:
        # config.yaml may hold "https://Example.com/x" pasted by hand; normalize
        # it the same way set_network_allow does.
        value = getattr(self.settings, "network_allow", ()) or ()
        return self.clean_network_allow(value)

    @staticmethod
    def clean_network_allow(hosts: object) -> Tuple[str, ...]:
        items = re.split(r"[\s,;]+", hosts) if isinstance(hosts, str) else list(hosts or ())
        cleaned: List[str] = []
        for item in items:
            name = str(item or "").strip().lower()
            name = re.sub(r"^https?://", "", name).rstrip(".")
            name = name.split("/", 1)[0].split(":", 1)[0]
            if not name or len(name) > 120:
                continue
            if not re.fullmatch(r"[a-z0-9.*_-]+", name):
                continue
            if name not in cleaned:
                cleaned.append(name)
        return tuple(cleaned[:50])

    def set_network_allow(self, hosts: object) -> Tuple[str, ...]:
        cleaned = self.clean_network_allow(hosts)
        self.settings = replace(self.settings, network_allow=cleaned)
        return cleaned

    def host_allowed(self, host: str) -> bool:
        name = str(host or "").strip().strip("[]").lower().rstrip(".")
        if not name:
            return False
        for pattern in self.network_allowlist():
            if fnmatch.fnmatchcase(name, pattern):
                return True
            # "example.com" also covers "www.example.com": the common case.
            if not any(char in pattern for char in "*?") and name == "www." + pattern:
                return True
        return False

    def network_verdict(self, tool: str, args: Dict[str, object]) -> Tuple[str, str]:
        """("allow"|"ask"|"deny", host) for an explicit network request.

        Only fetch_url is checked: search_web talks to a fixed search provider.
        """
        if tool != "fetch_url" or not self.network_allowlist():
            return "", ""
        try:
            host = (urlparse(str(args.get("url", ""))).hostname or "").lower()
        except ValueError:
            host = ""
        if self.host_allowed(host):
            return "allow", host
        if self.mode == "strict":
            return "deny", host
        if self.mode == "autonomous":
            return "allow", host
        return "ask", host

    def network_guard(self):
        """Callable for redirect checks; None when the allowlist does not apply."""
        if self.mode == "autonomous" or not self.network_allowlist():
            return None
        return self.host_allowed

    def grant(self, capability: Capability, seconds: float = GRANT_SECONDS) -> float:
        """Remember one capability for a short session window."""
        if capability in {Capability.AGENT, Capability.MCP}:
            return 0.0
        with self._lock:
            self._grants[capability] = time.time() + max(30.0, float(seconds))
        return max(30.0, float(seconds))

    def revoke(self, capability: Capability) -> None:
        with self._lock:
            self._grants.pop(capability, None)

    def _granted(self, capability: Capability) -> bool:
        if self.mode != "balanced":
            return False
        with self._lock:
            expires = self._grants.get(capability)
            if not expires:
                return False
            if expires <= time.time():
                self._grants.pop(capability, None)
                return False
            return True

    # ── Paths ────────────────────────────────────────────────────────
    def _remap_placeholder_user(self, text: str) -> str:
        normalized = str(text or "").replace("/", "\\")
        match = re.match(r"^([A-Za-z]:)\\Users\\([^\\]+)(\\.*)?$", normalized, re.IGNORECASE)
        if not match:
            return text
        user = match.group(2)
        tail = (match.group(3) or "").strip("\\")
        if user.lower() not in PLACEHOLDER_USERS or os.path.exists(text):
            return text
        first = tail.split("\\")[0].lower() if tail else ""
        if first and first not in PLACEHOLDER_TAILS and first not in HOME_ALIASES:
            return text
        home = os.path.expanduser("~")
        mapped = HOME_ALIASES.get(first, "")
        base = os.path.join(home, mapped) if mapped else home
        rest = tail.split("\\")[1:] if tail else []
        return os.path.join(base, *rest) if rest else base

    def _expand_alias(self, raw_path: str) -> str:
        text = str(raw_path or "").strip().strip('"').strip("'")
        if not text or text.startswith("~"):
            return text
        remapped = self._remap_placeholder_user(text)
        if remapped != text:
            return remapped
        if os.path.isabs(text):
            return text
        match = re.match(r"^([^\\/]+)([\\/].*)?$", text)
        if not match:
            return text
        head = match.group(1).lower()
        tail = match.group(2) or ""
        # Small models often copy the label from <entorno> and write
        # "Workspace/nota.txt". Treat that literal prefix as the root, unless a
        # real folder with that name exists (then the user meant it).
        if head == "workspace":
            if os.path.exists(os.path.join(self.root, match.group(1))):
                return text
            return tail.lstrip("\\/") or "."
        target = HOME_ALIASES.get(head)
        if target is None:
            return text
        if head in CONDITIONAL_ALIASES and os.path.exists(os.path.join(self.root, text)):
            return text
        base = os.path.expanduser("~")
        if target:
            base = os.path.join(base, target)
        return base + tail

    def project_candidate(self, raw_path: str) -> str:
        """Absolute path a human meant: aliases, ``~`` and relatives of the workspace.

        Used when the *user* picks a project folder. It is the same resolver the
        model's paths go through, minus the in-jail decision, so "escritorio/mi-web"
        means the same thing to both.
        """
        return self._candidate(str(raw_path or "").strip().strip('"').strip("'"))

    def _candidate(self, raw_path: str) -> str:
        expanded = self._expand_alias(raw_path)
        expanded = os.path.expandvars(os.path.expanduser(expanded))
        if os.name == "nt":
            _, remainder = os.path.splitdrive(expanded)
            if ":" in remainder:
                raise PolicyError("Acceso denegado: flujos alternativos de datos (ADS) no permitidos.")
        candidate = expanded if os.path.isabs(expanded) else os.path.join(self.root, expanded)
        return os.path.realpath(os.path.abspath(candidate))

    @staticmethod
    def _outside_key(resolved: str) -> str:
        return os.path.normcase(os.path.realpath(os.path.abspath(resolved)))

    def register_outside(self, tool: str, args: Dict[str, object], seconds: float = 0.0) -> List[str]:
        """Authorize one approved action outside the workspace (one-shot)."""
        targets = self._outside_targets(tool, args)
        if seconds <= 0:
            seconds = float(
                getattr(self.settings, "outside_remember_seconds", 60.0) or 60.0
            )
        if targets:
            with self._outside_lock:
                now = time.time()
                self._sweep_outside(now)
                for target in targets:
                    self._outside_tokens[self._outside_key(target)] = now + max(5.0, float(seconds))
        return targets

    def clear_outside(self, tool: str, args: Dict[str, object]) -> None:
        for target in self._outside_targets(tool, args):
            with self._outside_lock:
                self._outside_tokens.pop(self._outside_key(target), None)

    def _has_outside(self, resolved: str) -> bool:
        key = self._outside_key(resolved)
        with self._outside_lock:
            expires = self._outside_tokens.get(key)
            if not expires:
                return False
            if expires <= time.time():
                self._outside_tokens.pop(key, None)
                return False
            return True

    def _sweep_outside(self, now: float) -> None:
        for key, expires in list(self._outside_tokens.items()):
            if expires <= now:
                self._outside_tokens.pop(key, None)

    def _outside_targets(self, tool: str, args: Dict[str, object]) -> List[str]:
        if tool in {"read_file", "list_directory", "create_directory", "search_text", "write_file", "edit_file"}:
            try:
                resolved = self._candidate(str(args.get("path", ".")))
            except PolicyError:
                return []
            return [] if self._inside_root(resolved) else [resolved]
        if tool == "run_command":
            outside = self._outside_path(str(args.get("command", "")))
            return [outside[1]] if outside else []
        return []

    def resolve_path(self, raw_path: str, *, for_write: bool = False, allow_outside: bool = False) -> str:
        if not raw_path or "\x00" in raw_path:
            raise PolicyError("Ruta vacía o inválida.")
        resolved = self._candidate(raw_path)
        if not self._inside_root(resolved):
            if self.secret_level(resolved) == "private":
                raise PolicyError("Acceso denegado: claves privadas.")
            if not (
                allow_outside
                or self.external_action() == "allow"
                or self._has_outside(resolved)
            ):
                raise OutsideWorkspace(raw_path, resolved)
            return resolved
        parts = [_clean_component(part) for part in os.path.normpath(resolved).split(os.sep)]
        blocked = self.writable_guard_dirs
        if for_write and any(part in blocked for part in parts):
            raise PolicyError("Acceso denegado: directorio protegido para escritura.")
        if (
            for_write
            and self.harness_guard
            and os.path.basename(resolved).lower() in PROTECTED_WRITE_NAMES
        ):
            raise PolicyError("Acceso denegado: la configuración del arnés se edita manualmente.")
        return resolved

    def _inside_root(self, resolved: str) -> bool:
        try:
            return os.path.commonpath([os.path.normcase(self.root), os.path.normcase(resolved)]) == os.path.normcase(self.root)
        except ValueError:
            return False

    def secret_level(self, resolved: str) -> str:
        parts = [part for part in re.split(r"[\\/]+", os.path.normpath(resolved)) if part]
        levels = {_component_secret_level(part) for part in parts}
        if "private" in levels:
            return "private"
        if "env" in levels:
            return "env"
        if any(_clean_component(part) in PROTECTED_READ_PARTS for part in parts):
            return "protected"
        return ""

    def is_secret_path(self, resolved: str) -> bool:
        return self.secret_level(resolved) in {"private", "env"}

    def is_private_key_path(self, resolved: str) -> bool:
        return self.secret_level(resolved) == "private"

    def is_env_path(self, resolved: str) -> bool:
        return self.secret_level(resolved) == "env"

    # ── Commands ─────────────────────────────────────────────────────
    @staticmethod
    def _matches_command(lowered: str, prefixes: Iterable[str]) -> bool:
        return any(
            lowered == prefix or lowered.startswith(prefix + " ")
            for prefix in (str(item).strip() for item in prefixes)
            if prefix
        )

    def _secret_reference(self, command: str) -> Optional[Tuple[str, str]]:
        for token in _tokenize(command):
            if "://" in token:
                continue
            for part in re.split(r"[:/\\]", token.strip("()[],;")):
                level = _component_secret_level(part)
                if level:
                    return token, level
        return None

    def _outside_path(self, command: str) -> Optional[Tuple[str, str]]:
        """Return (token, resolved) for the first path that escapes the workspace."""
        for token in _tokenize(command):
            candidate = token.strip("()[],;")
            if not candidate or "://" in candidate:
                continue
            if "$" in candidate or "`" in candidate:
                # Dynamic expansion is never auto-approved; it is classified as EXEC.
                continue
            if not _token_looks_like_path(candidate):
                continue
            if candidate.startswith("~"):
                return candidate, os.path.realpath(os.path.expanduser(candidate))
            try:
                joined = candidate if os.path.isabs(candidate) else os.path.join(self.root, candidate)
                resolved = os.path.realpath(os.path.abspath(joined))
            except OSError:
                return candidate, candidate
            if not self._inside_root(resolved):
                return candidate, resolved
        return None

    def classify_command(self, command: str, allow_outside: bool = False) -> Tuple[Capability, str]:
        """Return (capability, reason). Raises PolicyError for hard denials."""
        raw = (command or "").strip()
        text = " ".join(raw.split())
        if not text:
            raise PolicyError("Comando vacío.")
        if len(raw) > 2000:
            raise PolicyError("Comando demasiado largo.")
        lowered = text.lower()
        for pattern in DENY_COMMAND_PATTERNS:
            if re.search(pattern, lowered):
                raise PolicyError(f"Comando bloqueado por política ({pattern}).")

        secret = self._secret_reference(raw)
        if secret and secret[1] == "private":
            raise PolicyError("Comando bloqueado: referencia a claves privadas.")
        outside = self._outside_path(raw)
        if (
            outside
            and not allow_outside
            and self.external_action() != "allow"
            and not self._has_outside(outside[1])
        ):
            raise OutsideWorkspace(outside[0], outside[1])
        if secret:
            # .env is sensitive, but reading/writing it is a normal developer
            # action. It becomes an explicit approval instead of a hard wall.
            return Capability.EXEC, "referencia a variables de entorno"

        if re.search(r"(?<![0-9])>{1,2}", raw):
            return Capability.WRITE, "redirección a archivo"
        if SHELL_METACHARACTERS.search(raw):
            return Capability.EXEC, "composición o expansión de shell"
        if self._matches_command(lowered, READONLY_COMMANDS) and "http://" not in lowered and "https://" not in lowered:
            return Capability.READ, "lectura/verificación"
        if self._matches_command(lowered, NETWORK_PREFIXES) or "http://" in lowered or "https://" in lowered:
            return Capability.NETWORK, "acceso a red"
        return Capability.EXEC, "ejecución de comandos"

    # ── Authorization ────────────────────────────────────────────────
    def authorize(self, tool: str, args: Dict[str, object], *, approved: bool = False) -> Decision:
        capability = Capability.MCP if tool.startswith("mcp__") else TOOL_CAPABILITIES.get(tool)
        if capability is None:
            return Decision(ACTION_DENY, Capability.COMPUTE, f"Herramienta desconocida: {tool}", "")

        try:
            preview, capability = self._inspect(tool, args, capability)
        except OutsideWorkspace as exc:
            if tool == "search_text":
                return Decision(
                    ACTION_DENY,
                    capability,
                    "Acceso denegado: la búsqueda solo opera dentro del workspace.",
                    "",
                    "",
                    self.mode,
                )
            secret = self.secret_level(exc.resolved)
            if secret == "private":
                return Decision(
                    ACTION_DENY,
                    capability,
                    "Las claves privadas no se leen ni se escriben desde el agente.",
                    "",
                    secret,
                    self.mode,
                )
            external = self.external_action()
            rule = self._matching_rule(tool, args)
            if rule is not None and rule.action == "deny":
                return Decision(
                    ACTION_DENY,
                    capability,
                    f"Acceso denegado por regla de política ({rule.tool}:{rule.pattern}).",
                    "",
                    secret,
                    self.mode,
                )
            if external == "deny":
                return Decision(
                    ACTION_DENY,
                    capability,
                    "Acceso denegado: policy.external_directory está en 'deny'.",
                    "",
                    secret,
                    self.mode,
                )
            rule_allows = (
                rule is not None and rule.action == "allow" and secret not in {"env", "private"}
            )
            if external == "ask" and not rule_allows:
                try:
                    preview, capability = self._inspect(tool, args, capability, allow_outside=True)
                except PolicyError:
                    if tool == "run_command":
                        preview = f"EJECUTAR FUERA DEL WORKSPACE:\n{str(args.get('command', ''))[:800]}"
                    else:
                        preview = f"ACCEDER FUERA DEL WORKSPACE:\n{exc.resolved}"
                preview += (
                    "\n\nFUERA DEL WORKSPACE: la aprobación vale solo para esta ruta; si la autorizas, se recuerda para ella según policy.outside_remember_seconds."
                )
                return Decision(
                    ACTION_APPROVAL,
                    capability,
                    f"requiere aprobación: ruta fuera del workspace ({exc.resolved})",
                    preview,
                    secret if secret in {"env", "private"} else "",
                    self.mode,
                    outside=True,
                )
            try:
                preview, capability = self._inspect(tool, args, capability, allow_outside=True)
            except PolicyError as exc2:
                return Decision(ACTION_DENY, capability, str(exc2), "", secret, self.mode)
        except PolicyError as exc:
            return Decision(ACTION_DENY, capability, str(exc), "")

        secret = self._action_secret_level(tool, args)
        if secret == "private":
            return Decision(
                ACTION_DENY,
                capability,
                "Las claves privadas no se leen ni se escriben desde el agente.",
                "",
                secret,
                self.mode,
            )

        rule = self._matching_rule(tool, args)
        if rule is not None:
            label = f"{rule.tool}:{rule.pattern}->{rule.action}"
            if rule.action == "deny":
                return Decision(
                    ACTION_DENY,
                    capability,
                    f"Acción denegada por regla de política ({label}).",
                    preview,
                    secret,
                    self.mode,
                )
            if rule.action == "allow" and secret != "env":
                return Decision(
                    ACTION_ALLOW,
                    capability,
                    f"permitido por regla de política ({label})",
                    preview,
                    secret,
                    self.mode,
                )
            if rule.action == "ask" and not approved:
                return Decision(
                    ACTION_APPROVAL,
                    capability,
                    f"requiere aprobación por regla de política ({label})",
                    preview,
                    secret,
                    self.mode,
                )

        verdict, host = self.network_verdict(tool, args)
        if verdict == "deny":
            return Decision(
                ACTION_DENY,
                capability,
                f"Host fuera de la allowlist de red ({host or 'sin host'}). "
                "Añádelo a policy.network_allow en config.yaml o cambia de modo.",
                preview,
                secret,
                self.mode,
            )
        if verdict == "ask" and not approved:
            return Decision(
                ACTION_APPROVAL,
                capability,
                f"requiere aprobación: host fuera de la allowlist ({host})",
                preview + f"\n\nHost fuera de la allowlist de red: {host}. "
                "La aprobación vale solo para esta vez.",
                secret,
                self.mode,
            )
        if verdict == "allow":
            reason = (
                f"host permitido por la allowlist ({host})"
                if self.host_allowed(host)
                else "modo autónomo (allowlist de red no restrictiva)"
            )
            return Decision(ACTION_ALLOW, capability, reason, preview, secret, self.mode)

        if self.mode == "autonomous":
            # Full autonomy, like Codex `danger-full-access`: no prompts for
            # anything that survived the hard denials above.
            return Decision(
                ACTION_ALLOW,
                capability,
                "modo autónomo (sin aprobaciones)",
                preview,
                secret,
                self.mode,
            )
        if approved:
            return Decision(ACTION_ALLOW, capability, "aprobado por el usuario", preview, secret, self.mode)
        if secret == "env" and not self.settings.allow_secret_reads:
            return Decision(
                ACTION_APPROVAL,
                capability,
                "requiere aprobación: credenciales (.env)",
                preview,
                secret,
                self.mode,
            )

        if self.mode == "strict" and capability is not Capability.COMPUTE:
            return Decision(
                ACTION_APPROVAL,
                capability,
                "requiere aprobación (modo estricto)",
                preview,
                secret,
                self.mode,
            )

        if capability is Capability.READ and self.settings.auto_approve_readonly:
            return Decision(ACTION_ALLOW, capability, "lectura autoaprobada", preview, secret, self.mode)

        if capability is Capability.AGENT:
            # Delegating to a subagent always asks the human, even if a custom
            # config forgot to list the "agent" capability.
            return Decision(ACTION_APPROVAL, capability, "requiere consentimiento (agent)", preview, secret, self.mode)

        if capability is Capability.MCP:
            # MCP servers are arbitrary external programs: every call is HITL,
            # even if the config forgot to list the "mcp" capability.
            return Decision(ACTION_APPROVAL, capability, "requiere aprobación (mcp)", preview, secret, self.mode)

        if self._granted(capability):
            return Decision(ACTION_ALLOW, capability, "permiso recordado (10 min)", preview, secret, self.mode)

        if capability.value in self.settings.require_approval:
            return Decision(
                ACTION_APPROVAL,
                capability,
                f"requiere aprobación ({capability.value})",
                preview,
                secret,
                self.mode,
            )

        return Decision(ACTION_ALLOW, capability, "permitido", preview, secret, self.mode)

    PATH_ARG_TOOLS = {
        "read_file",
        "list_directory",
        "create_directory",
        "search_text",
        "write_file",
        "edit_file",
        "run_diagnostics",
        "glob",
        "lsp",
    }

    def _rule_subjects(self, tool: str, args: Dict[str, object]) -> List[str]:
        subjects: List[str] = []
        if tool in self.PATH_ARG_TOOLS:
            raw = str(args.get("path", "") or "")
            subjects.append(raw.replace("\\", "/"))
            try:
                resolved = self._candidate(raw or ".")
            except PolicyError:
                resolved = ""
            if resolved:
                subjects.append(resolved.replace("\\", "/"))
        elif tool == "run_command":
            subjects.extend(rule_subjects(str(args.get("command", ""))))
        elif tool == "apply_patch":
            for piece in self._patch_pieces(str(args.get("patch_text", "") or "")):
                subjects.extend(piece)
        elif tool == "spawn_subagent":
            subjects.extend(subagent_tasks(args))
        elif tool in self.TARGET_ARG_TOOLS:
            subjects.extend(self._target_texts(tool, args))
        else:
            try:
                subjects.append(json.dumps(args, sort_keys=True, ensure_ascii=False))
            except (TypeError, ValueError):
                subjects.append(str(args))
        return subjects

    # Herramientas cuyo "objetivo" no es una ruta: lo que la acción alcanza es el
    # host al que conecta o la variable que escribe, y la regla debe medirse ahí.
    TARGET_ARG_TOOLS = {"fetch_url": "url", "set_env_var": "name"}

    def _target_texts(self, tool: str, args: Dict[str, object]) -> List[str]:
        field = self.TARGET_ARG_TOOLS.get(tool, "")
        raw = str(args.get(field, "") or "").strip()
        if not raw:
            return []
        if tool != "fetch_url":
            return [raw]
        texts = [raw]
        try:
            host = (urlparse(raw).hostname or "").lower().rstrip(".")
        except ValueError:
            host = ""
        if host and host not in texts:
            texts.append(host)
        return texts

    def _patch_pieces(self, patch_text: str) -> List[List[str]]:
        """Archivos que toca un parche: cada uno con su ruta tal cual y resuelta.

        La regla se mide contra las rutas, nunca contra el texto añadido, porque
        un `allow apply_patch:*secreto*` había autorizado cualquier parche solo
        porque el contenido mencionara "secreto" — incluida un alta fuera del
        workspace, que así no pedía aprobación.
        """
        pieces: List[List[str]] = []
        for _action, raw in parse_patch_summary(patch_text):
            subject = raw.replace("\\", "/")
            try:
                resolved = self._candidate(raw).replace("\\", "/")
            except PolicyError:
                resolved = ""
            piece = [subject] if not resolved or resolved == subject else [subject, resolved]
            if piece not in pieces:
                pieces.append(piece)
        return pieces

    MULTI_TARGET_TOOLS = {"run_command", "apply_patch", "spawn_subagent"}

    def _rule_pieces(self, tool: str, args: Dict[str, object]) -> List[List[str]]:
        """Piezas que una regla tiene que cubrir para autorizar esta acción."""
        if tool == "run_command":
            return [[piece] for piece in executable_pieces(str(args.get("command", "") or ""))]
        if tool == "apply_patch":
            return self._patch_pieces(str(args.get("patch_text", "") or ""))
        return [[task] for task in subagent_tasks(args)]

    def _matching_rule(self, tool: str, args: Dict[str, object]):
        """Last matching rule wins, so later rules can override earlier ones.

        Las acciones con varios objetivos (`run_command` encadenado,
        `apply_patch` multiarchivo, `spawn_subagent` en lote) se juzgan pieza a
        pieza: una regla escrita para un objetivo no autoriza los demás.
        """
        if tool in self.MULTI_TARGET_TOOLS:
            return self._pieces_rule(
                tool, self._rule_subjects(tool, args), self._rule_pieces(tool, args)
            )
        return self._last_rule(tool, self._rule_subjects(tool, args))

    def _last_rule(self, tool: str, subjects: Iterable[str]):
        rules = getattr(self.settings, "rules", ()) or ()
        matched = None
        for rule in rules:
            if not fnmatch.fnmatch(tool, str(getattr(rule, "tool", "*") or "*")):
                continue
            pattern = str(getattr(rule, "pattern", "*") or "*")
            if any(fnmatch.fnmatch(subject, pattern) for subject in subjects):
                matched = rule
        return matched

    def _pieces_rule(self, tool: str, broad_subjects: List[str], pieces: List[List[str]]):
        """Regla de una acción con varios objetivos; None si ninguna casa.

        Dos pasadas, cada una con su alcance:
        - Negar se busca en todos los sujetos amplios: los tramos del comando y lo
          que va entre comillas (aunque no detectemos el envoltorio), cada archivo
          del parche, cada tarea del lote de subagentes.
        - Permitir exige que TODAS las piezas estén cubiertas por su propia regla
          `allow`; si falta una se pide aprobación y el motivo nombra la pieza que
          tu regla no cubría. Así `npm run *->allow` ya no regala el
          `curl http://169.254.169.254/...` encadenado, `apply_patch:*secreto*` ya
          no autoriza un archivo cualquiera y un `allow spawn_subagent:*` no
          autoriza las tareas que no aparecían en tu regla.
        """
        if not pieces:
            return None
        broad = self._last_rule(tool, broad_subjects)
        if broad is not None and broad.action == "deny":
            return broad
        exact = [self._last_rule(tool, piece) for piece in pieces]
        if len(pieces) == 1:
            return exact[0]
        matched = [rule for rule in exact if rule is not None]
        if not matched:
            return None
        for rule in matched:
            if rule.action == "deny":
                return rule
        for rule in matched:
            if rule.action == "ask":
                return rule
        uncovered = [piece[0] for piece, rule in zip(pieces, exact) if rule is None]
        if uncovered:
            return PermissionRule(
                tool=tool,
                pattern=f"cubre {len(matched)}/{len(pieces)} piezas; sin regla: "
                f"{uncovered[0][:60]}",
                action="ask",
            )
        return matched[-1]

    def _action_secret_level(self, tool: str, args: Dict[str, object]) -> str:
        if tool in {
            "read_file",
            "list_directory",
            "create_directory",
            "search_text",
            "write_file",
            "edit_file",
            "run_diagnostics",
        }:
            try:
                # Detect credentials even for allowed paths outside the jail.
                path = self._candidate(str(args.get("path", ".")))
            except PolicyError:
                return ""
            return self.secret_level(path)
        if tool == "run_command":
            reference = self._secret_reference(str(args.get("command", "")))
            return reference[1] if reference else ""
        if tool == "set_env_var":
            return "env"
        return ""

    def _inspect(
        self,
        tool: str,
        args: Dict[str, object],
        capability: Capability,
        *,
        allow_outside: bool = False,
    ) -> Tuple[str, Capability]:
        if tool.startswith("mcp__"):
            server, _, name = tool[len("mcp__"):].partition("__")
            return f"MCP {server}::{name}\n\n{str(args)[:600]}", capability

        if tool in {"read_file", "list_directory", "search_text"}:
            path = self.resolve_path(
                str(args.get("path", ".")), for_write=False, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: claves privadas.")
            if tool == "search_text" and not self._inside_root(path):
                raise PolicyError("Acceso denegado: la búsqueda solo opera dentro del workspace.")
            if tool == "search_text" and self.is_env_path(path):
                # A search returns raw lines; masking arbitrary matches is not
                # reliable, so credential scanning is a hard denial.
                raise PolicyError("Acceso denegado: no se busca dentro de .env. Usa read_file o set_env_var.")
            if tool == "search_text":
                query = str(args.get("query", ""))[:200]
                preview = f"BUSCAR \"{query}\" en {path}"
            else:
                preview = f"LEER {path}"
            if self.is_env_path(path) and not self.settings.allow_secret_reads:
                preview += "\n\n(credenciales: se pedirá permiso y el valor no se muestra aquí)"
            return preview, capability

        if tool == "run_diagnostics":
            path = self.resolve_path(
                str(args.get("path", ".") or "."), for_write=False, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: claves privadas.")
            if self.is_env_path(path):
                raise PolicyError("Acceso denegado: no se diagnostica .env.")
            return f"DIAGNÓSTICO de {path}", capability

        if tool == "glob":
            pattern = str(args.get("pattern", "")).strip()
            if not pattern:
                raise PolicyError("Patrón vacío.")
            path = self.resolve_path(
                str(args.get("path", ".") or "."), for_write=False, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: claves privadas.")
            return f"BUSCAR ARCHIVOS \"{pattern[:200]}\" en {path}", capability

        if tool == "lsp":
            operation = str(args.get("operation", "")).strip().lower()
            if operation in {"workspace_symbols", "workspace_symbol"}:
                return (
                    f"LSP: buscar símbolos en el proyecto ({str(args.get('query', ''))[:120]})",
                    capability,
                )
            path = self.resolve_path(
                str(args.get("path", "")), for_write=False, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: no se consulta LSP sobre claves privadas.")
            if self.is_env_path(path):
                raise PolicyError("Acceso denegado: no se consulta LSP sobre .env.")
            try:
                line = int(args.get("line", 1) or 1)
                column = int(args.get("column", 1) or 1)
            except (TypeError, ValueError):
                line, column = 1, 1
            return f"LSP {operation or 'consulta'} en {path}:{line}:{column}", capability

        if tool == "apply_patch":
            operations = parse_patch_summary(str(args.get("patch_text", "")))
            if not operations:
                raise PolicyError("Parche vacío o ilegible.")
            for action, raw in operations:
                path = self.resolve_path(raw, for_write=True, allow_outside=allow_outside)
                if self.is_private_key_path(path):
                    raise PolicyError("Acceso denegado: no se parchean claves privadas.")
                if self.is_env_path(path):
                    raise PolicyError("Acceso denegado: .env no se parchea; usa set_env_var.")
            shown = "\n".join(f"{action.upper()} {raw}" for action, raw in operations)
            return f"APLICAR PARCHE ({len(operations)} archivo(s))\n\n{shown[:800]}", capability

        if tool == "write_file":
            path = self.resolve_path(
                str(args.get("path", "")), for_write=True, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: no se puede escribir sobre claves privadas.")
            content = str(args.get("content", ""))
            if len(content.encode("utf-8")) > self.settings.max_write_bytes:
                raise PolicyError("Contenido demasiado grande para escritura.")
            shown = mask_env_text(content) if self.is_env_path(path) else content
            note = "\n\n(credenciales: valores enmascarados en la vista previa)" if self.is_env_path(path) else ""
            return f"ESCRIBIR {path} ({len(content)} chars)\n\n{shown[:600]}{note}", capability

        if tool == "create_directory":
            path = self.resolve_path(
                str(args.get("path", "")), for_write=True, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: no se crean carpetas sobre claves privadas.")
            return f"CREAR CARPETA {path}", capability

        if tool == "edit_file":
            path = self.resolve_path(
                str(args.get("path", "")), for_write=True, allow_outside=allow_outside
            )
            if self.is_private_key_path(path):
                raise PolicyError("Acceso denegado: no se puede editar claves privadas.")
            target = str(args.get("target", ""))
            replacement = str(args.get("replacement", ""))
            if len(replacement.encode("utf-8")) > self.settings.max_write_bytes:
                raise PolicyError("Reemplazo demasiado grande.")
            if self.is_env_path(path):
                target = mask_env_text(target)
                replacement = mask_env_text(replacement)
            preview = (
                f"EDITAR {path}\n\n--- REEMPLAZAR ---\n{target[:400]}\n\n"
                f"--- POR ---\n{replacement[:400]}"
            )
            return preview, capability

        if tool == "set_env_var":
            name = str(args.get("name", "")).strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", name):
                raise PolicyError("Nombre de variable inválido.")
            value = str(args.get("value", ""))
            preview = f"GUARDAR CREDENCIAL en .env\n\n{name}={mask_secret_value(value)}"
            return preview, capability

        if tool == "run_command":
            command = str(args.get("command", ""))
            capability, reason = self.classify_command(command, allow_outside=allow_outside)
            preview = f"EJECUTAR PowerShell en {self.root}:\n{command}\n\nMotivo: {reason}"
            return preview, capability

        if tool == "search_web":
            return f"BUSCAR EN WEB: {str(args.get('query', ''))[:200]}", capability

        if tool == "fetch_url":
            return f"ABRIR URL: {str(args.get('url', ''))[:300]}", capability

        if tool == "spawn_subagent":
            batch = subagent_tasks(args)
            try:
                steps = int(args.get("max_steps", 3) or 3)
            except (TypeError, ValueError):
                steps = 3
            role = str(args.get("role", "explorer")).strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", role):
                role = "explorer"
            if len(batch) > 1:
                listed = "\n".join(f"{index}. {text[:200]}" for index, text in enumerate(batch[:6], 1))
                if len(batch) > 6:
                    listed += f"\n… y {len(batch) - 6} más"
                head = f"DELEGAR {len(batch)} SUBAGENTES {role.upper()} (solo lectura, sin aprobaciones)"
                body = f"Tareas:\n{listed}"
            else:
                head = f"DELEGAR A UN SUBAGENTE {role.upper()} (solo lectura, sin aprobaciones)"
                body = f"Tarea: {(batch[0] if batch else '')[:600]}"
            preview = (
                f"{head}\n\n"
                f"{body}\n"
                f"Presupuesto: {max(1, min(steps, 4))} pasos por subagente\n"
                "Devuelve resumen, evidencia leída y nivel de confianza."
            )
            return preview, capability

        return f"{tool} {str(args)[:200]}", capability


class ApprovalGate:
    """In-memory pending approvals with TTL. State is deliberately not persisted."""

    def __init__(self, ttl_seconds: float = 300.0):
        self.ttl = ttl_seconds
        self._pending: Dict[str, PendingApproval] = {}
        self._lock = threading.Lock()

    def create(self, tool: str, args: Dict[str, object], preview: str) -> PendingApproval:
        approval = PendingApproval(id=uuid.uuid4().hex[:12], tool=tool, args=dict(args), preview=preview)
        with self._lock:
            self._sweep()
            self._pending[approval.id] = approval
        return approval

    def take(self, approval_id: str) -> Optional[PendingApproval]:
        with self._lock:
            self._sweep()
            item = self._pending.pop(approval_id, None)
        if item and item.expired(self.ttl):
            return None
        return item

    def pending_ids(self) -> Iterable[str]:
        with self._lock:
            self._sweep()
            return tuple(self._pending)

    def _sweep(self) -> None:
        expired = [key for key, item in self._pending.items() if item.expired(self.ttl)]
        for key in expired:
            self._pending.pop(key, None)
