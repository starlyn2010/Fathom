"""Custom subagent roles from ``.fathom/agents/*.md``.

Each file adds a role the model can ask ``spawn_subagent`` for. The body is the
role prompt; frontmatter may carry ``description`` and ``name``. Custom roles
stay read-only like the built-ins: the subagent budget and tool wall do not
change because of a file in the workspace.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

import yaml

MAX_INSTRUCTIONS_CHARS = 4000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class AgentSpec:
    def __init__(self, name: str, instructions: str, metadata: Dict[str, object], source: str):
        self.name = name
        self.instructions = instructions.strip()[:MAX_INSTRUCTIONS_CHARS]
        self.metadata = metadata
        self.source = source

    @property
    def description(self) -> str:
        text = self.metadata.get("description") or self.metadata.get("summary") or ""
        return " ".join(str(text).split())[:160]


def _split_frontmatter(text: str):
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    try:
        data = yaml.safe_load(text[3:end])
    except yaml.YAMLError:
        return {}, text
    return (data if isinstance(data, dict) else {}), text[end + 4 :].lstrip("\n")


class AgentLoader:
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
        self.agents: Dict[str, AgentSpec] = {}
        self.load_all()

    def _compose_dirs(self) -> List[str]:
        dirs = list(self.extra_dirs)
        if self.project_dir:
            dirs.append(os.path.join(self.project_dir, ".fathom", "agents"))
        if self.home_dir:
            dirs.append(os.path.join(self.home_dir, ".fathom", "agents"))
        return dirs

    def set_project_dir(self, base_path: str) -> None:
        """The project folder moved: re-read subagent roles from the new one."""
        self.project_dir = base_path
        self.dirs = self._compose_dirs()
        self.load_all()

    def load_all(self) -> None:
        self.agents = {}
        for directory in self.dirs:
            if not os.path.isdir(directory):
                continue
            try:
                names = sorted(os.listdir(directory))
            except OSError:
                continue
            for filename in names[:100]:
                if not filename.lower().endswith(".md"):
                    continue
                path = os.path.join(directory, filename)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as handle:
                        raw = handle.read(MAX_INSTRUCTIONS_CHARS * 2)
                except OSError:
                    continue
                metadata, body = _split_frontmatter(raw)
                name = str(metadata.get("name") or filename[:-3]).strip().lower()
                if not NAME_RE.match(name) or name in self.agents or not body.strip():
                    continue
                self.agents[name] = AgentSpec(name, body, metadata, path)

    def get(self, name: str) -> Optional[AgentSpec]:
        return self.agents.get(str(name or "").strip().lower())

    def catalog(self) -> List[Dict[str, str]]:
        return [
            {"name": name, "description": self.agents[name].description}
            for name in sorted(self.agents)
        ]
