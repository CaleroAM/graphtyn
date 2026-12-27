import json
import os

from graphtyn.core import openclaw_agent_tokens as per_agent
from graphtyn.core.storage import data_home


def _stores(tmp_path):
    code = tmp_path / "code-project"
    code.mkdir()
    brains = data_home() / "brains" / "openclaw-x"
    (brains / "coordinator").mkdir(parents=True)
    (brains / "writer").mkdir()
    (brains / "coordinator-shared").mkdir()
    (data_home() / "registered_projects.json").write_text(json.dumps([
        {"name": "code", "path": str(code)}, {"name": "Ada", "path": str(brains / "coordinator")},
        {"name": "gone", "path": str(tmp_path / "missing")}]), encoding="utf-8")
    agents = [{"id": "coordinator", "brain_path": str(brains / "coordinator"), "family_path": str(brains / "coordinator-shared"),
               "memory_enabled": True},
              {"id": "writer", "brain_path": str(brains / "writer"), "memory_enabled": True},
              {"id": "video"}]
    return code.resolve(), brains.resolve(), agents


def test_server_names_are_provider_safe():
    assert per_agent.server_name("coordinator") == "graphtyn-coordinator"
    assert per_agent.server_name("Ada Code!") == "graphtyn-ada-code"


def test_only_code_projects_are_shared_between_agents(tmp_path):
    code, _brains, _agents = _stores(tmp_path)
    assert per_agent.code_projects() == [str(code)]


def test_each_agent_gets_a_bound_reader_token_limited_to_its_own_stores(tmp_path):
    code, brains, agents = _stores(tmp_path)
    tokens_file = tmp_path / "tokens.json"

    first = per_agent.ensure_agent_tokens(tokens_file, "openclaw-x", agents)
    again = per_agent.ensure_agent_tokens(tokens_file, "openclaw-x", agents)
    saved = json.loads(tokens_file.read_text(encoding="utf-8"))

    assert first == again and len(set(first.values())) == 3
    assert saved[first["coordinator"]] == {"role": "reader", "agent_id": "openclaw/coordinator", "installation": "openclaw-x",
                                     "projects": [str(brains / "coordinator"), str(brains / "coordinator-shared")],
                                     "registered_projects": True}
    assert per_agent.token_projects(saved[first["coordinator"]]) == [
        str(code), str(brains / "coordinator"), str(brains / "coordinator-shared")]
    assert per_agent.token_projects(saved[first["video"]]) == [str(code)]
    assert str(brains / "coordinator") not in per_agent.token_projects(saved[first["writer"]])
    assert oct(os.stat(tokens_file).st_mode & 0o777) == "0o600"


def test_the_config_has_one_server_per_agent_and_each_denies_the_others():
    config = {"mcp": {"servers": {"graphtyn": {"url": "http://host:9210/mcp", "transport": "streamable-http",
                                               "supportsParallelToolCalls": True,
                                               "headers": {"Authorization": "Bearer shared"}},
                                  "unity": {"url": "http://host:8081/mcp"}}},
              "agents": {"entries": {"coordinator": {"model": "m", "tools": {"deny": ["exec"]}}, "writer": {"model": "m"}}}}

    result = per_agent.per_agent_config(config, "http://host:9210/mcp", {"coordinator": "t-n", "writer": "t-c"})
    servers = result["mcp"]["servers"]

    assert "graphtyn" not in servers and "unity" in servers
    assert servers["graphtyn-coordinator"]["headers"] == {"Authorization": "Bearer t-n"}
    assert servers["graphtyn-coordinator"]["supportsParallelToolCalls"] is True
    assert servers["graphtyn-writer"]["toolFilter"] == per_agent.TOOL_FILTER
    assert result["agents"]["entries"]["coordinator"]["tools"]["deny"] == ["exec", "graphtyn-writer__*"]
    assert result["agents"]["entries"]["writer"] == {"model": "m", "tools": {"deny": ["graphtyn-coordinator__*"]}}
    assert config["mcp"]["servers"]["graphtyn"]["headers"]["Authorization"] == "Bearer shared"
    listed = per_agent.per_agent_config({"agents": {"entries": [{"id": "coordinator"}]}}, "http://h/mcp", {"coordinator": "t", "qa": "u"})
    assert {item["id"]: item["tools"]["deny"] for item in listed["agents"]["entries"]} == {
        "coordinator": ["graphtyn-qa__*"], "qa": ["graphtyn-coordinator__*"]}


def test_connecting_replaces_the_shared_token_and_revokes_it_after_writing(tmp_path):
    from graphtyn.core.openclaw_integration import configure_per_agent_mcp, registry_path

    code, brains, _agents = _stores(tmp_path)
    config_path = tmp_path / "openclaw.json"
    config_path.write_text(json.dumps({"mcp": {"servers": {"graphtyn": {
        "url": "http://host:9210/mcp", "headers": {"Authorization": "Bearer shared"}}}},
        "agents": {"entries": {"coordinator": {"model": "m"}, "writer": {"model": "m"}}}}), encoding="utf-8")
    registry_path().write_text(json.dumps({"installations": [{
        "id": "openclaw-x", "kind": "local", "target": None, "config_path": str(config_path),
        "agents": [{"id": "coordinator", "brain_path": str(brains / "coordinator"), "memory_enabled": True}]}]}), encoding="utf-8")
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(json.dumps({"shared": {"role": "reader", "projects": []},
                                       "admin": {"role": "admin", "projects": []}}), encoding="utf-8")

    result = configure_per_agent_mcp("openclaw-x", tokens_file)
    written = json.loads(config_path.read_text(encoding="utf-8"))
    saved = json.loads(tokens_file.read_text(encoding="utf-8"))

    assert result["ok"] and result["servers"] == {"writer": "graphtyn-writer", "main": "graphtyn-main",
                                                  "coordinator": "graphtyn-coordinator"}
    assert "shared" not in saved and "admin" in saved and result["revoked_shared_token"]
    assert set(written["mcp"]["servers"]) == {"graphtyn-writer", "graphtyn-main", "graphtyn-coordinator"}
    assert json.loads(open(result["backup"], encoding="utf-8").read())["mcp"]["servers"]["graphtyn"]
    assert result["projects"]["coordinator"] == 2 and result["projects"]["writer"] == 1


def test_a_bound_token_cannot_ask_as_another_agent(tmp_path, monkeypatch):
    from graphtyn.api import main as api_main

    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(json.dumps({"t-n": {"role": "reader", "agent_id": "openclaw/coordinator", "projects": []}}),
                           encoding="utf-8")
    monkeypatch.setenv("GRAPHTYN_MEMORY_TOKENS_FILE", str(tokens_file))

    assert api_main._agent_scope_denial("Bearer t-n", "openclaw/coordinator") is None
    assert api_main._agent_scope_denial("Bearer t-n", "openclaw/writer").status_code == 403


def test_the_ssh_writer_keeps_the_mode_and_writes_the_backup(tmp_path, monkeypatch):
    import stat

    from graphtyn.core import openclaw_integration

    config_path = tmp_path / "openclaw.json"
    config_path.write_text(json.dumps({"old": True}), encoding="utf-8")
    config_path.chmod(0o600)
    # Run the remote script locally: the same python3 -c command the SSH session would run.
    monkeypatch.setattr(openclaw_integration, "ssh_command", lambda target: ["sh", "-c"])

    written = openclaw_integration.write_openclaw_config(
        {"kind": "ssh", "target": "root@vm", "config_path": str(config_path)}, {"new": True})

    assert written["ok"], written
    assert json.loads(config_path.read_text(encoding="utf-8")) == {"new": True}
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert json.loads(open(written["backup"], encoding="utf-8").read()) == {"old": True}


def test_a_project_registered_later_is_readable_without_a_new_token(tmp_path, monkeypatch):
    from graphtyn.api import main as api_main

    code, _brains, agents = _stores(tmp_path)
    tokens_file = tmp_path / "tokens.json"
    issued = per_agent.ensure_agent_tokens(tokens_file, "openclaw-x", agents)
    tokens = json.loads(tokens_file.read_text(encoding="utf-8"))
    tokens["fixed"] = {"role": "reader", "agent_id": "openclaw/old", "projects": [str(code)]}
    tokens_file.write_text(json.dumps(tokens), encoding="utf-8")
    monkeypatch.setenv("GRAPHTYN_MEMORY_TOKENS_FILE", str(tokens_file))
    later = tmp_path / "later-project"
    later.mkdir()
    registry = data_home() / "registered_projects.json"
    registry.write_text(json.dumps([*json.loads(registry.read_text(encoding="utf-8")),
                                    {"name": "later", "path": str(later)}]), encoding="utf-8")

    assert str(later.resolve()) in api_main._memory_principal("Bearer " + issued["writer"])["projects"]
    # A token issued with a fixed list keeps it.
    assert api_main._memory_principal("Bearer fixed")["projects"] == [str(code)]


def test_graph_tools_go_only_to_the_chosen_agents_and_survive_a_plain_rerun():
    config = {"mcp": {"servers": {"graphtyn": {"url": "http://h/mcp"}}}, "agents": {"entries": {}}}
    tokens = {"coordinator": "t-c1", "writer": "t-w"}

    chosen = per_agent.per_agent_config(config, "http://h/mcp", tokens, {"coordinator"})
    rerun = per_agent.per_agent_config(chosen, "http://h/mcp", tokens)
    cleared = per_agent.per_agent_config(rerun, "http://h/mcp", tokens, set())

    def tools(result, agent):
        return result["mcp"]["servers"][f"graphtyn-{agent}"]["toolFilter"]["include"]

    assert set(per_agent.GRAPH_TOOLS) <= set(tools(chosen, "coordinator"))
    assert not set(per_agent.GRAPH_TOOLS) & set(tools(chosen, "writer"))
    assert tools(rerun, "coordinator") == tools(chosen, "coordinator") and per_agent.graph_agents_now(rerun) == {"coordinator"}
    assert per_agent.graph_agents_now(cleared) == set()
    assert tools(cleared, "writer") == per_agent.TOOL_FILTER["include"]
