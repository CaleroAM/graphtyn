"""Which discovered sessions belong to a project: one rule for the preview and for the import."""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterator

from .project_hints import ProjectHints, is_path_hint
from .secret_redaction import redact_secrets


@contextlib.contextmanager
def identity_registry(factory: Any, *, read_only: bool) -> Iterator[Any]:
    """The project identity registry; read-only callers register into a throwaway copy."""
    registry = factory()
    if not read_only:
        yield registry
        return
    with tempfile.TemporaryDirectory(prefix="graphtyn-identities-") as folder:
        copy = Path(folder) / registry.path.name
        if registry.path.is_file():
            shutil.copyfile(registry.path, copy)
        yield factory(copy)


def route_sessions(sessions: list[dict[str, Any]], *, project: dict[str, Any], policy: dict[str, Any],
                   agent_ids: list[str] | None, hints: ProjectHints, brain_disabled: str,
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split sessions into selected, ambiguous (left pending) and excluded."""
    from .history_import import _agent_id_matches as agent_id_matches
    selected, ambiguous, excluded = [], [], []
    authorized_agents = sorted({str(value).strip().casefold() for value in (agent_ids or [])
                                if str(value).strip()})
    for raw in sessions:
        raw_agent = str(raw.get("agent_id") or "").strip().casefold()
        if brain_disabled:
            excluded.append({"session": raw.get("external_session_id"),
                             "agent_id": raw.get("agent_id"),
                             "reason": brain_disabled})
            continue
        if (policy["restricted"] and not authorized_agents) or (
                authorized_agents and not any(agent_id_matches(owner, raw_agent) for owner in authorized_agents)):
            excluded.append({"session": raw.get("external_session_id"), "agent_id": raw.get("agent_id"),
                             "expected_agent_ids": authorized_agents,
                             "reason": "identidad de agente fuera del espacio de memoria"})
            continue
        workspace_hint = str(raw.get("workspace") or "").strip()
        if workspace_hint:
            # A filesystem path is strong project evidence only when it points
            # to a registered path. Matching just Path.name can silently mix
            # separate checkouts that happen to share a folder name.
            if is_path_hint(workspace_hint):
                matched = hints.path_owner(workspace_hint)
                if not matched or matched["id"] != project["id"]:
                    windows_hint = PureWindowsPath(workspace_hint)
                    suggested = windows_hint.name if windows_hint.is_absolute() else PurePosixPath(workspace_hint).name
                    ambiguous.append({"session": raw.get("external_session_id"), "workspace": workspace_hint,
                                      "suggested_project": (matched or {}).get("canonical_name") or suggested,
                                      "reason": "ruta de proyecto no coincide exactamente"})
                    continue
            else:
                hinted = hints.named(workspace_hint)
                if hinted and hinted["id"] != project["id"]:
                    ambiguous.append({"session": raw.get("external_session_id"), "workspace": workspace_hint,
                                      "suggested_project": hinted["canonical_name"]})
                    continue
                if not hinted:
                    current_names = {project["canonical_name"].casefold(),
                                     *(a.casefold() for a in project.get("aliases", []))}
                    if workspace_hint.casefold() not in current_names:
                        ambiguous.append({"session": raw.get("external_session_id"), "workspace": workspace_hint,
                                          "suggested_project": workspace_hint, "reason": "proyecto no registrado"})
                        continue
        if not workspace_hint and not raw.get("explicit_project_selection"):
            ambiguous.append({"session": raw.get("external_session_id"), "reason": "sin metadatos de proyecto ni selección explícita"})
            continue
        selected.append(raw)
    return selected, ambiguous, excluded


def _pending_groups(ambiguous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], int] = {}
    for row in ambiguous:
        key = (str(row.get("workspace") or ""), str(row.get("reason") or "pertenece a otro proyecto"))
        groups[key] = groups.get(key, 0) + 1
    return [{"workspace": workspace or None, "reason": reason, "sessions": count}
            for (workspace, reason), count in sorted(groups.items(), key=lambda pair: (-pair[1], pair[0]))]


def bootstrap_preview(discovered: dict[str, Any], routed: dict[str, Any]) -> dict[str, Any]:
    """What ``memory bootstrap --apply`` would import, without conversation text or credentials."""
    sessions = [{**{key: value for key, value in row.items() if key != "messages"},
                 "task": redact_secrets(str(row.get("task") or ""))[0]} for row in routed["sessions"]]
    excluded = [*discovered["excluded"], *routed["excluded"]]
    message = ("Revise el plan y repita con --apply --consent" if sessions else
               "Ninguna sesión descubierta pertenece a este proyecto; revise pending")
    return {"ok": discovered["ok"], "dry_run": True,
            "project": {key: routed["project"].get(key) for key in ("id", "canonical_name")},
            "sessions": sessions, "pending": _pending_groups(routed["ambiguous"]), "excluded": excluded,
            "errors": discovered["errors"], "warnings": discovered["warnings"],
            "discovered_count": discovered["count"], "count": len(sessions),
            "pending_count": len(routed["ambiguous"]), "excluded_count": len(excluded), "message": message}
