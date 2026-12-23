"""Starts project capture while a coding agent works in it and stops it when nobody does.

``graphtyn memory supervise`` is meant to run every few seconds from a timer. Each run finds the
coding agents that are running, maps the folder each one works in to the nearest project with a
Graphtyn memory store (a store exists only for projects whose memory was enabled), starts one
``memory sync --watch`` per such project and stops the watchers it started once their project has
had no agent for ``grace`` seconds. Claude Code is skipped in projects where its capture hook is
enabled, so the same turns do not arrive twice. The grace period lets the watcher capture the last turns and
avoids restarting it when an agent is merely reopened. Watchers started by anything else are never
stopped. Agent detection reads ``/proc``, so it only works on Linux.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .shared_memory import existing_store_db
from .storage import atomic_write_json, data_home

# Process names of the coding agents whose histories Graphtyn imports.
DEFAULT_AGENTS = ("agy", "codex", "opencode", "claude")


def state_file() -> Path:
    return data_home() / "memory-supervisor.json"


def _process_name(entry: Path) -> str:
    try:
        name = (entry / "comm").read_text(encoding="utf-8").strip()
        argv0 = (entry / "cmdline").read_bytes().split(b"\0", 1)[0].decode("utf-8", "replace")
    except OSError:
        return ""
    # comm is cut at 15 characters; argv[0] keeps the full name of wrapped launchers.
    return Path(argv0).name if argv0 and len(name) >= 15 else name


def running_agents(names: tuple[str, ...] = DEFAULT_AGENTS, proc: Path = Path("/proc")) -> list[dict[str, Any]]:
    """Running processes named like a coding agent, with the folder each one works in."""
    wanted = set(names)
    found = []
    for entry in proc.iterdir() if proc.is_dir() else ():
        if not entry.name.isdigit():
            continue
        name = _process_name(entry)
        if name not in wanted:
            continue
        try:
            cwd = os.readlink(entry / "cwd")
        except OSError:  # gone, or another user's process
            continue
        found.append({"pid": int(entry.name), "agent": name, "cwd": cwd})
    return found


def nearest_memory_project(folder: str | Path, *, home: Path | None = None,
                           has_store: Callable[[Path], Any] = existing_store_db) -> Path | None:
    """The folder itself or its closest parent with a memory store, below the home folder.

    The home folder is excluded on purpose: Graphtyn keeps its own data there, and an agent opened
    in ``~`` does not work on any project.
    """
    home = (home or Path.home()).resolve()
    current = Path(folder).resolve()
    if current == home or home not in current.parents:
        return None
    while current != home:
        if has_store(current) is not None:
            return current
        current = current.parent
    return None


def project_root_under(root: str | Path, folder: str | Path) -> Path | None:
    """The project a folder belongs to inside a folder of projects, or None outside it.

    It is the shallowest folder with a ``.git`` between the two, so a worktree or a subfolder maps
    to its repository and grouping folders without one are skipped; failing that, the direct child
    of ``root``.
    """
    root, folder = Path(root).expanduser().resolve(), Path(folder).resolve()
    if root not in folder.parents:
        return None
    chain = [folder, *folder.parents]
    below = list(reversed(chain[:chain.index(root)]))  # root's child first, folder last
    return next((path for path in below if (path / ".git").exists()), below[0])


def register_memory_project(project: Path) -> None:
    """Register a folder as a shared project, open to every agent, and create its store."""
    from .shared_memory import SharedMemoryStore
    registry = data_home() / "registered_projects.json"
    try:
        rows = json.loads(registry.read_text(encoding="utf-8"))
    except FileNotFoundError:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("registered_projects.json must contain a list")
    if not any(isinstance(row, dict) and row.get("path")
               and Path(str(row["path"])).expanduser().resolve() == project for row in rows):
        rows.append({"id": project.name, "name": project.name, "path": str(project),
                     "mode": "single_folder", "space_type": "project", "agent_ids": []})
        atomic_write_json(registry, rows)
    SharedMemoryStore(project).status()


def _is_our_watcher(pid: int, root: str, proc: Path) -> bool:
    """True only for a live ``memory sync --watch`` of this exact project, so a reused pid is never killed."""
    try:
        argv = (proc / str(pid) / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
    except OSError:
        return False
    return "sync" in argv and "--watch" in argv and "--path" in argv and root in argv


def reconcile(agents: list[dict[str, Any]], state: dict[str, Any], *, now: float, grace: float,
              apply: bool, active_watcher: Callable[[Path], dict | None],
              start_watcher: Callable[[Path], dict], stop_watcher: Callable[[int], bool],
              project_of: Callable[[str], Path | None] = nearest_memory_project,
              captured_elsewhere: Callable[[str, Path], bool] = lambda agent, project: False,
              proc: Path = Path("/proc")) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decide (and with ``apply`` perform) which project watchers to start and stop."""
    projects: dict[str, dict[str, Any]] = {key: dict(value) for key, value in (state.get("projects") or {}).items()}
    report: dict[str, Any] = {"agents": [], "started": [], "kept": [], "stopped": [], "waiting": [], "errors": []}
    busy: dict[str, list[str]] = {}
    for agent in agents:
        project = project_of(agent["cwd"])
        handled = bool(project) and captured_elsewhere(agent["agent"], project)
        report["agents"].append({**agent, "project": str(project) if project else None,
                                 **({"captured_by": "hook"} if handled else {})})
        if project and not handled:
            busy.setdefault(str(project), []).append(agent["agent"])

    for root, names in busy.items():
        entry = projects.setdefault(root, {"started_by_supervisor": False, "pid": None})
        entry.update(last_seen=now, agents=sorted(set(names)))
        current = active_watcher(Path(root))
        if not current and entry["started_by_supervisor"] and entry.get("pid") and \
                _is_our_watcher(int(entry["pid"]), root, proc):
            current = {"pid": entry["pid"]}  # alive, only its heartbeat is late
        if current:
            report["kept"].append({"project": root, "pid": current.get("pid"),
                                   "started_by_supervisor": entry["started_by_supervisor"]})
            continue
        if not apply:
            report["started"].append({"project": root, "planned": True})
            continue
        result = start_watcher(Path(root))
        if result.get("active"):
            entry.update(pid=result.get("pid"), started_by_supervisor=True, started_at=now)
            report["started"].append({"project": root, "pid": result.get("pid")})
        else:
            report["errors"].append({"project": root, "error": result.get("error") or "watcher not started",
                                     "log": result.get("log")})

    for root in [key for key in projects if key not in busy]:
        entry = projects[root]
        idle = now - float(entry.get("last_seen") or 0)
        if idle < grace:
            report["waiting"].append({"project": root, "idle_seconds": round(idle), "stops_in": round(grace - idle)})
            continue
        pid = entry.get("pid")
        if entry.get("started_by_supervisor") and pid and _is_our_watcher(int(pid), root, proc):
            if not apply:
                report["stopped"].append({"project": root, "pid": pid, "planned": True})
                continue
            if not stop_watcher(int(pid)):
                report["errors"].append({"project": root, "error": f"could not stop watcher {pid}"})
                continue
            report["stopped"].append({"project": root, "pid": pid})
        if apply:
            projects.pop(root)
    return {"version": 1, "projects": projects}, report


def _hook_captures(agent: str, project: Path) -> bool:
    """A project with the Claude Code hook enabled already captures Claude's turns on its own."""
    if agent != "claude":
        return False
    from .claude_capture import capture_enabled
    return capture_enabled(project)


def _terminate(pid: int) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)  # the watcher records "stopped" in its store and exits
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def launch_under_systemd(root: Path, interval: float,
                         active_watcher: Callable[[Path], dict | None]) -> dict[str, Any] | None:
    """Start the watcher as its own user unit; None when not running under systemd.

    A process started from a oneshot service dies with it, because systemd stops the whole cgroup
    when the service ends.
    """
    runner = shutil.which("systemd-run")
    if not runner or not os.environ.get("INVOCATION_ID"):
        return None
    digest = hashlib.sha256(str(root).encode()).hexdigest()[:10]
    slug = "".join(ch if ch.isalnum() else "-" for ch in root.name.lower())[:30].strip("-") or "project"
    unit = f"graphtyn-capture-{slug}-{digest}"
    command = [runner, "--user", "--collect", f"--unit={unit}", f"--working-directory={root}",
               "--property=Nice=10"]
    if os.environ.get("GRAPHTYN_HOME"):
        command.append(f"--setenv=GRAPHTYN_HOME={os.environ['GRAPHTYN_HOME']}")
    command += ["--", sys.executable, "-m", "graphtyn.cli", "memory", "sync", "--path", str(root),
                "--watch", "--interval", str(max(1.0, float(interval))), "--consent"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"active": False, "error": str(exc)}
    if done.returncode != 0:
        return {"active": False, "error": (done.stderr or done.stdout).strip()[-500:], "unit": unit}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        watcher = active_watcher(root)
        if watcher:
            return {"active": True, "pid": watcher.get("pid"), "unit": unit}
        time.sleep(0.2)
    return {"active": False, "error": "the watcher did not report a heartbeat", "unit": unit}


def _new_projects(agents: list[dict[str, Any]], roots: tuple[str, ...]) -> dict[str, Path]:
    """Agent folders inside a folder of projects whose project has no memory yet."""
    found = {}
    for agent in agents:
        if nearest_memory_project(agent["cwd"]) is not None:
            continue
        project = next((p for p in (project_root_under(root, agent["cwd"]) for root in roots) if p), None)
        if project is not None:
            found[agent["cwd"]] = project
    return found


def supervise(*, apply: bool, grace: float, agents: tuple[str, ...], interval: float,
              start_watcher: Callable[[Path, float], dict],
              active_watcher: Callable[[Path], dict | None],
              register_under: tuple[str, ...] = ()) -> dict[str, Any]:
    """One supervisor pass; the state file only changes with ``apply``.

    With ``register_under``, a project inside one of those folders gets its memory turned on the
    first time an agent works in it; its first capture cycle then imports the earlier
    conversations held in that folder.
    """
    if not Path("/proc").is_dir():
        return {"ok": False, "error": "agent detection needs /proc (Linux)"}
    found = running_agents(agents)
    new = _new_projects(found, register_under)
    registered, register_errors = [], []
    for project in sorted(set(new.values())):
        if not apply:
            registered.append({"project": str(project), "planned": True})
            continue
        try:
            register_memory_project(project)
            registered.append({"project": str(project)})
        except (OSError, ValueError) as exc:
            register_errors.append({"project": str(project), "error": f"could not register: {exc}"})
    planned = {cwd: project for cwd, project in new.items() if not apply}
    path = state_file()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    new_state, report = reconcile(
        found, state, now=time.time(), grace=grace, apply=apply,
        project_of=lambda cwd: planned.get(cwd) or nearest_memory_project(cwd),
        active_watcher=active_watcher, captured_elsewhere=_hook_captures,
        start_watcher=lambda root: (launch_under_systemd(root, interval, active_watcher)
                                    or start_watcher(root, interval)),
        stop_watcher=_terminate)
    if apply:
        atomic_write_json(path, new_state)
    report["errors"] = register_errors + report["errors"]
    return {"ok": not report["errors"], "apply": apply, "grace_seconds": grace,
            "registered": registered, **report}
