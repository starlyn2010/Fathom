"""Background shells: start a long command, keep working, read it later.

`run_command` is blocking and capped by `tool_timeout_sec`, so a real gate
(ruff + pytest + evals) cannot finish inside one tool call. A background shell
reuses the same hardening as the blocking path -- scrubbed environment, jail
cwd, no shell metacharacters beyond the one command, tree kill -- but keeps the
process and a bounded ring buffer of its output instead of waiting for it.

The caps exist so nothing leaks on a 4 GB machine: a fixed number of concurrent
shells, a byte cap per shell, a tail cap per poll and a hard wall clock after
which the process is killed.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from collections import deque
from typing import Any, Dict, List, Optional

from core.security import runner
from core.security.job import ResourceJail
from core.security.redact import redact_secrets

MAX_SHELLS = 4
BUFFER_CHARS = 200_000
TAIL_CHARS = 4_000
WALL_LIMIT_SEC = 1800
RECENT_SECONDS = 60


class Shell:
    def __init__(self, shell_id: str, command: str, process: subprocess.Popen, started: float,
                 jail: Optional[ResourceJail] = None):
        self.id = shell_id
        self.command = command
        self.process = process
        self.started = started
        self.cursor = 0
        self.dropped = 0
        self.killed = False
        self.jail = jail
        self.timed_out = False
        self._lock = threading.Lock()
        self._lines: deque = deque()
        self._size = 0

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    @property
    def returncode(self) -> Optional[int]:
        return self.process.poll()

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        text = redact_secrets(chunk)
        with self._lock:
            self._lines.append(text)
            self._size += len(text)
            while self._size > BUFFER_CHARS and len(self._lines) > 1:
                dropped = self._lines.popleft()
                self._size -= len(dropped)
                self.dropped += len(dropped)

    def snapshot(self) -> str:
        with self._lock:
            return "".join(self._lines)

    def read_after(self, cursor: int) -> tuple:
        """Output produced since ``cursor``, tail-capped so one poll stays small."""
        body = self.snapshot()
        total = len(body)
        piece = body[max(0, min(cursor, total)) :]
        note = ""
        if self.dropped:
            note = f"[{self.dropped} caracteres iniciales descartados del búfer]"
        if len(piece) > TAIL_CHARS:
            omitted = len(piece) - TAIL_CHARS
            piece = f"[... {omitted} caracteres recortados del principio ...]\n{piece[-TAIL_CHARS:]}"
        return piece, total, note


def _reader(shell: Shell, stream) -> None:
    try:
        for line in iter(stream.readline, ""):
            if not line:
                break
            shell.append(line)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _reap(shell: "Shell", seconds: float = 1.0) -> None:
    """Wait briefly so the killed tree is really gone, not just signalled."""
    try:
        shell.process.wait(timeout=seconds)
    except Exception:
        pass


class ShellRegistry:
    def __init__(self, cwd: str, wall_limit: int = WALL_LIMIT_SEC, max_shells: int = MAX_SHELLS,
                 memory_mb: int = 0):
        self.cwd = cwd
        self.wall_limit = max(30, int(wall_limit or WALL_LIMIT_SEC))
        self.max_shells = max(1, int(max_shells or MAX_SHELLS))
        self.memory_mb = max(0, int(memory_mb or 0))
        self._shells: Dict[str, Shell] = {}
        self._lock = threading.Lock()

    def _reap_locked(self) -> None:
        """Kill anything that outlived its wall limit; keep finished ones readable."""
        now = time.time()
        for shell in list(self._shells.values()):
            if shell.running and now - shell.started > self.wall_limit:
                shell.timed_out = True
                shell.killed = True
                runner.kill_tree(shell.process)
                if shell.jail is not None:
                    shell.jail.close()
                _reap(shell, 0.5)

    def start(self, command: str) -> Dict[str, Any]:
        text = str(command or "").strip()
        if not text:
            return {"status": "error", "error": "Comando vacío."}
        with self._lock:
            self._reap_locked()
            alive = [shell for shell in self._shells.values() if shell.running]
            if len(alive) >= self.max_shells:
                return {
                    "status": "error",
                    "error": (
                        f"Hay {len(alive)} comandos en segundo plano (máximo {self.max_shells}); "
                        "mata alguno con shell_kill antes de lanzar otro."
                    ),
                    "activos": [shell.id for shell in alive],
                }
            shell_id = uuid.uuid4().hex[:8]
            try:
                jail = ResourceJail(self.memory_mb)
                process = subprocess.Popen(
                    runner.shell_argv(text),
                    cwd=self.cwd,
                    env=runner.scrubbed_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    **runner.launch_kwargs(),
                    **jail.popen_kwargs(),
                )
            except Exception as exc:
                return {"status": "error", "error": f"No se pudo lanzar: {type(exc).__name__}"}
            shell = Shell(shell_id, text, process, time.time(), jail)
            # The child is already running: attach it to the jail immediately and
            # keep the handle for the life of the shell (kill-on-close is what
            # guarantees no orphan outlives the session).
            shell.jail.attach(process)
            self._shells[shell_id] = shell
        threading.Thread(
            target=_reader, args=(shell, process.stdout), daemon=True, name=f"nova-shell-{shell_id}"
        ).start()
        return {
            "status": "started",
            "shell_id": shell_id,
            "pid": process.pid,
            "output": (
                f"Comando en segundo plano. Lee su salida con shell_output('{shell_id}') "
                f"y matalo con shell_kill('{shell_id}')."
            ),
        }

    def get(self, shell_id: str) -> Optional[Shell]:
        with self._lock:
            self._reap_locked()
            return self._shells.get(str(shell_id or "").strip())

    def read(self, shell_id: str, cursor: int = 0) -> Dict[str, Any]:
        shell = self.get(shell_id)
        if shell is None:
            return {"status": "error", "error": f"No existe el shell {shell_id!r}."}
        piece, next_cursor, note = shell.read_after(int(cursor or 0))
        state = self.state_of(shell)
        payload = {
            "status": "success",
            "shell_id": shell.id,
            "estado": state,
            "running": shell.running,
            "returncode": shell.returncode,
            "segundos": round(time.time() - shell.started, 1),
            "siguiente_cursor": next_cursor,
            "jail": (shell.jail.reason if shell.jail and shell.jail.active else ""),
            "output": (piece or "(sin salida nueva)") + (f"\n{note}" if note else ""),
        }
        return payload

    def kill(self, shell_id: str) -> Dict[str, Any]:
        shell = self.get(shell_id)
        if shell is None:
            return {"status": "error", "error": f"No existe el shell {shell_id!r}."}
        if not shell.running:
            return {
                "status": "success",
                "shell_id": shell.id,
                "output": "El comando ya había terminado.",
                "returncode": shell.returncode,
            }
        shell.killed = True
        runner.kill_tree(shell.process)
        if shell.jail is not None:
            shell.jail.close()
        _reap(shell)
        return {"status": "success", "shell_id": shell.id, "output": "Comando terminado."}

    def state_of(self, shell: Shell) -> str:
        if shell.running:
            return "corriendo"
        if shell.timed_out:
            return "agotó su tiempo límite"
        return "matado" if shell.killed else "terminado"

    def summary(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._reap_locked()
            return [
                {
                    "shell_id": shell.id,
                    "running": shell.running,
                    "estado": self.state_of(shell),
                    "segundos": round(time.time() - shell.started, 1),
                    "command": shell.command[:120],
                    "pid": shell.process.pid,
                    "returncode": shell.returncode,
                    "caracteres": len(shell.snapshot()),
                    "jail": (shell.jail.reason if shell.jail and shell.jail.active else ""),
                }
                for shell in self._shells.values()
            ]

    def close_all(self) -> int:
        """Kill whatever is still running: a finished session leaves no orphans."""
        with self._lock:
            victims = [shell for shell in self._shells.values() if shell.running]
            for shell in self._shells.values():
                if shell.jail is not None:
                    # Closing every jail is what makes "no orphans" true even for
                    # shells that already finished and are still listed.
                    shell.jail.close()
            for shell in victims:
                shell.killed = True
                runner.kill_tree(shell.process)
            self._shells.clear()
        for shell in victims:
            # Outside the lock: waiting on a process must not block other shells.
            _reap(shell)
        return len(victims)

    def running_count(self) -> int:
        with self._lock:
            self._reap_locked()
            return sum(1 for shell in self._shells.values() if shell.running)


def default_cwd() -> str:
    return os.path.realpath(os.path.abspath(os.getcwd()))
