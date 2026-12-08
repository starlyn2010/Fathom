"""Isolated command execution: scrubbed environment, cwd jail, bounded output."""

from __future__ import annotations

import locale
import os
import signal
import subprocess
import time
from dataclasses import dataclass

from core.security.job import ResourceJail
from core.security.redact import redact_secrets

KEEP_ENV_WINDOWS = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PROCESSOR_ARCHITECTURE",
}

KEEP_ENV_POSIX = {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "SHELL", "TERM"}


@dataclass
class CommandResult:
    ok: bool
    output: str
    returncode: int
    timed_out: bool
    duration: float
    jail: str = ""      # "job object" / "rlimit" / "" y por qué


def scrubbed_env() -> dict:
    """Public alias: a background shell must run with the same scrubbed env."""
    return _scrubbed_env()


def shell_argv(command: str) -> list:
    """The exact argv ``run_command`` uses, so background is not a second policy."""
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    return ["/bin/bash", "-lc", command]


def launch_kwargs() -> dict:
    return _launch_kwargs()


def kill_tree(proc: subprocess.Popen) -> None:
    _kill_tree(proc)


def _scrubbed_env() -> dict:
    keep = KEEP_ENV_WINDOWS if os.name == "nt" else KEEP_ENV_POSIX
    return {key: value for key, value in os.environ.items() if key.upper() in keep}


def _launch_kwargs() -> dict:
    if os.name == "nt":
        return {
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        }
    return {"start_new_session": True}


def _texto(datos: bytes) -> str:
    """Salida de un hijo: UTF-8 primero y el locale del SO como red.

    Con ``text=True`` sin ``encoding`` el código del hijo se elegía según el
    modo del padre: un hook que habla UTF-8 (el idioma del JSON de hooks) salía
    como mojibake en esta máquina, y con ``-X utf8`` salía mojibake al revés.
    """
    try:
        return datos.decode("utf-8")
    except UnicodeDecodeError:
        return datos.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def _execute(
    argv,
    cwd: str,
    timeout: int,
    max_output: int,
    stdin_text: str = None,
    jail: ResourceJail = None,
) -> CommandResult:
    started = time.time()
    extra = dict(jail.popen_kwargs()) if jail is not None else {}
    entrada = stdin_text.encode("utf-8", "replace") if stdin_text is not None else None
    entorno = _scrubbed_env()
    if entrada is not None:
        # El JSON de los hooks se escribe en UTF-8; sin esto, un hook en Python
        # lo decodificaría con el locale del hijo y perdería los acentos.
        entorno["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=entorno,
        stdin=subprocess.PIPE if entrada is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **_launch_kwargs(),
        **extra,
    )
    jail_note = ""
    if jail is not None and jail.attach(proc):
        jail_note = jail.reason
    timed_out = False
    try:
        stdout, stderr = proc.communicate(input=entrada, timeout=max(1, timeout))
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout, stderr = b"", b""

    output = _texto(stdout or b"") + (("\n" + _texto(stderr)) if stderr else "")
    output = redact_secrets(output.strip())
    if len(output) > max_output:
        output = output[:max_output] + f"\n[... salida truncada a {max_output} caracteres]"
    if timed_out:
        output = f"[timeout tras {timeout}s]\n{output}"
    if jail is not None:
        jail.close()
    return CommandResult(
        ok=(proc.returncode == 0 and not timed_out),
        output=output,
        returncode=proc.returncode if proc.returncode is not None else -1,
        timed_out=timed_out,
        duration=round(time.time() - started, 3),
        jail=jail_note,
    )


def run_command(
    command: str,
    cwd: str,
    timeout: int = 30,
    max_output: int = 32_768,
    stdin_text: str = None,
    memory_mb: int = 0,
) -> CommandResult:
    """Run one command, optionally inside an OS resource jail."""
    jail = ResourceJail(memory_mb) if memory_mb else None
    return _execute(
        shell_argv(command), cwd, timeout, max_output, stdin_text=stdin_text, jail=jail
    )


def run_argv(
    argv,
    cwd: str,
    timeout: int = 30,
    max_output: int = 32_768,
    stdin_text: str = None,
    memory_mb: int = 0,
) -> CommandResult:
    """Run an already-tokenized argument vector: no shell, no expansion."""
    if not argv or not all(isinstance(item, str) and item for item in argv):
        raise ValueError("argv inválido.")
    jail = ResourceJail(memory_mb) if memory_mb else None
    return _execute(
        list(argv), cwd, timeout, max_output, stdin_text=stdin_text, jail=jail
    )


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
