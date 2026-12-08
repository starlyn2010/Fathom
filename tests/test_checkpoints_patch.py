"""Lo que `apply_patch` toca tiene que ser lo que el checkpoint guarda y el rewind revierte.

El bug que estos tests cierran: `WRITE_TOOLS` solo nombraba `write_file` y
`edit_file`, así que un turno que mutaba por `apply_patch` no dejaba ninguna
copia. El listado decía «este turno no tocó archivos», el diff salía vacío y al
rebobinar quedaban escritos los tres archivos del parche — incluido el borrado,
que no volvía. La promesa de `docs/AUDIT_HARNESS.md` (rebobinar archivos por
turno) se medía aquí contra el ejecutor real, no contra una lista a mano.
"""

from __future__ import annotations

import os

from core.config import AgentLimits, PolicySettings
from core.security.checkpoints import CheckpointStore
from core.security.policy import PolicyEngine
from core.tools.registry import ToolRegistry

PARCHE = (
    "*** Begin Patch\n"
    "*** Update File: a.txt\n"
    "@@\n"
    "-hola mundo\n"
    "+hola change\n"
    "*** Add File: src/nuevo.py\n"
    "+VALOR = 1\n"
    "*** Delete File: dupe.txt\n"
    "*** End Patch"
)
PARCHE_SECRETO = (
    "*** Begin Patch\n"
    "*** Update File: .env\n"
    "@@\n"
    "-NOVA_GITHUB_TOKEN=secret\n"
    "+NOVA_GITHUB_TOKEN=otro\n"
    "*** End Patch"
)


def _rio(raiz):
    """Política, ejecutor y checkpoint sobre el mismo workspace: el trío del turno real."""
    policy = PolicyEngine(
        PolicySettings(
            workspace_root=str(raiz),
            require_approval=(),
            permission_mode="autonomous",
        )
    )
    return ToolRegistry(policy, AgentLimits()), CheckpointStore(str(raiz / "data"), policy)


def _rutas(manifest_entries):
    return sorted(str(item["path"]).replace("\\", "/") for item in manifest_entries)


def _entradas(store, session="s1", run="run1"):
    manifest_path = os.path.join(store.directory, session, run, "manifest.json")
    return store._read_manifest(manifest_path)["entries"]


def test_el_checkpoint_del_parche_cubre_los_archivos_que_el_ejecutor_escribe(workspace):
    tools, store = _rio(workspace)
    captured = store.capture("run1", "s1", "apply_patch", {"patch_text": PARCHE})
    assert captured is not None, "el parche no dejó ninguna copia"

    result = tools.execute("apply_patch", {"patch_text": PARCHE})
    assert result["status"] == "success", result
    escritos = sorted(str(item["path"]).replace("\\", "/") for item in result["operations"])
    entradas = _entradas(store)
    assert _rutas(entradas) == escritos
    assert sorted(captured["files"]) == escritos
    assert [item["run_id"] for item in store.list_for_session("s1")] == ["run1"]
    # Un `Add` no existía antes del turno: el rewind lo tiene que borrar, no restaurar.
    existed = {str(item["path"]).replace("\\", "/"): item["existed"] for item in entradas}
    assert existed == {"a.txt": True, "src/nuevo.py": False, "dupe.txt": True}


def test_rebobinar_un_parche_devuelve_los_tres_estados(workspace):
    tools, store = _rio(workspace)
    store.capture("run1", "s1", "apply_patch", {"patch_text": PARCHE})
    assert tools.execute("apply_patch", {"patch_text": PARCHE})["status"] == "success"
    assert (workspace / "src" / "nuevo.py").is_file() and not (workspace / "dupe.txt").exists()

    result = store.rewind("s1", "run1")

    assert result["status"] == "success", result
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "hola mundo"
    assert not (workspace / "src" / "nuevo.py").exists()
    assert (workspace / "dupe.txt").read_text(encoding="utf-8") == "x = 1\nx = 1\n"
    assert store.list_for_session("s1") == []


def test_un_parche_de_secretos_o_de_fuera_no_deja_checkpoint(workspace):
    _tools, store = _rio(workspace)
    fuera = "*** Begin Patch\n*** Add File: ../fuera.txt\n+x\n*** End Patch"

    assert store.capture("run1", "s1", "apply_patch", {"patch_text": PARCHE_SECRETO}) is None
    assert store.capture("run2", "s1", "apply_patch", {"patch_text": fuera}) is None
    assert not (workspace / "data" / "checkpoints").exists()


def test_el_turno_de_parche_se_media_en_el_diffstat_y_en_el_diff(workspace):
    tools, store = _rio(workspace)
    store.capture("run1", "s1", "apply_patch", {"patch_text": PARCHE})
    tools.execute("apply_patch", {"patch_text": PARCHE})
    store.record_turn("s1", "run1", 0, "parchea la nota")

    row = store.list_for_session("s1")[0]
    assert row["file_count"] == 3
    # a.txt cambia una línea, el archivo nuevo aporta 1+, dupe.txt aporta 2-.
    assert (row["added"], row["removed"]) == (2, 3)

    changes = store.turn_diff("s1", "run1")
    texto = "\n".join(str(item["diff"]) + str(item["note"]) for item in changes["files"])
    assert "-hola mundo" in texto and "+hola change" in texto
    assert "+VALOR = 1" in texto
    assert "-x = 1" in texto


def test_capture_paths_solo_nombra_herramientas_de_archivo(workspace):
    _tools, store = _rio(workspace)
    assert CheckpointStore.capture_paths("write_file", {"path": "a.txt"}) == ["a.txt"]
    assert CheckpointStore.capture_paths("edit_file", {"path": "a.txt"}) == ["a.txt"]
    assert len(CheckpointStore.capture_paths("apply_patch", {"patch_text": PARCHE})) == 3
    assert CheckpointStore.capture_paths("run_command", {"command": "Get-Content a.txt"}) == []
    assert CheckpointStore.capture_paths("read_file", {"path": "a.txt"}) == []
    assert CheckpointStore.capture_paths("apply_patch", {"patch_text": "sin secciones"}) == []


def test_el_checkpoint_copia_lo_que_el_ejecutor_va_a_tocar_y_nada_mas(workspace):
    """Ni una ruta de más: lo que va tras `*** End Patch` no se aplica ni se copia.

    Es el mismo criterio de `core.security.policy.patch_lines` (corta en End Patch y
    lee `\r` como final de línea). Si el checkpoint lo leyera distinto, o se guardaría
    un borrador de un archivo que nadie tocó o dejaría de guardar el que sí cambia.
    """
    tools, store = _rio(workspace)
    despues_del_corte = PARCHE + "\n*** Add File: module.py\n+borrador\n*** End Patch"
    pegado = "*** Begin Patch\r\n*** Add File: uno.txt\r*** Add File: dos.txt\r\n+x\n*** End Patch\r\n"

    captured = store.capture("run1", "s1", "apply_patch", {"patch_text": despues_del_corte})
    assert "module.py" not in captured["files"]
    escritos = {str(item["path"]).replace("\\", "/") for item in tools.execute(
        "apply_patch", {"patch_text": despues_del_corte}
    )["operations"]}
    assert set(captured["files"]) == escritos

    pegado_paths = CheckpointStore.capture_paths("apply_patch", {"patch_text": pegado})
    assert sorted(p.replace("\\", "/") for p in pegado_paths) == ["dos.txt", "uno.txt"]
    captured2 = store.capture("run2", "s1", "apply_patch", {"patch_text": pegado})
    assert set(captured2["files"]) == {"uno.txt", "dos.txt"}
    # El `\r` suelto abre una segunda sección también en el ejecutor: si algún día
    # dejan de coincidir, el rebobinado se queda corto frente a lo escrito.
    result = tools.execute("apply_patch", {"patch_text": pegado})
    assert result["status"] == "success", result
    assert {str(item["path"]).replace("\\", "/") for item in result["operations"]} == {
        "uno.txt",
        "dos.txt",
    }


def test_un_parche_grande_para_de_copiar_en_el_tope_total(workspace, monkeypatch):
    """El tope de bytes por turno es acumulado: un parche de mil archivos no clona mil copias.

    Sin acumular, cada archivo se mediría solo contra `MAX_FILE_BYTES` y el turno
    podría llenar el disco con backups; el tercero se marca como no rebobinable.
    """
    from core.security import checkpoints as ck

    monkeypatch.setattr(ck, "MAX_TOTAL_BYTES", 100)
    _tools, store = _rio(workspace)
    relleno = "x" * 40
    parche = "*** Begin Patch\n" + "".join(
        f"*** Update File: {name}\n@@\n-{relleno}\n+{relleno}y\n" for name in ("a.txt", "dupe.txt", "module.py")
    ) + "*** End Patch"
    for name in ("a.txt", "dupe.txt"):
        (workspace / name).write_text(relleno, encoding="utf-8")
    (workspace / "module.py").write_text(relleno, encoding="utf-8")

    store.capture("run1", "s1", "apply_patch", {"patch_text": parche})

    entradas = _entradas(store)
    assert len(entradas) == 3
    assert [bool(entry.get("skipped")) for entry in entradas] == [False, False, True]
    assert entradas[2]["skipped"] == "demasiado grande"
    listing = store.list_for_session("s1")[0]
    assert listing["added"] is None and listing["removed"] is None, "el diffstat no debe fingir con una copia faltante"
