"""Merge two memory stores of one workspace into the larger one, keeping the other as a backup."""

from __future__ import annotations

import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def _auto_consolidate_stores(primary: Path, secondary: Path) -> None:
    """Merge sessions, messages, and memories from *secondary* into *primary*.

    After a successful merge the secondary file is renamed to a timestamped
    backup so the conflict does not recur.  The merge is idempotent: rows that
    already exist in the primary (by primary key) are silently skipped.
    """
    backup_suffix = f".consolidated-{time.strftime('%Y%m%d%H%M%S')}"
    backup_path = secondary.with_suffix(secondary.suffix + backup_suffix)
    try:
        # First, checkpoint the secondary WAL so ATTACH reads all data
        with closing(sqlite3.connect(secondary, timeout=5)) as tmp:
            try:
                tmp.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                pass

        # Use isolation_level=None (autocommit) so we can control transactions
        # explicitly and DETACH won't fail with "database src is locked"
        dst = sqlite3.connect(str(primary), timeout=10, isolation_level=None)
        try:
            dst.execute("PRAGMA journal_mode=WAL")
            dst.execute("PRAGMA busy_timeout=10000")
            dst.execute("ATTACH DATABASE ? AS src", (str(secondary),))

            # Tables to merge in dependency order:
            # agents → sessions → messages, memories → memory_embeddings, memory_provenance
            _MERGE_TABLES = [
                ("agents",             ["id", "client", "display_name", "created_at"]),
                ("agent_aliases",      ["alias", "canonical", "source", "created_at"]),
                ("sessions",           ["id", "agent_id", "task", "branch", "base_commit", "worktree",
                                        "capture_enabled", "started_at", "ended_at", "status"]),
                ("messages",           ["id", "session_id", "agent_id", "role", "content",
                                        "event_type", "metadata_json", "content_sha256", "created_at"]),
                ("message_embeddings", ["message_id", "provider", "dimensions", "content_sha256",
                                        "vector_json", "updated_at"]),
                ("memories",           ["id", "session_id", "agent_id", "kind", "scope", "status",
                                        "title", "content", "task", "branch", "base_commit",
                                        "observed_commit", "confidence", "files_json", "node_ids_json",
                                        "tests_json", "metadata_json", "content_sha256",
                                        "created_at", "updated_at", "supersedes_id"]),
                ("memory_embeddings",  ["memory_id", "provider", "dimensions", "content_sha256",
                                        "vector_json", "updated_at"]),
                ("memory_provenance",  ["memory_id", "session_id", "agent_id",
                                        "source_message_ids_json", "observed_at"]),
            ]
            src_tables = {row[0] for row in dst.execute(
                "SELECT name FROM src.sqlite_master WHERE type='table'").fetchall()}

            dst.execute("BEGIN")
            for table, columns in _MERGE_TABLES:
                if table not in src_tables:
                    continue
                # Verify columns exist in both sides before merging
                dst_cols = {row[1] for row in dst.execute(f"PRAGMA table_info({table})")}
                src_cols = {row[1] for row in dst.execute(f"PRAGMA src.table_info({table})")}
                usable = [c for c in columns if c in dst_cols and c in src_cols]
                if not usable:
                    continue
                col_list = ", ".join(usable)
                dst.execute(
                    f"INSERT OR IGNORE INTO main.{table} ({col_list}) "
                    f"SELECT {col_list} FROM src.{table}"
                )
            # Also merge FTS index entries for any new memories
            if "memories_fts" in src_tables:
                try:
                    dst.execute("""
                        INSERT OR IGNORE INTO main.memories_fts
                            (memory_id, title, content, task, files, nodes)
                        SELECT memory_id, title, content, task, files, nodes
                        FROM src.memories_fts
                        WHERE memory_id NOT IN (SELECT memory_id FROM main.memories_fts)
                    """)
                except sqlite3.OperationalError:
                    pass  # FTS schema mismatch; embeddings will be rebuilt on next access
            if "messages_fts" in src_tables:
                try:
                    dst.execute("""INSERT INTO main.messages_fts(message_id,content,task)
                        SELECT message_id,content,task FROM src.messages_fts
                        WHERE message_id NOT IN (SELECT message_id FROM main.messages_fts)""")
                except sqlite3.OperationalError:
                    pass
            dst.execute("COMMIT")
            dst.execute("DETACH DATABASE src")
        finally:
            dst.close()

        # Success — rename the secondary to a backup
        shutil.move(str(secondary), str(backup_path))
        # Also clean up WAL/SHM leftovers if present
        for suffix in ("-wal", "-shm"):
            leftover = secondary.with_suffix(secondary.suffix + suffix)
            if leftover.exists():
                try:
                    leftover.unlink()
                except OSError:
                    pass
    except Exception:
        # If anything fails, leave both files intact and let the caller
        # fall through to the old MemoryStoreConflictError behavior.
        raise


def _store_record_count(db_path: Path) -> int:
    """Return a rough size metric (sessions + memories) for choosing the primary store."""
    try:
        with closing(sqlite3.connect(db_path, timeout=5)) as conn:
            sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            return sessions + memories
    except Exception:
        return 0
