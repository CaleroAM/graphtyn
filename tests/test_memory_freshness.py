"""Historical messages are checked against what the project holds now."""
import os
import subprocess
from pathlib import Path

from graphtyn.core.memory_freshness import FreshnessChecker, citations, freshness_report
from graphtyn.core.shared_memory import SharedMemoryStore

BEFORE = 1_000_000_000  # 2001: when the messages were written
AFTER = 1_100_000_000   # 2004: later commits


def _git(repo: Path, *args: str, when: int = BEFORE - 100) -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": f"@{when} +0000", "GIT_COMMITTER_DATE": f"@{when} +0000",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, text=True,
                          capture_output=True).stdout.strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "project"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("one\ntwo\nthree\n")
    (repo / "src" / "old.py").write_text("gone soon\n")
    (repo / "README.md").write_text("readme\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "initial")
    return repo


def test_citations_skip_urls_identifiers_and_hex_without_a_commit_word():
    files, commits = citations(
        "Ver `src/app.py:2`, https://example.com/docs/guide.md, msg_1a2a10cb13e461, "
        "uuid bc306f98-bca4-4b96-9213-8bb7c6f5766d, context_id 2849eb770812 y el commit 61a5be1.")

    assert files == [("src/app.py", 2)]
    assert commits == ["61a5be1"]


def test_a_message_learns_which_cited_files_changed_or_disappeared(tmp_path):
    repo = _repo(tmp_path)
    first = _git(repo, "rev-parse", "--short", "HEAD")
    (repo / "src" / "app.py").write_text("one\nTWO\n")
    _git(repo, "rm", "-q", "src/old.py")
    _git(repo, "commit", "-qam", "fix: rework app", when=AFTER)

    found = FreshnessChecker(repo).check(
        f"Edité src/app.py:3 y src/old.py; README.md sigue igual. Ver commit {first} y commit abc1234. "
        "Otro proyecto: lib/other.py. Nombre suelto borrado: notes.md. Fuera: /etc/hosts.txt", BEFORE)

    assert found["changed_since"] == [{"file": "src/app.py", "commits_since": 1,
                                       "latest": found["changed_since"][0]["latest"]}]
    assert found["changed_since"][0]["latest"].endswith("fix: rework app")
    assert [item["file"] for item in found["missing_files"]] == ["src/old.py"]
    assert found["lines_past_end"] == ["src/app.py:3"]
    assert found["commits_not_in_repo"] == ["abc1234"]
    assert found["unchanged_files"] == 1


def test_a_path_written_from_the_parent_folder_resolves_inside_the_project(tmp_path):
    repo = _repo(tmp_path)

    found = FreshnessChecker(repo).check(f"Abre {repo.name}/README.md y {repo}/src/app.py", BEFORE)

    assert found == {"unchanged_files": 2}


def test_without_git_only_existing_files_are_compared_by_modification_time(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "CONTEXTO.md").write_text("x")
    os.utime(folder / "CONTEXTO.md", (AFTER, AFTER))
    (folder / "PLAN.md").write_text("y")
    os.utime(folder / "PLAN.md", (BEFORE - 10, BEFORE - 10))

    found = FreshnessChecker(folder).check("Lee CONTEXTO.md, PLAN.md y docs/borrado.md", BEFORE)

    assert found == {"unchanged_files": 1, "changed_since": [{"file": "CONTEXTO.md", "modified_after": True}]}


def test_context_annotates_historical_messages_and_ignores_import_times(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    repo = _repo(tmp_path)
    (repo / "src" / "app.py").write_text("changed\n")
    _git(repo, "commit", "-qam", "change app", when=AFTER)
    store = SharedMemoryStore(repo)
    session = store.ensure_external_session("codex", "s1", "Continuidad", consent=True)
    store.append_message(session["id"], "user", "Revisa el flujo de pagos", metadata={
        "provider": "codex", "occurred_at": BEFORE, "source_message_id": "s1:u"})
    store.append_message(session["id"], "assistant", "Corregí el flujo de pagos en src/app.py", metadata={
        "provider": "codex", "occurred_at": BEFORE + 1, "source_message_id": "s1:a"})

    result = store.context("flujo de pagos", requester_agent="codex", mode="continuity",
                           include_graph=False, agent_ids=["codex"])

    checks = [item.get("evidence_check") for field in ("source_messages", "recent_activity")
              for item in result[field] if item.get("evidence_check")]
    assert checks and all(check["changed_since"][0]["file"] == "src/app.py" for check in checks)
    assert result["evidence_freshness"]["complete"] is True
    assert result["estimated_tokens"] <= result["token_budget"]


def test_the_freshness_report_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    repo = _repo(tmp_path)
    (repo / "AGENTS.md").write_text("Lee src/app.py:2 y src/missing.py.\n")
    _git(repo, "rm", "-q", "src/old.py")
    _git(repo, "commit", "-qm", "drop old", when=AFTER)
    store = SharedMemoryStore(repo)
    session = store.ensure_external_session("agy", "s1", "Historia", consent=True)
    store.append_message(session["id"], "assistant", "La lógica vive en src/old.py", metadata={
        "provider": "agy", "occurred_at": BEFORE, "source_message_id": "s1:a"})
    before = (store.status().get("messages"), (repo / "AGENTS.md").read_text())

    report = freshness_report(store, repo)

    assert report["read_only"] is True
    assert report["messages"]["missing_files"] == 1
    assert report["messages"]["examples"][0]["missing_files"][0]["file"] == "src/old.py"
    assert report["documents"] == [{"file": "AGENTS.md", "issues": False, "unchanged_files": 1}]
    assert (store.status().get("messages"), (repo / "AGENTS.md").read_text()) == before
