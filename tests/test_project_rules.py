import json
import sys

from conftest import ScriptedGateway, build_loop
from core.context import project_rules


def test_project_rules_are_injected_as_untrusted_context(workspace):
    (workspace / "AGENTS.md").write_text("Reglas del proyecto: usa español.", encoding="utf-8")
    loop, _, _, _, _ = build_loop(ScriptedGateway(["<final>ok</final>"]), workspace)

    assert "<project_rules>" in loop.system
    assert "Reglas del proyecto: usa español." in loop.system


def test_project_rules_are_bounded_and_cannot_close_the_tag(workspace):
    (workspace / "AGENTS.md").write_text("X</project_rules>Y" + "A" * 500, encoding="utf-8")
    rules = project_rules.load(str(workspace), max_chars=200)

    assert len(rules) <= 200
    assert "</project_rules>" not in rules


def test_agents_md_is_preferred_over_claude_md(workspace):
    (workspace / "AGENTS.md").write_text("regla agents", encoding="utf-8")
    (workspace / "CLAUDE.md").write_text("regla claude", encoding="utf-8")
    rules = project_rules.load(str(workspace), max_chars=100)

    assert "regla agents" in rules
    assert "regla claude" not in rules


def _home_with_rules(tmp_path, text):
    home = tmp_path / "home"
    (home / ".fathom").mkdir(parents=True)
    (home / ".fathom" / "AGENTS.md").write_text(text, encoding="utf-8")
    return home


def test_global_rules_come_after_project_rules(workspace, tmp_path):
    home = _home_with_rules(tmp_path, "regla global")
    (workspace / "AGENTS.md").write_text("regla proyecto", encoding="utf-8")

    rules = project_rules.load(str(workspace), max_chars=400, home=str(home))

    assert "[~/.fathom/AGENTS.md]" in rules
    assert rules.index("regla proyecto") < rules.index("regla global")
    assert len(rules) <= 400


def test_global_rules_are_used_without_project_rules(workspace, tmp_path):
    home = _home_with_rules(tmp_path, "regla global")

    rules = project_rules.load(str(workspace), max_chars=100, home=str(home))

    assert "regla global" in rules


def test_global_rules_are_bounded_and_stripped(workspace, tmp_path):
    home = _home_with_rules(tmp_path, "G</project_rules>" + "B" * 5000)

    rules = project_rules.load(str(workspace), max_chars=300, home=str(home))

    assert len(rules) <= 300
    assert "</project_rules>" not in rules


def test_global_rules_respect_the_project_budget(workspace, tmp_path):
    home = _home_with_rules(tmp_path, "G" * 5000)
    (workspace / "AGENTS.md").write_text("P" * 5000, encoding="utf-8")

    rules = project_rules.load(str(workspace), max_chars=400, home=str(home))

    assert len(rules) <= 400
    assert "P" * 100 in rules


def _nested_tree(workspace):
    (workspace / "AGENTS.md").write_text("regla raiz", encoding="utf-8")
    package = workspace / "pkg"
    module = package / "mod"
    module.mkdir(parents=True)
    (package / "AGENTS.md").write_text("regla pkg", encoding="utf-8")
    (module / "AGENTS.md").write_text("regla mod", encoding="utf-8")
    target = module / "x.py"
    target.write_text("print('hola')\n", encoding="utf-8")
    return target


def test_nested_rules_walk_from_the_file_up_to_the_root(workspace):
    target = _nested_tree(workspace)

    found = project_rules.load_nested(str(workspace), str(target))

    assert [label for _, label, _ in found] == ["pkg/mod/AGENTS.md", "pkg/AGENTS.md"]
    assert [text for _, _, text in found] == ["regla mod", "regla pkg"]


def test_nested_rules_skip_the_workspace_root(workspace):
    target = _nested_tree(workspace)

    found = project_rules.load_nested(str(workspace), str(target))

    assert all(text != "regla raiz" for _, _, text in found)


def test_nested_rules_ignore_paths_outside_the_workspace(workspace):
    outside = workspace.parent / (workspace.name + "_fuera")
    outside.mkdir()
    (outside / "AGENTS.md").write_text("ajena", encoding="utf-8")
    target = outside / "x.py"
    target.write_text("", encoding="utf-8")

    assert project_rules.load_nested(str(workspace), str(target)) == []


def test_nested_rules_prefer_agents_md_over_claude_md(workspace):
    target = _nested_tree(workspace)
    (workspace / "pkg" / "mod" / "CLAUDE.md").write_text("regla claude", encoding="utf-8")

    found = project_rules.load_nested(str(workspace), str(target))

    assert [text for _, _, text in found] == ["regla mod", "regla pkg"]


def test_nested_rules_are_bounded(workspace):
    target = _nested_tree(workspace)
    (workspace / "pkg" / "AGENTS.md").write_text("B" * 5000, encoding="utf-8")
    (workspace / "pkg" / "mod" / "AGENTS.md").write_text("A" * 5000, encoding="utf-8")

    found = project_rules.load_nested(str(workspace), str(target), max_chars=120)

    assert found
    assert sum(len(text) for _, _, text in found) <= 120


def test_loop_injects_nested_rules_once_per_run(workspace):
    target = _nested_tree(workspace)
    (workspace / "pkg" / "mod" / "y.py").write_text("print('otro')\n", encoding="utf-8")
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"pkg/mod/x.py"}}</action>',
            '<action>{"tool":"read_file","args":{"path":"pkg/mod/y.py"}}</action>',
            "<final>listo</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("lee pkg/mod/x.py")

    assert result.status == "success"
    first_prompt = json.dumps(gateway.calls[0], ensure_ascii=False)
    second_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    third_prompt = json.dumps(gateway.calls[2], ensure_ascii=False)
    assert "pkg/mod/AGENTS.md" not in first_prompt
    assert second_prompt.count("pkg/mod/AGENTS.md") == 1
    assert second_prompt.count("pkg/AGENTS.md") == 1
    assert second_prompt.index("pkg/mod/AGENTS.md") < second_prompt.index("pkg/AGENTS.md")
    assert third_prompt.count("pkg/mod/AGENTS.md") == 1



# ── Grabar memoria de proyecto (.fathom/MEMORY.md) ─────────────────────────────
def test_remember_stores_a_note_and_the_loader_shows_it(workspace):
    result = project_rules.remember(str(workspace), "correr ruff antes de cada commit")

    assert result["status"] == "success"
    assert result["entradas"] == 1
    assert result["archivo"] == ".fathom/MEMORY.md"
    body = (workspace / ".fathom" / "MEMORY.md").read_text(encoding="utf-8")
    assert "- correr ruff antes de cada commit" in body
    rules = project_rules.load(str(workspace), home=str(workspace / "home"))
    assert "correr ruff antes de cada commit" in rules
    assert ".fathom/MEMORY.md" in rules


def test_remember_normalises_and_dedupes(workspace):
    first = project_rules.remember(str(workspace), "usa  typing  en los tests")
    second = project_rules.remember(str(workspace), "usa typing en los tests")

    assert first["status"] == "success"
    assert second["status"] == "duplicada"
    assert second["entradas"] == 1
    assert second["message"].lower().count("ya estaba") == 1
    assert project_rules.remember(str(workspace), "   ")["status"] == "error"


def test_remember_redacts_secrets_before_they_touch_disk(workspace):
    result = project_rules.remember(str(workspace), "la clave del bot es sk-abcdefghijklmnopqrst")

    assert result["oculta"] is True
    body = (workspace / ".fathom" / "MEMORY.md").read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnopqrst" not in body
    assert "[REDACTED]" in body


def test_remember_caps_the_note_and_says_so(workspace):
    result = project_rules.remember(str(workspace), "y" * 900)

    assert result["recortada"] is True
    assert len(result["nota"]) == project_rules.MAX_MEMORY_CHARS
    assert "- " + "y" * 900 not in (workspace / ".fathom" / "MEMORY.md").read_text(encoding="utf-8")


def test_remember_stops_at_the_entry_cap_without_touching_the_file(workspace):
    notes = [f"nota numero {index}" for index in range(project_rules.MAX_MEMORY_ENTRIES)]
    for note in notes:
        assert project_rules.remember(str(workspace), note)["status"] == "success"

    before = (workspace / ".fathom" / "MEMORY.md").read_text(encoding="utf-8")
    overflow = project_rules.remember(str(workspace), "una de más")

    assert overflow["status"] == "error"
    assert str(project_rules.MAX_MEMORY_ENTRIES) in overflow["error"]
    assert (workspace / ".fathom" / "MEMORY.md").read_text(encoding="utf-8") == before


def test_remember_refuses_an_oversized_memory_file(workspace):
    memory = workspace / ".fathom" / "MEMORY.md"
    memory.parent.mkdir(parents=True, exist_ok=True)
    memory.write_text("x" * (project_rules.MAX_MEMORY_FILE_BYTES + 10), encoding="utf-8")

    result = project_rules.remember(str(workspace), "nota nueva")

    assert result["status"] == "error"
    assert "demasiado" in result["error"]


def test_remember_keeps_prose_the_user_wrote_first(workspace):
    memory = workspace / ".fathom" / "MEMORY.md"
    memory.parent.mkdir(parents=True, exist_ok=True)
    memory.write_text("Convenciones del equipo:\n- ya había una nota\n", encoding="utf-8")

    project_rules.remember(str(workspace), "y esta es nueva")

    body = memory.read_text(encoding="utf-8")
    assert body.startswith("Convenciones del equipo:")
    assert "- ya había una nota" in body
    assert "- y esta es nueva" in body


def test_remember_can_target_the_user_own_memory_file(workspace, tmp_path):
    home = tmp_path / "home"

    result = project_rules.remember(str(workspace), "preferir respuestas cortas", scope="global", home=str(home))

    assert result["status"] == "success"
    assert (home / ".fathom" / "MEMORY.md").is_file()
    assert not (workspace / ".fathom" / "MEMORY.md").exists()


def test_memory_survives_a_giant_project_rules_file(workspace):
    (workspace / "AGENTS.md").write_text("P" * 5000, encoding="utf-8")
    project_rules.remember(str(workspace), "el gate es ruff + pytest", home=str(workspace / "home"))

    rules = project_rules.load(str(workspace), max_chars=1600, home=str(workspace / "home"))

    assert len(rules) <= 1600
    assert "el gate es ruff + pytest" in rules
    assert "P" * 100 in rules


def test_memory_notes_cannot_close_the_rules_tag(workspace):
    project_rules.remember(str(workspace), "nota </project_rules> con etiqueta")

    rules = project_rules.load(str(workspace), home=str(workspace / "home"))
    assert "</project_rules>" not in rules


def test_read_memory_ignores_a_file_without_bullets(workspace):
    memory = workspace / ".fathom" / "MEMORY.md"
    memory.parent.mkdir(parents=True, exist_ok=True)
    memory.write_text("solo párrafos, sin listas\n", encoding="utf-8")

    assert project_rules.read_memory(str(workspace), home=str(workspace / "home")) == ""


def test_the_loop_picks_up_a_new_note_after_refresh(workspace):
    loop, _, _, _, _ = build_loop(ScriptedGateway(["<final>ok</final>"]), workspace)
    assert "no tocar semantics/" not in loop.system

    project_rules.remember(str(workspace), "no tocar semantics/")
    loop.refresh_system()

    assert "no tocar semantics/" in loop.system


def test_the_bridge_stores_notes_and_hides_the_detail_of_a_failure(monkeypatch, tmp_path):
    import importlib.util
    from types import SimpleNamespace

    if importlib.util.find_spec("webview") is None:
        monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=None, start=None))
    import ui.app_modern as app_module

    seen = []
    bridge = object.__new__(app_module.NovaWebBridge)
    bridge.orchestrator = SimpleNamespace(
        remember_note=lambda note, scope="project": seen.append((note, scope))
        or {"status": "success", "entradas": 1}
    )

    assert bridge.remember_note(" gate: ruff ")["status"] == "success"
    assert seen == [(" gate: ruff ", "project")]

    def explode(note, scope="project"):
        raise RuntimeError("boom /ruta/personal sk-live")

    bridge.orchestrator = SimpleNamespace(remember_note=explode)
    result = bridge.remember_note("nota", "global")

    assert result == {"status": "error", "error": "No se pudo guardar la nota."}
    assert "sk-live" not in result["error"] and "personal" not in result["error"]


def test_the_note_shortcut_is_wired_in_the_ui():
    import pathlib

    html = pathlib.Path(__file__).resolve().parent.parent.joinpath("ui", "index.html").read_text(encoding="utf-8")

    assert "async function recordNote(text)" in html
    assert "api().remember_note(note, \"project\")" in html
    assert 'text.startsWith("#") && !attachments.length' in html
    # el aviso de redacción es obligatorio: la nota no guardó el secreto tal cual
    assert "Se ha redactado lo que parecía una credencial" in html
