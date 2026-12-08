import os
import sys

from core.config import MCPServerSettings, MCPSettings
from core.mcp.client import (
    MAX_PROMPT_CHARS,
    MCPClient,
    MCPError,
    MCPManager,
    _prompt_text,
    wire_name,
)
from orchestrator import Orchestrator

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fake_mcp_server.py")


def _manager():
    settings = MCPSettings(
        enabled=True,
        servers=(MCPServerSettings(name="fake", command=sys.executable, args=(FIXTURE,)),),
    )
    return MCPManager(settings)


class StubClient:
    def __init__(self, prompts=None, error=None):
        self._prompts = list(prompts or [])
        self.error = error
        self.calls = []
        self.server_info = {"name": "stub", "version": "1"}
        self.protocol_version = "2024-11-05"

    def list_tools(self):
        return []

    def list_prompts(self):
        return list(self._prompts)

    def get_prompt(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        if self.error:
            raise MCPError(self.error)
        return {"status": "success", "text": f"{name}:{arguments}", "description": ""}

    def close(self):
        pass


def _bare_orchestrator(manager, catalog=None):
    orch = Orchestrator.__new__(Orchestrator)
    orch.mcp = manager
    orch.commands = type("Commands", (), {"catalog": lambda self: list(catalog or [])})()
    orch.policy = None
    return orch


def test_client_lists_and_expands_prompts():
    client = MCPClient("fake", sys.executable, [FIXTURE], timeout=10)
    try:
        client.start()
        assert [prompt["name"] for prompt in client.list_prompts()] == [
            "revisar",
            "explicar",
            "fija",
        ]
        result = client.get_prompt("revisar", {"objetivo": "los tests"})
        assert result["status"] == "success"
        assert result["text"] == "Revisa con cuidado: los tests"
    finally:
        client.close()


def test_client_treats_prompts_as_optional():
    client = MCPClient("fake", sys.executable, [FIXTURE], timeout=10)

    def boom(*_args, **_kwargs):
        raise MCPError("método no soportado")

    client._request = boom  # type: ignore[method-assign]
    assert client._fetch_prompts() == []


def test_manager_indexes_prompts_with_wire_names():
    manager = _manager()
    assert manager.start() is True
    try:
        specs = {item["name"]: item for item in manager.prompt_specs()}
        revisar = wire_name("fake", "revisar")
        assert set(specs) == {
            revisar,
            wire_name("fake", "explicar"),
            wire_name("fake", "fija"),
        }
        assert specs[revisar]["server"] == "fake"
        assert specs[revisar]["prompt"] == "revisar"
        assert specs[revisar]["arguments"] == ["objetivo"]
        assert "Revision" in specs[revisar]["description"]
        assert manager.status()["servers"][0]["prompts"] == ["revisar", "explicar", "fija"]
    finally:
        manager.close()


def test_manager_single_argument_keeps_full_text():
    manager = _manager()
    assert manager.start() is True
    try:
        result = manager.expand_prompt(wire_name("fake", "revisar"), "hola mundo entero")
        assert result["text"] == "Revisa con cuidado: hola mundo entero"
    finally:
        manager.close()


def test_manager_multiple_arguments_use_shlex():
    manager = _manager()
    assert manager.start() is True
    try:
        result = manager.expand_prompt(
            wire_name("fake", "explicar"), '"src/a py.py" errores'
        )
        assert result["text"] == "Explica src/a py.py enfocado en errores"
    finally:
        manager.close()


def test_manager_expands_prompt_without_arguments():
    manager = _manager()
    manager.clients = {"fake": StubClient([{"name": "fija"}])}
    manager._refresh_prompts()
    result = manager.expand_prompt(wire_name("fake", "fija"), "ignorado")
    assert result["status"] == "success"
    assert manager.clients["fake"].calls == [("fija", {})]


def test_manager_returns_none_for_unknown_prompt():
    manager = _manager()
    manager.clients = {"fake": StubClient([{"name": "revisar"}])}
    manager._refresh_prompts()
    assert manager.expand_prompt("mcp__fake__nada", "x") is None


def test_manager_reports_disconnected_server():
    manager = _manager()
    manager.clients = {"fake": StubClient([{"name": "revisar"}])}
    manager._refresh_prompts()
    manager.clients.clear()
    result = manager.expand_prompt(wire_name("fake", "revisar"), "x")
    assert result["status"] == "error"
    assert "no conectado" in result["error"]


def test_manager_redacts_prompt_errors():
    manager = _manager()
    manager.clients = {"fake": StubClient([{"name": "revisar"}], error="falló con sk-" + "a" * 24)}
    manager._refresh_prompts()
    result = manager.expand_prompt(wire_name("fake", "revisar"), "x")
    assert result["status"] == "error"
    assert "a" * 24 not in result["error"]
    assert "[REDACTED]" in result["error"]


def test_prompt_text_joins_parts_and_redacts():
    result = _prompt_text(
        {
            "description": "demo",
            "messages": [
                {"role": "user", "content": {"type": "text", "text": "primero"}},
                {"role": "user", "content": "segundo"},
                {"role": "user", "content": {"type": "image", "data": "zzz"}},
                {"role": "user", "content": {"type": "text", "text": "token: abcdef123456"}},
            ],
        }
    )
    assert result["status"] == "success"
    assert result["text"].startswith("primero\n\nsegundo")
    assert "abcdef123456" not in result["text"]
    assert "[REDACTED]" in result["text"]


def test_prompt_text_is_capped():
    result = _prompt_text(
        {"messages": [{"role": "user", "content": {"type": "text", "text": "x" * 9000}}]}
    )
    assert len(result["text"]) == MAX_PROMPT_CHARS


def test_prompt_text_requires_text():
    assert _prompt_text({"messages": []})["status"] == "error"
    assert _prompt_text({"messages": [{"content": {"type": "image"}}]})["status"] == "error"


def test_prepare_input_expands_mcp_prompt():
    manager = _manager()
    manager.start()
    try:
        orch = _bare_orchestrator(manager)
        prepared = orch._prepare_input("/mcp__fake__revisar hola mundo")
        assert prepared["status"] == "ok"
        assert prepared["command"] == "mcp__fake__revisar"
        assert prepared["text"] == "Revisa con cuidado: hola mundo"
    finally:
        manager.close()


def test_prepare_input_reports_mcp_prompt_failure():
    manager = _manager()
    manager.clients = {"fake": StubClient([{"name": "revisar"}])}
    manager._refresh_prompts()
    manager.clients.clear()
    orch = _bare_orchestrator(manager)
    prepared = orch._prepare_input("/mcp__fake__revisar algo")
    assert prepared["status"] == "unknown"
    assert "no conectado" in prepared["text"]


def test_help_lists_mcp_prompts():
    manager = _manager()
    manager.clients = {
        "fake": StubClient(
            [
                {"name": "revisar", "description": "Revisa", "arguments": [{"name": "objetivo"}]},
                {"name": "fija"},
            ]
        )
    }
    manager._refresh_prompts()
    help_text = _bare_orchestrator(manager)._commands_help()
    assert "**Prompts MCP**" in help_text
    assert "/mcp__fake__revisar <objetivo>" in help_text
    assert "/mcp__fake__fija" in help_text
