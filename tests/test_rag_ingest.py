from __future__ import annotations

from core.config import PolicySettings
from core.memory.engine import MemoryEngine, chunk_text
from core.memory.ingest import DocumentIngestor
from core.security.policy import PolicyEngine

from conftest import ScriptedGateway, build_loop


def make_ingestor(tmp_path, *, external="ask"):
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    memory = MemoryEngine(str(tmp_path / "data"), max_units=200, max_context_chars=600)
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), permission_mode="balanced", external_directory=external)
    )
    return workspace, memory, DocumentIngestor(policy, memory)


def test_chunk_text_respects_limit_and_order():
    text = "\n\n".join(f"Parrafo {index} " + ("dato " * 120) for index in range(6))
    chunks = chunk_text(text, max_chars=400)
    assert chunks
    assert all(len(chunk) <= 400 for chunk in chunks)
    assert chunks[0].startswith("Parrafo 0")
    assert any("Parrafo 5" in chunk for chunk in chunks)


def test_ingest_document_chunks_dedupes_and_lists_source(tmp_path):
    _, memory, _ = make_ingestor(tmp_path)
    result = memory.ingest_document("uno dos tres\n\n" + ("cuatro " * 200), source="archivo:notas.md", metadata={"kind": "document"})
    assert result["status"] == "success"
    assert result["chunks"] >= 2
    assert result["added"] == result["chunks"]

    again = memory.ingest_document("uno dos tres\n\n" + ("cuatro " * 200), source="archivo:notas.md", metadata={"kind": "document"})
    assert again["added"] == 0
    assert again["duplicates"] == again["chunks"]

    sources = memory.sources()
    assert len(sources) == 1
    assert sources[0]["source"] == "archivo:notas.md"
    assert sources[0]["chunks"] == result["chunks"]


def test_ingest_path_indexes_text_and_blocks_secrets(tmp_path):
    workspace, memory, ingestor = make_ingestor(tmp_path)
    note = workspace / "notas.md"
    note.write_text("La energía solar crece cada año.\n\nCostos bajan.", encoding="utf-8")
    result = ingestor.ingest_path(str(note))
    assert result["status"] == "success"
    assert result["label"] == "notas.md"
    assert result["added"] >= 1
    assert memory.sources()[0]["source"] == "archivo:notas.md"

    env_file = workspace / ".env"
    env_file.write_text("TOKEN=secreto\n", encoding="utf-8")
    assert ingestor.ingest_path(str(env_file))["status"] == "error"

    private = workspace / "id_rsa"
    private.write_text("clave", encoding="utf-8")
    assert ingestor.ingest_path(str(private))["status"] == "error"

    binary = workspace / "bin.dat"
    binary.write_bytes(b"\x00\x01\x02")
    assert ingestor.ingest_path(str(binary))["status"] == "error"

    unknown = workspace / "archivo.xyz"
    unknown.write_text("texto", encoding="utf-8")
    assert ingestor.ingest_path(str(unknown))["status"] == "error"


def test_ingest_path_honours_external_directory(tmp_path):
    workspace, _, denied = make_ingestor(tmp_path, external="deny")
    outside = tmp_path / "fuera.txt"
    outside.write_text("contenido externo", encoding="utf-8")
    result = denied.ingest_path(str(outside))
    assert result["status"] == "error"
    assert "deny" in result["error"]

    _, _, allowed = make_ingestor(tmp_path / "otro", external="allow")
    result = allowed.ingest_path(str(outside))
    assert result["status"] == "success"


def test_ingest_path_rejects_files_over_the_profile_limit(tmp_path):
    workspace, memory, _ = make_ingestor(tmp_path)
    policy = PolicyEngine(
        PolicySettings(workspace_root=str(workspace), permission_mode="balanced")
    )
    ingestor = DocumentIngestor(policy, memory, max_file_bytes=1024 * 1024)
    big = workspace / "grande.txt"
    big.write_text("x" * 1_200_000, encoding="utf-8")

    result = ingestor.ingest_path(str(big))
    assert result["status"] == "error"
    assert "1.1 MB" in result["error"]
    assert "1.0 MB" in result["error"]
    assert memory.sources() == []


def test_ingest_messages_and_forget(tmp_path):
    _, memory, ingestor = make_ingestor(tmp_path)
    messages = [
        {"role": "user", "content": "Explícame cómo funciona el protocolo MCP en Nova."},
        {"role": "assistant", "content": "MCP conecta herramientas externas por stdio JSON-RPC."},
        {"role": "user", "content": "ok"},
    ]
    result = ingestor.ingest_messages(messages, "sess_demo", "Prueba")
    assert result["status"] == "success"
    assert result["messages"] == 2
    assert result["added"] >= 2

    again = ingestor.ingest_messages(messages, "sess_demo", "Prueba")
    assert again["added"] == 0
    assert again["duplicates"] == result["added"]

    source = result["source"]
    assert memory.sources()[0]["kind"] == "conversation"
    assert ingestor.forget(source)["removed"] >= 2
    assert memory.sources() == []


def test_long_pasted_message_is_indexed_by_the_loop(workspace):
    loop, _, _, memory, _ = build_loop(ScriptedGateway(["<final>ok</final>"]), workspace)
    pasted = "INICIO " + ("mensaje antiguo " * 500) + "PREGUNTA FINAL"
    result = loop.start(pasted, session_id="sess_paste")
    assert result.status == "success"
    sources = memory.sources()
    assert any(item["source"] == "pegado:sess_paste" for item in sources)
