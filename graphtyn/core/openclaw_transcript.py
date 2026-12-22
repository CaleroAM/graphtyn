"""Reads OpenClaw transcript events, including the ones stored compressed.

Since OpenClaw 2026.12, ``transcript_events`` keeps many events, often the longest user prompts,
zstd-compressed in ``event_zstd`` and leaves ``event_json`` empty. Reading only ``event_json``
silently dropped them. Decompression runs in process (the standard library from Python 3.14, the
``zstandard`` package before that); the ``zstd`` program is the last resort and runs once per
database, not once per event, because the sync rereads the table every few minutes.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


def _in_process_decompressor() -> Callable[[bytes], bytes] | None:
    try:
        from compression import zstd  # type: ignore[import-not-found]  # Python 3.14+
        return zstd.decompress
    except ImportError:
        pass
    try:
        import zstandard
    except ImportError:
        return None
    # decompressobj accepts frames that do not record their decompressed size.
    return lambda blob: zstandard.ZstdDecompressor().decompressobj().decompress(blob)


def _with_zstd_program(blobs: list[bytes]) -> list[bytes | None]:
    program = shutil.which("zstd")
    if not program or not blobs:
        return [None] * len(blobs)
    with tempfile.TemporaryDirectory(prefix="graphtyn-zstd-") as folder:
        sources = [Path(folder, f"{index}.zst") for index in range(len(blobs))]
        for path, blob in zip(sources, blobs):
            path.write_bytes(blob)
        listing = Path(folder, "files.txt")
        listing.write_text("\n".join(map(str, sources)), encoding="utf-8")
        try:
            subprocess.run([program, "-d", "-q", "-f", "--filelist", str(listing)],
                           capture_output=True, timeout=300, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return [None] * len(blobs)
        return [path.with_suffix("").read_bytes() if path.with_suffix("").exists() else None
                for path in sources]


def _decode(blobs: list[bytes]) -> list[bytes | None]:
    decompress = _in_process_decompressor()
    if decompress is None:
        return _with_zstd_program(blobs)
    decoded: list[bytes | None] = []
    for blob in blobs:
        try:
            decoded.append(decompress(blob))
        except Exception:  # a damaged frame must not stop the other events
            decoded.append(None)
    return decoded


def transcript_rows(conn: sqlite3.Connection, source: Path) -> list[tuple[sqlite3.Row, str | None]]:
    """Every ``transcript_events`` row in order, with its event JSON whether stored plain or compressed."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(transcript_events)")}
    compressed = "event_zstd" if "event_zstd" in columns else "NULL AS event_zstd"
    rows = conn.execute(f"SELECT session_id,seq,event_json,{compressed},created_at FROM transcript_events "
                        "ORDER BY created_at,seq").fetchall()
    pending = [index for index, row in enumerate(rows) if not row["event_json"] and row["event_zstd"]]
    texts: list[str | None] = [row["event_json"] for row in rows]
    unread = 0
    for index, data in zip(pending, _decode([bytes(rows[index]["event_zstd"]) for index in pending])):
        try:
            texts[index] = data.decode("utf-8") if data is not None else None
        except UnicodeDecodeError:
            texts[index] = None
        unread += texts[index] is None
    if unread:
        logger.warning("%s: %d of %d compressed OpenClaw events could not be read; install the "
                       "'zstandard' package or the zstd program to import them", source, unread, len(pending))
    return list(zip(rows, texts))
