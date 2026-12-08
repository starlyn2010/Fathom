import os
import sys

from core.config import AgentLimits, MCPServerSettings, MCPSettings, PolicySettings
from core.mcp.client import MCPClient, MCPManager, wire_name
from core.security.policy import ACTION_APPROVAL, PolicyEngine
from core.tools.registry import ToolRegistry

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fake_mcp_server.py")


def _client():
    # 30 s porque el hijo es un intérprete de Python arrancando en un portátil
    # de dos núcleos con entrenamientos encima; lo que se prueba es el protocolo.
    return MCPClient("fake", sys.executable, [FIXTURE], timeout=30)


def test_client_lists_and_calls_tools():
    client = _client()
    try:
        client.start()
        assert [tool["name"] for tool in client.list_tools()] == ["echo", "fail"]
        result = client.call_tool("echo", {"text": "hola"})
        assert result["status"] == "success"
        assert result["content"] == "echo:hola"

        failed = client.call_tool("fail")
        assert failed["status"] == "error"
        assert "fallo" in failed["error"]
    finally:
        client.close()


def test_manager_and_registry_call_mcp_tool(workspace):
    settings = MCPSettings(
        enabled=True,
        servers=(
            MCPServerSettings(
                name="fake",
                command=sys.executable,
                args=(FIXTURE,),
            ),
        ),
    )
    manager = MCPManager(settings)
    assert manager.start() is True
    try:
        names = [spec["function"]["name"] for spec in manager.tool_specs()]
        assert wire_name("fake", "echo") in names

        policy = PolicyEngine(
            PolicySettings(workspace_root=str(workspace), require_approval=())
        )
        tools = ToolRegistry(policy, AgentLimits())
        tools.attach_mcp(manager)
        assert wire_name("fake", "echo") in [
            spec["function"]["name"] for spec in tools.get_tools_schema()
        ]

        decision = policy.authorize(wire_name("fake", "echo"), {"text": "x"})
        assert decision.action == ACTION_APPROVAL

        result = tools.execute(wire_name("fake", "echo"), {"text": "hola"}, approved=True)
        assert result["status"] == "success"
        assert result["content"] == "echo:hola"
    finally:
        manager.close()


def test_mcp_tool_without_connection_is_an_error(workspace):
    policy = PolicyEngine(PolicySettings(workspace_root=str(workspace)))
    tools = ToolRegistry(policy, AgentLimits())
    result = tools.execute(wire_name("fake", "echo"), {"text": "x"}, approved=True)
    assert result["status"] == "error"
    assert "no conectada" in result["error"]


def test_mcp_always_requires_approval_even_if_config_forgets_it(workspace):
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), require_approval=())
    )
    decision = policy.authorize("mcp__server__tool", {"x": 1})
    assert decision.action == ACTION_APPROVAL
    assert decision.capability.value == "mcp"
    assert "MCP" in decision.preview


def test_manager_reports_failed_servers_without_crashing():
    settings = MCPSettings(
        enabled=True,
        servers=(
            MCPServerSettings(
                name="broken",
                command="nova-command-that-does-not-exist",
            ),
        ),
    )
    manager = MCPManager(settings)
    assert manager.start() is False
    status = manager.status()
    assert status["enabled"] is True
    assert "broken" in status["errors"]
    manager.close()
