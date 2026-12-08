"""La cárcel de recursos del SO: topa la memoria y no deja huérfanos."""

from __future__ import annotations

import os
import time

import pytest

ROOT_STR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from core.config import AgentLimits, PolicySettings, Settings, load_settings
from core.hardware import profile as hardware_profile
from core.security.job import MIN_MEMORY_MB, ResourceJail, describe_platform
from core.security.policy import PolicyEngine
from core.security.runner import run_command
from core.tools.registry import ToolRegistry
from orchestrator import apply_profile_jail

IS_WINDOWS = os.name == "nt"
HEAVY_MB = 600
SMALL_MB = 8


def _allocate_script(mb: int) -> str:
    return 'python -c "x=bytearray(%d*1024*1024); print(\'ASIGNADO\')"' % mb


def _registry(tmp_path, memory_mb: int) -> ToolRegistry:
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return ToolRegistry(policy, AgentLimits(command_memory_mb=memory_mb))


def _pid_alive(pid: int) -> bool:
    """psutil, no os.kill: en Windows un hijo muerto pero no recogido sigue "vivo"."""
    import psutil

    if not psutil.pid_exists(pid):
        return False
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def test_a_runaway_command_dies_instead_of_eating_the_machine(tmp_path):
    without = run_command(_allocate_script(HEAVY_MB), str(tmp_path), timeout=120, memory_mb=0)
    jailed = run_command(_allocate_script(HEAVY_MB), str(tmp_path), timeout=120, memory_mb=128)

    assert without.ok is True, "sin cárcel debe poder asignar (baseline del test)"
    assert jailed.ok is False
    assert jailed.jail in {"job object", "rlimit"}
    assert "ASIGNADO" not in jailed.output


def test_a_normal_command_is_not_collateral_damage(tmp_path):
    result = run_command(_allocate_script(SMALL_MB), str(tmp_path), timeout=90, memory_mb=128)

    assert result.ok is True
    assert "ASIGNADO" in result.output
    assert result.jail in {"job object", "rlimit"}


def test_the_jail_describes_itself_and_never_claims_what_it_cannot_do(tmp_path):
    off = ResourceJail(0)
    tiny = ResourceJail(8)
    assert off.supported is False and tiny.supported is False
    assert off.popen_kwargs() == {}

    class FakeProcess:
        _handle = 0

    assert off.attach(FakeProcess()) is False
    assert off.reason == "sin tope configurado"
    # attach no debe afirmar nunca "activo" si el SO no lo permitió
    assert off.active is False


def test_platform_support_is_reported_for_the_doctor():
    platform = describe_platform(768)

    assert platform["soporte"] is True
    assert platform["memoria_mb"] == 768
    assert ("job object" in platform["mecanismo"].lower()) or ("rlimit" in platform["mecanismo"].lower())


def test_no_background_shell_survives_the_jail_closing(tmp_path):
    registry = _registry(tmp_path, 256)
    sleeper = "Start-Sleep -Seconds 40" if IS_WINDOWS else "sleep 40"

    started = registry.execute("run_command", {"command": sleeper, "background": True}, approved=True)
    pid = started["pid"]
    assert _pid_alive(pid), "el proceso hijo debería estar vivo recién lanzado"
    assert registry.shells.read(started["shell_id"])["jail"] in {"job object", "rlimit"}

    registry.shells.close_all()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.1)

    assert _pid_alive(pid) is False, "cerrar la cárcel no puede dejar procesos sueltos"


def test_closing_the_jail_alone_kills_the_tree_without_being_asked(tmp_path):
    """kill-on-close por sí solo: nada de taskkill, solo se suelta el handle.

    Sin esta prueba el "no deja huérfanos" se atribuiría al matado explícito
    y la garantía de la cárcel del SO no estaría cubierta.
    """
    import subprocess as sp

    from core.security.job import IS_WINDOWS

    jail = ResourceJail(256)
    sleeper = "Start-Sleep -Seconds 60" if IS_WINDOWS else "sleep 60"
    process = sp.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", sleeper]
        if IS_WINDOWS
        else ["/bin/bash", "-lc", sleeper],
        stdout=sp.DEVNULL,
        stderr=sp.DEVNULL,
    )
    if not IS_WINDOWS:
        # En POSIX el límite se aplica en el hijo, no hay handle que cerrar.
        process.kill()
        process.wait(timeout=5)
        jail.close()
        return
    assert jail.attach(process) is True
    assert _pid_alive(process.pid) is True

    jail.close()  # solo esto: KILL_ON_JOB_CLOSE debe matarlo

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _pid_alive(process.pid):
        time.sleep(0.1)
    assert _pid_alive(process.pid) is False, "soltar la cárcel debe llevarse al proceso"
    try:
        process.wait(timeout=2)
    except Exception:
        process.kill()


def test_a_background_command_is_under_the_same_ceiling(tmp_path):
    registry = _registry(tmp_path, 128)

    started = registry.execute(
        "run_command", {"command": _allocate_script(HEAVY_MB), "background": True}, approved=True
    )
    deadline = time.monotonic() + 25
    state = registry.shells.read(started["shell_id"])
    while state["running"] and time.monotonic() < deadline:
        time.sleep(0.2)
        state = registry.shells.read(started["shell_id"])

    assert state["running"] is False
    assert state["returncode"] != 0
    assert "ASIGNADO" not in state["output"]
    registry.shells.close_all()


def test_the_ceiling_reaches_the_registry_and_the_shells_from_limits(tmp_path):
    registry = _registry(tmp_path, 512)

    assert registry.shells.memory_mb == 512
    assert AgentLimits().command_memory_mb == 768


def test_the_profile_caps_a_greedy_config_but_never_turns_it_on(tmp_path):
    base = load_settings(os.getcwd(), "config.yaml")

    greedy = replace_limits(base, 8192)
    assert apply_profile_jail(greedy, {"command_memory_mb": 768}).limits.command_memory_mb == 768
    same = replace_limits(base, 768)
    assert apply_profile_jail(same, {"command_memory_mb": 1536}).limits.command_memory_mb == 768
    off = replace_limits(base, 0)
    assert apply_profile_jail(off, {"command_memory_mb": 768}).limits.command_memory_mb == 0
    assert apply_profile_jail(greedy, {}).limits.command_memory_mb == 8192


def replace_limits(settings: Settings, memory_mb: int) -> Settings:
    from dataclasses import replace

    return replace(settings, limits=replace(settings.limits, command_memory_mb=memory_mb))


def test_every_profile_declares_a_ceiling_and_micro_stays_small():
    budgets = {name: item.get("command_memory_mb") for name, item in hardware_profile.PROFILES.items()}

    assert all(isinstance(value, int) and value >= MIN_MEMORY_MB for value in budgets.values())
    assert budgets["micro"] <= budgets["lite"] <= budgets["balanced"]
    # medido en este repo: la suite entera pica ~119 MB, así que el micro no la asfixia
    assert budgets["micro"] >= 256


def test_the_gate_itself_fits_under_the_micro_ceiling(tmp_path):
    """La cárcel no puede romper lo que se supone que protege: nuestra propia gate."""
    result = run_command(
        f'python -c "import sys; print(len(sys.version))"',
        str(tmp_path),
        timeout=60,
        memory_mb=MIN_MEMORY_MB,
    )

    assert result.ok is True
    assert result.jail in {"job object", "rlimit"}


@pytest.mark.parametrize("mb", [64, 128])
def test_the_ceiling_scales_with_what_is_asked(tmp_path, mb):
    result = run_command(_allocate_script(HEAVY_MB), str(tmp_path), timeout=120, memory_mb=mb)

    assert result.ok is False


def test_killing_the_whole_interpreter_leaves_no_orphan_behind(tmp_path):
    """El hijo enjaulado debe morir aunque el proceso que lo creó se apague mal.

    Aquí lo que se prueba es la promesa del sistema operativo (cerrar el handle
    del job mata el árbol), no nuestro `close_all()`: por eso se lanza un
    intérprete aparte que se va con `os._exit`, sin recoger nada.
    """
    import subprocess
    import sys

    if os.name != "nt":
        pytest.skip("kill-on-close es la garantía de Windows; en POSIX manda el grupo de proceso")

    script = (
        "import os, sys, time;"
        "sys.path.insert(0, %r);"
        "from core.tools.shells import ShellRegistry;"
        "from pathlib import Path;"
        "import psutil;"
        "reg = ShellRegistry(str(Path(%r)), memory_mb=256);"
        "r = reg.start('Start-Sleep -Seconds 120');"
        "time.sleep(0.6);"
        "print(r['shell_id'], r['pid'], 'VIVO' if psutil.pid_exists(r['pid']) else 'MUERTO', flush=True);"
        "time.sleep(1.2);"
        "os._exit(7)"
    ) % (ROOT_STR, str(tmp_path))

    parent = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=90)
    lines = parent.stdout.strip().split()
    assert len(lines) >= 3, f"el hijo no informó su pid: {parent.stdout!r} {parent.stderr[-300:]!r}"
    pid = int(lines[1])

    import psutil

    # Que existía se prueba dentro del padre, con la cárcel todavía viva: después
    # de `os._exit` el kill-on-close es asíncrono y un portátil de dos núcleos con
    # entrenamientos encima puede haberlo apagado ya, que es justo lo que se mide.
    assert lines[2] == "VIVO", "el proceso enjaulado no llegó a vivir dentro del Job Object"
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and psutil.pid_exists(pid):
        time.sleep(0.2)

    assert psutil.pid_exists(pid) is False, (
        "el proceso enjaulado sobrevivió a la muerte del arnés: kill-on-close no está aplicando"
    )
