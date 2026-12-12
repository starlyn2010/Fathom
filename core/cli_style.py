"""Color y formato para la CLI de Nova, sin dependencias externas.

Usa secuencias ANSI estándar (Windows 10+ las soporta en consola moderna).
Se apaga solo si NO_COLOR está definido, si la salida no es una terminal o si
se pide --no-color. El texto sigue siendo legible sin color.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"

_COLORS_256 = {
    "accent": "130",  # bermellón del sitio
    "clay": "209",  # #DA7756 del arnés de Claude Code
    "green": "36",
    "red": "203",
    "yellow": "178",
    "muted": "244",
    "cyan": "73",
    "paper": "230",
    "blue": "68",
}

_enabled = None


def _vt_ok() -> bool:
    """Activa el procesado VT en la consola de Windows (mejor esfuerzo)."""
    if os.name != "nt":
        return True
    try:
        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def enabled() -> bool:
    global _enabled
    if _enabled is None:
        override = str(os.environ.get("NOVA_COLOR", "")).strip().lower()
        if os.environ.get("NO_COLOR") is not None or "dumb" in str(os.environ.get("TERM", "")):
            _enabled = False
        elif override in {"0", "off", "false", "no"}:
            _enabled = False
        else:
            _enabled = _vt_ok() and (
                override in {"1", "on", "true", "yes"} or sys.stdout.isatty()
            )
    return _enabled


def disable() -> None:
    global _enabled
    _enabled = False


def paint(text: str, color: str = "", bold: bool = False, dim: bool = False) -> str:
    if not enabled():
        return text
    prefix = ""
    if bold:
        prefix += BOLD
    if dim:
        prefix += DIM
    code = _COLORS_256.get(color)
    if code:
        prefix += f"\x1b[38;5;{code}m"
    return f"{prefix}{text}{RESET}" if prefix else text


_INLINE_CODE = re.compile(r"`([^`]+)`")
_INLINE_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_HEADER = re.compile(r"^(#{1,6})\s+(.*)$")


def markdown_lite(text: str) -> str:
    """Negritas, código y encabezados con color; el resto se deja intacto."""
    if not enabled():
        return text
    lines = []
    for line in str(text or "").split("\n"):
        header = _HEADER.match(line)
        if header:
            line = paint(header.group(2), "accent", bold=True)
        else:
            line = _INLINE_BOLD.sub(lambda m: paint(m.group(1), bold=True), line)
            line = _INLINE_CODE.sub(lambda m: paint(m.group(1), "cyan"), line)
        lines.append(line)
    return "\n".join(lines)


def step_line(step: dict) -> str:
    """Una línea por paso de herramienta: verde ok, rojo error, gris denegado."""
    tool = str(step.get("tool") or "?")
    status = str(step.get("status") or "")
    ms = step.get("duration_ms")
    timing = f" ({float(ms):.0f}ms)" if isinstance(ms, (int, float)) else ""
    mark = "ok" if status in {"success", "ok"} else (status or "?")
    color = "green" if status in {"success", "ok"} else ("muted" if status == "denied" else "red")
    return f"  - {tool}: {paint(mark, color)}{paint(timing, 'muted')}"


def status_line(result: dict) -> str:
    """Resumen final: duración, tokens y estado, cada cosa en su color."""
    status = str(result.get("status") or "")
    color = (
        "green"
        if status == "success"
        else ("yellow" if status in {"incomplete", "needs_approval"} else "red")
    )
    parts = []
    secs = result.get("duration")
    if isinstance(secs, (int, float)):
        parts.append(f"{secs:.1f}s")
    tok = int(result.get("tokens_in") or 0) + int(result.get("tokens_out") or 0)
    if tok:
        parts.append(f"{tok} tokens")
    parts.append(status or "?")
    return paint("[" + " | ".join(parts) + "]", color)


def prompt(label: str, color: str = "accent") -> str:
    return paint(label, color, bold=True)


def safe(text: str) -> str:
    """Texto imprimible aunque la consola no soporte algún carácter (emoji en cp1252)."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        return str(text).encode(encoding, "replace").decode(encoding, "replace")
    except Exception:
        return str(text)


def _box_chars() -> tuple:
    """Caja de una linea si la consola puede dibujarla; ASCII si no."""
    encoding = str(getattr(sys.stdout, "encoding", "") or "utf-8")
    try:
        "\u250c\u2500\u2510\u2514\u2518\u2502".encode(encoding)
        return ("\u250c", "\u2500", "\u2510", "\u2514", "\u2518", "\u2502")
    except (LookupError, UnicodeEncodeError):
        return ("+", "-", "+", "+", "+", "|")


def read_input(label: str = "Tu") -> str:
    """Entrada con marco estilo Gemini CLI: borde arriba, prompt, borde abajo."""
    import shutil

    width = min(74, max(40, shutil.get_terminal_size((74, 20)).columns - 2))
    top_c, dash, top_r, bot_l, bot_r, side = _box_chars()
    head = f"{top_c}{dash} {label} "
    print(paint(head + dash * max(0, width - len(head)) + top_r, "muted"))
    try:
        line = input(paint(f"{side} ", "muted") + paint("> ", "accent", bold=True))
    except (EOFError, KeyboardInterrupt):
        print(paint(bot_l + dash * width + bot_r, "muted"))
        raise
    print(paint(bot_l + dash * width + bot_r, "muted"))
    return line


def glyph(symbol: str, fallback: str) -> str:
    """El simbolo si la consola lo soporta; si no, el ASCII de respaldo."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        symbol.encode(encoding)
        return symbol
    except (LookupError, UnicodeEncodeError):
        return fallback

