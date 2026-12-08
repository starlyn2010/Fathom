from __future__ import annotations

from core.config import AgentLimits, PolicySettings
from core.security.policy import PolicyEngine
from core.skills.loader import SkillLoader
from core.tools.registry import ToolRegistry

from conftest import ScriptedGateway, build_loop


def _skills_dir(tmp_path):
    skills = tmp_path / "skills"
    (skills / "commit").mkdir(parents=True)
    (skills / "commit" / "SKILL.md").write_text(
        "---\ndescription: Revisa el diff antes de confirmar\n---\n\nPASO SECRETO DEL CUERPO\n",
        encoding="utf-8",
    )
    (skills / "notes").mkdir()
    (skills / "notes" / "SKILL.md").write_text("# Notas\n\nEscribe notas cortas.\n", encoding="utf-8")
    return skills


def test_loader_exposes_name_and_description_only(tmp_path):
    loader = SkillLoader(str(_skills_dir(tmp_path)))

    assert loader.list_skills() == ["commit", "notes"]
    assert loader.catalog() == [
        {"name": "commit", "description": "Revisa el diff antes de confirmar"},
        {"name": "notes", "description": ""},
    ]
    assert "PASO SECRETO DEL CUERPO" not in str(loader.catalog())
    assert "PASO SECRETO DEL CUERPO" in loader.get_skill_instructions("commit")


def test_load_skill_tool_is_registered_and_returns_body(tmp_path):
    loader = SkillLoader(str(_skills_dir(tmp_path)))
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    tools = ToolRegistry(policy, AgentLimits())
    tools.attach_skills(loader)

    names = [item["function"]["name"] for item in tools.get_tools_schema()]
    assert "load_skill" in names

    result = tools.execute("load_skill", {"name": "commit"})
    assert result["status"] == "success"
    assert "PASO SECRETO DEL CUERPO" in result["instructions"]

    missing = tools.execute("load_skill", {"name": "nope"})
    assert missing["status"] == "error"
    assert "commit" in missing["error"]


def test_loop_prompt_lists_skills_without_loading_bodies(tmp_path):
    loader = SkillLoader(str(_skills_dir(tmp_path)))
    gateway = ScriptedGateway(responses=["<final>ok</final>"])
    loop, tools, _, _, _ = build_loop(gateway, tmp_path)
    tools.attach_skills(loader)

    loop.start("hola")
    system = gateway.calls[0][0]["content"]

    assert "<skills>" in system
    assert "commit: Revisa el diff" in system
    assert "PASO SECRETO DEL CUERPO" not in system
    assert "load_skill" in system


def test_resolve_skills_dir_prefers_agents_convention(tmp_path):
    from core.skills.loader import resolve_skills_dir

    assert resolve_skills_dir(str(tmp_path)) == str(tmp_path / "skills")
    (tmp_path / ".agents" / "skills" / "frontend-design").mkdir(parents=True)
    assert resolve_skills_dir(str(tmp_path)) == str(tmp_path / ".agents" / "skills")
