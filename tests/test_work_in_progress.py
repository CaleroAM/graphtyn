import json
import subprocess

from graphtyn.core.ast_parser import ASTParser
from graphtyn.core.shared_memory import SharedMemoryStore
from graphtyn.core.work_in_progress import render_markdown, work_in_progress


def _git(root, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=root, check=True,
                   capture_output=True)


def _repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "pricing.py").write_text(
        "def tax(amount):\n    return amount * 0.16\n\n\n"
        "def total(amount):\n    return amount + tax(amount)\n", encoding="utf-8")
    (root / "notes.py").write_text("def banner():\n    return 'v1'\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    # Committed work on a branch with no worktree.
    _git(root, "checkout", "-q", "-b", "banner", "main")
    (root / "notes.py").write_text("def banner():\n    return 'v2'\n", encoding="utf-8")
    _git(root, "commit", "-qam", "banner")
    _git(root, "checkout", "-q", "main")
    # Two worktrees changing the same function: one committed, one not yet.
    rate, caller, idle = tmp_path / "rate", tmp_path / "caller", tmp_path / "idle"
    _git(root, "worktree", "add", "-q", "-b", "rate", str(rate), "main")
    (rate / "pricing.py").write_text((rate / "pricing.py").read_text().replace("0.16", "0.18"), encoding="utf-8")
    _git(rate, "commit", "-qam", "rate")
    _git(root, "worktree", "add", "-q", "-b", "caller", str(caller), "main")
    (caller / "pricing.py").write_text((caller / "pricing.py").read_text().replace("0.16", "0.17"), encoding="utf-8")
    (caller / "draft.md").write_text("borrador\n", encoding="utf-8")
    _git(root, "worktree", "add", "-q", "-b", "idle", str(idle), "main")  # nothing changed
    return root


def test_work_in_progress_shows_each_worktree_and_where_they_cross(tmp_path):
    root = _repo(tmp_path)
    store = SharedMemoryStore(root)
    session = store.start_session("claude", "Ajustar impuestos", capture_enabled=True)
    store.append_message(session["id"], "user", "Sube la tasa de impuestos")
    store.append_message(session["id"], "assistant", "Cambio la tasa en pricing.tax")

    result = work_in_progress(root, ASTParser().scan_directory(root))

    work = {item["branch"]: item for item in result["work"]}
    assert set(work) == {"rate", "caller", "banner"}
    assert work["rate"]["commits_ahead"] == 1 and work["rate"]["committed_files"] == ["pricing.py"]
    assert work["caller"]["uncommitted_files"] == ["pricing.py"] and work["caller"]["untracked_files"] == ["draft.md"]
    assert work["caller"]["worktree"] == str(tmp_path / "caller") and work["banner"]["worktree"] is None
    assert "tax" in work["rate"]["symbols"] and "tax" in work["caller"]["symbols"]
    pair = next(item for item in result["overlaps"] if set(item["between"]) == {"rate", "caller"})
    assert pair["risk"] == "high" and pair["shared_symbols"] == ["tax"] and pair["both_uncommitted"] == []
    assert not any("banner" in item["between"] for item in result["overlaps"])
    assert [agent["agent_id"] for agent in result["active_agents"]] == ["claude"]
    assert "rate ↔ caller" in render_markdown(result) or "caller ↔ rate" in render_markdown(result)


def test_the_dashboard_route_serves_the_work_view(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))

    from graphtyn.api.agent_activity import work_in_progress_view
    data = work_in_progress_view(path=str(root))

    assert data["ok"] is True and {item["branch"] for item in data["work"]} == {"rate", "caller", "banner"}
    assert json.dumps(data)  # serialisable for the panel


def test_a_folder_without_git_says_so_instead_of_reporting_no_work(tmp_path):
    from graphtyn.core.pr_triage import branch_triage_tool

    folder = tmp_path / "plan"
    folder.mkdir()
    (folder / "CONTEXTO.md").write_text("# Plan\n", encoding="utf-8")

    wip = work_in_progress(folder, {"nodes": [], "links": []})
    triage = branch_triage_tool(folder, {"nodes": [], "links": []}, {})

    # "no branches, no work" would read as "safe to assign"; without git nothing can be told.
    assert wip["git_repository"] is False and triage["git_repository"] is False
    assert "no es un repositorio git" in wip["note"] and "no es un repositorio git" in triage["note"]
    assert "no es un repositorio git" in render_markdown(wip)
    assert work_in_progress(_repo(tmp_path), {"nodes": [], "links": []})["git_repository"] is True
