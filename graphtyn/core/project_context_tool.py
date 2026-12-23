"""Project-scoped memory for MCP clients that are not bound to one project.

``memory_project_context`` names its project, so an agent registered once for every project (or an
OpenClaw agent, which has no project folder) can read any registered project's shared memory. A
client started in the home folder has no project at all; project-bound tools refuse instead of
indexing the whole home or reading a store that belongs to no project.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .memory_scope import expand_agent_aliases, resolve_memory_scope
from .openclaw_project_routing import readable_projects, resolve_registered_project
from .shared_memory import SharedMemoryStore

# Memory tools that name their project or agent themselves and work without a startup project.
_PROJECT_FREE_MEMORY_TOOLS = {"memory_project_context", "memory_operation_status",
                              "memory_agent_context", "memory_agent_status"}


def personal_folder_refusal(workspace: Path, name: str, args: dict[str, Any], *,
                            home: Path) -> dict[str, Any] | None:
    """The answer to a project-bound tool called on a server started in the home folder, else None."""
    try:
        personal = workspace.resolve() == Path.home().resolve()
    except (OSError, RuntimeError):
        return None
    graph_call = name.startswith("graph_") and name != "graph_register_project" and not args.get("path")
    memory_call = name.startswith("memory_") and name not in _PROJECT_FREE_MEMORY_TOOLS
    if not personal or not (graph_call or memory_call):
        return None
    return {"ok": False, "code": "no_project",
            "error": ("Este servidor se abrió en la carpeta personal, que no es un proyecto. "
                      "Pasa path con la ruta del proyecto en las herramientas graph_*, o usa "
                      "memory_project_context con el nombre del proyecto."),
            "available_projects": readable_projects(None, home=home)}


def project_context_tool(args: dict[str, Any], *, home: Path) -> dict[str, Any]:
    """Shared memory of a registered project chosen by exact name, ID or path."""
    resolution = resolve_registered_project(str(args.get("project") or ""), home=home)
    if resolution["status"] != "matched":
        return {"ok": False, "status": resolution["status"],
                "candidates": resolution.get("candidates", []),
                "available_projects": readable_projects(None, home=home),
                "error": ("El proyecto no está registrado o el nombre no coincide exactamente"
                          if resolution["status"] == "unresolved" else
                          "Hay varios proyectos con ese nombre; especifica su ID o ruta")}
    target = resolution["project"]
    requester = str(args.get("requester_agent") or "").strip().casefold()
    if not requester:
        return {"ok": False, "error": "requester_agent es obligatorio"}
    target_path = Path(target["path"]).resolve()
    project_scope = resolve_memory_scope(target_path)
    owners = expand_agent_aliases(project_scope["agent_ids"])
    if project_scope["restricted"] and not (expand_agent_aliases(requester) & owners):
        return {"ok": False, "error": "el agente no está autorizado para este proyecto"}
    context = SharedMemoryStore(target_path).context(
        str(args.get("query") or ""), requester_agent=requester,
        token_budget=max(300, min(3000, int(args.get("token_budget") or 1800))),
        limit=max(1, min(50, int(args.get("limit") or 8))),
        mode=str(args.get("mode") or "continuity"),
        include_graph=False,
        activity_limit=max(0, min(10, int(args.get("activity_limit")
            if args.get("activity_limit") is not None else 3))),
        agent_ids=project_scope["agent_ids"] if project_scope["restricted"] else [])
    return {"ok": True, "project": {"id": target["id"], "name": target["name"], "path": str(target_path)},
            "requester_agent": requester, "context": context}
