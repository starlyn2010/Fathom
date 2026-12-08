import os
import sys

from core.config import MCPServerSettings, MCPSettings
from core.mcp.client import (
    MAX_RESOURCE_CHARS,
    MCPClient,
    MCPManager,
    _resource_text,
    wire_name,
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fake_mcp_server.py")


def _manager():
    settings = MCPSettings(
        enabled=True,
        servers=(MCPServerSettings(name="fake", command=sys.executable, args=(FIXTURE,)),),
    )
    return MCPManager(settings)


class ResourceStub:
    def __init__(self, tools=None, resources=None):
        self._tools = list(tools or [])
        self._resources = list(resources or [])
        self.server_info = {"name": "stub", "version": "1"}
        self.protocol_version = "2024-11-05"
        self.reads = []

    def list_tools(self):
        return list(self._tools)

    def list_prompts(self):
        return []

    def list_resources(self):
        return list(self._resources)

    def read_resource(self, uri):
        self.reads.append(uri)
        return {"status": "success", "content": f"stub:{uri}"}

    def call_tool(self, name, arguments=None):
        return {"status": "success", "content": f"tool:{name}"}

    def close(self):
        pass


def test_client_lists_and_reads_resources():
    client = MCPClient("fake", sys.executable, [FIXTURE], timeout=10)
    try:
        client.start()
        assert [item["uri"] for item in client.list_resources()] == [
            "fake://nota",
            "fake://imagen",
        ]
        result = client.read_resource("fake://nota")
        assert result["status"] == "success"
        assert result["content"] == "Contenido de la nota."
    finally:
        client.close()


def test_manager_exposes_resources_as_read_only_tool():
    manager = _manager()
    assert manager.start() is True
    try:
        wire = wire_name("fake", "read_resource")
        spec = next(
            item for item in manager.tool_specs() if item["function"]["name"] == wire
        )
        schema = spec["function"]["parameters"]
        assert schema["required"] == ["uri"]
        assert schema["properties"]["uri"]["enum"] == ["fake://nota", "fake://imagen"]
        assert "nota" in spec["function"]["description"]

        result = manager.call(wire, {"uri": "fake://nota"})
        assert result["status"] == "success"
        assert result["content"] == "Contenido de la nota."

        unknown = manager.call(wire, {"uri": "fake://nada"})
        assert unknown["status"] == "error"
        assert "desconocido" in unknown["error"]

        binary = manager.call(wire, {"uri": "fake://imagen"})
        assert binary["status"] == "error"
        assert "binario" in binary["error"]

        assert manager.status()["servers"][0]["resources"] == [
            "fake://nota",
            "fake://imagen",
        ]
    finally:
        manager.close()


def test_manager_without_resources_adds_no_tool():
    manager = MCPManager(MCPSettings(enabled=True, servers=()))
    manager.clients = {"fake": ResourceStub()}
    manager._refresh_index()
    manager._refresh_resources()
    assert manager._resource_tools == {}
    assert manager.tool_specs() == []


def test_real_tool_with_same_name_wins():
    manager = MCPManager(MCPSettings(enabled=True, servers=()))
    manager.clients = {
        "fake": ResourceStub(
            tools=[{"name": "read_resource", "inputSchema": {"type": "object"}}],
            resources=[{"uri": "fake://nota", "name": "nota"}],
        )
    }
    manager._refresh_index()
    manager._refresh_resources()
    assert manager._resource_tools == {}
    wire = wire_name("fake", "read_resource")
    assert [item["function"]["name"] for item in manager.tool_specs()] == [wire]
    assert manager.call(wire, {})["content"] == "tool:read_resource"


def test_manager_read_resource_reports_disconnected_server():
    manager = MCPManager(MCPSettings(enabled=True, servers=()))
    manager.clients = {"fake": ResourceStub(resources=[{"uri": "fake://nota"}])}
    manager._refresh_index()
    manager._refresh_resources()
    wire = wire_name("fake", "read_resource")
    manager.clients.clear()
    result = manager.call(wire, {"uri": "fake://nota"})
    assert result["status"] == "error"
    assert "no conectado" in result["error"]


def test_resource_text_redacts_and_caps():
    result = _resource_text(
        {"contents": [{"text": "token: abcdef123456"}, {"blob": "AAAA"}]}
    )
    assert result["status"] == "success"
    assert "abcdef123456" not in result["content"]
    assert "[REDACTED]" in result["content"]

    big = _resource_text({"contents": [{"text": "x" * 20000}]})
    assert len(big["content"]) == MAX_RESOURCE_CHARS


def test_resource_text_errors_without_text():
    assert _resource_text({"contents": []})["status"] == "error"
    assert "binario" in _resource_text({"contents": [{"blob": "AAAA"}]})["error"]
