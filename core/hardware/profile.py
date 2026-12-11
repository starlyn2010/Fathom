"""Hardware-adaptive profile: the same harness, dimensioned to the machine.

The 4 GB laptop profile is the floor, never a special case: tiers only raise
context, RAG, step budgets and subagent availability when the RAM is there.
"""

from __future__ import annotations

import ctypes
import os
import platform
import subprocess
from dataclasses import replace
from typing import Any, Dict, List, Optional

from core.config import Settings, effective_context_window, effective_output_tokens
from core.llm import gguf, model_catalog

try:  # optional at import time so the CLI can explain how to install it
    import psutil  # type: ignore
except Exception:  # pragma: no cover - exercised only on broken installs
    psutil = None


PROFILES: Dict[str, Dict[str, Any]] = {
    "micro": {
        "label": "Micro (4 GB; el SO reporta ~3.5-4.5)",
        "context_window": 1024,
        "max_tokens": 256,
        "threads_max": 2,
        "n_batch": 32,
        "memory_units": 150,
        "memory_context_chars": 800,
        "max_steps": 5,
        "max_tool_calls": 6,
        "max_wall_seconds": 120.0,
        "max_total_tokens": 4000,
        "max_observation_chars": 1600,
        "subagents": False,
        "subagent_steps": 0,
        "rag_units": 150,
        "rag_file_mb": 2,
        "command_memory_mb": 768,
        "rag_document_chunks": 120,
    },
    "lite": {
        "label": "Ligero (8 GB; el SO reporta ~7-8.5)",
        "context_window": 2048,
        "max_tokens": 512,
        "threads_max": 4,
        "n_batch": 64,
        "memory_units": 400,
        "memory_context_chars": 1200,
        "max_steps": 6,
        "max_tool_calls": 8,
        "max_wall_seconds": 150.0,
        "max_total_tokens": 6000,
        "max_observation_chars": 2400,
        "subagents": False,
        "subagent_steps": 0,
        "rag_units": 400,
        "rag_file_mb": 4,
        "command_memory_mb": 1024,
        "rag_document_chunks": 160,
    },
    "balanced": {
        "label": "Equilibrado (16 GB; el SO reporta ~15-16.5)",
        "context_window": 4096,
        "max_tokens": 512,
        "threads_max": 6,
        "n_batch": 128,
        "memory_units": 900,
        "memory_context_chars": 1600,
        "max_steps": 8,
        "max_tool_calls": 12,
        "max_wall_seconds": 240.0,
        "max_total_tokens": 12000,
        "max_observation_chars": 3000,
        "subagents": True,
        "subagent_steps": 3,
        "rag_units": 900,
        "rag_file_mb": 8,
        "command_memory_mb": 1536,
        "rag_document_chunks": 240,
    },
    "power": {
        "label": "Potente (32 GB; el SO reporta ~31-32.5)",
        "context_window": 8192,
        "max_tokens": 768,
        "threads_max": 12,
        "n_batch": 256,
        "memory_units": 1800,
        "memory_context_chars": 2200,
        "max_steps": 10,
        "max_tool_calls": 16,
        "max_wall_seconds": 300.0,
        "max_total_tokens": 20000,
        "max_observation_chars": 4000,
        "subagents": True,
        "subagent_steps": 4,
        "rag_units": 1800,
        "rag_file_mb": 16,
        "command_memory_mb": 2048,
        "rag_document_chunks": 400,
    },
    "workstation": {
        "label": "Estación de trabajo (>32.5 GB RAM o GPU dedicada)",
        "context_window": 16384,
        "max_tokens": 1024,
        "threads_max": 16,
        "n_batch": 512,
        "memory_units": 3500,
        "memory_context_chars": 3000,
        "max_steps": 12,
        "max_tool_calls": 20,
        "max_wall_seconds": 360.0,
        "max_total_tokens": 32000,
        "max_observation_chars": 5000,
        "subagents": True,
        "subagent_steps": 5,
        "rag_units": 3500,
        "rag_file_mb": 32,
        "command_memory_mb": 3072,
        "rag_document_chunks": 600,
    },
}

TIER_ORDER = ["micro", "lite", "balanced", "power", "workstation"]
TIER_RANK = {name: index for index, name in enumerate(TIER_ORDER)}


def classify_tier(total_ram_gb: float) -> str:
    if total_ram_gb <= 5.0:
        return "micro"
    if total_ram_gb <= 8.5:
        return "lite"
    if total_ram_gb <= 16.5:
        return "balanced"
    if total_ram_gb <= 32.5:
        return "power"
    return "workstation"


def _total_ram_gb() -> float:
    if psutil is not None:
        try:
            return round(psutil.virtual_memory().total / (1024 ** 3), 1)
        except Exception:
            pass
    if os.name == "nt":
        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return round(status.ullTotalPhys / (1024 ** 3), 1)
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3), 1)
    except Exception:
        return 8.0


def _available_ram_gb() -> float:
    if psutil is not None:
        try:
            return round(psutil.virtual_memory().available / (1024 ** 3), 1)
        except Exception:
            pass
    return round(_total_ram_gb() * 0.6, 1)


def _cpu_name() -> str:
    name = platform.processor() or f"CPU {os.cpu_count() or 4} hilos"
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            )
            name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except Exception:
            pass
    return name


def _gpu() -> Dict[str, Any]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        line = (result.stdout or "").strip().splitlines()[0]
        name, vram = [part.strip() for part in line.split(",", 1)]
        return {"name": name, "vram_gb": round(float(vram) / 1024, 1)}
    except Exception:
        return {"name": "", "vram_gb": 0.0}


def _cpu_mhz() -> int:
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            )
            return int(winreg.QueryValueEx(key, "~MHz")[0])
        except Exception:
            return 0
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.lower().startswith("cpu mhz"):
                    return int(float(line.split(":", 1)[1].strip()))
    except Exception:
        pass
    return 0


def _cpu_features() -> Dict[str, bool]:
    if os.name == "nt":
        try:
            kernel = ctypes.windll.kernel32
            return {
                "avx": bool(kernel.IsProcessorFeaturePresent(39)),
                "avx2": bool(kernel.IsProcessorFeaturePresent(40)),
                "avx512": bool(kernel.IsProcessorFeaturePresent(41)),
            }
        except Exception:
            return {"avx": False, "avx2": False, "avx512": False}
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as handle:
            flags = ""
            for line in handle:
                if line.lower().startswith("flags"):
                    flags = line.lower()
                    break
        return {
            "avx": " avx " in flags,
            "avx2": " avx2 " in flags,
            "avx512": " avx512f " in flags,
        }
    except Exception:
        return {"avx": False, "avx2": False, "avx512": False}


def estimate_tokens_per_second(
    params_b: float,
    logical_cores: int,
    cpu_mhz: int,
    avx2: bool = True,
    gpu_vram_gb: float = 0.0,
) -> float:
    """Conservative throughput estimate, calibrated on an i5-7300U.

    The calibration point is the one users report: a 4B Q4 model on a 2C/4T
    2.7 GHz CPU runs at roughly 4 tokens/s. RAM alone never decides a model.
    """
    params = max(0.3, float(params_b or 0))
    if gpu_vram_gb >= 3.5:
        return round(min(100.0, (50.0 * float(gpu_vram_gb)) / params), 1)
    cores = max(1, int(logical_cores or 1))
    mhz = max(800, int(cpu_mhz or 2600))
    factor = 1.5 if avx2 else 0.7
    return round(max(0.2, factor * cores * (mhz / 1000.0) / params), 1)


def speed_class(tps_1_5b: float) -> str:
    if tps_1_5b < 5.0:
        return "muy lenta"
    if tps_1_5b < 10.0:
        return "lenta"
    if tps_1_5b < 20.0:
        return "media"
    return "rapida"


def build_profile(
    total_ram_gb: float,
    logical_cores: int,
    physical_cores: int = 0,
    cpu_name: str = "",
    gpu_name: str = "",
    gpu_vram_gb: float = 0.0,
    available_ram_gb: float = 0.0,
    models_dir: str = "",
    installed_names: Optional[set] = None,
    forced_tier: Optional[str] = None,
    cpu_mhz: int = 0,
    avx2: bool = True,
    avx512: bool = False,
) -> Dict[str, Any]:
    tier = forced_tier if forced_tier in PROFILES else classify_tier(total_ram_gb)
    profile = dict(PROFILES[tier])
    cores = max(1, int(logical_cores))
    threads = max(1, min(profile["threads_max"], cores - 1)) if cores > 1 else 1
    gpu_layers = -1 if gpu_vram_gb >= 3.5 else 0
    n_batch = max(profile["n_batch"], 128) if gpu_layers else profile["n_batch"]

    mhz = int(cpu_mhz or 2600)
    hardware: Dict[str, Any] = {
        "tier": tier,
        "tier_label": profile["label"],
        "total_ram_gb": total_ram_gb,
        "available_ram_gb": available_ram_gb or total_ram_gb,
        "logical_cores": cores,
        "physical_cores": physical_cores or max(1, cores // 2),
        "cpu_name": cpu_name or f"CPU {cores} hilos",
        "cpu_mhz": mhz,
        "avx2": bool(avx2),
        "avx512": bool(avx512),
        "gpu_name": gpu_name,
        "gpu_vram_gb": gpu_vram_gb,
        "models_dir": models_dir,
        "profile": {
            "context_window": profile["context_window"],
            "max_tokens": profile["max_tokens"],
            "n_threads": threads,
            "n_batch": n_batch,
            "n_gpu_layers": gpu_layers,
            "memory_units": profile["memory_units"],
            "memory_context_chars": profile["memory_context_chars"],
            "max_steps": profile["max_steps"],
            "max_tool_calls": profile["max_tool_calls"],
            "max_wall_seconds": profile["max_wall_seconds"],
            "max_total_tokens": profile["max_total_tokens"],
            "max_observation_chars": profile["max_observation_chars"],
            "subagents": profile["subagents"],
            "subagent_steps": profile["subagent_steps"],
            "rag_units": profile["rag_units"],
            "rag_file_mb": profile["rag_file_mb"],
            "rag_document_chunks": profile["rag_document_chunks"],
        },
    }
    hardware["cpu_class"] = speed_class(
        estimate_tokens_per_second(1.5, cores, mhz, hardware["avx2"], gpu_vram_gb)
    )
    hardware["catalog"] = fit_catalog(hardware)
    recommended = recommend_model(hardware, hardware["catalog"]) or {}
    hardware["recommended_model"] = recommended
    installed = recommended.get("filename") in (installed_names or set())
    if not installed_names and models_dir and os.path.isdir(models_dir):
        try:
            installed = os.path.isfile(os.path.join(models_dir, str(recommended.get("filename", ""))))
        except Exception:
            installed = False
    hardware["recommended_model_installed"] = bool(installed)
    hardware["why"] = _why(hardware)
    return hardware


def fit_catalog(hardware: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Annotate every catalog model with throughput and a fit verdict."""
    models_dir = str(hardware.get("models_dir") or "")
    entries = model_catalog.local_models(models_dir)
    total_ram = float(hardware.get("total_ram_gb") or 4.0)
    rank = TIER_RANK.get(str(hardware.get("tier") or "micro"), 0)
    cores = int(hardware.get("logical_cores") or 2)
    mhz = int(hardware.get("cpu_mhz") or 2600)
    avx2 = bool(hardware.get("avx2", True))
    vram = float(hardware.get("gpu_vram_gb") or 0.0)

    for item in entries:
        params = float(item.get("params_b") or 0.0)
        if params <= 0 and item.get("size_mb"):
            params = round(float(item["size_mb"]) / 700.0, 1)
            item["params_b"] = params
        tps = estimate_tokens_per_second(params, cores, mhz, avx2, vram)
        item["est_tps"] = tps
        tier_ok = TIER_RANK.get(str(item.get("min_tier") or "micro"), 0) <= rank
        ram_ok = float(item.get("ram_required_gb") or 0.0) <= max(1.0, total_ram * 0.7)
        if not ram_ok:
            item["fit"] = "no_cabe"
        elif not tier_ok:
            # Fits in RAM but this machine class is below the model's tier: it can
            # run, yet the profile deliberately does not recommend it.
            item["fit"] = "no_recomendado"
        elif tps < 5.0:
            item["fit"] = "lento"
        elif tps < 8.0:
            item["fit"] = "usable"
        else:
            item["fit"] = "fluido"
    return entries


def recommend_model(
    hardware: Dict[str, Any], catalog: Optional[List[Dict[str, Any]]] = None
) -> Optional[Dict[str, Any]]:
    """Largest model that fits RAM and keeps at least ~5 tokens/s.

    RAM alone would recommend a 7B/8B on a 16 GB laptop with a 2-core CPU; that
    is exactly the trap this function avoids.
    """
    entries = catalog if catalog is not None else fit_catalog(hardware)
    fits = [item for item in entries if item.get("fit") in {"fluido", "usable"}]
    if not fits:
        fits = [item for item in entries if item.get("fit") == "lento"]
    if not fits:
        return entries[0] if entries else None
    return max(fits, key=lambda item: (float(item.get("params_b") or 0), float(item.get("est_tps") or 0)))


def _why(hardware: Dict[str, Any]) -> str:
    profile = hardware.get("profile") or {}
    rec = hardware.get("recommended_model") or {}
    cores = hardware.get("logical_cores")
    mhz = hardware.get("cpu_mhz")
    ram = hardware.get("total_ram_gb")
    parts = [f"{ram} GB de RAM, CPU {cores} hilos a {mhz} MHz"]
    if not hardware.get("avx2", True):
        parts.append("sin AVX2: evita modelos de mas de 3B")
    if hardware.get("gpu_name"):
        parts.append(
            f"GPU {hardware['gpu_name']} ({hardware.get('gpu_vram_gb')} GB)"
        )
    parts.append(
        f"contexto {profile.get('context_window')}, RAG {profile.get('rag_units')}, "
        f"subagentes {'si' if profile.get('subagents') else 'no'}"
    )
    if rec:
        tps = rec.get("est_tps")
        parts.append(f"recomendado {rec.get('name')} (~{tps} t/s)")
        slow = [item for item in hardware.get("catalog", []) if item.get("fit") == "lento"]
        if slow:
            biggest = max(slow, key=lambda item: float(item.get("params_b") or 0))
            parts.append(
                f"evita {biggest.get('name')}: ~{biggest.get('est_tps')} t/s en esta CPU"
            )
    return ". ".join(parts) + "."


def detect(models_dir: str = "", forced_tier: Optional[str] = None) -> Dict[str, Any]:
    total = _total_ram_gb()
    logical = os.cpu_count() or 4
    physical = 0
    if psutil is not None:
        try:
            physical = psutil.cpu_count(logical=False) or 0
        except Exception:
            physical = 0
    gpu = _gpu()
    features = _cpu_features()
    return build_profile(
        total_ram_gb=total,
        logical_cores=logical,
        physical_cores=physical,
        cpu_name=_cpu_name(),
        gpu_name=gpu["name"],
        gpu_vram_gb=gpu["vram_gb"],
        available_ram_gb=_available_ram_gb(),
        models_dir=models_dir,
        forced_tier=forced_tier,
        cpu_mhz=_cpu_mhz(),
        avx2=features["avx2"],
        avx512=features["avx512"],
    )


def subagents_enabled(hardware: Dict[str, Any], preference: str = "auto") -> bool:
    preference = (preference or "auto").lower()
    if preference == "on":
        return True
    if preference == "off":
        return False
    return bool(hardware.get("profile", {}).get("subagents"))


def rag_limits(hardware: Dict[str, Any]) -> Dict[str, int]:
    """Document size and chunk budget the detected tier can ingest comfortably."""
    profile = hardware.get("profile") or {}
    max_file_mb = max(1.0, float(profile.get("rag_file_mb") or 2))
    return {
        "max_file_mb": max_file_mb,
        "max_file_bytes": int(max_file_mb * 1024 * 1024),
        "max_chunks": max(1, int(profile.get("rag_document_chunks") or 120)),
    }


RAG_FILE_MB_MIN = 1.0
RAG_FILE_MB_MAX = 256.0


def resolve_rag_file_limit(hardware: Dict[str, Any], override_mb: Any = 0) -> Dict[str, Any]:
    """Return the effective document limit; an explicit override wins under the user's risk."""
    auto = rag_limits(hardware)
    try:
        requested = float(override_mb or 0)
    except (TypeError, ValueError):
        requested = 0.0
    if requested <= 0:
        return {**auto, "auto": True, "auto_max_file_mb": auto["max_file_mb"]}
    value = round(max(RAG_FILE_MB_MIN, min(RAG_FILE_MB_MAX, requested)), 1)
    return {
        "max_file_mb": value,
        "max_file_bytes": int(value * 1024 * 1024),
        "max_chunks": auto["max_chunks"],
        "auto": False,
        "auto_max_file_mb": auto["max_file_mb"],
        "clamped": value != requested,
    }



def apply_to_settings(settings: Settings, hardware: Dict[str, Any], switch_model: bool = False) -> Settings:
    """Tune numeric budgets to the detected machine. Never invents a model file."""
    profile = hardware.get("profile") or {}
    if not profile:
        return settings

    llm = replace(
        settings.llm,
        context_window=int(profile["context_window"]),
        max_tokens=int(profile["max_tokens"]),
        n_threads=int(profile["n_threads"]),
        n_batch=int(profile["n_batch"]),
        n_gpu_layers=int(profile["n_gpu_layers"]),
    )
    # El perfil calibra el hardware, pero lo que el usuario escribe en
    # config.yaml manda: lo explícito gana y el resto sigue al perfil.
    explicit = set(getattr(settings, "explicit_agent_keys", ()) or ())
    limits = replace(
        settings.limits,
        max_steps=int(
            settings.limits.max_steps if "max_steps" in explicit else profile["max_steps"]
        ),
        max_tool_calls=int(
            settings.limits.max_tool_calls
            if "max_tool_calls" in explicit
            else profile["max_tool_calls"]
        ),
        max_wall_seconds=float(
            settings.limits.max_wall_seconds
            if "max_wall_seconds" in explicit
            else profile["max_wall_seconds"]
        ),
        max_total_tokens=int(
            settings.limits.max_total_tokens
            if "max_total_tokens" in explicit
            else profile["max_total_tokens"]
        ),
        max_observation_chars=int(profile["max_observation_chars"]),
    )
    updates: Dict[str, Any] = {
        "llm": llm,
        "limits": limits,
        "memory_max_units": int(profile["memory_units"]),
        "memory_max_context_chars": int(profile["memory_context_chars"]),
    }

    recommended = hardware.get("recommended_model") or {}
    path = str(getattr(llm, "model_path", "") or "")
    if (
        switch_model
        and hardware.get("recommended_model_installed")
        and recommended.get("filename")
        and path
    ):
        base_dir = os.path.dirname(path)
        if not os.path.isabs(base_dir):
            base_dir = os.path.join(settings.base_path, base_dir)
        candidate = os.path.join(base_dir, str(recommended["filename"]))
        if os.path.isfile(candidate):
            updates["llm"] = replace(llm, model_path=candidate)
    return replace(settings, **updates)


def summary_lines(hardware: Dict[str, Any]) -> List[str]:
    profile = hardware.get("profile", {})
    rec = hardware.get("recommended_model") or {}
    lines = [
        f"Hardware: {hardware.get('cpu_name', '?')} | {hardware.get('total_ram_gb', '?')} GB RAM"
        + (f" | GPU {hardware.get('gpu_name')} ({hardware.get('gpu_vram_gb')} GB)" if hardware.get("gpu_name") else ""),
        f"CPU: {hardware.get('physical_cores')}C/{hardware.get('logical_cores')}T | "
        f"{hardware.get('cpu_mhz')} MHz | AVX2 {'si' if hardware.get('avx2') else 'no'} | "
        f"clase {hardware.get('cpu_class', '?')}",
        f"Perfil: {hardware.get('tier_label', hardware.get('tier', '?'))}",
        f"Contexto {profile.get('context_window')} | hilos {profile.get('n_threads')} | batch {profile.get('n_batch')}"
        f" | RAG {profile.get('rag_units')} unidades",
        f"Subagentes: {'si (bajo demanda)' if profile.get('subagents') else 'no'}",
        f"Modelo recomendado: {_ascii(rec.get('name', '?'))} (~{rec.get('est_tps', '?')} t/s) "
        f"({'instalado' if hardware.get('recommended_model_installed') else 'no instalado'})",
        _ascii(hardware.get("why", "")),
    ]
    return [line for line in lines if line]


def _ascii(text: str) -> str:
    """Windows consoles may not render accents or middle dots."""
    replacements = {
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
        "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U",
        "ñ": "n", "Ñ": "N", "·": "|", "–": "-", "—": "-",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return text


def _ui_model(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item.get("id", ""),
        "model_id": item.get("id", ""),
        "name": item.get("name", ""),
        "filename": item.get("filename", ""),
        "description": item.get("notes", ""),
        "architecture": item.get("architecture", ""),
        "size_mb": item.get("size_mb", 0),
        "ram_required_gb": item.get("ram_required_gb", 0),
        "license": item.get("license", ""),
        "url": item.get("url", ""),
        "gated": bool(item.get("gated")),
        "params_b": item.get("params_b", 0),
        "est_tps": item.get("est_tps", 0),
        "fit": item.get("fit", ""),
        "is_downloaded": bool(item.get("installed")),
        "downloaded": bool(item.get("installed")),
        "is_active": False,
    }


def ui_payload(hardware: Dict[str, Any], models_dir: str = "", settings: Any = None) -> Dict[str, Any]:
    """Hardware profile plus model catalog in the shape the GUI already reads."""
    data = dict(hardware)
    models = [dict(item) for item in (hardware.get("catalog") or model_catalog.local_models(models_dir))]
    for item in models:
        if "est_tps" not in item:
            params = float(item.get("params_b") or 0.0) or round(float(item.get("size_mb") or 0) / 700.0, 1)
            item["est_tps"] = estimate_tokens_per_second(
                params,
                int(data.get("logical_cores") or 2),
                int(data.get("cpu_mhz") or 2600),
                bool(data.get("avx2", True)),
                float(data.get("gpu_vram_gb") or 0.0),
            )
        if item.get("installed") and not item.get("architecture"):
            info = gguf.describe(str(item.get("path", "")))
            item["architecture"] = info.get("architecture", "")
            if not item.get("native_context"):
                item["native_context"] = info.get("context_length", 0)

    recommended = data.get("recommended_model") or {}
    profile = data.get("profile") or {}
    context = int(profile.get("context_window") or 1024)
    settings_block = {
        "context_window": context,
        "max_tokens": profile.get("max_tokens"),
        "n_threads": profile.get("n_threads"),
        "memory_units": profile.get("memory_units"),
        "max_steps": profile.get("max_steps"),
    }
    if settings is not None:
        settings_block = {
            "context_window": effective_context_window(settings.llm),
            "max_tokens": effective_output_tokens(settings.llm),
            "n_threads": settings.llm.n_threads,
            "memory_units": settings.memory_max_units,
            "max_steps": settings.limits.max_steps,
        }

    percent = 0.0
    if psutil is not None:
        try:
            percent = float(psutil.virtual_memory().percent)
        except Exception:
            percent = 0.0

    data.update(
        {
            "ram_total_gb": data.get("total_ram_gb", 0),
            "avail_ram_gb": data.get("available_ram_gb", 0),
            "ram_percent": percent,
            "cpu_cores": data.get("logical_cores", 0),
            "recommended_threads": profile.get("n_threads"),
            "recommended_model_id": recommended.get("id", ""),
            "recommended_model_tps": recommended.get("est_tps", 0),
            "cpu_class": data.get("cpu_class", ""),
            "context_limits": {
                "min": max(512, context // 2),
                "recommended": context,
                "max": min(context * 2, 32768),
                "advice": data.get("why", ""),
            },
            "rag_limits": rag_limits(data),
            "available_models": [_ui_model(item) for item in models],
            "catalog": [_ui_model(item) for item in models if item.get("url")],
            "settings": settings_block,
        }
    )
    return data
