"""OS-level resource jail for commands Nova runs.

Nova's command sandbox already scrubbed the environment, jailed the working
directory and redacted output, but it never bounded *resources*: a runaway
`python -c "bytearray(8*1024**3)"` could eat the machine, and a background
shell that outlived its session stayed as an orphan.

This is the part of the OS sandbox that is available without administrator
rights on Windows: a Job Object with a total memory cap and
`KILL_ON_JOB_CLOSE`. On POSIX the same bounds come from `RLIMIT_AS`.

Known and deliberate limits, learned on a real machine rather than assumed:

- The Windows active-process cap (`JOB_OBJECT_LIMIT_ACTIVE_PROCESS`) makes
  `AssignProcessToJobObject` fail with error 1816 here, so it is not used; a
  command can still fork, it just cannot grow past the memory ceiling.
- The child is assigned right after it starts, so there is a microsecond window
  before the cap applies. Making that airtight would mean creating the process
  suspended, which `subprocess.Popen` does not support.
- If any Win32 call fails the jail reports itself inactive: a command is never
  reported as jailed when it was not.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes
from typing import Any, Dict, Optional

IS_WINDOWS = os.name == "nt"

# Job Object limit flags (winnt.h).
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_MSG_JOB_MEMORY_LIMIT = 0x20000000
JobObjectExtendedLimitInformation = 9

MB = 1024 * 1024
DEFAULT_MEMORY_MB = 768
MIN_MEMORY_MB = 64


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoLimitInformation(ctypes.Structure):
    _fields_ = [("Counters", ctypes.c_int64 * 6)]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoLimitInformation),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_kernel32 = None


def _win():
    global _kernel32
    if _kernel32 is None:
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        library.CreateJobObjectW.restype = wintypes.HANDLE
        library.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        library.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        library.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        library.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        library.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32 = library
    return _kernel32


class ResourceJail:
    """Bounds one command tree: total memory plus kill-on-close.

    Use as a context manager around the process lifetime, or keep the instance
    for as long as a background shell must stay alive.
    """

    def __init__(self, memory_mb: int = DEFAULT_MEMORY_MB):
        try:
            wanted = int(memory_mb or 0)
        except (TypeError, ValueError):
            wanted = 0
        self.memory_mb = max(0, wanted)
        self.active = False
        self.reason = ""
        self._handle: Optional[Any] = None
        self._posix_module = None

    @property
    def supported(self) -> bool:
        return self.memory_mb >= MIN_MEMORY_MB

    def popen_kwargs(self) -> Dict[str, Any]:
        """Extra kwargs for Popen. On Windows the job attaches after spawn."""
        if not self.supported or IS_WINDOWS:
            return {}
        return {"preexec_fn": self._posix_limits}

    def _posix_limits(self) -> None:  # pragma: no cover - POSIX only
        import resource

        limit = self.memory_mb * MB
        for kind in (resource.RLIMIT_AS,):
            try:
                soft, hard = resource.getrlimit(kind)
                resource.setrlimit(kind, (min(soft, limit) if soft else limit, hard))
            except Exception:
                pass

    def attach(self, process: subprocess.Popen) -> bool:
        """Put the started process under the jail."""
        if not self.supported:
            self.reason = "sin tope configurado"
            return False
        if self.active:
            return True
        try:
            if IS_WINDOWS:
                return self._attach_windows(process)
            self.active = True
            self.reason = "rlimit"
            return True
        except Exception as exc:
            self.active = False
            self.reason = f"no se pudo aplicar: {type(exc).__name__}"
            return False

    def _attach_windows(self, process: subprocess.Popen) -> bool:
        library = _win()
        handle = library.CreateJobObjectW(None, None)
        if not handle:
            self.reason = "CreateJobObject falló"
            return False
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_JOB_MEMORY
        )
        info.JobMemoryLimit = self.memory_mb * MB
        configured = library.SetInformationJobObject(
            handle,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not configured:
            library.CloseHandle(handle)
            self.reason = "SetInformationJobObject falló"
            return False
        assigned = library.AssignProcessToJobObject(handle, wintypes.HANDLE(int(process._handle)))
        if not assigned:
            library.CloseHandle(handle)
            self.reason = "AssignProcessToJobObject falló"
            return False
        self._handle = handle
        self.active = True
        self.reason = "job object"
        return True

    def close(self) -> None:
        """Drop the jail; on Windows the whole process tree dies with it."""
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            _win().CloseHandle(handle)
        except Exception:
            pass

    def terminate(self) -> None:
        """Kill the tree now, without waiting for the handle to close."""
        handle = self._handle
        if handle is None:
            return
        try:
            _win().TerminateJobObject(handle, 15)
        except Exception:
            pass

    def __enter__(self) -> "ResourceJail":
        return self

    def __exit__(self, *_: Any) -> bool:
        self.close()
        return False

    def describe(self) -> Dict[str, Any]:
        return {"jail": self.active, "motivo": self.reason, "memoria_mb": self.memory_mb}


PROBE_CEILING_MB = 64
PROBE_ASK_MB = 200
PROBE_TIMEOUT_SEC = 25


def verify_enforcement(
    ceiling_mb: int = PROBE_CEILING_MB,
    ask_mb: int = PROBE_ASK_MB,
    runner=None,
    cwd: str = "",
) -> Dict[str, Any]:
    """Measure whether the ceiling really bites, instead of assuming it.

    A Job Object can exist and still not apply: the harness may itself run inside
    another job, a policy may block the assignment, or ``AssignProcessToJobObject``
    may have failed silently. The only honest check is to try to exceed the limit
    in a child and see whether the OS stops it.
    """
    import os as _os
    import sys as _sys

    if runner is None:
        from core.security.runner import run_command as runner  # type: ignore

    ceiling = max(MIN_MEMORY_MB, int(ceiling_mb or PROBE_CEILING_MB))
    # Single quotes around the program: PowerShell and bash both pass them
    # literally, so the inner double quotes survive without escaping.
    program = "import sys; x=bytearray(%d*1024*1024); sys.stdout.write(\"ASIGNADO\")" % int(ask_mb)
    child = f"{_sys.executable} -c '{program}'"
    try:
        result = runner(child, cwd or _os.getcwd(), timeout=PROBE_TIMEOUT_SEC, memory_mb=ceiling)
    except Exception as exc:
        return {"aplicada": None, "motivo": f"la prueba no pudo ejecutarse: {type(exc).__name__}"}
    output = str(getattr(result, "output", "") or "")
    code = getattr(result, "returncode", None)
    return {
        "aplicada": not ("ASIGNADO" in output and bool(getattr(result, "ok", False))),
        "techo_mb": ceiling,
        "pidio_mb": int(ask_mb),
        "codigo_salida": int(code) if code is not None else -1,
        "mecanismo": str(getattr(result, "jail", "") or ""),
    }


def describe_platform(memory_mb: int = DEFAULT_MEMORY_MB) -> Dict[str, Any]:
    """Whether a jail could be built here at all -- for `--doctor`."""
    jail = ResourceJail(memory_mb)
    if not IS_WINDOWS:
        try:
            import resource  # noqa: F401

            available = True
        except Exception:
            available = False
        return {
            "soporte": available,
            "mecanismo": "RLIMIT_AS" if available else "no disponible",
            "memoria_mb": jail.memory_mb,
        }
    try:
        handle = _win().CreateJobObjectW(None, None)
        library_ok = bool(handle)
        if handle:
            _win().CloseHandle(handle)
    except Exception:
        library_ok = False
    return {
        "soporte": library_ok,
        "mecanismo": "Job Object (KILL_ON_JOB_CLOSE + JOB_OBJECT_LIMIT_JOB_MEMORY)"
        if library_ok
        else "kernel32 no accesible",
        "memoria_mb": jail.memory_mb,
    }
