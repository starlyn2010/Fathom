"""El diff de un turno: lo que se vería al rebobinar, en texto legible."""

from __future__ import annotations

from core.config import PolicySettings
from core.security.checkpoints import CheckpointStore, DIFF_MAX_LINES, MAX_FILE_BYTES
from core.security.policy import PolicyEngine


def _store(tmp_path) -> CheckpointStore:
    policy = PolicyEngine(PolicySettings(workspace_root=str(tmp_path)))
    return CheckpointStore(str(tmp_path / "data"), policy)


def test_the_diff_compares_the_backup_with_the_file_now(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("uno\ndos\ntres\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("uno\nDOS\ntres\ncuatro\n", encoding="utf-8")

    result = store.turn_diff("s1", "run1")

    assert result["status"] == "success"
    item = result["files"][0]
    assert item["path"] == "a.txt"
    assert item["note"] == ""
    assert (item["added"], item["removed"]) == (2, 1)
    assert "-dos" in item["diff"]
    assert "+DOS" in item["diff"]
    assert "+cuatro" in item["diff"]
    assert "a.txt (antes)" in item["diff"]
    assert result["truncated"] is False


def test_a_file_created_by_the_turn_shows_only_additions(tmp_path):
    store = _store(tmp_path)
    store.capture("run1", "s1", "write_file", {"path": "nuevo.txt"})
    (tmp_path / "nuevo.txt").write_text("a\nb\n", encoding="utf-8")

    item = store.turn_diff("s1", "run1")["files"][0]

    assert (item["added"], item["removed"]) == (2, 0)
    assert "+a" in item["diff"] and "+b" in item["diff"]


def test_a_file_deleted_after_the_turn_shows_only_removals(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("uno\ndos\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").unlink()

    item = store.turn_diff("s1", "run1")["files"][0]

    assert (item["added"], item["removed"]) == (0, 2)
    assert "-uno" in item["diff"] and "-dos" in item["diff"]


def test_an_unchanged_file_diffs_to_nothing(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("igual\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})

    item = store.turn_diff("s1", "run1")["files"][0]

    assert item["diff"] == "" and (item["added"], item["removed"]) == (0, 0)


def test_an_unknown_turn_is_an_error(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})

    assert "No existe ese checkpoint" in store.turn_diff("s1", "run-fantasma")["error"]
    assert store.turn_diff("s1", "")["status"] == "error"


def test_a_pure_chat_turn_has_no_files_but_is_not_an_error(tmp_path):
    store = _store(tmp_path)
    store.record_turn("s1", "run-chat", 2, "solo charla")

    result = store.turn_diff("s1", "run-chat")

    assert result["status"] == "success"
    assert result["files"] == []
    assert result["message"] == "Este turno no tocó archivos."


def test_binary_and_oversized_files_explain_why_they_are_not_shown(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02")
    store.capture("run1", "s1", "write_file", {"path": "bin.dat"})
    (tmp_path / "bin.dat").write_bytes(b"\x00\x09\x08")
    (tmp_path / "largo.txt").write_text("x\n" * (DIFF_MAX_LINES + 5), encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "largo.txt"})
    (tmp_path / "largo.txt").write_text("y\n" * (DIFF_MAX_LINES + 5), encoding="utf-8")

    files = {item["path"]: item for item in store.turn_diff("s1", "run1")["files"]}

    assert files["bin.dat"]["note"] == "no es texto"
    assert files["bin.dat"]["diff"] == ""
    assert files["bin.dat"]["added"] is None
    assert files["largo.txt"]["note"] == "demasiado grande para mostrar"


def test_a_file_too_big_to_copy_keeps_its_reason(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "gordo.bin").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    store.capture("run1", "s1", "write_file", {"path": "gordo.bin"})

    item = store.turn_diff("s1", "run1")["files"][0]

    assert item["note"] == "demasiado grande"
    assert item["diff"] == ""


def test_the_line_budget_stops_showing_files(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("uno\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("\n".join(f"l{i}" for i in range(40)) + "\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("otro\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "b.txt"})
    (tmp_path / "b.txt").write_text("distinto\n", encoding="utf-8")

    result = store.turn_diff("s1", "run1", max_lines=48)

    a, b = result["files"]
    assert a["diff"].startswith("--- a.txt (antes)")
    assert a["diff"].count("\n") == 43
    assert b["diff"] == "" and b["note"] == "omitido por límite de líneas"
    assert result["truncated"] is True
    # El recuento de líneas sigue aunque el texto no quepa.
    assert (b["added"], b["removed"]) == (1, 1)


def test_more_files_than_the_limit_marks_the_diff_truncated(tmp_path):
    store = _store(tmp_path)
    for index in range(4):
        name = f"f{index}.txt"
        (tmp_path / name).write_text("v1\n", encoding="utf-8")
        store.capture("run1", "s1", "write_file", {"path": name})
        (tmp_path / name).write_text("v2\n", encoding="utf-8")

    result = store.turn_diff("s1", "run1", max_files=2)

    assert len(result["files"]) == 2
    assert result["truncated"] is True


def test_secrets_inside_the_diff_are_redacted(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "a.txt").write_text("clave: vieja\n", encoding="utf-8")
    store.capture("run1", "s1", "write_file", {"path": "a.txt"})
    (tmp_path / "a.txt").write_text("clave: sk-abcdefghijklmnopqrst\n", encoding="utf-8")

    item = store.turn_diff("s1", "run1")["files"][0]

    assert "sk-abcdefghijklmnopqrst" not in item["diff"]
