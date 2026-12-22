"""A subproject keeps its own memory: one store, one source owner, one identity."""
import json
import subprocess
from pathlib import Path

import pytest

from graphtyn.core import shared_memory as memory_store_module
from graphtyn.core.history_import import (
    ProjectIdentityRegistry, SourceOwnerConflict, configured_sources, import_histories, save_source,
)
from graphtyn.core.project_hints import ProjectHints
from graphtyn.core.project_integrations import ensure_project_identity
from graphtyn.core.shared_memory import SharedMemoryStore, _resolve_store_path


def _checkout(path: Path, remote: str = "https://example.test/team/root.git") -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", remote], check=True)
    return path


# 1. Store resolution does not depend on GRAPHTYN_HOME being set.

def test_existing_workspace_store_wins_with_or_without_graphtyn_home(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.delenv("GRAPHTYN_HOME", raising=False)
    monkeypatch.setattr(memory_store_module, "data_home", lambda: tmp_path / "home")
    local = SharedMemoryStore(project)
    assert local.db_path == project / ".graphtyn" / "memory-v2.db"

    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    service = SharedMemoryStore(project)

    assert service.db_path == local.db_path
    assert not list((tmp_path / "home").glob("*/memory-v2.db"))


def test_graphtyn_home_still_decides_where_a_new_store_is_created(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    monkeypatch.setenv("GRAPHTYN_HOME", str(home))

    created = _resolve_store_path(project, create=True)
    monkeypatch.delenv("GRAPHTYN_HOME")
    monkeypatch.setattr(memory_store_module, "data_home", lambda: home)

    assert created.is_relative_to(home)
    SharedMemoryStore(project, db_path=created)
    assert _resolve_store_path(project, create=True) == created


def test_read_only_workspace_store_is_ignored_under_graphtyn_home(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    local = project / ".graphtyn" / "memory-v2.db"
    SharedMemoryStore(project, db_path=local)
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(memory_store_module, "_writable_store", lambda path: False)

    assert _resolve_store_path(project, create=False).is_relative_to(tmp_path / "home")


# 2. A saved source keeps its owner unless the move is explicit.

def test_saving_an_owned_source_for_another_project_is_refused(tmp_path):
    config = tmp_path / "sources.json"
    brain = tmp_path / "brain"
    save_source("antigravity", str(brain), label="setup discovery", path=config)
    before = config.read_text(encoding="utf-8")

    with pytest.raises(SourceOwnerConflict) as conflict:
        save_source("antigravity", str(brain), project_path=tmp_path / "story", path=config)

    assert conflict.value.previous == {}
    assert conflict.value.requested == {"project_path": str((tmp_path / "story").resolve())}
    assert config.read_text(encoding="utf-8") == before


def test_move_reassigns_a_source_and_same_owner_updates_in_place(tmp_path):
    config = tmp_path / "sources.json"
    brain, story = tmp_path / "brain", tmp_path / "story"
    save_source("antigravity", str(brain), project_path=story, capture_from=5.0, path=config)
    save_source("antigravity", str(brain), project_path=story, label="renamed", path=config)
    with pytest.raises(SourceOwnerConflict):
        save_source("antigravity", str(brain), label="setup discovery", path=config)

    moved = save_source("antigravity", str(brain), project_path=tmp_path / "other", move=True, path=config)

    assert [row["label"] for row in configured_sources(config)] == [""]
    assert moved["project_path"] == str((tmp_path / "other").resolve())
    assert moved["capture_from"] == 5.0


def test_setup_discovery_keeps_the_owner_of_a_configured_source(tmp_path, monkeypatch):
    from graphtyn.core import deployment

    brain = tmp_path / "brain"
    save_source("antigravity", str(brain), project_path=tmp_path / "story")

    kept = deployment._save_discovered_source({"provider": "antigravity", "source": str(brain)})

    assert kept["kept_owner"] is True
    assert configured_sources()[0]["project_path"] == str((tmp_path / "story").resolve())


def test_cli_reports_the_owner_and_sessions_before_moving_a_source(tmp_path, monkeypatch, capsys):
    from graphtyn import cli

    brain = tmp_path / "brain"
    brain.mkdir()
    save_source("antigravity", str(brain), label="setup discovery")
    monkeypatch.setattr("sys.argv", ["graphtyn", "memory", "sources", "add", "--provider", "antigravity",
                                     "--source", str(brain), "--workspace", str(tmp_path / "story")])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    result = json.loads(capsys.readouterr().out)

    assert exit_info.value.code == 1
    assert result["code"] == "source_owner_conflict"
    assert result["previous_owner"] == {} and result["sessions_affected"] == 0
    assert "project_path" not in configured_sources()[0]


# 3. A subfolder of a registered repository is its own project.

def test_registering_a_subfolder_keeps_the_root_identity_unchanged(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    story = root / "data" / "workspace" / "story"
    story.mkdir(parents=True)
    registry = ProjectIdentityRegistry()
    parent = registry.register(root)
    before = json.loads(json.dumps(parent))

    sub = registry.register(story)

    stored_root = next(item for item in registry.list() if item["id"] == parent["id"])
    assert sub["id"] != parent["id"]
    assert sub["parent"] == parent["id"] and sub["separate"] is True
    assert sub["paths"] == [str(story)]
    assert stored_root["paths"] == before["paths"] and stored_root["aliases"] == before["aliases"]
    assert registry.register(story)["id"] == sub["id"]


def test_root_registered_after_its_subfolder_gets_its_own_identity(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    story = root / "story"
    story.mkdir()
    registry = ProjectIdentityRegistry()
    sub = registry.register(story)

    parent = registry.register(root)

    assert parent["id"] != sub["id"]
    assert next(item for item in registry.list() if item["id"] == sub["id"])["paths"] == [str(story)]


def test_clones_of_the_same_remote_still_share_one_identity(tmp_path):
    first = _checkout(tmp_path / "laptop" / "repo")
    second = _checkout(tmp_path / "server" / "repo")
    registry = ProjectIdentityRegistry()

    assert registry.register(first)["id"] == registry.register(second)["id"]


def test_separate_splits_a_subfolder_that_an_older_version_merged(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    story = root / "story"
    story.mkdir()
    registry = ProjectIdentityRegistry()
    parent = registry.register(root)
    data = json.loads(registry.path.read_text(encoding="utf-8"))
    merged = next(item for item in data["projects"] if item["id"] == parent["id"])
    merged["paths"].append(str(story))
    merged["aliases"] += ["story", str(story)]
    registry.path.write_text(json.dumps(data), encoding="utf-8")
    (story / ".graphtyn").mkdir()
    (story / ".graphtyn" / "graphtyn.json").write_text(json.dumps(
        {"version": 1, "name": "story", "project_id": parent["id"]}), encoding="utf-8")
    assert registry.nested()[0]["path"] == str(story)

    identity = ensure_project_identity(story, separate=True)

    root_item = next(item for item in registry.list() if item["id"] == parent["id"])
    metadata = json.loads((story / ".graphtyn" / "graphtyn.json").read_text(encoding="utf-8"))
    assert identity["detached_from"] == parent["id"] and identity["id"] != parent["id"]
    assert identity["canonical_name"] == "story" and identity["parent"] == parent["id"]
    assert root_item["paths"] == [str(root)] and root_item["aliases"] == ["openclaw"]
    assert metadata["project_id"] == identity["id"]
    assert registry.nested() == []
    assert "detached_from" not in ensure_project_identity(story)


def test_path_owner_picks_the_deepest_registered_folder(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    story = root / "data" / "workspace" / "story"
    story.mkdir(parents=True)
    nested_repo = _checkout(root / "vendor" / "lib", remote="https://example.test/other.git")
    registry = ProjectIdentityRegistry()
    parent, sub = registry.register(root), registry.register(story)
    hints = ProjectHints(registry)

    assert hints.path_owner(str(story / "videos"))["id"] == sub["id"]
    assert hints.path_owner(str(story))["id"] == sub["id"]
    assert hints.path_owner(str(root / "data" / "other"))["id"] == parent["id"]
    assert hints.path_owner(str(nested_repo / "src")) is None
    assert hints.path_owner(str(tmp_path / "elsewhere")) is None


def test_subproject_import_routes_its_sessions_and_leaves_the_root_alone(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    story = root / "story"
    story.mkdir()
    registry = ProjectIdentityRegistry()
    parent = registry.register(root)
    sessions = [{"external_session_id": "s-story", "agent_id": "claude", "workspace": str(story / "clips"),
                 "messages": [{"role": "user", "content": "Kira"}]},
                {"external_session_id": "s-root", "agent_id": "claude", "workspace": str(root / "data"),
                 "messages": [{"role": "user", "content": "raíz"}]}]

    preview = import_histories(story, sessions, consent=True, dry_run=True)
    registry.register(story)  # a dry run no longer registers the project it previews
    root_preview = import_histories(root, sessions, consent=True, dry_run=True)

    assert [row["external_session_id"] for row in preview["sessions"]] == ["s-story"]
    assert [row["external_session_id"] for row in root_preview["sessions"]] == ["s-root"]
    assert next(item for item in registry.list() if item["id"] == parent["id"])["paths"] == [str(root)]


def test_parent_does_not_absorb_a_folder_with_its_own_graphtyn_space(tmp_path):
    root = _checkout(tmp_path / "openclaw")
    chapters, video, plain = (root / "workspace" / name for name in ("chapters", "video", "plain"))
    for folder in (chapters, video, plain):
        folder.mkdir(parents=True)
    SharedMemoryStore(chapters, db_path=chapters / ".graphtyn" / "memory-v2.db")
    (video / ".graphtyn").mkdir()
    (video / ".graphtyn" / "graphtyn.json").write_text('{"version": 1, "name": "video"}', encoding="utf-8")
    registry = ProjectIdentityRegistry()
    parent = registry.register(root)
    hints = ProjectHints(registry)

    assert hints.path_owner(str(chapters / "clips")) is None
    assert hints.path_owner(str(video)) is None
    assert hints.path_owner(str(plain / "x"))["id"] == parent["id"]
    sessions = [{"external_session_id": f"s-{folder.name}", "agent_id": "claude", "workspace": str(folder),
                 "messages": [{"role": "user", "content": folder.name}]} for folder in (chapters, video, plain)]
    preview = import_histories(root, sessions, consent=True, dry_run=True)
    assert [row["external_session_id"] for row in preview["sessions"]] == ["s-plain"]
    assert {row["session"] for row in preview["ambiguous"]} == {"s-chapters", "s-video"}


def test_saving_a_source_keeps_disabled_sources_and_their_fields(tmp_path):
    config = tmp_path / "sources.json"
    config.write_text(json.dumps({"version": 1, "sources": [
        {"provider": "codex", "source": "/old", "enabled": False, "label": "paused", "note": "keep"},
        {"provider": "claude", "source": "/claude", "enabled": True},
    ]}), encoding="utf-8")

    save_source("opencode", "/opencode.db", path=config)
    from graphtyn.core.history_import import delete_source
    delete_source("claude", "/claude", path=config)

    rows = json.loads(config.read_text(encoding="utf-8"))["sources"]
    assert rows[0] == {"provider": "codex", "source": "/old", "enabled": False, "label": "paused", "note": "keep"}
    assert [row["provider"] for row in rows] == ["codex", "opencode"]
    with pytest.raises(SourceOwnerConflict):
        save_source("codex", "/old", project_path=tmp_path / "p", path=config)


def test_api_returns_409_for_an_owned_source_and_moves_it_on_request(tmp_path, monkeypatch):
    from graphtyn.api import main as api_main

    monkeypatch.setattr(api_main, "_require_role", lambda *args, **kwargs: ("admin", None))
    brain = str(tmp_path / "brain")
    save_source("antigravity", brain, project_path=tmp_path / "story")
    body = {"provider": "antigravity", "source": brain, "path": str(tmp_path / "other")}

    refused = api_main.import_source_save(body, authorization="Bearer x")
    moved = api_main.import_source_save({**body, "move": True}, authorization="Bearer x")

    assert refused.status_code == 409
    payload = json.loads(refused.body)
    assert payload["code"] == "source_owner_conflict"
    assert payload["previous_owner"] == {"project_path": str((tmp_path / "story").resolve())}
    assert moved["ok"] is True and moved["source"]["project_path"] == str((tmp_path / "other").resolve())


def test_dashboard_confirms_before_moving_an_owned_source():
    memory = (Path(__file__).parent.parent / "graphtyn" / "web" / "js" / "memory.js").read_text(encoding="utf-8")

    assert "error.data?.code !== 'source_owner_conflict'" in memory
    assert "confirm(`Esta fuente ya pertenece a" in memory and "await save(true)" in memory
    assert "Object.assign(new Error(" in memory


def test_doctor_reports_foreign_key_violations_as_json(tmp_path):
    import sqlite3

    store = SharedMemoryStore(tmp_path, db_path=tmp_path / "memory.db")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("""INSERT INTO memory_embeddings(memory_id, provider, dimensions, content_sha256, vector_json,
                        updated_at) VALUES ('missing', 'local', 1, 'x', '[0]', 0)""")

    report = store.doctor()

    assert report["checks"]["foreign_keys"][0]["table"] == "memory_embeddings"
    json.dumps(store.project_doctor())
