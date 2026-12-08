"""Opt-in formatter hook after the agent writes a file.

OpenCode formats edited files with the project's formatter. Nova keeps this
opt-in (`policy.auto_format`) and only uses binaries already on PATH: no
downloads, no shell, a hard timeout and paths that leave the workspace are
ignored. A missing or failing formatter never turns a good write into an error.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from typing import List, Optional

from core.security.runner import _scrubbed_env

FORMAT_TIMEOUT = 10.0
MAX_FILES = 8

PRETTIER_SUFFIXES = {
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".json",
    ".css",
    ".scss",
    ".html",
    ".md",
    ".yaml",
    ".yml",
}

CLANG_SUFFIXES = {".c", ".h", ".cc", ".cpp", ".cxx", ".hpp"}


def _which(*names: str) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return ""


def formatter_command(path: str) -> Optional[List[str]]:
    """Command that formats ``path``, or None when nothing is installed."""
    suffix = os.path.splitext(path)[1].lower()
    if suffix in {".py", ".pyi"}:
        found = _which("ruff", "ruff.exe")
        if found:
            return [found, "format"]
        found = _which("black", "black.exe")
        if found:
            return [found, "--quiet"]
        try:
            if importlib.util.find_spec("black") is not None:
                return [sys.executable, "-m", "black", "--quiet"]
        except (ImportError, ValueError):
            return None
        return None
    if suffix in PRETTIER_SUFFIXES:
        found = _which("prettier", "prettier.cmd", "prettier.exe")
        if found:
            return [found, "--write"]
        return None
    if suffix == ".go":
        found = _which("gofmt", "gofmt.exe")
        return [found, "-w"] if found else None
    if suffix == ".rs":
        found = _which("rustfmt", "rustfmt.exe")
        return [found] if found else None
    if suffix in CLANG_SUFFIXES:
        found = _which("clang-format", "clang-format.exe")
        return [found, "-i"] if found else None
    return None


def _inside(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(root), os.path.realpath(path)]) == os.path.realpath(
            root
        )
    except ValueError:
        return False


def format_file(path: str, root: str) -> str:
    """Format one file in place; return the formatter name or "" on skip/failure."""
    try:
        real = os.path.realpath(path)
        if not os.path.isfile(real) or not _inside(root, real):
            return ""
        command = formatter_command(real)
        if not command:
            return ""
        subprocess.run(
            command + [real],
            cwd=os.path.realpath(root),
            env=_scrubbed_env(),
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=FORMAT_TIMEOUT,
            check=False,
        )
        return os.path.basename(command[0])
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""


def format_files(paths: List[str], root: str) -> List[str]:
    """Format a bounded list of written files, skipping paths outside ``root``."""
    names: List[str] = []
    for path in list(paths)[:MAX_FILES]:
        name = format_file(path, root)
        if name and name not in names:
            names.append(name)
    return names
