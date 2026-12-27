"""HTTP MCP tools that name a registered project instead of the server's own workspace.

OpenClaw agents run from their own workspace, so they reach a project by its registered name, ID or
path. ``memory_project_context`` reads its shared memory; ``memory_project_note`` lets an agent leave
a decision, handoff, outcome or correction there, signed with the agent the token belongs to, so the
agents that work in the project folder find it with the rest of the project's history.
"""
from __future__ import annotations

import time
from typing import Any

NOTE_KINDS = ("decision", "handoff", "outcome", "correction")
NOTE_STATUSES = ("proposed", "observed")

PROJECT_NOTE_TOOL = {
    "name": "memory_project_note",
    "description": (
        "Guarda en la memoria compartida de un proyecto registrado una decisión, entrega (handoff), "
        "resultado o corrección, firmada por tu agente, para que los demás agentes del proyecto la vean. "
        "Úsalo solo para lo que el proyecto debe recordar; no copies conversaciones. status=proposed "
        "para planes o propuestas, observed para algo que ya ocurrió. Nunca incluyas secretos."),
    "inputSchema": {"type": "object", "properties": {
        "project": {"type": "string", "description": "Nombre, ID estable, alias exacto o ruta registrada."},
        "kind": {"type": "string", "enum": list(NOTE_KINDS)},
        "title": {"type": "string", "description": "Una línea que resuma la nota."},
        "content": {"type": "string", "description": "La nota, con su fuente (persona, mensaje o archivo)."},
        "status": {"type": "string", "enum": list(NOTE_STATUSES)},
        "files": {"type": "array", "items": {"type": "string"},
                  "description": "Archivos del proyecto que la nota cita, relativos a su carpeta."},
        "requester_agent": {"type": "string"},
    }, "required": ["project", "kind", "title", "content", "requester_agent"]},
}


def _resolve(args: dict, authorization: str | None, required: str) -> tuple[dict | None, str, dict | None]:
    """The registered project and requesting agent, or the error to return."""
    from . import main as api
    from ..core.openclaw_project_routing import readable_projects, resolve_registered_project

    resolution = resolve_registered_project(str(args.get("project") or ""), home=api._index_store())
    if resolution["status"] != "matched":
        return None, "", {
            "ok": False, "status": resolution["status"], "candidates": resolution.get("candidates", []),
            "available_projects": readable_projects(
                (api._memory_principal(authorization) or {}).get("projects"), home=api._index_store()),
            "error": ("El proyecto no está registrado o el nombre no coincide exactamente"
                      if resolution["status"] == "unresolved" else
                      "Hay varios proyectos con ese nombre; especifica su ID o ruta"),
        }
    target = resolution["project"]
    principal = api._memory_principal(authorization) or {}
    requester = str(args.get("requester_agent") or principal.get("agent_id") or "").strip().casefold()
    if not requester:
        raise ValueError("requester_agent es obligatorio para atribuir la consulta")
    denied = api._agent_scope_denial(authorization, requester)
    if not denied:
        _, denied = api._require_role(authorization, required, target["path"])
    if denied:
        return None, requester, {"ok": False, "error": denied.body.decode("utf-8", "replace")}
    return target, requester, None


def _context(api: Any, target: dict, requester: str, args: dict) -> tuple[bool, dict]:
    ok, context = api._bounded_memory_call(
        lambda: api.SharedMemoryStore(target["path"]).context(
            str(args.get("query") or ""), requester_agent=requester,
            token_budget=max(300, min(3000, int(args.get("token_budget") or 1800))),
            limit=max(1, min(50, int(args.get("limit") or 8))),
            mode=str(args.get("mode") or "continuity"),
            activity_limit=max(0, min(10, int(
                args.get("activity_limit") if args.get("activity_limit") is not None else 3))),
            agent_ids=api._memory_space_agent_ids(target["path"]),
        ),
        operation_id=args.get("operation_id"),
    )
    return ok, context if not ok else {"ok": True, "project": {"id": target["id"], "name": target["name"]},
                                       "requester_agent": requester, "context": context}


def write_note(path: str, agent_id: str, args: dict) -> dict[str, Any]:
    """Append the note as a message and a memory of the agent's notes session in that project."""
    from ..core.shared_memory import SharedMemoryStore

    kind = str(args.get("kind") or "")
    status = str(args.get("status") or "proposed")
    if kind not in NOTE_KINDS or status not in NOTE_STATUSES:
        raise ValueError(f"kind debe ser uno de {', '.join(NOTE_KINDS)} y status uno de {', '.join(NOTE_STATUSES)}")
    title = " ".join(str(args.get("title") or "").split())[:200]
    content = str(args.get("content") or "").strip()[:8000]
    if not title or not content:
        raise ValueError("title y content son obligatorios")
    files = [str(item) for item in (args.get("files") or []) if str(item).strip()][:20]
    store = SharedMemoryStore(path)
    session = store.ensure_external_session(agent_id, f"project-notes:{agent_id}", f"Notas de {agent_id}",
                                            consent=True, reopen_closed=True)
    message = store.append_message(session["id"], "assistant", f"{title}\n\n{content}", event_type="project_note",
                                   metadata={"provider": agent_id.split("/", 1)[0], "occurred_at": time.time(),
                                             "capture_mode": "project_note", "note_kind": kind})
    memory = store.checkpoint(session["id"], kind, title, content, scope="project", status=status, files=files,
                              metadata={"source_message_ids": [message["id"]], "written_by": "memory_project_note"})
    return {"memory_id": memory["id"], "message_id": message["id"], "kind": kind, "status": status,
            "redacted": bool(message.get("redactions"))}


def project_tool(req_id: Any, name: str, args: dict, authorization: str | None):
    """Run ``memory_project_context`` or ``memory_project_note`` for an HTTP MCP request."""
    from . import main as api

    note = name == "memory_project_note"
    try:
        # A token bound to an agent may sign notes in the projects it reads; any other
        # token needs the writer role, since it could sign for any agent.
        bound = bool((api._memory_principal(authorization) or {}).get("agent_id"))
        target, requester, failure = _resolve(args, authorization, "writer" if note and not bound else "reader")
        if failure:
            return api._mcp_tool_response(req_id, failure, is_error=True)
        if not note:
            ok, data = _context(api, target, requester, args)
            return api._mcp_tool_response(req_id, data, is_error=not ok)
        from ..core.openclaw_integration import assert_agent_memory_enabled
        assert_agent_memory_enabled(target["path"], requester)
        ok, written = api._bounded_memory_call(lambda: write_note(target["path"], requester, args),
                                               write=True, operation_id=args.get("operation_id"))
        data = written if not ok else {"ok": True, "project": {"id": target["id"], "name": target["name"]},
                                       "agent_id": requester, **written}
        return api._mcp_tool_response(req_id, data, is_error=not ok)
    except (KeyError, ValueError, PermissionError, TypeError) as exc:
        return api._mcp_tool_response(req_id, {"ok": False, "error": str(exc), "tool": name}, is_error=True)


PROJECT_ARGUMENT = {"type": "string", "description": "Nombre, ID o alias exacto de un proyecto registrado; alternativa a path."}


def graph_root(args: dict, authorization: str | None, scoped: bool, default: str):
    """The project a graph tool runs on, or the JSON-RPC error to return instead.

    ``project`` names a registered project; otherwise ``path`` or the server's workspace is used.
    A per-agent or scoped token only reaches the projects it may read: graph tools are read-only,
    but without this check a token could index and read any folder on the host.
    """
    from pathlib import Path

    from . import main as api
    from ..core.openclaw_project_routing import readable_projects, resolve_registered_project

    req_id = args.get("_request_id")
    if str(args.get("project") or "").strip():
        resolution = resolve_registered_project(str(args["project"]), home=api._index_store())
        if resolution["status"] != "matched":
            data = {"ok": False, "status": resolution["status"], "candidates": resolution.get("candidates", []),
                    "available_projects": readable_projects(
                        (api._memory_principal(authorization) or {}).get("projects"), home=api._index_store()),
                    "error": "El proyecto no está registrado o el nombre no es único"}
            return None, api._mcp_tool_response(req_id, data, is_error=True)
        root = Path(resolution["project"]["path"]).resolve()
    else:
        root = Path(args.get("path") or default).resolve()
    if not root.is_dir():
        return None, api._mcp_protocol_error(req_id, -32602, "Ruta de proyecto inválida")
    if scoped:
        _, denied = api._require_role(authorization, "reader", str(root))
        if denied:
            body = denied.body.decode("utf-8", "replace")
            return None, api._mcp_tool_response(req_id, {"ok": False, "error": body}, is_error=True)
    return root, None
