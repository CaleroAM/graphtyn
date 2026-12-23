"""The supervisor starts capture where an agent works and stops only the watchers it started."""
import os
from pathlib import Path

from graphtyn.core import memory_supervisor as sup


def _process(proc: Path, pid: int, comm: str, cwd: Path, argv: list[str] | None = None) -> None:
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "comm").write_text(comm + "\n")
    (entry / "cmdline").write_bytes("\0".join(argv or [comm]).encode() + b"\0")
    os.symlink(cwd, entry / "cwd")


def _watcher_argv(root: Path) -> list[str]:
    return ["python", "-m", "graphtyn.cli", "memory", "sync", "--path", str(root), "--watch", "--consent"]


def _layout(tmp_path):
    home = tmp_path / "home"
    project = home / "work" / "api-service"
    (project / "src" / "deep").mkdir(parents=True)
    other = home / "work" / "notes"
    other.mkdir(parents=True)
    has_store = lambda path: path if path == project else None
    return home, project, other, has_store


def test_agents_are_found_by_process_name_with_their_folder(tmp_path):
    proc = tmp_path / "proc"
    _process(proc, 10, "agy", tmp_path)
    _process(proc, 11, "bash", tmp_path)
    _process(proc, 12, "codex", tmp_path)

    found = sup.running_agents(("agy", "codex"), proc=proc)

    assert sorted((item["pid"], item["agent"]) for item in found) == [(10, "agy"), (12, "codex")]
    assert found[0]["cwd"] == str(tmp_path)


def test_a_subfolder_belongs_to_the_closest_project_and_home_to_none(tmp_path):
    home, project, other, has_store = _layout(tmp_path)

    assert sup.nearest_memory_project(project / "src" / "deep", home=home, has_store=has_store) == project
    assert sup.nearest_memory_project(other, home=home, has_store=has_store) is None
    # Graphtyn keeps a store in the home folder itself; it is not a project.
    assert sup.nearest_memory_project(home, home=home, has_store=lambda path: path) is None
    assert sup.nearest_memory_project(tmp_path, home=home, has_store=lambda path: path) is None


class _Watchers:
    def __init__(self, proc: Path):
        self.proc, self.active, self.started, self.stopped = proc, {}, [], []

    def start(self, root: Path) -> dict:
        pid = 500 + len(self.started)
        _process(self.proc, pid, "python", root, _watcher_argv(root))
        self.active[str(root)] = {"pid": pid}
        self.started.append(root)
        return {"active": True, "pid": pid}

    def stop(self, pid: int) -> bool:
        self.stopped.append(pid)
        self.active = {key: value for key, value in self.active.items() if value["pid"] != pid}
        return True


def _run(watchers, agents, state, now, project_of, apply=True, **extra):
    return sup.reconcile(agents, state, now=now, grace=120, apply=apply, **extra,
                         active_watcher=lambda root: watchers.active.get(str(root)),
                         start_watcher=watchers.start, stop_watcher=watchers.stop,
                         project_of=project_of, proc=watchers.proc)


def test_capture_starts_with_the_agent_and_stops_after_the_grace_period(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    watchers = _Watchers(tmp_path / "proc")
    project_of = lambda cwd: sup.nearest_memory_project(cwd, home=home, has_store=has_store)
    agent = [{"pid": 1, "agent": "agy", "cwd": str(project / "src")}]

    state, report = _run(watchers, agent, {}, 1000, project_of)
    assert watchers.started == [project] and report["started"][0]["pid"] == 500

    state, report = _run(watchers, agent, state, 1015, project_of)
    assert len(watchers.started) == 1 and report["kept"]

    state, report = _run(watchers, [], state, 1100, project_of)
    assert watchers.stopped == [] and report["waiting"][0]["stops_in"] == 35

    state, report = _run(watchers, [], state, 1200, project_of)
    assert watchers.stopped == [500] and state["projects"] == {}


def test_a_watcher_the_supervisor_did_not_start_is_never_stopped(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    watchers = _Watchers(tmp_path / "proc")
    watchers.active[str(project)] = {"pid": 77}
    _process(watchers.proc, 77, "python", project, _watcher_argv(project))
    project_of = lambda cwd: sup.nearest_memory_project(cwd, home=home, has_store=has_store)

    state, _ = _run(watchers, [{"pid": 1, "agent": "codex", "cwd": str(project)}], {}, 0, project_of)
    state, _ = _run(watchers, [], state, 500, project_of)

    assert watchers.started == [] and watchers.stopped == [] and state["projects"] == {}


def test_a_live_watcher_with_a_late_heartbeat_is_not_duplicated(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    watchers = _Watchers(tmp_path / "proc")
    project_of = lambda cwd: sup.nearest_memory_project(cwd, home=home, has_store=has_store)
    agent = [{"pid": 1, "agent": "agy", "cwd": str(project)}]
    state, _ = _run(watchers, agent, {}, 0, project_of)
    watchers.active.clear()  # the store no longer reports it, but the process lives

    state, report = _run(watchers, agent, state, 15, project_of)

    assert len(watchers.started) == 1 and report["kept"][0]["pid"] == 500


def test_a_reused_pid_is_not_killed(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    watchers = _Watchers(tmp_path / "proc")
    _process(watchers.proc, 900, "firefox", home, ["firefox"])
    state = {"projects": {str(project): {"pid": 900, "started_by_supervisor": True, "last_seen": 0}}}

    state, _ = _run(watchers, [], state, 500, lambda cwd: None)

    assert watchers.stopped == [] and state["projects"] == {}


def test_claude_counts_unless_its_hook_already_captures_the_project(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    project_of = lambda cwd: sup.nearest_memory_project(cwd, home=home, has_store=has_store)
    claude = [{"pid": 1, "agent": "claude", "cwd": str(project)}]

    watchers = _Watchers(tmp_path / "proc")
    _run(watchers, claude, {}, 0, project_of)
    assert watchers.started == [project]

    hooked = _Watchers(tmp_path / "proc2")
    _state, report = _run(hooked, claude, {}, 0, project_of,
                          captured_elsewhere=lambda agent, root: agent == "claude")
    assert hooked.started == [] and report["agents"][0]["captured_by"] == "hook"


def test_the_preview_changes_nothing(tmp_path):
    home, project, _other, has_store = _layout(tmp_path)
    watchers = _Watchers(tmp_path / "proc")
    project_of = lambda cwd: sup.nearest_memory_project(cwd, home=home, has_store=has_store)

    _state, report = _run(watchers, [{"pid": 1, "agent": "agy", "cwd": str(project)}], {}, 0, project_of,
                          apply=False)

    assert watchers.started == [] and report["started"] == [{"project": str(project), "planned": True}]


def test_systemd_is_used_only_inside_a_systemd_service(monkeypatch, tmp_path):
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    assert sup.launch_under_systemd(tmp_path, 30, lambda root: None) is None

    calls = []
    monkeypatch.setenv("INVOCATION_ID", "abc")
    monkeypatch.setattr(sup.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(sup.subprocess, "run",
                        lambda command, **kwargs: calls.append(command) or type("R", (), {"returncode": 0})())
    result = sup.launch_under_systemd(tmp_path, 30, lambda root: {"pid": 42})

    assert result["active"] and result["pid"] == 42 and result["unit"].startswith("graphtyn-capture-")
    assert calls[0][:3] == ["/usr/bin/systemd-run", "--user", "--collect"]
    assert calls[0][calls[0].index("--path") + 1] == str(tmp_path)


def test_the_project_of_a_folder_inside_a_folder_of_projects(tmp_path):
    root = tmp_path / "projects"
    (root / "group" / "app" / ".git").mkdir(parents=True)
    (root / "group" / "app" / "src").mkdir()
    (root / "plain" / "docs").mkdir(parents=True)
    (root / "repo" / ".git").mkdir(parents=True)
    (root / "repo" / "worktrees" / "wt").mkdir(parents=True)
    (root / "repo" / "worktrees" / "wt" / ".git").write_text("gitdir: elsewhere")

    assert sup.project_root_under(root, root / "group" / "app" / "src") == (root / "group" / "app").resolve()
    assert sup.project_root_under(root, root / "plain" / "docs") == (root / "plain").resolve()
    assert sup.project_root_under(root, root / "repo" / "worktrees" / "wt") == (root / "repo").resolve()
    assert sup.project_root_under(root, root) is None
    assert sup.project_root_under(root, tmp_path) is None


def test_a_new_project_is_registered_once_and_open_to_every_agent(tmp_path, monkeypatch):
    import json
    from graphtyn.core.shared_memory import existing_store_db

    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "projects" / "vendor"
    project.mkdir(parents=True)

    sup.register_memory_project(project.resolve())
    sup.register_memory_project(project.resolve())

    rows = json.loads((tmp_path / "state" / "registered_projects.json").read_text(encoding="utf-8"))
    assert rows == [{"id": "vendor", "name": "vendor", "path": str(project.resolve()), "mode": "single_folder",
                     "space_type": "project", "agent_ids": []}]
    assert existing_store_db(project) is not None


def test_the_preview_only_plans_registration(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    root = tmp_path / "projects"
    (root / "vendor" / "docs").mkdir(parents=True)
    monkeypatch.setattr(sup, "running_agents", lambda names: [{"pid": 1, "agent": "agy", "cwd": str(root / "vendor" / "docs")}])
    monkeypatch.setattr(sup, "nearest_memory_project", lambda cwd, **kw: None)
    started = []

    report = sup.supervise(apply=False, grace=120, agents=("agy",), interval=30,
                           start_watcher=lambda root, interval: started.append(root) or {"active": True},
                           active_watcher=lambda root: None, register_under=(str(root),))

    assert report["registered"] == [{"project": str((root / "vendor").resolve()), "planned": True}]
    assert report["started"] == [{"project": str((root / "vendor").resolve()), "planned": True}]
    assert started == [] and not (tmp_path / "state" / "registered_projects.json").exists()
