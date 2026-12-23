"""Measurement tools: citation resolution for judges, paired statistics, resumable runs."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "benchmarks" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_citation_is_resolved_to_the_symbol_around_it(tmp_path):
    judge = _module("judge_grades")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "class Flask:\n    def handle_user_exception(self, e):\n        handler = self._find(e)\n        return handler\n",
        encoding="utf-8")
    answer = ("Error handlers use it ([src/app.py:3](/runs/x/workspaces/codex_T_r1/src/app.py:3)) "
              "and src/missing.py:9 does not exist.")

    resolved = judge.resolve_citations(answer, tmp_path)

    assert resolved == ["- src/app.py:3 → Flask.handle_user_exception: handler = self._find(e)"]
    prompt = judge._prompt({"request": "q", "rubric": [{"id": "handlers", "any": ["handle_user_exception"]}]},
                           answer, resolved)
    assert "resolved by the harness" in prompt and "handle_user_exception: handler" in prompt
    assert "resolved by the harness" not in judge._prompt({"request": "q", "rubric": []}, answer, [])


def test_paired_statistics_resample_tasks_and_pair_by_repetition():
    stats = _module("paired_stats")

    def row(variant, task, repetition, hits, tokens):
        verdict = {f"f{index}": index < hits for index in range(4)}
        return {"variant": variant, "task": task, "repetition": repetition, "tokens": tokens,
                "consensus": verdict, "gemini": verdict, "gpt": verdict, "literal": verdict}

    rows = [row("main", "A", 1, 2, 100), row("fix", "A", 1, 3, 50),
            row("main", "B", 1, 4, 100), row("fix", "B", 1, 4, 100),
            row("main", "C", 1, 1, 100)]  # C has no pair and is left out

    tasks = stats.per_task(rows, "main", "fix", "consensus")
    summary = stats.summarize(tasks)

    assert [task["task"] for task in tasks] == ["A", "B"]
    assert summary["fact_share_difference"] == 0.125 and summary["tasks_better"] == 1 and summary["tasks_worse"] == 0
    assert summary["fact_share_difference_95ci"] == [0.0, 0.25]
    assert summary["token_ratio"] == 0.707


def test_a_finished_run_is_recognised_for_resuming(tmp_path):
    runner = _module("run_three_client_mcp_comparison")
    (tmp_path / "done").mkdir()
    (tmp_path / "done" / "summary.json").write_text(json.dumps({"session_status": "complete"}), encoding="utf-8")
    (tmp_path / "failed").mkdir()
    (tmp_path / "failed" / "summary.json").write_text(json.dumps({"session_status": "error"}), encoding="utf-8")

    assert runner._complete_run(tmp_path / "done")
    assert not runner._complete_run(tmp_path / "failed") and not runner._complete_run(tmp_path / "absent")


def test_judges_leave_no_conversation_in_the_users_history(tmp_path, monkeypatch):
    judge = _module("judge_grades")
    home = tmp_path / "home"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("token", encoding="utf-8")
    monkeypatch.setattr(judge.Path, "home", classmethod(lambda cls: home))

    env = judge._agy_env(tmp_path / "agy-home")

    # Antigravity writes its conversations under HOME: a private copy of the sign-in, not the user's state.
    assert env["HOME"] == str(tmp_path / "agy-home")
    assert (tmp_path / "agy-home" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").read_text() == "token"
    assert "--ephemeral" in judge.JUDGES["gpt"]("p", "/w")
    assert "--no-session-persistence" in judge.TIEBREAK["claude"]("p", "/w")


def test_opencode_runs_get_only_their_arm_servers(tmp_path):
    isolation = _module("opencode_isolation")
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    (global_dir / "opencode.json").write_text(json.dumps({"mcp": {"servers": {
        "graphtyn": {"type": "local", "command": ["graphtyn", "mcp"], "disabled": False},
        "unityMCP": {"type": "remote", "url": "http://127.0.0.1:8080/mcp", "disabled": False}}}}))
    (global_dir / "opencode.jsonc").write_text('{\n  // comments are not JSON\n}')

    baseline = isolation.isolated_config({"mcp": {"unityMCP": {"enabled": False}, "graphify": {"enabled": False}}},
                                         global_dir)
    treatment = isolation.isolated_config({"mcp": {"graphtyn_benchmark": {
        "type": "local", "command": ["graphtyn", "mcp", "--path", "/w"], "enabled": True}}}, global_dir)

    assert baseline["mcp"] == {
        "graphtyn": {"type": "local", "command": ["graphtyn", "mcp"], "enabled": False},
        "unityMCP": {"type": "remote", "url": "http://127.0.0.1:8080/mcp", "enabled": False}}
    assert treatment["mcp"]["graphtyn"]["enabled"] is False
    assert treatment["mcp"]["graphtyn_benchmark"]["enabled"] is True


def test_the_opencode_project_config_is_put_back_after_the_run(tmp_path):
    isolation = _module("opencode_isolation")
    empty = tmp_path / "no-global"
    project = tmp_path / "project"
    project.mkdir()

    with isolation.project_config(project, {"mcp": {}}, empty) as written:
        assert json.loads(written.read_text()) == {"mcp": {}}
    assert not (project / "opencode.json").exists()

    (project / "opencode.json").write_text('{"own": true}')
    with isolation.project_config(project, {"mcp": {}}, empty):
        pass
    assert (project / "opencode.json").read_text() == '{"own": true}'
