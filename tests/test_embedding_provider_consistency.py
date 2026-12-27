"""A store keeps one embedding provider, and deliberate project notes are found first."""
import sqlite3

from graphtyn.api.project_tools import write_note
from graphtyn.core import shared_memory
from graphtyn.core.semantic_index import hashed_embedding
from graphtyn.core.shared_memory import SharedMemoryStore

OLLAMA = "ollama:fake-embed:cosine-v1"


def _fake_ollama(monkeypatch):
    monkeypatch.setattr(shared_memory, "ollama_embedding", lambda text: hashed_embedding(text, 768))


def _providers(store, table="memory_embeddings"):
    with sqlite3.connect(store.db_path) as conn:
        return dict(conn.execute(f"SELECT provider,COUNT(*) FROM {table} GROUP BY provider").fetchall())


def test_a_process_with_another_model_does_not_switch_the_store(tmp_path, monkeypatch):
    monkeypatch.delenv("GRAPHTYN_EMBED_MODEL", raising=False)
    store = SharedMemoryStore(tmp_path)
    session = store.start_session("agy", "Arquitectura del gateway")
    for title in ("Gateway MQTT", "Buffer SQLite", "Panel de flotilla"):
        store.checkpoint(session["id"], "decision", title, f"{title}: decisión tomada con el equipo.")

    # The dashboard runs with an embedding model configured; the store was built with hashes.
    monkeypatch.setenv("GRAPHTYN_EMBED_MODEL", "fake-embed")
    _fake_ollama(monkeypatch)
    later = store.checkpoint(session["id"], "decision", "Reintentos del gateway",
                             "El gateway reintenta el envío MQTT con espera exponencial.")
    found = store.search("reintentos del gateway MQTT", requester_agent="claude-code", limit=5)

    assert _providers(store) == {"feature-hash-v2": 4}
    assert found[0]["id"] == later["id"]
    assert found[0]["score_components"]["rrf_vector"] > 0
    assert found[0]["retrieval"] == "hybrid-rrf:feature-hash-v2"

    # Moving to the configured model is an explicit full re-embed.
    store.reindex_embeddings()
    assert _providers(store)[OLLAMA] == 4
    assert store._store_provider() == OLLAMA
    assert store.search("reintentos del gateway MQTT", requester_agent="claude-code",
                        limit=5)[0]["retrieval"] == f"hybrid-rrf:{OLLAMA}"


def test_message_search_follows_the_majority_provider(tmp_path, monkeypatch):
    monkeypatch.delenv("GRAPHTYN_EMBED_MODEL", raising=False)
    store = SharedMemoryStore(tmp_path)
    session = store.start_session("agy", "Gateway", capture_enabled=True)
    for text in ("El gateway usa MQTT con QoS 1.", "El buffer SQLite guarda lecturas sin red."):
        store.append_message(session["id"], "assistant", text)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("""INSERT INTO message_embeddings(message_id,provider,dimensions,content_sha256,vector_json,updated_at)
            SELECT message_id,?,768,content_sha256,'[]',updated_at+1 FROM message_embeddings LIMIT 1""", (OLLAMA,))

    assert _providers(store, "message_embeddings") == {"feature-hash-v2": 2, OLLAMA: 1}
    assert store._store_provider("message_embeddings") == "feature-hash-v2"


def test_a_project_note_outranks_an_automatic_summary_and_survives_continuity(tmp_path, monkeypatch):
    monkeypatch.delenv("GRAPHTYN_EMBED_MODEL", raising=False)
    store = SharedMemoryStore(tmp_path)
    session = store.start_session("agy", "Reparto del MVP", capture_enabled=True)
    for index in range(8):
        store.append_message(session["id"], "user" if index % 2 == 0 else "assistant",
                             f"Hablamos del reparto de ramas del MVP, ronda {index}: " + "detalle del equipo " * 60)
    store.end_session(session["id"])
    note = write_note(str(tmp_path), "openclaw/coordinator", {
        "kind": "decision", "status": "proposed", "title": "Reparto de ramas del MVP",
        "content": "Rosa integra; cada fase tiene su rama y su alcance."})

    found = store.search("¿Qué reparto de ramas se propuso para el MVP?", requester_agent="claude-code", limit=5)
    context = store.context("¿Qué reparto de ramas se propuso para el MVP?", requester_agent="claude-code",
                            mode="continuity", token_budget=1800, activity_limit=3)

    assert found[0]["id"] == note["memory_id"]
    assert found[0]["score_components"]["project_note_bonus"] > 0
    assert [item["id"] for item in context["memories"]] == [note["memory_id"]]
    assert context["source_messages"] and context["recent_activity"]
