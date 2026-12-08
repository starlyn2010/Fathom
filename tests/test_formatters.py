from __future__ import annotations

import os
import subprocess
import uuid

import pytest

from core.config import AgentLimits, PolicySettings
from core.security.policy import PolicyEngine
from core.tools import formatters
from core.tools.registry import ToolRegistry


def _tools(workspace, auto_format=True):
    policy = PolicyEngine(
        PolicySettings(
            workspace_root=str(workspace),
            require_approval=(),
            auto_format=auto_format,
        )
    )
    return ToolRegistry(policy, AgentLimits())


def test_formatter_command_maps_suffixes(monkeypatch):
    monkeypatch.setattr(formatters, "_which", lambda *names: "/bin/" + names[0])

    assert formatters.formatter_command("a.py") == ["/bin/ruff", "format"]
    assert formatters.formatter_command("a.pyi") == ["/bin/ruff", "format"]
    assert formatters.formatter_command("a.ts") == ["/bin/prettier", "--write"]
    assert formatters.formatter_command("a.md") == ["/bin/prettier", "--write"]
    assert formatters.formatter_command("a.go") == ["/bin/gofmt", "-w"]
    assert formatters.formatter_command("a.rs") == ["/bin/rustfmt"]
    assert formatters.formatter_command("a.cpp") == ["/bin/clang-format", "-i"]
    assert formatters.formatter_command("a.rb") is None
    assert formatters.formatter_command("README") is None


def test_formatter_command_falls_back_to_black_module(monkeypatch):
    monkeypatch.setattr(formatters, "_which", lambda *names: "")
    monkeypatch.setattr(
        formatters.importlib.util,
        "find_spec",
        lambda name: object() if name == "black" else None,
    )

    command = formatters.formatter_command("a.py")
    assert command[1:] == ["-m", "black", "--quiet"]


def test_format_file_runs_without_shell_and_bounded(workspace, monkeypatch):
    target = workspace / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((list(command), dict(kwargs)))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(formatters, "formatter_command", lambda path: ["ruff", "format"])
    monkeypatch.setattr(formatters.subprocess, "run", fake_run)
    monkeypatch.setenv("NOVA_TEST_SECRET", "do-not-leak")

    assert formatters.format_file(str(target), str(workspace)) == "ruff"
    command, kwargs = calls[0]
    assert command[0] == "ruff"
    assert command[-1].endswith("mod.py")
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == os.path.realpath(workspace)
    assert kwargs["timeout"] == formatters.FORMAT_TIMEOUT
    assert "NOVA_TEST_SECRET" not in kwargs["env"]


def test_format_file_skips_outside_root_and_failures(workspace, monkeypatch):
    outside = workspace.parent / f"nova_outside_{uuid.uuid4().hex}.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(formatters, "formatter_command", lambda path: ["ruff", "format"])
    monkeypatch.setattr(
        formatters.subprocess,
        "run",
        lambda command, **kwargs: calls.append(command) or subprocess.CompletedProcess(command, 0),
    )
    try:
        assert formatters.format_file(str(outside), str(workspace)) == ""
        assert calls == []
    finally:
        outside.unlink(missing_ok=True)

    def boom(command, **kwargs):
        raise subprocess.TimeoutExpired(command, formatters.FORMAT_TIMEOUT)

    monkeypatch.setattr(formatters.subprocess, "run", boom)
    target = workspace / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")
    assert formatters.format_file(str(target), str(workspace)) == ""


def test_write_file_formats_only_when_enabled(workspace, monkeypatch):
    calls = []

    def fake_format(paths, root):
        calls.append((list(paths), root))
        return ["ruff"]

    monkeypatch.setattr(formatters, "format_files", fake_format)

    enabled = _tools(workspace, auto_format=True)
    result = enabled.execute(
        "write_file", {"path": "nuevo.py", "content": "def hola():\n    return 1\n"}
    )
    assert result["status"] == "success", result
    assert result["formatted"] == "ruff"
    assert "Formateado con ruff" in result["message"]
    assert calls and calls[0][0][0].endswith("nuevo.py")

    calls.clear()
    disabled = _tools(workspace, auto_format=False)
    plain = disabled.execute(
        "write_file", {"path": "otro.py", "content": "def hola():\n    return 2\n"}
    )
    assert plain["status"] == "success"
    assert "formatted" not in plain
    assert calls == []


def test_edit_file_diff_reflects_formatter_output(workspace, monkeypatch):
    (workspace / "m.py").write_text("x = 1\n", encoding="utf-8")

    def fake_format(paths, root):
        for path in paths:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text.rstrip("\n") + "  # fmt\n")
        return ["ruff"]

    monkeypatch.setattr(formatters, "format_files", fake_format)
    result = _tools(workspace).execute(
        "edit_file", {"path": "m.py", "target": "x = 1", "replacement": "x = 2"}
    )
    assert result["status"] == "success", result
    assert result["formatted"] == "ruff"
    assert "x = 2  # fmt" in result["diff"]
    assert "x = 2  # fmt" in (workspace / "m.py").read_text(encoding="utf-8")


def test_apply_patch_reports_formatters(workspace, monkeypatch):
    monkeypatch.setattr(formatters, "format_files", lambda paths, root: ["ruff"])
    patch = (
        "*** Begin Patch\n"
        "*** Add File: nuevo.py\n"
        "+def hola():\n"
        "+    return 1\n"
        "*** End Patch\n"
    )
    result = _tools(workspace).execute("apply_patch", {"patch_text": patch})
    assert result["status"] == "success", result
    assert result["formatted"] == ["ruff"]
