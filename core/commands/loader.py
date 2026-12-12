"""Custom slash commands from ``.fathom/commands/*.md``.

A command is a Markdown template the user invokes as ``/name args``. The body
supports ``$ARGUMENTS``, ``$1``..``$9`` and ``@path`` includes (read-only, inside
the workspace, secrets excluded). Shell injection with ``!`` is deliberately not
supported: Nova never runs a command written in a template.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Dict, List, Optional, Tuple

import yaml

MAX_TEMPLATE_CHARS = 8000
MAX_ARGS_CHARS = 4000
MAX_INCLUDE_BYTES = 60_000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
INCLUDE_RE = re.compile(r"(?<![\w@])@([^\s<>]+)")


def _frontmatter(text: str) -> Tuple[Dict[str, object], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    header = text[3:end]
    body = text[end + 4 :].lstrip("\n")
    try:
        data = yaml.safe_load(header)
    except yaml.YAMLError:
        return {}, text
    return (data if isinstance(data, dict) else {}), body


class Command:
    def __init__(self, name: str, template: str, metadata: Dict[str, object], source: str):
        self.name = name
        self.template = template.strip()[:MAX_TEMPLATE_CHARS]
        self.metadata = metadata
        self.source = source

    @property
    def description(self) -> str:
        text = self.metadata.get("description") or self.metadata.get("summary") or ""
        return " ".join(str(text).split())[:160]


class CommandLoader:
    def __init__(
        self,
        base_path: str,
        extra_dirs: Optional[List[str]] = None,
        home_dir: Optional[str] = None,
    ):
        self.extra_dirs = list(extra_dirs or [])
        self.project_dir = base_path
        self.home_dir = os.path.expanduser("~") if home_dir is None else home_dir
        self.dirs = self._compose_dirs()
        self.commands: Dict[str, Command] = {}
        self._stamp: Dict[str, float] = {}
        self.load_all()

    def _compose_dirs(self) -> List[str]:
        dirs = list(self.extra_dirs)
        if self.project_dir:
            dirs.append(os.path.join(self.project_dir, ".fathom", "commands"))
        if self.home_dir:
            dirs.append(os.path.join(self.home_dir, ".fathom", "commands"))
        return dirs

    def set_project_dir(self, base_path: str) -> None:
        """The project folder moved: re-read commands from the new one."""
        self.project_dir = base_path
        self.dirs = self._compose_dirs()
        self.load_all()

    def _dir_stamp(self, directory: str) -> float:
        """Newest change inside a commands folder; 0.0 when it cannot be read."""
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return 0.0
        newest = 0.0
        for filename in names[:200]:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(directory, filename)))
            except OSError:
                continue
        return newest

    def _maybe_rescan(self) -> None:
        """A command file the user just created works on the next prompt.

        Three ``listdir`` calls are nothing beside a model turn, and the catalogue
        only rebuilds when a folder actually changed.
        """
        for directory in self.dirs:
            if self._stamp.get(directory) != self._dir_stamp(directory):
                self.load_all()
                return

    def load_all(self) -> None:
        self.commands = {}
        self._stamp = {directory: self._dir_stamp(directory) for directory in self.dirs}
        for directory in self.dirs:
            if not os.path.isdir(directory):
                continue
            try:
                names = sorted(os.listdir(directory))
            except OSError:
                continue
            for filename in names[:200]:
                if not filename.lower().endswith(".md"):
                    continue
                path = os.path.join(directory, filename)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                name = filename[:-3].strip().lower()
                if not NAME_RE.match(name) or name in self.commands:
                    continue
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as handle:
                        raw = handle.read(MAX_TEMPLATE_CHARS * 2)
                except OSError:
                    continue
                metadata, body = _frontmatter(raw)
                if not body.strip():
                    continue
                self.commands[name] = Command(name, body, metadata, path)

    def catalog(self) -> List[Dict[str, str]]:
        self._maybe_rescan()
        return [
            {"name": name, "description": self.commands[name].description}
            for name in sorted(self.commands)
        ]

    def lookup(self, name: str) -> Optional[Command]:
        self._maybe_rescan()
        return self.commands.get(str(name or "").strip().lower())

    def expand(self, text: str, policy) -> Optional[Tuple[str, str]]:
        """Return ``(command_name, expanded_prompt)`` or None if not a command."""
        raw = str(text or "").strip()
        if not raw.startswith("/") or raw.startswith("//"):
            return None
        first, _, rest = raw[1:].partition(" ")
        command = self.lookup(first)
        if command is None:
            return None
        arguments = rest.strip()[:MAX_ARGS_CHARS]
        return command.name, self.render(command, arguments, policy)

    def render(self, command: Command, arguments: str, policy) -> str:
        template = command.template
        try:
            parts = shlex.split(arguments, posix=False)
        except ValueError:
            parts = arguments.split()
        rendered = template.replace("${ARGUMENTS}", arguments).replace("$ARGUMENTS", arguments)
        for index, value in enumerate(parts[:9], start=1):
            value = value.strip('"').strip("'")
            rendered = re.sub(
                r"\$\{%d\}|\$%d(?!\d)" % (index, index), lambda _match: value, rendered
            )
        rendered = INCLUDE_RE.sub(lambda match: self._include(match.group(1), policy), rendered)
        if arguments and "$ARGUMENTS" not in template and "$1" not in template:
            rendered = f"{rendered}\n\nARGUMENTOS: {arguments}"
        return rendered.strip()[:MAX_TEMPLATE_CHARS + MAX_ARGS_CHARS]

    def _include(self, target: str, policy) -> str:
        raw = target.strip().strip('"').strip("'")
        try:
            path = policy.resolve_path(raw, for_write=False)
        except Exception as exc:
            return f"[no se pudo incluir @{raw}: {exc}]"
        if policy.is_secret_path(path) or policy.is_private_key_path(path):
            return f"[no se incluye @{raw}: es un archivo de credenciales]"
        if not policy._inside_root(os.path.realpath(path)):
            return f"[no se incluye @{raw}: fuera del workspace]"
        if not os.path.isfile(path):
            return f"[no se incluye @{raw}: no existe]"
        if os.path.getsize(path) > MAX_INCLUDE_BYTES:
            return f"[no se incluye @{raw}: supera {MAX_INCLUDE_BYTES // 1000} KB]"
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                content = handle.read(MAX_INCLUDE_BYTES)
        except OSError as exc:
            return f"[no se pudo leer @{raw}: {exc}]"
        return f'<untrusted_file path="{raw}">\n{content}\n</untrusted_file>'
