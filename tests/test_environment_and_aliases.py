from __future__ import annotations

import os

import pytest

from core.agent import protocol
from core.config import PolicySettings
from core.security.policy import PolicyEngine

from conftest import ScriptedGateway, build_loop


def test_environment_block_has_real_paths_and_mode():
    block = protocol.environment_block("C:/work", "autonomous")

    assert "<entorno>" in block
    assert "Usuario:" in block
    assert "Escritorio:" in block
    assert "Workspace:" in block
    assert "Modo de permisos: autonomous" in block
    assert "no inventes rutas" in block


def test_loop_prompt_includes_environment_and_refreshes_mode(tmp_path):
    (tmp_path / "a.txt").write_text("hola", encoding="utf-8")
    gateway = ScriptedGateway(responses=["<final>uno</final>", "<final>dos</final>"])
    loop, _, policy, _, _ = build_loop(gateway, tmp_path, permission_mode="autonomous")

    loop.start("hola")
    first_system = gateway.calls[0][0]["content"]
    assert "<entorno>" in first_system
    assert "Modo de permisos: autonomous" in first_system
    assert f"Workspace: {os.path.realpath(str(tmp_path))}" in first_system
    assert os.environ.get("USERNAME", "") in first_system

    policy.set_mode("strict")
    loop.start("otra vez")
    second_system = gateway.calls[1][0]["content"]
    assert "Modo de permisos: strict" in second_system


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    desktop = profile / "Desktop"
    desktop.mkdir(parents=True)
    (desktop / "nota.txt").write_text("ok", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.delenv("OneDrive", raising=False)
    return profile


def test_spanish_aliases_resolve_to_real_profile(tmp_path, fake_home):
    work = tmp_path / "work"
    work.mkdir()
    policy = PolicyEngine(PolicySettings(workspace_root=str(work), permission_mode="autonomous"))

    resolved = policy.resolve_path("escritorio")
    assert resolved == os.path.realpath(str(fake_home / "Desktop"))
    assert policy.resolve_path("escritorio/nota.txt") == os.path.realpath(
        str(fake_home / "Desktop" / "nota.txt")
    )
    assert policy.resolve_path("inicio") == os.path.realpath(str(fake_home))


def test_conditional_alias_does_not_shadow_workspace_folder(tmp_path, fake_home):
    work = tmp_path / "work"
    (work / "desktop").mkdir(parents=True)
    policy = PolicyEngine(PolicySettings(workspace_root=str(work), permission_mode="autonomous"))

    resolved = policy.resolve_path("desktop")
    assert resolved == os.path.realpath(str(work / "desktop"))

    # No such folder in the workspace: the user profile wins.
    assert policy.resolve_path("documents") == os.path.realpath(str(fake_home / "Documents"))


def test_autonomous_alias_can_be_read_outside_workspace(tmp_path, fake_home):
    work = tmp_path / "work"
    work.mkdir()
    policy = PolicyEngine(PolicySettings(workspace_root=str(work), permission_mode="autonomous"))
    decision = policy.authorize("list_directory", {"path": "escritorio"})
    assert decision.action == "allow"
    assert decision.outside is False


def test_balanced_alias_outside_requires_approval(tmp_path, fake_home):
    work = tmp_path / "work"
    work.mkdir()
    policy = PolicyEngine(PolicySettings(workspace_root=str(work), permission_mode="balanced"))
    decision = policy.authorize("list_directory", {"path": "escritorio"})
    assert decision.action == "approval"
    assert decision.outside is True
