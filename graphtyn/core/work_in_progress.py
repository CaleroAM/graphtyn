"""Who is touching what: open work in a repository's worktrees and branches, and where it overlaps.

Git is the source of truth. Each worktree contributes what it committed beyond the base and what it
has not committed yet; branches without a worktree contribute their recent commits. Changed lines
map onto the indexed symbols, and two pieces of work that change the same files or symbols are
reported as an overlap. Agent sessions from shared memory only say who was active recently: a
session records where it started, not which worktree it edits, so it is never used to assign work.

Advisory only: nothing is locked, and the symbol mapping uses the indexed revision.
"""
from __future__ import annotations

import time
from itertools import combinations
from pathlib import Path
from typing import Any

from .impact import _git
from .pr_triage import (NOT_A_REPOSITORY, _base_ranges, active_branches, default_base, diff_ranges,
                        is_git_repository, symbols_in_ranges)

ACTIVE_HOURS = 24

WORK_IN_PROGRESS_TOOL = {
    "name": "graph_work_in_progress",
    "description": (
        "Antes de empezar o repartir un cambio, muestra quién está tocando qué en el repositorio: cada "
        "worktree con su rama, lo que ya confirmó frente a la base y lo que aún no, los símbolos que toca, "
        "las ramas recientes sin worktree, los pares que tocan los mismos archivos o símbolos, y los agentes "
        "con actividad reciente en la memoria del proyecto. Es orientativo: no bloquea nada."),
    "inputSchema": {"type": "object", "properties": {
        "base": {"type": "string", "description": "Rama base; por defecto main o la rama principal del remoto"},
        "path": {"type": "string", "description": "Ruta del proyecto; si se omite usa el workspace del MCP"},
    }},
}


def worktrees(root: Path) -> list[dict[str, Any]]:
    """``git worktree list`` as records: path, branch (None when detached) and HEAD."""
    items, current = [], {}
    for line in _git(root, "worktree", "list", "--porcelain").stdout.splitlines() + [""]:
        if not line.strip():
            if current.get("path") and not current.get("bare"):
                items.append(current)
            current = {}
        elif line.startswith("worktree "):
            current = {"path": line[9:], "branch": None}
        elif line.startswith("HEAD "):
            current["head"] = line[5:]
        elif line.startswith("branch refs/heads/"):
            current["branch"] = line[len("branch refs/heads/"):]
        elif line == "bare":
            current["bare"] = True
    return items


def _uncommitted(path: Path) -> tuple[dict[str, list[tuple[int, int]]], list[str], float]:
    """Changed line ranges against HEAD, untracked files, and when the newest of them changed."""
    ranges = diff_ranges(path, "HEAD")
    untracked = [item for item in _git(path, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
                 if item.strip()]
    stamps = []
    for name in [*ranges, *untracked]:
        try:
            stamps.append((path / name).stat().st_mtime)
        except OSError:
            pass
    return ranges, untracked, max(stamps, default=0.0)


def _work_item(root: Path, graph: dict[str, Any], base: str, branch: str | None, path: Path | None,
               max_symbols: int = 8) -> dict[str, Any]:
    committed: dict[str, list[tuple[int, int]]] = {}
    ahead, last_commit = 0, 0.0
    if branch and branch != base:
        merge_base = _git(root, "merge-base", base, branch).stdout.strip()
        if merge_base:
            committed = _base_ranges(root, merge_base, branch)
            count = _git(root, "rev-list", "--count", f"{merge_base}..{branch}").stdout.strip()
            ahead = int(count) if count.isdigit() else 0
    stamp = _git(root, "log", "-1", "--format=%ct", branch or "HEAD").stdout.strip()
    last_commit = float(stamp) if stamp.isdigit() and ahead else 0.0
    pending, untracked, last_edit = _uncommitted(path) if path else ({}, [], 0.0)
    symbols = symbols_in_ranges(graph, committed)
    symbols.update(symbols_in_ranges(graph, pending))
    names = sorted({str(node.get("name")) for node in symbols.values()})
    return {
        "branch": branch, "worktree": str(path) if path else None, "commits_ahead": ahead,
        "committed_files": sorted(committed), "uncommitted_files": sorted(pending), "untracked_files": untracked[:30],
        "symbols": names[:max_symbols], "symbol_count": len(names), "_symbol_ids": set(symbols),
        "last_change_at": max(last_commit, last_edit) or None,
        "_files": set(committed) | set(pending) | set(untracked), "_pending": set(pending) | set(untracked),
    }


def _overlaps(items: list[dict[str, Any]], graph: dict[str, Any]) -> list[dict[str, Any]]:
    names = {str(node.get("id")): str(node.get("name")) for node in graph.get("nodes", [])}
    found = []
    for left, right in combinations(items, 2):
        files = sorted(left["_files"] & right["_files"])
        symbols = sorted(names.get(item, item) for item in left["_symbol_ids"] & right["_symbol_ids"])
        if not files:
            continue
        both_pending = sorted(set(files) & left["_pending"] & right["_pending"])
        risk = "high" if symbols or both_pending else "medium"
        found.append({"between": [_label(left), _label(right)], "risk": risk, "shared_files": files[:20],
                      "shared_symbols": symbols[:12], "both_uncommitted": both_pending[:20]})
    return sorted(found, key=lambda item: (item["risk"] != "high", item["between"]))


def _label(item: dict[str, Any]) -> str:
    return item["branch"] or f"(sin rama) {item['worktree']}"


def _recent_agents(root: Path, hours: int) -> list[dict[str, Any]]:
    from .shared_memory import SharedMemoryStore, existing_store_db

    if not existing_store_db(root):
        return []
    try:
        activity = SharedMemoryStore(root).recent_activity(limit=10)
    except Exception:  # noqa: BLE001 - the work view must not fail because memory is unavailable
        return []
    cutoff, agents = time.time() - hours * 3600, {}
    for item in activity:
        when = float(item.get("occurred_at") or 0)
        if when >= cutoff and when > agents.get(item["agent_id"], {}).get("last_activity_at", 0):
            agents[item["agent_id"]] = {"agent_id": item["agent_id"], "provider": item.get("provider"),
                                        "last_activity_at": when, "task": str(item.get("task") or "")[:120]}
    return sorted(agents.values(), key=lambda item: -item["last_activity_at"])


def work_in_progress(root: str | Path, graph: dict[str, Any], *, base: str | None = None,
                     hours: int = ACTIVE_HOURS) -> dict[str, Any]:
    """Open work per worktree and recent branch, the overlaps between them, and recently active agents."""
    root = Path(root).resolve()
    if not is_git_repository(root):
        # An empty list here would read as "nothing in progress"; say instead that git can't tell.
        return {"git_repository": False, "base": None, "work": [], "overlaps": [],
                "active_agents": _recent_agents(root, hours), "note": NOT_A_REPOSITORY}
    base = base or default_base(root)
    items, seen = [], set()
    for tree in worktrees(root):
        path = Path(tree["path"])
        if not path.is_dir():
            continue
        item = _work_item(root, graph, base, tree["branch"], path)
        seen.add(tree["branch"])
        if item["_files"]:
            items.append(item)
    for branch in active_branches(root, base):
        if branch not in seen:
            item = _work_item(root, graph, base, branch, None)
            if item["_files"]:
                items.append(item)
    overlaps = _overlaps(items, graph)
    public = [{key: value for key, value in item.items() if not key.startswith("_")} for item in items]
    return {"git_repository": True, "base": base,
            "work": sorted(public, key=lambda item: -(item["last_change_at"] or 0)),
            "overlaps": overlaps, "active_agents": _recent_agents(root, hours),
            "note": ("Orientativo: nada se bloquea. Los símbolos se ubican sobre la revisión indexada. "
                     "Las sesiones de agentes dicen quién estuvo activo, no qué worktree edita.")}


def work_in_progress_tool(root: Path, graph: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Run ``graph_work_in_progress`` for an MCP request."""
    return work_in_progress(root, graph, base=str(args.get("base") or "").strip() or None)


def render_markdown(result: dict[str, Any]) -> str:
    if not result.get("git_repository", True):
        return f"# Trabajo en curso\n\n{result['note']}\n"
    lines = [f"# Trabajo en curso frente a `{result['base']}`", ""]
    if not result["work"]:
        lines.append("Sin cambios abiertos en worktrees ni ramas recientes.")
    for item in result["work"]:
        where = f" en `{item['worktree']}`" if item["worktree"] else " (sin worktree)"
        counts = (f"{item['commits_ahead']} commits, {len(item['committed_files'])} archivos confirmados, "
                  f"{len(item['uncommitted_files']) + len(item['untracked_files'])} sin confirmar")
        symbols = ", ".join(f"`{name}`" for name in item["symbols"]) or "sin símbolos indexados"
        lines.append(f"- **{_label(item)}**{where}: {counts}; símbolos: {symbols}")
    if result["overlaps"]:
        lines += ["", "## Se cruzan"]
        for pair in result["overlaps"]:
            detail = ", ".join(f"`{name}`" for name in pair["shared_symbols"] or pair["shared_files"][:5])
            lines.append(f"- **{pair['risk']}** {' ↔ '.join(pair['between'])}: {detail}")
    if result["active_agents"]:
        lines += ["", "## Agentes activos en la memoria del proyecto"]
        for agent in result["active_agents"]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(agent["last_activity_at"]))
            lines.append(f"- {agent['agent_id']} ({when}): {agent['task']}")
    lines += ["", f"_{result['note']}_"]
    return "\n".join(lines)
