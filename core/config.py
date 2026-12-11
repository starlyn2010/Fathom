"""Typed runtime settings loaded from config.yaml.

All sizes are chosen for a 4 GB RAM laptop: the harness must never rely on
more than the configured context window and tool budget.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple
from urllib.parse import urlparse

import yaml

# Headers with these words carry credentials; config.yaml must never store them.
_SECRET_HEADER_MARKERS = (
    "auth",
    "cookie",
    "key",
    "secret",
    "token",
    "password",
    "credential",
    "session",
)


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class LLMSettings:
    backend: str = "llama_cpp"
    model_path: str = ""
    model: str = "qwen2.5-coder-1.5b"
    host: str = "http://localhost:11434"
    context_window: int = 2048
    max_tokens: int = 512
    temperature: float = 0.2
    n_threads: int = 2
    n_batch: int = 64
    n_gpu_layers: int = 0
    request_timeout_sec: int = 120
    # Cloud API backend (Gemini/Groq). Keys live in .env, never here.
    api_provider: str = ""
    api_model: str = ""
    api_base_url: str = ""
    api_key_env: str = ""
    api_max_tokens: int = 1024
    # 0 = provider default (Groq free tier: 8000 tokens/minute).
    api_max_tokens_per_minute: int = 0
    api_min_interval_sec: float = 4.0
    api_timeout_sec: int = 60
    api_context_window: int = 16384


CLOUD_BACKENDS = frozenset({"gemini", "groq", "anthropic", "openai", "api"})
# Canonical list for argparse choices: local backends first, then cloud providers.
BACKEND_CHOICES = (
    "llama_cpp",
    "local",
    "ollama",
    "gemini",
    "groq",
    "anthropic",
    "openai",
    "api",
)


def uses_cloud_api(backend: str) -> bool:
    return str(backend or "").strip().lower() in CLOUD_BACKENDS


def effective_context_window(llm: LLMSettings) -> int:
    """Context used for prompts: local window, or the API's larger window."""
    if uses_cloud_api(llm.backend):
        return max(2048, int(llm.api_context_window or 0))
    return max(1024, int(llm.context_window or 0))


def effective_output_tokens(llm: LLMSettings) -> int:
    """Output budget: the local cap is too small to judge an API model."""
    if uses_cloud_api(llm.backend):
        return max(64, int(llm.api_max_tokens or 0))
    return max(64, int(llm.max_tokens or 0))


@dataclass(frozen=True)
class AgentLimits:
    max_steps: int = 6
    max_tool_calls: int = 8
    max_wall_seconds: float = 150.0
    # One more window when the clock ends mid-work (0 = stop at the first limit).
    wall_clock_extensions: int = 0
    # Dynamic time: stop early when nothing progresses, extend while it does.
    stall_seconds: float = 0.0
    progress_window_seconds: float = 120.0
    max_total_tokens: int = 6000
    tool_timeout_sec: int = 30
    max_observation_chars: int = 2400
    repeat_action_limit: int = 2
    # Calls executed from a single model response (Codex and Claude Code run the
    # whole batch). 1 keeps the old one-action-per-turn behaviour.
    max_calls_per_step: int = 3
    approval_ttl_seconds: int = 300
    max_reviews: int = 12
    # Only honoured on cloud backends; one local engine has a single context.
    max_parallel_subagents: int = 2
    # Memory ceiling (MB) for one command tree; 0 turns the OS jail off.
    command_memory_mb: int = 768
    # Fold the oldest turns of a full prompt instead of dropping them (Claude
    # Code auto-compacts here too). Off means `fit()` keeps truncating.
    autocompact: bool = True
    autocompact_folds: int = 2
    # Asking a 1.5 tok/s model for the fold costs ~1 minute; the extractive
    # fold is the default and this is for cloud backends.
    autocompact_model: bool = False


@dataclass(frozen=True)
class PermissionRule:
    tool: str = "*"
    pattern: str = "*"
    action: str = "ask"


@dataclass(frozen=True)
class PolicySettings:
    workspace_root: str = "."
    auto_approve_readonly: bool = True
    require_approval: Tuple[str, ...] = ("exec", "write", "network", "agent", "mcp")
    max_write_bytes: int = 262_144
    max_read_bytes: int = 262_144
    max_command_output: int = 32_768
    allow_secret_reads: bool = False
    permission_mode: str = "balanced"
    # How long an outside-workspace approval is remembered per path (0 = one shot).
    outside_remember_seconds: float = 60.0
    # "" means "follow the mode": ask in strict/balanced, allow in autonomous.
    external_directory: str = ""
    # Empty = no allowlist (SSRF guard still applies). Host patterns, e.g. "github.com".
    network_allow: Tuple[str, ...] = ()
    # Semantic navigation (LSP) is opt-in: a language server costs RAM.
    lsp_enabled: bool = False
    # Run an installed formatter (ruff/black, prettier, gofmt...) after writes.
    auto_format: bool = False
    # Opt-in second-model review of mutating actions that need no human approval.
    auto_review: bool = False
    rules: Tuple[PermissionRule, ...] = ()


@dataclass(frozen=True)
class HardwareSettings:
    auto_tune: bool = True
    tier: str = "auto"
    auto_select_model: bool = False
    subagents: str = "auto"
    rag_max_file_mb: float = 0.0


@dataclass(frozen=True)
class MCPServerSettings:
    name: str
    command: str = ""
    args: Tuple[str, ...] = ()
    enabled: bool = True
    timeout_sec: int = 30
    transport: str = "stdio"
    url: str = ""
    auth_env: str = ""
    headers: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class MCPSettings:
    enabled: bool = False
    servers: Tuple[MCPServerSettings, ...] = ()


@dataclass(frozen=True)
class Settings:
    base_path: str
    llm: LLMSettings = field(default_factory=LLMSettings)
    limits: AgentLimits = field(default_factory=AgentLimits)
    explicit_agent_keys: Tuple[str, ...] = ()
    policy: PolicySettings = field(default_factory=PolicySettings)
    hardware: HardwareSettings = field(default_factory=HardwareSettings)
    mcp: MCPSettings = field(default_factory=MCPSettings)
    hooks_enabled: bool = False
    memory_max_units: int = 2000
    memory_max_context_chars: int = 1200
    traces_path: str = "logs/traces.jsonl"
    audit_path: str = "logs/audit.jsonl"


def load_settings(base_path: str | None = None, config_path: str = "config.yaml") -> Settings:
    base = os.path.abspath(base_path or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    raw: Dict[str, Any] = {}
    path = config_path if os.path.isabs(config_path) else os.path.join(base, config_path)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
    except Exception:
        raw = {}

    llm_raw = raw.get("llm") or {}
    agent_raw = raw.get("agent") or {}
    policy_raw = raw.get("policy") or {}
    memory_raw = raw.get("memory") or {}
    obs_raw = raw.get("observability") or {}
    hardware_raw = raw.get("hardware") or {}
    mcp_raw = raw.get("mcp") or {}

    workspace = str(policy_raw.get("workspace_root", "."))
    if not os.path.isabs(workspace):
        workspace = os.path.abspath(os.path.join(base, workspace))

    require = policy_raw.get("require_approval")
    if isinstance(require, str):
        require = (require,)
    elif isinstance(require, (list, tuple)):
        require = tuple(str(item).lower() for item in require)
    else:
        require = PolicySettings.require_approval

    backend = str(llm_raw.get("backend", "llama_cpp")).strip().lower()
    if backend in {"google", "google-gemini", "google_gemini"}:
        backend = "gemini"
    if backend in {"claude", "anthropic-claude"}:
        backend = "anthropic"
    if backend in {"openrouter", "openai-compatible", "openai_compatible", "compatible", "custom"}:
        backend = "openai"
    api_raw = llm_raw.get("api") if isinstance(llm_raw.get("api"), dict) else {}

    def _api_value(key: str, nested: str = "") -> Any:
        value = llm_raw.get(f"api_{key}")
        if value in (None, "") and nested:
            value = api_raw.get(nested)
        return value

    api_provider = str(_api_value("provider", "provider") or "").strip().lower()
    if api_provider in {"google", "google-gemini", "google_gemini"}:
        api_provider = "gemini"
    if api_provider in {"openrouter", "custom", "compatible"}:
        api_provider = "openai"
    if api_provider in {"claude", "anthropic-claude"}:
        api_provider = "anthropic"
    if api_provider not in {"", "gemini", "groq", "anthropic", "openai"}:
        api_provider = ""
    api_key_env = str(_api_value("key_env", "key_env") or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", api_key_env or ""):
        api_key_env = ""
    api_base_url = str(_api_value("base_url", "base_url") or "").strip()
    local_base = False
    if api_base_url:
        parsed_base = urlparse(api_base_url)
        loopback_base = str(parsed_base.hostname or "").lower() in {"127.0.0.1", "::1", "localhost"}
        if not (api_base_url.startswith("https://") or (api_base_url.startswith("http://") and loopback_base)):
            api_base_url = ""
        else:
            local_base = loopback_base

    llm = LLMSettings(
        backend=backend,
        model_path=str(llm_raw.get("model_path", "")),
        model=str(llm_raw.get("default_model") or llm_raw.get("chat_model") or "qwen2.5-coder-1.5b"),
        host=str(llm_raw.get("host", "http://localhost:11434")),
        context_window=_int(llm_raw.get("context_window"), 2048),
        max_tokens=_int(llm_raw.get("max_tokens"), 512),
        temperature=_float(llm_raw.get("temperature"), 0.2),
        n_threads=_int(llm_raw.get("n_threads"), 2),
        n_batch=_int(llm_raw.get("n_batch"), 64),
        n_gpu_layers=_int(llm_raw.get("n_gpu_layers"), 0),
        request_timeout_sec=_int(
            llm_raw.get("request_timeout_sec", llm_raw.get("timeout", 120)), 120
        ),
        api_provider=api_provider,
        api_model=str(_api_value("model", "model") or "").strip(),
        api_base_url=api_base_url,
        api_key_env=api_key_env,
        api_max_tokens=max(64, min(4096, _int(_api_value("max_tokens", "max_tokens"), 1024))),
        api_max_tokens_per_minute=max(
            0,
            min(
                2_000_000,
                _int(
                    _api_value("max_tokens_per_minute", "max_tokens_per_minute"), 0
                ),
            ),
        ),
        api_min_interval_sec=max(
            0.0,
            min(120.0, _float(_api_value("min_interval_sec", "min_interval_sec"),
                              0.0 if local_base else 4.0)),
        ),
        # Un `llama-server` en el propio portátil no tasa, pero sí va lento: a ~10 tokens por
        # segundo, una respuesta larga pasa holgadamente de 60 s. Los 60 s que le van bien a la
        # nube dejarían muerto el modelo local, así que ahí se pide el techo en vez del mínimo.
        api_timeout_sec=max(
            10, min(300, _int(_api_value("timeout_sec", "timeout_sec"), 300 if local_base else 60))
        ),
        api_context_window=max(
            2048, min(32768, _int(_api_value("context_window", "context_window"), 16384))
        ),
    )

    limits = AgentLimits(
        max_steps=_int(agent_raw.get("max_steps"), 6),
        max_tool_calls=_int(agent_raw.get("max_tool_calls"), 8),
        max_wall_seconds=_float(agent_raw.get("max_wall_seconds"), 150.0),
        wall_clock_extensions=max(0, min(5, _int(agent_raw.get("wall_clock_extensions"), 0))),
        stall_seconds=max(0.0, _float(agent_raw.get("stall_seconds"), 0.0)),
        progress_window_seconds=max(30.0, _float(agent_raw.get("progress_window_seconds"), 120.0)),
        max_total_tokens=_int(agent_raw.get("max_total_tokens"), 6000),
        tool_timeout_sec=_int(agent_raw.get("tool_timeout_sec"), 30),
        max_observation_chars=_int(agent_raw.get("max_observation_chars"), 2400),
        repeat_action_limit=_int(agent_raw.get("repeat_action_limit"), 2),
        max_calls_per_step=max(1, min(4, _int(agent_raw.get("max_calls_per_step"), 3))),
        approval_ttl_seconds=_int(agent_raw.get("approval_ttl_seconds"), 300),
        max_reviews=max(0, min(50, _int(agent_raw.get("max_reviews"), 12))),
        max_parallel_subagents=max(1, min(4, _int(agent_raw.get("max_parallel_subagents"), 2))),
        command_memory_mb=max(0, min(65536, _int(agent_raw.get("command_memory_mb"), 768))),
        autocompact=bool(agent_raw.get("autocompact", True)),
        autocompact_folds=max(0, min(4, _int(agent_raw.get("autocompact_folds"), 2))),
        autocompact_model=bool(agent_raw.get("autocompact_model", False)),
    )

    rules: list = []
    raw_rules = policy_raw.get("rules")
    if isinstance(raw_rules, list):
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            pattern = str(item.get("pattern", "*")).strip() or "*"
            action = str(item.get("action", "ask")).strip().lower()
            if action not in {"allow", "ask", "deny"}:
                continue
            rules.append(
                PermissionRule(
                    tool=str(item.get("tool", "*")).strip() or "*",
                    pattern=pattern,
                    action=action,
                )
            )

    external = str(policy_raw.get("external_directory", "")).strip().lower()
    if external not in {"", "allow", "ask", "deny"}:
        external = ""

    raw_allow = policy_raw.get("network_allow")
    if isinstance(raw_allow, str):
        raw_allow = raw_allow.replace(";", ",").split(",")
    network_allow: list = []
    if isinstance(raw_allow, (list, tuple)):
        for item in raw_allow:
            name = str(item or "").strip().lower().rstrip(".")
            if name and len(name) <= 120 and re.fullmatch(r"[a-z0-9.*_-]+", name):
                if name not in network_allow:
                    network_allow.append(name)

    policy = PolicySettings(
        workspace_root=workspace,
        auto_approve_readonly=bool(policy_raw.get("auto_approve_readonly", True)),
        require_approval=require,
        max_write_bytes=_int(policy_raw.get("max_write_bytes"), 262_144),
        max_read_bytes=_int(policy_raw.get("max_read_bytes"), 262_144),
        max_command_output=_int(policy_raw.get("max_command_output"), 32_768),
        allow_secret_reads=bool(policy_raw.get("allow_secret_reads", False)),
        permission_mode=str(policy_raw.get("permission_mode", "balanced")).lower(),
        outside_remember_seconds=_float(policy_raw.get("outside_remember_seconds"), 60.0),
        external_directory=external,
        network_allow=tuple(network_allow),
        lsp_enabled=bool(policy_raw.get("lsp_enabled", False)),
        auto_format=bool(policy_raw.get("auto_format", False)),
        auto_review=bool(policy_raw.get("auto_review", False)),
        rules=tuple(rules),
    )

    mcp_servers: list = []
    raw_servers = mcp_raw.get("servers")
    if isinstance(raw_servers, list):
        for item in raw_servers:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            command = str(item.get("command", "")).strip()
            url = str(item.get("url", "")).strip()
            transport = str(item.get("transport", "")).strip().lower()
            if not transport:
                transport = "http" if url else "stdio"
            if transport in {"sse", "streamable-http", "streamable_http"}:
                transport = "http"
            if not name or transport not in {"stdio", "http"}:
                continue
            if transport == "http":
                if not re.match(r"^https?://[^\s/]+", url):
                    continue
                command = ""
            elif not command:
                continue
            raw_args = item.get("args") or ()
            if isinstance(raw_args, str):
                args = (raw_args,)
            elif isinstance(raw_args, (list, tuple)):
                args = tuple(str(arg) for arg in raw_args)
            else:
                args = ()
            auth_env = str(item.get("auth_env", "")).strip()
            if not re.fullmatch(r"NOVA_[A-Za-z0-9_]{1,96}", auth_env):
                auth_env = ""
            headers: list = []
            raw_headers = item.get("headers")
            if isinstance(raw_headers, dict):
                for header_name, header_value in raw_headers.items():
                    header_name = str(header_name).strip()
                    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", header_name):
                        continue
                    if any(marker in header_name.lower() for marker in _SECRET_HEADER_MARKERS):
                        continue
                    value = str(header_value).replace("\r", " ").replace("\n", " ").strip()
                    if value and len(value) <= 500:
                        headers.append((header_name, value))
            mcp_servers.append(
                MCPServerSettings(
                    name=name,
                    command=command,
                    args=args,
                    enabled=bool(item.get("enabled", True)),
                    timeout_sec=_int(item.get("timeout_sec"), 30),
                    transport=transport,
                    url=url,
                    auth_env=auth_env,
                    headers=tuple(headers),
                )
            )

    return Settings(
        explicit_agent_keys=tuple(
            key
            for key in ("max_steps", "max_tool_calls", "max_wall_seconds", "max_total_tokens")
            if key in agent_raw
        ),
        base_path=base,
        llm=llm,
        limits=limits,
        policy=policy,
        hardware=HardwareSettings(
            auto_tune=bool(hardware_raw.get("auto_tune", True)),
            tier=str(hardware_raw.get("tier", "auto")).lower(),
            auto_select_model=bool(hardware_raw.get("auto_select_model", False)),
            subagents=str(hardware_raw.get("subagents", "auto")).lower(),
            rag_max_file_mb=_float(hardware_raw.get("rag_max_file_mb"), 0.0),
        ),
        mcp=MCPSettings(
            enabled=bool(mcp_raw.get("enabled", False)),
            servers=tuple(mcp_servers),
        ),
        hooks_enabled=bool(agent_raw.get("hooks", False)),
        memory_max_units=_int(memory_raw.get("max_units"), 2000),
        memory_max_context_chars=_int(memory_raw.get("max_context_chars"), 1200),
        traces_path=str(obs_raw.get("traces", "logs/traces.jsonl")),
        audit_path=str(obs_raw.get("audit", "logs/audit.jsonl")),
    )
