"""Who owns a history source or a project folder.

A physical transcript source and a registered folder each have one owner. These rules decide when a
change of owner is a conflict, and when a folder nested in another project's path is a project of its own.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .project_hints import is_path_hint


class SourceOwnerConflict(ValueError):
    """Saving a source would hand its sessions to another project or agent."""

    def __init__(self, provider: str, source: str, previous: dict[str, Any], requested: dict[str, Any]):
        self.provider, self.source, self.previous, self.requested = provider, source, previous, requested
        before = previous.get("project_path") or "sin proyecto"
        after = requested.get("project_path") or "sin proyecto"
        super().__init__(f"la fuente {provider} {source} ya pertenece a {before}"
                         + (f" ({previous['agent_id']})" if previous.get("agent_id") else "")
                         + f"; guardarla para {after} movería sus sesiones. Repite con --move si es intencional")


def _source_owner(row: dict[str, Any]) -> dict[str, str]:
    agent_id = str(row.get("agent_id") or row.get("agent") or "").strip().casefold()
    project_path = str(row.get("project_path") or row.get("workspace") or "").strip()
    owner = {"agent_id": agent_id} if agent_id else {}
    if project_path:
        owner["project_path"] = str(Path(project_path).expanduser().resolve())
    return owner


def _stored_source_rows(target: Path) -> list[dict[str, Any]]:
    """Every row of the sources file as written, so rewriting it keeps disabled sources and their fields."""
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = payload.get("sources", []) if isinstance(payload, dict) else payload
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _is_source(row: dict[str, Any], provider: str, source: str) -> bool:
    return (str(row.get("provider") or "").strip().casefold() == provider
            and str(row.get("source") or "").strip() == source)


def _nested_paths(item: dict[str, Any], root: Path) -> bool:
    """Whether an identity holds a folder that contains ``root`` or lies inside it."""
    for value in item.get("paths", []):
        path = Path(value)
        if path != root and (root.is_relative_to(path) or path.is_relative_to(root)):
            return True
    return False


def _detach_path(item: dict[str, Any], root: Path) -> None:
    """Remove a folder, and the aliases it contributed, from an identity that absorbed it."""
    item["paths"] = [value for value in item.get("paths", []) if Path(value) != root]
    kept_names = {Path(value).name for value in item["paths"]} | {item.get("canonical_name")}

    def contributed(alias: str) -> bool:
        if is_path_hint(alias):
            return Path(alias).expanduser().resolve().is_relative_to(root)
        return alias == root.name and alias not in kept_names

    item["aliases"] = [alias for alias in item.get("aliases", []) if not contributed(str(alias))]
    item["updated_at"] = time.time()


def _separate_identity(projects: list[dict[str, Any]], parent: dict[str, Any], root: Path, remote: str) -> str:
    """A stable id for a subproject: its remote plus its path inside the parent, portable across clones."""
    anchor = next((Path(value) for value in parent.get("paths", []) if root.is_relative_to(Path(value))), None)
    basis = f"{remote}#{root.relative_to(anchor).as_posix()}" if remote and anchor else str(root)
    taken = {str(item.get("id")) for item in projects}
    for candidate in (basis, f"{root}#separate"):
        value = hashlib.sha256(candidate.casefold().encode()).hexdigest()[:20]
        if value not in taken:
            return value
    raise ValueError(f"no se pudo crear una identidad propia para {root}")
