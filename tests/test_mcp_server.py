import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

MCP_RUNNER = "from pathlib import Path\nfrom graphtyn.mcp_server import run_mcp_server\nrun_mcp_server(Path(%r))\n"


def _mcp_call(workspace, requests, env=None):
    lines = "\n".join(json.dumps(r) for r in requests) + "\n"
    e = dict(os.environ)
    if env:
        e.update(env)
    res = subprocess.run(
        [sys.executable, "-c", MCP_RUNNER % str(workspace)],
        input=lines, capture_output=True, text=True, timeout=60, cwd=str(workspace), env=e,
    )
    responses = []
    for line in res.stdout.splitlines():
        if line.strip():
            responses.append(json.loads(line))
    return res, responses


def _compound_confidence_graph(second_confidence):
    handler = "symbol:src/handler.py:handler"
    service = "symbol:src/service.py:Service"
    database = "symbol:src/db.py:Database"
    return {
        "metadata": {"path": ""},
        "nodes": [
            {"id": handler, "name": "handler", "kind": "function", "file": "src/handler.py",
             "line": 1, "end_line": 15, "details": "Handles requests"},
            {"id": service, "name": "Service", "kind": "class", "file": "src/service.py",
             "line": 1, "end_line": 30, "details": "Coordinates tasks"},
            {"id": database, "name": "Database", "kind": "class", "file": "src/db.py",
             "line": 1, "end_line": 20, "details": "Stores records"},
        ],
        "links": [
            {"source": handler, "target": service, "label": "llama", "confidence": "EXTRACTED",
             "file": "src/handler.py", "line": 5},
            {"source": service, "target": database, "label": "llama", "confidence": second_confidence,
             "file": "src/service.py", "line": 10},
        ],
    }


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import helper\n\nprint(helper())\n", encoding="utf-8")
    return tmp_path


def test_mcp_initialize_and_tools_list(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ])
    init = next(r for r in resp if r.get("id") == 1)
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "graphtyn-mcp"
    tools = next(r for r in resp if r.get("id") == 2)
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"graph_neighborhood", "graph_blast_radius", "graph_search_concepts",
            "graph_context_bundle", "graph_analyze_change", "graph_query_intent",
            "graph_history_search", "graph_history_timeline", "graph_history_get",
            "graph_register_project", "memory_session_start", "memory_checkpoint",
            "memory_append", "memory_search", "memory_context", "memory_project_context", "memory_session_end",
            "memory_status", "memory_correct", "memory_forget", "memory_compact"} <= names
    intent_tool = next(t for t in tools["result"]["tools"] if t["name"] == "graph_query_intent")
    assert "overview" in intent_tool["inputSchema"]["properties"]["intent"]["enum"]
    assert intent_tool["inputSchema"]["properties"]["evidence_mode"]["enum"] == ["auto", "compact", "balanced", "precision"]
    context_tool = next(t for t in tools["result"]["tools"] if t["name"] == "memory_context")
    assert context_tool["inputSchema"]["properties"]["mode"]["enum"] == ["semantic", "continuity"]
    assert context_tool["inputSchema"]["properties"]["activity_limit"]["maximum"] == 10
    assert "expected_project" in context_tool["inputSchema"]["properties"]


def test_bounded_memory_call_returns_structured_timeout():
    from graphtyn.mcp_server import _bounded_memory_call

    ok, result = _bounded_memory_call(lambda: time.sleep(0.2), timeout_seconds=0.05)

    assert ok is False
    assert result["code"] == "memory_timeout"
    assert result["retryable"] is True


def test_mcp_expected_project_rejects_wrong_workspace(workspace):
    _, responses = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 77, "method": "tools/call",
        "params": {"name": "graph_query_intent", "arguments": {
            "request": "resume el proyecto", "intent": "overview",
            "expected_project": "otro-proyecto"}}}])

    assert responses[0]["error"]["code"] == -32602
    assert "otro-proyecto" in responses[0]["error"]["message"]


def test_expected_project_accepts_registered_alias(workspace, monkeypatch):
    from graphtyn.core import project_integrations
    from graphtyn.mcp_server import _validate_expected_project, _workspace_context

    monkeypatch.setattr(project_integrations, "_registered_identity", lambda _root: {
        "id": "stable-id", "canonical_name": "sample", "aliases": ["legacy-name"],
    })

    context = _workspace_context(workspace)
    _validate_expected_project(workspace, {"expected_project": "legacy-name"})

    assert context["project_id"] == "stable-id"
    assert context["project_name"] == "sample"
    assert context["project_aliases"] == ["legacy-name"]


def test_mcp_initialize_reports_bound_project_context(workspace):
    metadata = workspace / ".graphtyn" / "graphtyn.json"
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({"name": "sample", "project_id": "abc123"}), encoding="utf-8")

    _, responses = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    ])

    info = responses[0]["result"]["serverInfo"]
    assert info["workspace"] == str(workspace.resolve())
    assert info["project_id"] == "abc123"
    assert info["project_name"] == "sample"
    assert info["scope"] == "project"


def test_mcp_stdio_ignores_notifications_without_shifting_responses(workspace):
    _, responses = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ])

    assert [response.get("id") for response in responses] == [1, 2]
    assert any(tool["name"] == "memory_context" for tool in responses[1]["result"]["tools"])


def test_mcp_intent_profile_exposes_context_and_topic_expansion(workspace):
    runner = "from pathlib import Path\nfrom graphtyn.mcp_server import run_mcp_server\nrun_mcp_server(Path(%r), 'intent')\n"
    res = subprocess.run(
        [sys.executable, "-c", runner % str(workspace)],
        input=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n",
        capture_output=True, text=True, timeout=60, cwd=str(workspace), env=dict(os.environ),
    )
    response = json.loads(res.stdout.strip())
    assert {tool["name"] for tool in response["result"]["tools"]} == {"graph_query_intent", "graph_validate_answer", "graph_branch_triage", "graph_work_in_progress", "project_doctor", "memory_context", "memory_project_context", "memory_status", "memory_evidence_status", "memory_entities", "memory_entity", "memory_topics", "memory_topic", "memory_message_window", "memory_topic_update", "memory_node", "memory_relation_candidates", "memory_relation_review"}


def test_mcp_query_profile_exposes_only_one_shot_retrieval(workspace):
    runner = "from pathlib import Path\nfrom graphtyn.mcp_server import run_mcp_server\nrun_mcp_server(Path(%r), 'query')\n"
    res = subprocess.run(
        [sys.executable, "-c", runner % str(workspace)],
        input=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n",
        capture_output=True, text=True, timeout=60, cwd=str(workspace), env=dict(os.environ),
    )
    response = json.loads(res.stdout.strip())
    assert [tool["name"] for tool in response["result"]["tools"]] == ["graph_query_intent"]


def test_mcp_memory_profile_exposes_memory_lifecycle_without_legacy_graph_catalog(workspace):
    runner = "from pathlib import Path\nfrom graphtyn.mcp_server import run_mcp_server\nrun_mcp_server(Path(%r), 'memory')\n"
    res = subprocess.run([sys.executable, "-c", runner % str(workspace)],
        input=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n",
        capture_output=True, text=True, timeout=60, cwd=str(workspace), env=dict(os.environ))
    names = {tool["name"] for tool in json.loads(res.stdout)["result"]["tools"]}
    assert "graph_query_intent" in names and "memory_compact" in names
    assert "graph_neighborhood" not in names and all(
        name in {"graph_query_intent", "project_doctor"} or name.startswith("memory_") for name in names
    )


def test_mcp_memory_project_context_resolves_registered_project(workspace, tmp_path, monkeypatch):
    from graphtyn.core.shared_memory import SharedMemoryStore

    home = tmp_path / ".graphtyn"
    project = tmp_path / "MuseumTours"
    project.mkdir()
    home.mkdir()
    monkeypatch.setenv("GRAPHTYN_HOME", str(home))
    (home / "registered_projects.json").write_text(json.dumps([{
        "id": "tour", "name": "MuseumTours", "path": str(project), "space_type": "project",
    }]), encoding="utf-8")
    store = SharedMemoryStore(project)
    session = store.start_session("openclaw/coordinator", "Decisión de MuseumTours")
    store.checkpoint(session["id"], "decision", "Persistir decisiones",
                     "La decisión queda registrada en la memoria compartida del proyecto.")

    _, responses = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 22, "method": "tools/call",
        "params": {"name": "memory_project_context", "arguments": {
            "project": "MuseumTours", "query": "memoria compartida proyecto",
            "requester_agent": "openclaw/coordinator"}}}], env={"GRAPHTYN_HOME": str(home)})
    result = json.loads(responses[0]["result"]["content"][0]["text"])

    assert result["ok"] is True
    assert result["project"]["name"] == "MuseumTours"
    assert result["context"]["memories"][0]["agent_id"] == "openclaw/coordinator"
    assert result["context"]["graph_neighbors"] == []


def test_mcp_memory_cross_session_attribution(workspace):
    requests = [
        {"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {"name": "memory_session_start", "arguments": {"agent_id": "agy", "task": "Cambiar autenticación"}}},
    ]
    _, response = _mcp_call(workspace, requests)
    session = json.loads(response[0]["result"]["content"][0]["text"])
    _, response = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {"name": "memory_checkpoint", "arguments": {"session_id": session["id"], "kind": "decision", "title": "JWT centralizado", "content": "AuthService valida todos los tokens"}}},
        {"jsonrpc": "2.0", "id": 103, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": "quién valida los tokens", "requester_agent": "opencode"}}},
    ])
    result = json.loads(response[1]["result"]["content"][0]["text"])
    assert result["results"][0]["attribution"]["agent_id"] == "agy"


def test_mcp_memory_context_continuity_returns_recent_other_agent(workspace):
    _, response = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 120,
        "method": "tools/call", "params": {"name": "memory_session_start", "arguments": {
            "agent_id": "opencode", "task": "Panel", "capture_enabled": True}}}])
    session = json.loads(response[0]["result"]["content"][0]["text"])
    _, response = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 121, "method": "tools/call", "params": {
            "name": "memory_append", "arguments": {"session_id": session["id"],
                "role": "user", "content": "Cambiar el botón del reporte"}}},
        {"jsonrpc": "2.0", "id": 122, "method": "tools/call", "params": {
            "name": "memory_append", "arguments": {"session_id": session["id"],
                "role": "assistant", "content": "OpenCode dejó pendiente validar el color."}}},
        {"jsonrpc": "2.0", "id": 123, "method": "tools/call", "params": {
            "name": "memory_context", "arguments": {"query": "qué quedó pendiente",
                "requester_agent": "codex", "mode": "continuity", "include_graph": False,
                "token_budget": 1000}}},
    ])
    context = json.loads(response[2]["result"]["content"][0]["text"])

    assert context["retrieval_mode"] == "continuity"
    assert context["recent_activity"][0]["agent_id"] == "opencode"
    assert "validar el color" in context["recent_activity"][0]["assistant_update"]


def test_mcp_memory_status_reports_bound_workspace(workspace):
    _, responses = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 108, "method": "tools/call",
        "params": {"name": "memory_status", "arguments": {}}}])
    status = json.loads(responses[0]["result"]["content"][0]["text"])

    assert status["ok"] is True
    assert status["path"] == str(workspace.resolve())
    assert status["db"]
    assert "topic_coverage" in status


def test_mcp_change_analyst_is_compact_and_grounded(workspace):
    _, resp = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 33, "method": "tools/call",
        "params": {"name": "graph_analyze_change", "arguments": {"request": "Cambiar helper y sus consumidores"}}}])
    result = json.loads(resp[0]["result"]["content"][0]["text"])
    assert result["format"] == "evidence-v1"
    assert result["plan"]["target_ids"]
    assert all(target.startswith("N") for target in result["plan"]["target_ids"])
    assert result["grounding"].startswith("deterministic-index")


def test_mcp_query_intent_supports_one_shot_and_delta(workspace):
    (workspace / "flow.py").write_text("def run():\n    return helper()\n", encoding="utf-8")
    _, first_response = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 34, "method": "tools/call",
        "params": {"name": "graph_query_intent", "arguments": {
            "request": "Explica el orden exacto del flujo helper", "limit": 8, "response_detail": "debug",
        }}}])
    first = json.loads(first_response[0]["result"]["content"][0]["text"])
    assert first["planner"] == "adaptive-intent-v2"
    assert first["do_not_expand"] is True
    assert first["context_id"]
    assert first["source_evidence"]
    assert set(first["timing_ms"]) == {
        "server_startup", "load_index", "retrieval", "coverage", "render", "total",
        "index_cache_hit", "preload_index",
    }
    # Delta must be exercised in the same MCP process because contexts are
    # intentionally session-local and never persisted to the repository.
    requests = [
        {"jsonrpc": "2.0", "id": 35, "method": "tools/call", "params": {"name": "graph_query_intent", "arguments": {"request": "Explica el orden exacto del flujo helper", "limit": 8, "response_detail": "debug"}}},
    ]
    _, seed_response = _mcp_call(workspace, requests)
    seed = json.loads(seed_response[0]["result"]["content"][0]["text"])
    # Use a direct server transcript with two calls so the second can extend
    # the first; obtain the deterministic context id from an equivalent call.
    _, responses = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 36, "method": "tools/call", "params": {"name": "graph_query_intent", "arguments": {"request": "Explica el orden exacto del flujo helper", "limit": 8, "response_detail": "debug"}}},
        {"jsonrpc": "2.0", "id": 37, "method": "tools/call", "params": {"name": "graph_query_intent", "arguments": {"request": "Explica el orden exacto del flujo helper", "limit": 8, "response_detail": "debug", "extends_context_id": seed["context_id"]}}},
    ])
    delta = json.loads(responses[1]["result"]["content"][0]["text"])
    assert delta["format"] == "evidence-delta-v1"
    assert delta["entities"] == {}
    assert delta["relations"] == []
    assert "source_evidence" not in delta
    assert isinstance(delta["timing_ms"]["index_cache_hit"], bool)
    assert delta["estimated_tokens"] < first["estimated_tokens"]


def test_workspace_graph_cache_reuses_and_invalidates_persisted_index(tmp_path, monkeypatch):
    from graphtyn import mcp_server

    index_dir = tmp_path / "store"
    index_dir.mkdir()
    index = index_dir / "index.json"
    index.write_text(json.dumps({"nodes": [{"id": "one"}], "links": []}), encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_cached_index_dir", lambda _workspace: index_dir)
    mcp_server._GRAPH_CACHE.clear()

    class Parser:
        def scan_directory(self, _workspace):
            raise AssertionError("persisted index should be used")

    first, first_hit = mcp_server.get_workspace_graph_with_meta(tmp_path, Parser())
    second, second_hit = mcp_server.get_workspace_graph_with_meta(tmp_path, Parser())
    index.write_text(json.dumps({"nodes": [{"id": "two-longer"}], "links": []}), encoding="utf-8")
    third, third_hit = mcp_server.get_workspace_graph_with_meta(tmp_path, Parser())

    assert first_hit is False
    assert second_hit is True
    assert second is first
    assert third_hit is False
    assert third["nodes"][0]["id"] == "two-longer"


def test_mcp_graph_queries_honor_explicit_project_path(workspace, tmp_path):
    other = tmp_path / "other-project"
    other.mkdir()
    (other / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")

    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 40, "method": "tools/call",
        "params": {"name": "graph_neighborhood", "arguments": {"path": str(other)}},
    }])
    neighborhood = json.loads(responses[0]["result"]["content"][0]["text"])
    assert "main.py" in {Path(path).name for path in neighborhood["files"].values()}
    assert "a.py" not in {Path(path).name for path in neighborhood["files"].values()}
    assert neighborhood["project_context"]["workspace"] == str(other.resolve())

    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 41, "method": "tools/call",
        "params": {"name": "graph_query_intent", "arguments": {
            "path": str(other), "request": "Dime qué archivos de código hay", "intent": "overview",
        }},
    }])
    overview = json.loads(responses[0]["result"]["content"][0]["text"])
    assert overview["project_context"]["workspace"] == str(other.resolve())
    assert overview["project_profile"]["entry_points"] == ["main.py"]


def test_mcp_context_delta_cannot_cross_project_boundaries(workspace, tmp_path):
    other = tmp_path / "other-project"
    other.mkdir()
    process = subprocess.Popen(
        [sys.executable, "-c", MCP_RUNNER % str(workspace)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(workspace), env=dict(os.environ),
    )
    try:
        process.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 42, "method": "tools/call",
            "params": {"name": "graph_query_intent", "arguments": {"request": "overview"}},
        }) + "\n")
        process.stdin.flush()
        first = json.loads(process.stdout.readline())
        context_id = json.loads(first["result"]["content"][0]["text"])["context_id"]

        process.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 43, "method": "tools/call",
            "params": {"name": "graph_query_intent", "arguments": {
                "path": str(other), "request": "overview", "extends_context_id": context_id,
            }},
        }) + "\n")
        process.stdin.flush()
        second = json.loads(process.stdout.readline())
        assert second["error"]["code"] == -32602
        assert "otro workspace" in second["error"]["message"]
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_mcp_query_intent_auto_adds_bounded_source_for_exact_flow(workspace):
    (workspace / "flow.py").write_text(
        "def run():\n    if helper():\n        return 1\n    return 0\n",
        encoding="utf-8",
    )
    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 39, "method": "tools/call",
        "params": {"name": "graph_query_intent", "arguments": {
            "request": "Explica el orden exacto y las condiciones de run", "intent": "flow", "limit": 8,
            "response_detail": "debug",
        }},
    }])
    result = json.loads(responses[0]["result"]["content"][0]["text"])
    assert result["evidence_mode"] == "precision"
    assert result["source_retrieval"]["enabled"] is True
    assert result["source_retrieval"]["characters"] < 12_000
    assert "if helper()" in result["source_evidence"][0]["text"]


def test_mcp_query_intent_overview_preserves_project_profile(workspace):
    (workspace / "README.md").write_text("# Sample service\n", encoding="utf-8")
    (workspace / "main.py").write_text("from a import helper\nprint(helper())\n", encoding="utf-8")
    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 38, "method": "tools/call",
        "params": {"name": "graph_query_intent", "arguments": {
            "request": "Utiliza Graphtyn y dime de qué trata este repositorio", "limit": 10,
            "response_detail": "debug",
        }},
    }])
    result = json.loads(responses[0]["result"]["content"][0]["text"])
    assert result["planner"] == "overview-v1"
    assert result["complete_for"] == ["overview"]
    assert result["project_profile"]["documentation"] == ["README.md"]
    assert result["project_profile"]["entry_points"] == ["main.py"]
    assert result["context_id"]


def test_mcp_validate_answer_preserves_unsupported_and_operation_status(workspace):
    (workspace / "service.py").write_text("def charge():\n    return True\n", encoding="utf-8")
    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 381, "method": "tools/call",
        "params": {"name": "graph_validate_answer", "arguments": {
            "answer": "charge procesa 99 pagos por segundo (service.py:99).",
        }},
    }])
    result = json.loads(responses[0]["result"]["content"][0]["text"])
    assert result["schema_version"] == "2.0"
    assert result["operation_ok"] is True
    assert result["summary"]["supported"] == 0
    assert result["summary"]["unsupported"] == 1
    assert result["evidence_resolution"]["unresolved_citations"]


@pytest.mark.parametrize(
    ("second_confidence", "expected_verdict", "expected_reason", "ambiguity_present"),
    [
        ("EXTRACTED", "supported", "extracted_relations_confirmed", False),
        ("AMBIGUOUS", "ambiguous", "claim_contains_ambiguous_relations", True),
        ("INFERRED", "partially_supported", "inferred_relations_require_verification", False),
    ],
)
def test_mcp_validate_answer_preserves_weakest_required_confidence(
    workspace, tmp_path, second_confidence, expected_verdict, expected_reason, ambiguity_present,
):
    from graphtyn.core.storage import project_store_dir

    home = tmp_path / "mcp-home"
    graph = _compound_confidence_graph(second_confidence)
    graph["metadata"]["path"] = str(workspace)
    index = project_store_dir(home, workspace) / "index.json"
    index.write_text(json.dumps(graph), encoding="utf-8")
    claim = "handler calls Service, then Service calls Database"

    _, responses = _mcp_call(workspace, [{
        "jsonrpc": "2.0", "id": 382, "method": "tools/call",
        "params": {"name": "graph_validate_answer", "arguments": {
            "answer": claim, "claims": [{"text": claim}],
        }},
    }], env={"GRAPHTYN_HOME": str(home)})

    result = json.loads(responses[0]["result"]["content"][0]["text"])
    verdict = result["claims"][0]
    assert verdict["verdict"] == expected_verdict
    assert verdict["verdict_reason"] == expected_reason
    assert verdict["ambiguity_present"] is ambiguity_present


def test_mcp_graph_neighborhood(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "graph_neighborhood", "arguments": {}}},
    ])
    r = next(x for x in resp if x.get("id") == 3)
    text = r["result"]["content"][0]["text"]
    graph = json.loads(text)
    assert {Path(path).name for path in graph["files"].values()} >= {"a.py", "b.py"}
    assert graph["relations"]
    assert graph["format"] == "evidence-v1"
    assert graph["estimated_tokens"] > 0


def test_mcp_compact_coverage_reports_zero_as_negative_evidence(workspace):
    _, resp = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 32, "method": "tools/call",
        "params": {"name": "graph_neighborhood", "arguments": {"symbol": "helper", "depth": 0}}}])
    result = json.loads(resp[0]["result"]["content"][0]["text"])
    assert result["complete"] is True
    assert result["coverage"]["incoming_calls_or_uses"] == 0
    assert result["coverage"]["outgoing_calls_or_uses"] == 0
    assert result["coverage"]["zero_is_evidence_when_complete"] is True
    assert "no incoming" in " ".join(result["negative_evidence"])


def test_evidence_answer_checks_make_requested_zeros_explicit():
    from graphtyn.mcp_server import evidence_result
    node = {"id": "class:AuctionService", "name": "AuctionService", "kind": "class", "file": "AuctionService.cs",
            "imports": ["using System;", "using UnityEngine;"]}
    compact = evidence_result({
        "matched": [node], "nodes": [node], "links": [],
        "intent_terms": ["dependencies", "interfaces", "consumers"],
    }, max_nodes=1)
    assert len(compact["answer_checks"]) == 3
    assert compact["entities"]["N1"]["imports"] == ["using System;", "using UnityEngine;"]


def test_mcp_full_response_is_opt_in(workspace):
    _, resp = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 30, "method": "tools/call",
        "params": {"name": "graph_neighborhood", "arguments": {"response_mode": "full"}}}])
    graph = json.loads(resp[0]["result"]["content"][0]["text"])
    assert "response_mode" not in graph


def test_mcp_context_bundle_combines_queries(workspace):
    _, resp = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 31, "method": "tools/call",
        "params": {"name": "graph_context_bundle", "arguments": {"symbols": ["helper", "a.py"]}}}])
    result = json.loads(resp[0]["result"]["content"][0]["text"])
    assert result["symbols"] == ["helper", "a.py"]
    assert len(result["contexts"]) == 2
    assert result["entities"] and result["relations"]
    assert result["estimated_tokens"] > 0
    assert result["planner"] == "relevance-v1"
    assert len(result["entities"]) <= result["budget"]["max_nodes"]


def test_context_bundle_enforces_one_global_budget(tmp_path):
    from graphtyn.mcp_server import context_bundle
    graph = {"nodes": [], "links": []}
    graph["nodes"].append({"id": "file:large.cs", "name": "large.cs", "kind": "file", "degree": 12})
    for i in range(12):
        nid = f"symbol:large.cs:M{i}"
        graph["nodes"].append({"id": nid, "name": f"M{i}", "kind": "method", "file": "large.cs", "line": i + 1, "degree": 1})
        graph["links"].append({"source": "file:large.cs", "target": nid, "label": "contiene", "confidence": "EXTRACTED"})
    result = context_bundle(graph, ["large.cs", "M11"], depth=1, max_nodes=5)
    ids = {node["id"] for node in result["nodes"]}
    assert len(result["nodes"]) == 5
    assert "file:large.cs" in ids and "symbol:large.cs:M11" in ids
    assert result["omitted"]["nodes"] > 0
    assert result["contexts"][0]["truncated"] is True


def test_qualified_selector_disambiguates_same_named_methods(tmp_path):
    (tmp_path / "a.py").write_text("class A:\n    def run(self): pass\nclass B:\n    def run(self): pass\n")
    from graphtyn.core.ast_parser import ASTParser
    from graphtyn.mcp_server import neighborhood_subgraph
    graph = ASTParser().scan_directory(tmp_path)
    result = neighborhood_subgraph(graph, "A.run", 0)
    assert len(result["matched"]) == 1
    assert result["matched"][0]["container"] == "A"


def test_mcp_graph_blast_radius(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "graph_blast_radius", "arguments": {"symbol": "helper", "depth": 2}}},
    ])
    r = next(x for x in resp if x.get("id") == 4)
    result = json.loads(r["result"]["content"][0]["text"])
    assert result["entities"]
    impacted = result["impact"]
    assert any(i[1] == 1 for i in impacted)
    assert result["format"] == "evidence-v1"


def test_mcp_graph_search_concepts(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "graph_search_concepts", "arguments": {"query": "helper"}}},
    ])
    r = next(x for x in resp if x.get("id") == 5)
    result = json.loads(r["result"]["content"][0]["text"])
    assert len(result["entities"]) >= 1


def test_mcp_search_concepts_matches_individual_query_terms(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 51, "method": "tools/call",
         "params": {"name": "graph_search_concepts",
                    "arguments": {"query": "missing phrase helper", "limit": 3}}},
    ])
    result = json.loads(resp[0]["result"]["content"][0]["text"])
    assert any(entity["name"] == "helper" for entity in result["entities"].values())
    assert len(result["entities"]) <= 3


def test_mcp_graph_search_concepts_finds_markdown_body(workspace):
    (workspace / "README.md").write_text(
        "# CRM\n\n## Reportes\nEl botón de reportes conserva el filtro mensual y usa color turquesa.\n",
        encoding="utf-8")
    _, responses = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 52, "method": "tools/call",
        "params": {"name": "graph_search_concepts", "arguments": {
            "query": "color turquesa botón reportes", "limit": 5}}}])
    result = json.loads(responses[0]["result"]["content"][0]["text"])

    assert any(node.get("kind") == "documentation_section" and node.get("name") == "Reportes"
               for node in result["entities"].values())


def test_evidence_format_deduplicates_paths_and_reduces_payload():
    from graphtyn.mcp_server import evidence_result
    path = "Assets/Very/Long/Repeated/Path/GameManager.cs"
    nodes = [
        {"id": f"symbol:{path}:M{i}", "name": f"M{i}", "kind": "method", "file": path,
         "line": i + 1, "signature": f"public void M{i}()"}
        for i in range(8)
    ]
    links = [
        {"source": nodes[i]["id"], "target": nodes[i + 1]["id"], "label": "llama",
         "confidence": "EXTRACTED", "file": path, "line": i + 1}
        for i in range(7)
    ]
    raw = {"nodes": nodes, "links": links}
    compact = evidence_result(raw)
    compact_text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    raw_text = json.dumps(raw, ensure_ascii=False)
    assert len(compact_text) < len(raw_text) * 0.6
    assert list(compact["files"].values()) == [path]
    assert len(compact["relations"]) == 7


def test_evidence_prioritizes_query_relevant_operations():
    from graphtyn.mcp_server import evidence_result
    node = {
        "id": "symbol:a.cs:Register", "name": "Register", "kind": "method", "file": "a.cs", "line": 1,
        "operations": [
            {"kind": "call", "name": f"Noise{i}", "line": i + 2, "text": f"Noise{i}()"}
            for i in range(15)
        ] + [{"kind": "call", "name": "AddScoped", "line": 40, "text": "services.AddScoped<IRepo, EfRepo>()"}],
    }
    compact = evidence_result({"query": "bindings AddScoped", "matches": [node], "links": []}, max_nodes=1)
    ops = compact["entities"]["N1"]["ops"]
    assert any(op[1] == "AddScoped" for op in ops)
    assert len(ops) == 10


def test_evidence_budget_applies_to_complete_serialized_payload():
    from graphtyn.mcp_server import evidence_result
    node = {
        "id": "symbol:service.py:run", "name": "run", "kind": "function",
        "file": "service.py", "line": 1, "details": "d" * 2000,
        "operations": [
            {"kind": "call", "name": f"step_{index}", "line": index + 2,
             "text": "execute(" + "x" * 500 + ")"}
            for index in range(30)
        ],
    }
    compact = evidence_result({
        "matched": [node], "nodes": [node], "links": [],
        "source_evidence": [{"symbol": "run", "file": "service.py", "start_line": 1,
                             "end_line": 200, "text": "source\n" * 2000}],
        "source_retrieval": {"enabled": True, "snippets": 1, "characters": 14000},
    }, max_nodes=4, token_budget=1200)

    assert compact["payload_tokens"] <= compact["payload_token_budget"]
    assert compact["estimated_tokens"] == compact["payload_tokens"]
    assert compact["payload_truncated"] is True
    assert compact["entities"]["N1"]["name"] == "run"
    assert compact["source_evidence"][0]["text"]


def test_evidence_budget_reopens_context_when_required_excerpt_is_dropped():
    from graphtyn.mcp_server import evidence_result
    node = {"id": "save", "name": "save", "kind": "function",
            "file": "service.py", "line": 1}
    compact = evidence_result({
        "matched": [node], "nodes": [node], "links": [],
        "complete_for": ["flow"], "missing": [], "do_not_expand": True,
        "stopping": {"sufficient_evidence": True},
        "source_coverage": {
            "required_obligations": {"validation_gate": True, "transaction_entry": True},
            "required_symbols": {}, "complete": True,
        },
        "source_evidence": [
            {"symbol": "save", "file": "service.py", "start_line": 1, "end_line": 2,
             "text": "v" * 1500, "covers": ["validation_gate"]},
            {"symbol": "save", "file": "transactions.py", "start_line": 1, "end_line": 2,
             "text": "t" * 1500, "covers": ["transaction_entry"]},
        ],
        "source_retrieval": {"enabled": True, "snippets": 2, "characters": 3000},
    }, max_nodes=1, token_budget=800)

    assert compact["source_coverage"]["complete"] is False
    assert compact["missing"]
    assert compact["complete_for"] == []
    assert compact["do_not_expand"] is False
    assert compact["stopping"]["sufficient_evidence"] is False


def test_evidence_budget_reopens_context_when_required_excerpt_is_shortened():
    from graphtyn.mcp_server import evidence_result
    node = {"id": "save", "name": "save", "kind": "function",
            "file": "service.py", "line": 1}
    compact = evidence_result({
        "matched": [node], "nodes": [node], "links": [],
        "complete_for": ["flow"], "missing": [], "do_not_expand": True,
        "stopping": {"sufficient_evidence": True},
        "source_coverage": {
            "required_obligations": {"transaction_entry": True},
            "required_symbols": {}, "complete": True,
        },
        "source_evidence": [
            {"symbol": "save", "file": "service.py", "start_line": 1, "end_line": 200,
             "text": "x" * 5000, "covers": ["transaction_entry"]},
        ],
        "source_retrieval": {"enabled": True, "snippets": 1, "characters": 5000},
    }, max_nodes=1, token_budget=800)

    assert compact["source_evidence"]
    assert compact["source_coverage"]["complete"] is False
    assert compact["missing"] == ["transaction_entry"]
    assert compact["do_not_expand"] is False


def test_source_evidence_preserves_planner_obligations(tmp_path):
    from graphtyn.core.source_evidence import attach_source_evidence
    source = tmp_path / "loader.py"
    source.write_text("def load():\n    return True\n", encoding="utf-8")
    result = {
        "intent": "flow", "requested_obligations": ["artifacts", "table_generation"],
        "matched": [{"id": "load", "name": "load", "kind": "function",
                     "file": "loader.py", "line": 1, "end_line": 2}],
        "nodes": [], "missing": [], "complete_for": ["flow"], "do_not_expand": True,
        "stopping": {"sufficient_evidence": True}, "validation": {"ok": True},
    }

    enriched = attach_source_evidence(tmp_path, result, "explica el flujo y errores", "balanced")

    assert set(enriched["requested_obligations"]) == {
        "artifacts", "table_generation", "order_and_control_flow", "failure_semantics",
    }


def test_source_evidence_prioritizes_symbol_covering_more_obligations(tmp_path):
    from graphtyn.core.source_evidence import attach_source_evidence
    (tmp_path / "generic.py").write_text("def validate():\n    return True\n", encoding="utf-8")
    (tmp_path / "loader.py").write_text("def load():\n    return True\n", encoding="utf-8")
    nodes = [
        {"id": "generic", "name": "validate", "kind": "function",
         "file": "generic.py", "line": 1, "end_line": 2},
        {"id": "loader", "name": "load", "kind": "function",
         "file": "loader.py", "line": 1, "end_line": 2},
    ]
    result = {
        "intent": "flow", "requested_obligations": ["one", "two"],
        "obligation_evidence": {"one": ["loader"], "two": ["loader"]},
        "matched": nodes, "nodes": nodes, "missing": [], "complete_for": ["flow"],
        "do_not_expand": True, "stopping": {"sufficient_evidence": True},
        "validation": {"ok": True}, "intent_terms": ["load"],
    }

    enriched = attach_source_evidence(tmp_path, result, "explica load y sus condiciones", "balanced")

    assert enriched["source_evidence"][0]["file"] == "loader.py"


def test_evidence_identities_ignore_local_alias_order():
    from graphtyn.core.intent_delta import _evidence_identities
    first = {
        "files": {"F1": "a.py", "F2": "b.py"},
        "entities": {
            "N1": {"name": "a", "kind": "function", "at": "F1:1"},
            "N2": {"name": "b", "kind": "function", "at": "F2:2"},
        },
        "relations": [["N1", "llama", "N2", "E", 1]],
    }
    reordered = {
        "files": {"F1": "b.py", "F2": "a.py"},
        "entities": {
            "N1": {"name": "b", "kind": "function", "at": "F1:2"},
            "N2": {"name": "a", "kind": "function", "at": "F2:1"},
        },
        "relations": [["N2", "llama", "N1", "E", 1]],
    }

    first_entities, first_relations, _ = _evidence_identities(first)
    second_entities, second_relations, _ = _evidence_identities(reordered)

    assert set(first_entities.values()) == set(second_entities.values())
    assert first_relations == second_relations


def test_mcp_history_flow(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
         "params": {"name": "graph_neighborhood", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "graph_history_timeline", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
         "params": {"name": "graph_history_search", "arguments": {"query": "neighborhood"}}},
    ])
    timeline = next(x for x in resp if x.get("id") == 7)
    entries = json.loads(timeline["result"]["content"][0]["text"])["timeline"]
    assert len(entries) >= 1
    assert entries[0]["action_type"] == "neighborhood"
    search = next(x for x in resp if x.get("id") == 8)
    results = json.loads(search["result"]["content"][0]["text"])["results"]
    assert len(results) >= 1


def test_mcp_unknown_method_returns_error(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 9, "method": "nope", "params": {}},
    ])
    r = next(x for x in resp if x.get("id") == 9)
    assert r["error"]["code"] == -32601


def test_mcp_memory_context_includes_project_context(workspace):
    _, resp = _mcp_call(workspace, [
        {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
         "params": {"name": "memory_context", "arguments": {"query": "context test", "requester_agent": "antigravity"}}},
    ])
    result = json.loads(resp[0]["result"]["content"][0]["text"])
    assert result["ok"] is True
    assert "project_context" in result
    assert result["project_context"]["workspace"] == str(workspace)
    assert result["workspace"] == str(workspace)


def test_mcp_memory_project_context_authorizes_agent_aliases(workspace, tmp_path, monkeypatch):
    from graphtyn.core.shared_memory import SharedMemoryStore

    home = tmp_path / ".graphtyn"
    project = tmp_path / "MyProject"
    project.mkdir()
    home.mkdir()
    monkeypatch.setenv("GRAPHTYN_HOME", str(home))
    (home / "registered_projects.json").write_text(json.dumps([{
        "id": "my_proj", "name": "MyProject", "path": str(project), "space_type": "project",
        "agent_ids": ["agy"], "restricted": True
    }]), encoding="utf-8")
    store = SharedMemoryStore(project)
    session = store.start_session("agy", "Tarea inicial")
    store.checkpoint(session["id"], "decision", "Título", "Contenido guardado")

    # Requester uses "antigravity", which is an alias of "agy"
    _, responses = _mcp_call(workspace, [{"jsonrpc": "2.0", "id": 30, "method": "tools/call",
        "params": {"name": "memory_project_context", "arguments": {
            "project": "MyProject", "query": "Contenido guardado",
            "requester_agent": "antigravity"}}}], env={"GRAPHTYN_HOME": str(home)})
    result = json.loads(responses[0]["result"]["content"][0]["text"])

    assert result["ok"] is True
    assert result["project"]["name"] == "MyProject"
    assert result["context"]["memories"][0]["title"] == "Título"


def test_a_server_started_in_the_home_folder_asks_for_a_project(tmp_path):
    home = tmp_path / "home"
    project = home / "work" / "app"
    project.mkdir(parents=True)
    state = home / ".graphtyn"
    state.mkdir()
    (state / "registered_projects.json").write_text(json.dumps([{
        "id": "app", "name": "app", "path": str(project), "space_type": "project"}]), encoding="utf-8")

    _, responses = _mcp_call(home, [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "graph_query_intent", "arguments": {"query": "¿Qué hace el proyecto?"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "memory_context", "arguments": {"query": "decisiones", "requester_agent": "agy"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "memory_project_context", "arguments": {
                "project": "app", "query": "decisiones", "requester_agent": "agy"}}},
    ], env={"HOME": str(home), "GRAPHTYN_HOME": str(state)})
    graph, memory, named = (json.loads(r["result"]["content"][0]["text"]) for r in responses)

    assert graph["code"] == memory["code"] == "no_project"
    assert graph["available_projects"] == [{"id": "app", "name": "app"}]
    assert named["ok"] is True and named["project"]["name"] == "app"
    assert not (home / ".graphtyn" / "index.json").exists()
