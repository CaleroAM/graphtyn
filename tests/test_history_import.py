import json
import os
import sqlite3
import time
from pathlib import Path
import pytest

from graphtyn.core.history_import import (
    ProjectIdentityRegistry, discover_histories, import_histories, parse_history_file,
    parse_history_database, configured_sources, save_source, _materialize_source,
    import_history_archive, default_sources, sync_memory_workspace,
)
from graphtyn.core.memory_jobs import MemoryJobManager
from graphtyn.core.shared_memory import SharedMemoryStore
from graphtyn.api import main as api_main
from graphtyn.mcp_server import _validate_memory_owner


def _openclaw_history(root: Path) -> Path:
    path = root / "agents" / "agent-beta" / "sessions" / "old-session.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "sessionId": "before-graphtyn-1", "workspaceDir": str(root / "UnityCommerceDemo"),
        "messages": [
            {"role": "user", "content": "Trabajamos en el proyecto UnityCommerceDemo"},
            {"role": "assistant", "content": "Se corrigió GameManager y las pruebas pasaron."},
        ],
    }) + "\n", encoding="utf-8")
    return path


def test_openclaw_history_discovery_preserves_attribution(tmp_path):
    source = tmp_path / "openclaw"
    path = _openclaw_history(source)

    sessions = parse_history_file(path, "openclaw")
    discovered = discover_histories("openclaw", [str(source)])

    assert len(sessions) == 1
    assert sessions[0].agent_id == "openclaw/agent-beta"
    assert sessions[0].external_session_id == "before-graphtyn-1"
    assert sessions[0].workspace.endswith("UnityCommerceDemo")
    assert discovered["count"] == 1
    assert discovered["sessions"][0]["fingerprint"]


def test_openclaw_trajectory_pointer_only_imports_canonical_transcript(tmp_path):
    agents = tmp_path / "agents"
    sessions = agents / "agent-z" / "sessions"
    sessions.mkdir(parents=True)
    transcript = sessions / "canonical.jsonl"
    transcript.write_text(json.dumps({"sessionId": "session-z", "messages": [
        {"id": "user-1", "role": "user", "content": "Cambiar el color del botón de Reportes"},
        {"id": "assistant-1", "role": "assistant", "content": "Revisaré el componente del reporte."},
    ]}) + "\n", encoding="utf-8")
    trace = sessions / "runtime.trajectory.jsonl"
    trace.write_text("\n".join([
        json.dumps({"type": "prompt.submitted", "data": {"prompt": "TRACE_SECRET_PROMPT_COPY"}}),
        json.dumps({"type": "session.started", "data": {"sessionFile": str(transcript)}}),
        json.dumps({"type": "model.completed", "data": {"messages": [{"content": "TRACE_TOOL_COPY"}]}}),
    ]) + "\n", encoding="utf-8")
    (sessions / "session.trajectory-path.json").write_text(
        json.dumps({"runtimeFile": str(trace), "sessionId": "session-z", "schemaVersion": 1}),
        encoding="utf-8")

    discovered = discover_histories("openclaw", [str(agents)])

    assert discovered["count"] == 1
    session = discovered["sessions"][0]
    assert session["agent_id"] == "openclaw/agent-z"
    assert session["external_session_id"] == "session-z"
    assert session["source"] == str(transcript)
    assert session["message_count"] == 2
    # Discovery is streaming: content is reread from the canonical transcript
    # only during import, rather than copied into the preview response.
    parsed = parse_history_file(transcript, "openclaw")
    assert [message["content"] for message in parsed[0].messages] == [
        "Cambiar el color del botón de Reportes", "Revisaré el componente del reporte."]
    assert all("TRACE_" not in message["content"] for message in session["messages"])
    assert parsed[0].messages[0]["metadata"]["source_message_id"] == "user-1"


def test_openclaw_pointer_cannot_escape_selected_source(tmp_path):
    agents = tmp_path / "agents"
    sessions = agents / "agent-z" / "sessions"
    sessions.mkdir(parents=True)
    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps({"sessionId": "outside", "messages": [
        {"role": "user", "content": "do not import"}]}), encoding="utf-8")
    trace = sessions / "runtime.trajectory.jsonl"
    trace.write_text(json.dumps({"type": "session.started", "data": {"sessionFile": str(outside)}}) + "\n",
                      encoding="utf-8")
    (sessions / "session.trajectory-path.json").write_text(json.dumps({"runtimeFile": str(trace)}),
                                                           encoding="utf-8")

    discovered = discover_histories("openclaw", [str(agents)])

    assert discovered["count"] == 0
    assert discovered["warnings"]


def test_openclaw_default_sources_include_custom_runtime_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("OPENCLAW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(tmp_path / "config" / "openclaw.json"))

    sources = default_sources()["openclaw"]

    assert tmp_path / "state" / "agents" in sources
    assert tmp_path / "home" / "agents" in sources
    assert tmp_path / "config" / "agents" in sources


def test_discovery_ignores_skill_templates_that_look_like_conversations(tmp_path):
    source = tmp_path / "hermes"
    template = source / "profiles" / "dev" / "skills" / "sample" / "templates" / "prefill.json"
    template.parent.mkdir(parents=True)
    template.write_text(json.dumps({"messages": [
        {"role": "user", "content": "template prompt"},
        {"role": "assistant", "content": "template completion"},
    ]}), encoding="utf-8")
    db = source / "profiles" / "dev" / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE messages(session_id TEXT, role TEXT, content TEXT)")
    conn.executemany("INSERT INTO messages VALUES(?,?,?)", [
        ("real", "user", "real question"), ("real", "assistant", "real answer")])
    conn.commit(); conn.close()

    discovered = discover_histories("hermes", [str(source)])

    assert discovered["count"] == 1
    assert discovered["sessions"][0]["external_session_id"] == "real"


def test_invalid_ssh_history_source_is_rejected_without_execution():
    result = discover_histories("openclaw", ["ssh://bad host/tmp/history"])
    assert result["count"] == 0
    assert result["errors"] and "SSH inválido" in result["errors"][0]["error"]


def test_history_sources_are_deployment_configuration(tmp_path):
    config = tmp_path / "history-sources.json"
    save_source("openclaw", "docker://agent/home/node/.openclaw/agents", path=config)
    save_source("custom-agent", "ssh://ops@example.test/var/lib/agent", path=config)

    rows = configured_sources(config)
    assert {row["provider"] for row in rows} == {"openclaw", "custom-agent"}
    if os.name != "nt": assert config.stat().st_mode & 0o777 == 0o600


def test_history_source_is_scoped_to_one_memory_space(tmp_path, monkeypatch):
    config = tmp_path / "history-sources.json"
    source = tmp_path / "openclaw"
    path = _openclaw_history(source)
    first = tmp_path / "brain-one"; second = tmp_path / "brain-two"
    first.mkdir(); second.mkdir()
    save_source("openclaw", str(source), project_path=first, path=config)
    save_source("openclaw", str(tmp_path / "unrelated"), project_path=second, path=config)
    monkeypatch.setattr("graphtyn.core.history_import.sources_config_file", lambda: config)

    selected = discover_histories("openclaw", project_path=first)

    assert selected["count"] == 1
    assert selected["sessions"][0]["source"].endswith(str(path.relative_to(source)))
    assert selected["sessions"][0]["explicit_project_selection"] is True


def test_history_source_owner_filters_a_shared_agent_directory(tmp_path):
    source = tmp_path / "openclaw"
    path = _openclaw_history(source)

    excluded = discover_histories("openclaw", [str(source)], agent_id="openclaw/career")
    selected = discover_histories("openclaw", [str(source)], agent_id="openclaw/agent-beta")

    assert excluded["count"] == 0
    assert excluded["excluded_count"] == 1
    assert excluded["excluded"][0]["expected_agent_id"] == "openclaw/career"
    assert selected["count"] == 1
    assert selected["sessions"][0]["agent_id"] == "openclaw/agent-beta"


def test_docker_history_source_uses_read_only_archive(tmp_path, monkeypatch):
    calls = []
    class Result:
        returncode = 1
        stderr = b"not running"
    def fake_run(command, **kwargs):
        calls.append(command)
        return Result()
    monkeypatch.setattr("graphtyn.core.history_import.subprocess.run", fake_run)

    with pytest.raises(OSError):
        _materialize_source("docker://my-agent/home/node/.openclaw/agents")
    assert calls[0][:4] == ["docker", "exec", "my-agent", "tar"]
    assert not any(part in {"rm", "mv", "cp"} for part in calls[0])


def test_remote_docker_source_does_not_assume_host_or_container(monkeypatch):
    calls = []
    class Result:
        returncode = 1
        stderr = b"unavailable"
    monkeypatch.setattr("graphtyn.core.history_import.subprocess.run",
                        lambda command, **kwargs: (calls.append(command), Result())[1])
    with pytest.raises(OSError):
        _materialize_source("ssh+docker://deploy@example.test:runtime-7/var/lib/agent/history")
    assert calls[0][:9] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                            "deploy@example.test", "docker", "exec", "runtime-7"]


def test_remote_history_uses_explicit_ssh_config(tmp_path, monkeypatch):
    ssh_config = tmp_path / "graphtyn-ssh.conf"
    ssh_config.write_text("Host *\n  BatchMode yes\n", encoding="utf-8")
    calls = []

    class Result:
        returncode = 1
        stderr = b"unavailable"

    monkeypatch.setenv("GRAPHTYN_SSH_CONFIG", str(ssh_config))
    monkeypatch.setattr("graphtyn.core.history_import.subprocess.run",
                        lambda command, **kwargs: (calls.append(command), Result())[1])

    with pytest.raises(OSError):
        _materialize_source("ssh://deploy@example.test/var/lib/agent/history")

    assert calls[0][:8] == ["ssh", "-F", str(ssh_config), "-o", "BatchMode=yes",
                            "-o", "ConnectTimeout=8", "deploy@example.test"]


def test_no_persona_or_machine_identity_is_hardcoded_in_runtime():
    root = Path(__file__).parents[1] / "graphtyn"
    runtime = "\n".join(path.read_text(encoding="utf-8", errors="replace")
                        for path in root.rglob("*.py"))
    for forbidden in ("openclaw/agent-alpha", "openclaw/agent-beta", "198.51.100.27"):
        assert forbidden not in runtime


def test_codex_nested_payload_and_sqlite_histories(tmp_path):
    codex = tmp_path / "codex.jsonl"
    codex.write_text("\n".join(json.dumps(item) for item in [
        {"session_id": "codex-old", "payload": {"role": "user", "content": [{"text": "Proyecto CRM"}]}},
        {"session_id": "codex-old", "payload": {"role": "assistant", "content": [{"text": "Se añadió facturación"}]}},
    ]), encoding="utf-8")
    db = tmp_path / "hermes.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE messages(session_id TEXT, role TEXT, content TEXT, workspace TEXT)")
    conn.executemany("INSERT INTO messages VALUES(?,?,?,?)", [
        ("hermes-old", "user", "Proyecto ERP", "/work/erp"),
        ("hermes-old", "assistant", "Se corrigió inventario", "/work/erp")])
    conn.commit(); conn.close()

    codex_sessions = parse_history_file(codex, "codex")
    hermes_sessions = parse_history_database(db, "hermes")

    assert [m["content"] for m in codex_sessions[0].messages] == ["Proyecto CRM", "Se añadió facturación"]
    assert hermes_sessions[0].external_session_id == "hermes-old"
    assert hermes_sessions[0].workspace == "/work/erp"


def test_codex_environment_context_is_not_imported_as_a_user_message(tmp_path):
    path = tmp_path / "codex.jsonl"
    path.write_text("\n".join(json.dumps(item) for item in [
        {"type": "session_meta", "payload": {"id": "codex-session", "cwd": "/work/project"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "<environment_context>\n<cwd>/work/project</cwd>\n</environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "¿Qué cambió en este proyecto?"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "OpenCode dejó pendiente validar el color."}]}},
    ]) + "\n", encoding="utf-8")

    parsed = parse_history_file(path, "codex")
    preview = discover_histories("codex", [str(path)])

    assert len(parsed) == 1
    assert [item["content"] for item in parsed[0].messages] == [
        "¿Qué cambió en este proyecto?", "OpenCode dejó pendiente validar el color."]
    assert preview["count"] == 1
    assert preview["sessions"][0]["message_count"] == 2


def test_project_sync_discovers_local_coding_histories_but_keeps_ambiguous_sessions_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "graphtyn-home"))
    project = tmp_path / "openclaw-project"
    project.mkdir()
    codex_root, claude_root, agy_root = (tmp_path / name for name in ("codex", "claude", "agy"))
    for root in (codex_root, claude_root): root.mkdir()
    (codex_root / "codex.jsonl").write_text("\n".join(json.dumps(row) for row in [
        {"session_id": "codex-project", "cwd": str(project), "role": "user", "content": "Revisar OpenCode"},
        {"session_id": "codex-project", "cwd": str(project), "role": "assistant", "content": "La memoria de OpenCode debe cargarse."},
    ]), encoding="utf-8")
    (claude_root / "claude.jsonl").write_text("\n".join(json.dumps(row) for row in [
        {"session_id": "claude-project", "workspace": str(project), "role": "user", "content": "Continuar panel"},
        {"session_id": "claude-project", "workspace": str(project), "role": "assistant", "content": "Retomo desde el historial."},
    ]), encoding="utf-8")
    transcript = agy_root / "brain" / "11111111-1111-4111-8111-111111111111" / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("\n".join(json.dumps(row) for row in [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Revisar este repo"},
        {"source": "MODEL", "type": "GENERIC", "role": "assistant", "content": "AGY habló sin metadata de workspace."},
        {"source": "MODEL", "type": "GENERIC", "toolName": "read_file", "content": "contenido técnico"},
    ]), encoding="utf-8")
    source_config = tmp_path / "history-sources.json"
    monkeypatch.setattr("graphtyn.core.history_import.sources_config_file", lambda: source_config)
    monkeypatch.setattr("graphtyn.core.history_import.default_sources", lambda: {
        "codex": [codex_root], "claude": [claude_root], "antigravity": [agy_root]})

    found = discover_histories(project_path=project)
    routed = import_histories(project, found["sessions"], consent=True, dry_run=True)

    assert {item["provider"] for item in found["sessions"]} == {"codex", "claude", "antigravity"}
    agy = next(item for item in found["sessions"] if item["provider"] == "antigravity")
    parsed_agy = parse_history_file(transcript, "antigravity")[0]
    assert [(item["role"], item["content"]) for item in parsed_agy.messages] == [
        ("user", "Revisar este repo"),
        ("assistant", "AGY habló sin metadata de workspace."),
        ("tool", "contenido técnico"),
    ]
    assert routed["selected"] == 2
    assert len(routed["ambiguous"]) == 1
    assert routed["ambiguous"][0]["session"] == "11111111-1111-4111-8111-111111111111"


def test_agent_brain_sync_skips_unassociated_default_coding_sources(tmp_path, monkeypatch):
    from graphtyn.core.storage import data_home
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "graphtyn-home"))
    brain = tmp_path / "cerebro-nexus"
    brain.mkdir()
    default_root = tmp_path / "default-opencode"
    explicit_root = tmp_path / "explicit-opencode"
    default_root.mkdir(); explicit_root.mkdir()
    (default_root / "default.jsonl").write_text(
        json.dumps({"session_id": "unrelated", "role": "user", "content": "No importar"}) + "\n",
        encoding="utf-8")
    (explicit_root / "associated.jsonl").write_text(
        json.dumps({"session_id": "associated", "role": "user", "content": "Captura permitida"}) + "\n",
        encoding="utf-8")
    registrations = data_home() / "registered_projects.json"
    registrations.parent.mkdir(parents=True, exist_ok=True)
    registrations.write_text(json.dumps([{"path": str(brain), "space_type": "agent_brain",
                                          "agent_ids": ["openclaw/nexus"]}]), encoding="utf-8")
    save_source("opencode", str(explicit_root), project_path=brain, path=data_home() / "history-sources.json")
    monkeypatch.setattr("graphtyn.core.history_import.default_sources",
                        lambda: {"opencode": [default_root]})

    found = discover_histories("opencode", project_path=brain)

    assert found["count"] == 1
    assert found["sessions"][0]["external_session_id"] == "associated"
    assert str(explicit_root) in found["sessions"][0]["source"]


def test_antigravity_workspace_metadata_routes_only_matching_project_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "graphtyn-home"))
    project = tmp_path / "openclaw"
    other = tmp_path / "unrelated"
    project.mkdir()
    other.mkdir()
    agy_root = tmp_path / ".gemini" / "antigravity-cli"
    brain = agy_root / "brain"
    ids = {
        "openclaw": "11111111-1111-4111-8111-111111111111",
        "unrelated": "22222222-2222-4222-8222-222222222222",
        "unknown": "33333333-3333-4333-8333-333333333333",
    }
    for key, session_id in ids.items():
        transcript = brain / session_id / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": f"Pregunta {key}"},
            {"source": "MODEL", "type": "GENERIC", "content": f"Respuesta {key}"},
        ]) + "\n", encoding="utf-8")

    summaries = sqlite3.connect(agy_root / "conversation_summaries.db")
    summaries.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
    summaries.executemany("INSERT INTO conversation_summaries VALUES (?, ?)", [
        (ids["openclaw"], json.dumps([project.as_uri()])),
        (ids["unrelated"], json.dumps([other.as_uri()])),
    ])
    summaries.commit()
    summaries.close()

    source_config = tmp_path / "history-sources.json"
    monkeypatch.setattr("graphtyn.core.history_import.sources_config_file", lambda: source_config)
    save_source("antigravity", str(agy_root), label="AGY", project_path=project,
                agent_id="agy", path=source_config)

    found = discover_histories("antigravity", project_path=project)
    routed = import_histories(project, found["sessions"], consent=True, dry_run=True)

    assert [row["external_session_id"] for row in found["sessions"]] == [ids["openclaw"], ids["unknown"]]
    assert found["sessions"][0]["workspace"] == str(project.resolve())
    assert any(row.get("session") == ids["unrelated"] and
               row.get("reason") == "workspace de AGY pertenece a otro proyecto"
               for row in found["excluded"])
    assert routed["selected"] == 1
    assert [row["session"] for row in routed["ambiguous"]] == [ids["unknown"]]


def test_antigravity_last_conversation_cache_scopes_new_cli_session(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "graphtyn-home"))
    project = tmp_path / "openclaw"
    other = tmp_path / "other-project"
    project.mkdir()
    other.mkdir()
    agy_root = tmp_path / ".gemini" / "antigravity-cli"
    ids = {
        str(project): "44444444-4444-4444-8444-444444444444",
        str(other): "55555555-5555-4555-8555-555555555555",
    }
    for session_id in ids.values():
        transcript = agy_root / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("\n".join(json.dumps(row) for row in [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Prueba de captura"},
            {"source": "MODEL", "type": "GENERIC", "content": "Respuesta de prueba"},
        ]) + "\n", encoding="utf-8")
    latest = agy_root / "cache" / "last_conversations.json"
    latest.parent.mkdir(parents=True)
    latest.write_text(json.dumps(ids), encoding="utf-8")

    source_config = tmp_path / "history-sources.json"
    monkeypatch.setattr("graphtyn.core.history_import.sources_config_file", lambda: source_config)
    save_source("antigravity", str(agy_root), project_path=project, agent_id="agy", path=source_config)

    found = discover_histories("antigravity", project_path=project)
    routed = import_histories(project, found["sessions"], consent=True, dry_run=True)

    assert [row["external_session_id"] for row in found["sessions"]] == [ids[str(project)]]
    assert found["sessions"][0]["workspace"] == str(project.resolve())
    assert routed["selected"] == 1


def test_opencode_json_sqlite_histories_keep_only_conversation_text_and_exact_project(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "openclaw"
    project.mkdir()
    db = tmp_path / "opencode-stable.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE session(id TEXT PRIMARY KEY, directory TEXT, title TEXT, time_created INTEGER, time_updated INTEGER)")
    conn.execute("CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)")
    conn.execute("CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    conn.executemany("INSERT INTO session VALUES(?,?,?,?,?)", [
        ("opencode-project", str(project), "Cambio de UI", 1789000000000, 1789000002000),
        ("opencode-other", str(tmp_path / "other" / "openclaw"), "Otro proyecto", 1789000000000, 1789000002000),
    ])
    conn.executemany("INSERT INTO message VALUES(?,?,?,?)", [
        ("user-1", "opencode-project", 1789000000000, json.dumps({"role": "user"})),
        ("assistant-1", "opencode-project", 1789000001000, json.dumps({"role": "assistant"})),
        ("reasoning-1", "opencode-project", 1789000001500, json.dumps({"role": "assistant"})),
        ("user-2", "opencode-other", 1789000000000, json.dumps({"role": "user"})),
    ])
    conn.executemany("INSERT INTO part VALUES(?,?,?,?,?)", [
        ("part-user", "user-1", "opencode-project", 1789000000000,
         json.dumps({"type": "text", "text": "Cambia el botón de reportes a verde"})),
        ("part-assistant", "assistant-1", "opencode-project", 1789000001000,
         json.dumps({"type": "text", "text": "Se actualizará el estilo y sus pruebas."})),
        ("part-reasoning", "reasoning-1", "opencode-project", 1789000001500,
         json.dumps({"type": "reasoning", "text": "PRIVATE_REASONING_SHOULD_NOT_IMPORT"})),
        ("part-tool", "reasoning-1", "opencode-project", 1789000001600,
         json.dumps({"type": "tool", "output": "PRIVATE_TOOL_OUTPUT_SHOULD_NOT_IMPORT"})),
        ("part-other", "user-2", "opencode-other", 1789000000000,
         json.dumps({"type": "text", "text": "Texto de otro proyecto"})),
    ])
    conn.commit(); conn.close()

    monkeypatch.setattr("graphtyn.core.history_import.default_sources",
                        lambda: {"opencode": [db]})
    discovery = discover_histories("opencode", project_path=project)
    parsed = parse_history_database(db, "opencode")
    scoped_parse = parse_history_database(db, "opencode", session_ids={"opencode-project"})
    preview = import_histories(project, discovery["sessions"], consent=True, dry_run=True)

    project_session = next(item for item in parsed if item.external_session_id == "opencode-project")
    assert [item.external_session_id for item in scoped_parse] == ["opencode-project"]
    assert project_session.agent_id == "opencode"
    assert project_session.workspace == str(project)
    assert [(item["role"], item["content"]) for item in project_session.messages] == [
        ("user", "Cambia el botón de reportes a verde"),
        ("assistant", "Se actualizará el estilo y sus pruebas."),
    ]
    assert project_session.messages[0]["metadata"]["source_message_id"] == "user-1"
    assert discovery["count"] == 2
    assert preview["selected"] == 1
    assert preview["sessions"][0]["external_session_id"] == "opencode-project"
    assert len(preview["ambiguous"]) == 1
    assert preview["ambiguous"][0]["reason"] == "ruta de proyecto no coincide exactamente"
    applied = sync_memory_workspace(project, provider="opencode", provider_model="deterministic", enrich=False)
    repeated = sync_memory_workspace(project, provider="opencode", provider_model="deterministic", enrich=False)
    assert applied["ok"] and applied["import"]["selected"] == 1
    assert len(applied["import"]["imported"]) == 1
    assert len(applied["import"]["ambiguous"]) == 1
    assert repeated["import"]["imported"] == [] and len(repeated["import"]["reused"]) == 1
    stored = SharedMemoryStore(project).session_detail(applied["import"]["imported"][0]["session_id"])
    assert [message["content"] for message in stored["messages"]] == [
        "Cambia el botón de reportes a verde", "Se actualizará el estilo y sus pruebas."]
    assert all("PRIVATE_" not in message["content"] for message in stored["messages"])


def test_opencode_default_source_prefers_database_file(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".local" / "share" / "opencode"
    root.mkdir(parents=True)
    database = root / "opencode-stable.db"
    database.touch()

    assert default_sources()["opencode"] == [database]


def test_openclaw_sqlite_transcript_events_are_imported_with_roles(tmp_path):
    db = tmp_path / "agents" / "career" / "agent" / "openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE session_windows(session_id TEXT PRIMARY KEY, session_key TEXT, display_name TEXT, agent_harness_id TEXT, started_at INTEGER)")
    conn.execute("CREATE TABLE transcript_events(session_id TEXT, seq INTEGER, event_json TEXT, created_at INTEGER, PRIMARY KEY(session_id,seq))")
    conn.execute("INSERT INTO session_windows VALUES(?,?,?,?,?)", ("new-session", "main", "Asesorías", "career", 1789000000000))
    conn.executemany("INSERT INTO transcript_events VALUES(?,?,?,?)", [
        ("new-session", 1, json.dumps({"type": "message", "id": "u1", "message": {"role": "user", "content": "Diseña la aplicación"}}), 1789000000000),
        ("new-session", 2, json.dumps({"type": "message", "id": "a1", "message": {"role": "assistant", "content": [{"type": "text", "text": "Primero definiremos el alcance."}]}}), 1789000001000),
    ])
    conn.commit(); conn.close()

    sessions = parse_history_database(db, "openclaw")

    assert len(sessions) == 1
    assert sessions[0].agent_id == "openclaw/career"
    assert sessions[0].external_session_id == "new-session"
    assert [(item["role"], item["content"]) for item in sessions[0].messages] == [
        ("user", "Diseña la aplicación"), ("assistant", "Primero definiremos el alcance.")]
    assert sessions[0].messages[0]["metadata"]["source_message_id"] == "u1"


def _openclaw_db_with_compressed_prompt(tmp_path, compress):
    db = tmp_path / "agents" / "career" / "agent" / "openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE transcript_events(session_id TEXT, seq INTEGER, event_json TEXT, created_at INTEGER, "
                 "event_zstd BLOB, PRIMARY KEY(session_id,seq))")
    prompt = {"type": "message", "id": "u2", "message": {"role": "user", "content": "Un prompt largo " * 200}}
    conn.executemany("INSERT INTO transcript_events VALUES(?,?,?,?,?)", [
        ("s", 1, json.dumps({"type": "message", "id": "u1", "message": {"role": "user", "content": "¿Sí puedes?"}}),
         1789000000000, None),
        ("s", 2, None, 1789000001000, compress(json.dumps(prompt).encode())),
        ("s", 3, json.dumps({"type": "message", "id": "a1", "message": {"role": "assistant", "content": "Sí."}}),
         1789000002000, None),
    ])
    conn.commit(); conn.close()
    return db


def test_openclaw_compressed_transcript_events_are_imported(tmp_path):
    zstandard = pytest.importorskip("zstandard")
    db = _openclaw_db_with_compressed_prompt(tmp_path, zstandard.ZstdCompressor().compress)

    messages = parse_history_database(db, "openclaw")[0].messages

    assert [item["metadata"]["source_message_id"] for item in messages] == ["u1", "u2", "a1"]
    assert messages[1]["content"].startswith("Un prompt largo")


def test_openclaw_compressed_events_fall_back_to_the_zstd_program(tmp_path, monkeypatch):
    import shutil
    zstandard = pytest.importorskip("zstandard")
    if not shutil.which("zstd"):
        pytest.skip("zstd program not installed")
    db = _openclaw_db_with_compressed_prompt(tmp_path, zstandard.ZstdCompressor().compress)
    monkeypatch.setattr("graphtyn.core.openclaw_transcript._in_process_decompressor", lambda: None)

    messages = parse_history_database(db, "openclaw")[0].messages

    assert [item["metadata"]["source_message_id"] for item in messages] == ["u1", "u2", "a1"]


def test_openclaw_unreadable_compressed_events_are_reported_not_hidden(tmp_path, monkeypatch, caplog):
    db = _openclaw_db_with_compressed_prompt(tmp_path, lambda data: b"not a zstd frame")
    monkeypatch.setattr("graphtyn.core.openclaw_transcript._in_process_decompressor", lambda: None)
    monkeypatch.setattr("graphtyn.core.openclaw_transcript.shutil.which", lambda name: None)

    messages = parse_history_database(db, "openclaw")[0].messages

    assert [item["metadata"]["source_message_id"] for item in messages] == ["u1", "a1"]
    assert "1 of 1 compressed OpenClaw events could not be read" in caplog.text


def test_antigravity_transcript_schema_and_brain_id(tmp_path):
    brain = tmp_path / "brain" / "8d7d6b91-6165-4f42-a275-7a79623c9ce9" / ".system_generated" / "logs"
    brain.mkdir(parents=True)
    path = brain / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(item) for item in [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Analiza el proyecto"},
        {"source": "SYSTEM", "type": "CHECKPOINT", "content": "ruido"},
        {"source": "MODEL", "type": "GENERIC", "content": "Resultado verificado"},
        {"source": "MODEL", "type": "GENERIC", "content": "Resultado verificado"},
    ]) + "\n", encoding="utf-8")
    sessions = parse_history_file(path, "antigravity")
    assert len(sessions) == 1
    assert sessions[0].external_session_id == "8d7d6b91-6165-4f42-a275-7a79623c9ce9"
    assert sessions[0].agent_id == "antigravity/agy"
    assert sessions[0].agent_id != sessions[0].external_session_id
    assert [m["role"] for m in sessions[0].messages] == ["user"]


def test_jsonl_parser_skips_oversized_record_without_oom(tmp_path):
    path = tmp_path / "large.jsonl"
    path.write_text(json.dumps({"role": "user", "content": "ok"}) + "\n" +
                    "{" + "x" * (8 * 1024 * 1024 + 100) + "}\n" +
                    json.dumps({"role": "assistant", "content": "respuesta"}) + "\n", encoding="utf-8")
    sessions = parse_history_file(path, "codex")
    assert len(sessions) == 1
    assert [m["content"] for m in sessions[0].messages] == ["ok", "respuesta"]


def test_historical_import_is_idempotent_and_searchable(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "UnityCommerceDemo"
    project.mkdir()
    source = tmp_path / "openclaw"
    _openclaw_history(source)
    sessions = discover_histories("openclaw", [str(source)])["sessions"]
    # The importer routes path-based project evidence only by an exact
    # registered workspace path; the test explicitly associates this session.
    sessions[0]["workspace"] = str(project)

    first = import_histories(project, sessions, consent=True, provider="deterministic")
    second = import_histories(project, sessions, consent=True, provider="deterministic")
    found = SharedMemoryStore(project).search("GameManager pruebas", requester_agent="codex")

    assert first["ok"] and len(first["imported"]) == 1
    assert second["imported"] == [] and len(second["reused"]) == 1
    assert found and found[0]["agent_id"] == "openclaw/agent-beta"


def test_historical_import_does_not_invent_source_time_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "codex-project"
    project.mkdir()
    session = {"provider": "codex", "agent_id": "codex", "external_session_id": "no-source-time",
               "task": "Imported without original timestamps", "source": "session.jsonl",
               "workspace": None, "explicit_project_selection": True,
               "messages": [{"role": "user", "content": "Resume the deployment work"},
                            {"role": "assistant", "content": "The last deploy used blue green."}]}

    result = import_histories(project, [session], consent=True)
    store = SharedMemoryStore(project)
    exported = store.export_snapshot(include_messages=True)
    imported = [row for row in exported["messages"] if row["session_id"] in {
        item["session_id"] for item in result["imported"]}]

    assert result["ok"] and len(imported) == 2
    assert all(message["metadata"]["capture_mode"] == "historical_import" for message in imported)
    assert all("occurred_at" not in message["metadata"] for message in imported)
    assert store.recent_activity() == []


def test_project_identity_recognizes_renamed_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "graphtyn"
    project.mkdir()
    registry = ProjectIdentityRegistry()
    saved = registry.register(project, ["aether-graph"])

    assert registry.resolve("conversation in aether-graph")["id"] == saved["id"]
    assert registry.resolve(str(project))["canonical_name"] == "graphtyn"


def test_import_does_not_mix_unknown_project_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "graphtyn"; project.mkdir()
    session = {"provider": "openclaw", "agent_id": "openclaw/agent-beta", "external_session_id": "other",
               "task": "Other project", "workspace": "/work/UnityCommerceDemo", "source": "history.jsonl",
               "messages": [{"role": "user", "content": "Change GameManager"}], "fingerprint": "other1"}

    result = import_histories(project, [session], consent=True, dry_run=True)

    assert result["selected"] == 0
    assert result["ambiguous"][0]["suggested_project"] == "UnityCommerceDemo"


def test_historical_import_enforces_configured_agent_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    brain = tmp_path / "cerebro-evi"; brain.mkdir()
    sessions = [
        {"provider": "openclaw", "agent_id": "openclaw/main", "external_session_id": "main-1",
         "task": "Main", "source": "main.jsonl", "workspace": None, "explicit_project_selection": True,
         "messages": [{"role": "user", "content": "Actualizar coordinador"}]},
        {"provider": "openclaw", "agent_id": "openclaw/career", "external_session_id": "career-1",
         "task": "Career", "source": "career.jsonl", "workspace": None, "explicit_project_selection": True,
         "messages": [{"role": "user", "content": "Preparar CV"}]},
    ]

    result = import_histories(brain, sessions, consent=True, agent_ids=["openclaw/main"])
    visible = SharedMemoryStore(brain).list_sessions_page(agent_ids=["openclaw/main"])

    assert result["selected"] == 1 and len(result["imported"]) == 1
    assert result["excluded"][0]["agent_id"] == "openclaw/career"
    assert [row["agent_id"] for row in visible["sessions"]] == ["openclaw/main"]


def test_mcp_memory_write_rejects_foreign_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    brain = tmp_path / "cerebro-evi"; brain.mkdir()
    save_source("openclaw", str(tmp_path / "agents" / "main"), project_path=brain,
                agent_id="openclaw/main")
    from graphtyn.core.storage import data_home
    registrations = data_home() / "registered_projects.json"
    registrations.parent.mkdir(parents=True, exist_ok=True)
    registrations.write_text(json.dumps([{"path": str(brain), "space_type": "agent_brain",
                                          "agent_ids": []}]), encoding="utf-8")

    _validate_memory_owner(brain, "openclaw/main")
    with pytest.raises(PermissionError, match="no está autorizado"):
        _validate_memory_owner(brain, "openclaw/career")


def test_explicit_archive_import_keeps_all_projects_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    archive = tmp_path / "historical-agent-memory"; archive.mkdir()
    sessions = [{"provider": "custom", "agent_id": "custom/alfa", "external_session_id": "one",
        "task": "Legacy", "workspace": "/srv/another-project", "source": "legacy.jsonl",
        "messages": [{"role": "user", "content": "Remember billing migration"}], "fingerprint": "archive1"}]

    first = import_history_archive(archive, sessions, consent=True)
    second = import_history_archive(archive, sessions, consent=True)
    exported = SharedMemoryStore(archive).export_snapshot(include_messages=True)

    assert len(first["imported"]) == 1 and first["ambiguous"] == []
    assert len(second["reused"]) == 1
    assert exported["messages"][0]["metadata"]["original_workspace"] == "/srv/another-project"


def test_historical_session_can_grow_after_it_was_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    archive = tmp_path / "archive"; archive.mkdir()
    base = {"provider": "agent", "agent_id": "agent/one", "external_session_id": "same",
            "task": "Growing", "source": "one.jsonl", "workspace": None}
    first = {**base, "fingerprint": "v1", "messages": [{"role": "user", "content": "first"}]}
    grown = {**base, "fingerprint": "v2", "messages": [{"role": "user", "content": "first"},
        {"role": "assistant", "content": "second"}]}

    import_history_archive(archive, [first], consent=True)
    result = import_history_archive(archive, [grown], consent=True)
    exported = SharedMemoryStore(archive).export_snapshot(include_messages=True)

    assert len(result["imported"]) == 1 and result["errors"] == []
    assert [(m["role"], m["content"]) for m in exported["messages"]] == [
        ("user", "first"), ("assistant", "second")]


def test_memory_job_persists_progress_and_result(tmp_path):
    manager = MemoryJobManager(tmp_path / "jobs")
    job = manager.create("discover", {})
    manager.run(job["id"], lambda update: (update(50, "half"), {"sessions": 3})[1])
    for _ in range(100):
        current = manager.get(job["id"])
        if current["status"] == "completed": break
        time.sleep(.01)

    assert current["progress"] == 100
    assert current["result"] == {"sessions": 3}


def test_v1_role_auth_and_discovery_job(tmp_path, monkeypatch):
    source = tmp_path / "openclaw"
    _openclaw_history(source)
    monkeypatch.setenv("GRAPHTYN_MEMORY_TOKENS", json.dumps({"read": "reader", "admin": "admin"}))
    monkeypatch.setattr(api_main, "memory_jobs", MemoryJobManager(tmp_path / "api-jobs"))

    denied = api_main.import_discover({"provider": "openclaw", "sources": [str(source)]}, "Bearer read")
    started = api_main.import_discover({"provider": "openclaw", "sources": [str(source)]}, "Bearer admin")
    assert denied.status_code == 403
    job_id = started["job"]["id"]
    for _ in range(100):
        job = api_main.memory_jobs.get(job_id)
        if job["status"] == "completed": break
        time.sleep(.01)
    assert job["result"]["count"] == 1


def test_v1_source_catalog_combines_builtins_and_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    save_source("company-agent", str(tmp_path / "history"))
    result = api_main.import_sources(None)
    assert "company-agent" in result["providers"]
    assert any(row["provider"] == "company-agent" for row in result["sources"])


def test_v1_token_project_acl_and_rate_limit(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"; allowed.mkdir()
    blocked = tmp_path / "blocked"; blocked.mkdir()
    monkeypatch.setenv("GRAPHTYN_MEMORY_TOKENS", json.dumps({
        "scoped": {"role": "writer", "projects": [str(allowed)]}}))
    monkeypatch.setenv("GRAPHTYN_MEMORY_RATE_LIMIT", "1")
    api_main._RATE_EVENTS.clear()

    role, first = api_main._require_role("Bearer scoped", "reader", str(allowed))
    _, blocked_response = api_main._require_role("Bearer scoped", "reader", str(blocked))
    _, limited = api_main._require_role("Bearer scoped", "reader", str(allowed))

    assert role == "writer" and first is None
    assert blocked_response.status_code == 403
    assert limited.status_code == 429


def test_export_and_retention_protect_verified_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    project = tmp_path / "project"; project.mkdir()
    store = SharedMemoryStore(project)
    session = store.start_session("codex", "governance", capture_enabled=True)
    proposed = store.checkpoint(session["id"], "fact", "Old proposal", "temporary", status="proposed")
    verified = store.checkpoint(session["id"], "fact", "Verified", "durable", status="verified")
    with store._connect() as conn:
        conn.execute("UPDATE memories SET updated_at=0 WHERE id IN (?,?)", (proposed["id"], verified["id"]))

    preview = store.apply_retention(1)
    applied = store.apply_retention(1, dry_run=False)
    exported = store.export_snapshot(include_messages=False)

    assert proposed["id"] in preview["memory_ids"] and verified["id"] not in preview["memory_ids"]
    assert applied["affected"] == 1
    assert [m["id"] for m in exported["memories"]] == [verified["id"]]
    assert exported["messages"] == []


def test_federated_v1_context_lists_preintegration_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("GRAPHTYN_MEMORY_TOKENS", raising=False)
    api_main._RATE_EVENTS.clear()
    for name, agent in (("UnityCommerceDemo", "antigravity"), ("graphtyn", "openclaw/agent-beta")):
        project = tmp_path / name; project.mkdir()
        ProjectIdentityRegistry().register(project)
        store = SharedMemoryStore(project)
        session = store.start_session(agent, f"Trabajo histórico en {name}")
        store.checkpoint(session["id"], "outcome", f"Proyecto histórico {name}",
                         f"Antes de Graphtyn se trabajó en {name}", status="observed",
                         metadata={"capture_mode": "historical_import", "occurred_at": 1})

    result = api_main.memory_v1_context({"query": "¿Qué proyectos teníamos antes de Graphtyn?",
        "requester_agent": "openclaw", "scope": {"projects": ["*"]}, "token_budget": 1200}, None)

    assert len(result["stores_consulted"]) == 2
    assert {Path(item["store"]).name for item in result["memories"]} == {"UnityCommerceDemo", "graphtyn"}
    assert {item["canonical_name"] for item in result["projects"]} == {"UnityCommerceDemo", "graphtyn"}


def test_optional_memory_encryption_hides_plaintext_at_rest(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("GRAPHTYN_MEMORY_ENCRYPTION_KEY", "test-only-secret")
    project = tmp_path / "encrypted"; project.mkdir()
    store = SharedMemoryStore(project)
    session = store.start_session("codex", "Encrypted", capture_enabled=True)
    message = store.append_message(session["id"], "user", "private roadmap phrase")
    memory = store.checkpoint(session["id"], "decision", "Private decision", "private implementation phrase")
    raw = store.db_path.read_bytes()

    assert b"private roadmap phrase" not in raw
    assert b"private implementation phrase" not in raw
    assert store.get_message(message["id"], "codex")["content"] == "private roadmap phrase"
    assert store.get(memory["id"], "codex")["content"] == "private implementation phrase"



def test_memory_bootstrap_preview_uses_module_level_history_imports(tmp_path, monkeypatch, capsys):
    from graphtyn import cli

    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    source = tmp_path / "empty-openclaw-history"
    workspace = tmp_path / "workspace"
    source.mkdir()
    workspace.mkdir()
    monkeypatch.setattr("sys.argv", [
        "graphtyn", "memory", "bootstrap", "--provider", "openclaw",
        "--source", str(source), "--path", str(workspace),
    ])

    cli.main()

    result = json.loads(capsys.readouterr().out)
    assert result["dry_run"] is True
    assert result["count"] == 0


def test_import_reads_project_paths_and_brain_policy_once_per_call(tmp_path, monkeypatch):
    """A watcher re-imports every known session each cycle; per-session lookups made it cost a CPU core."""
    from graphtyn.core import history_import, openclaw_integration

    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    projects = [tmp_path / f"p{index}" for index in range(5)]
    for project in projects:
        project.mkdir()
        ProjectIdentityRegistry().register(project)
    calls = {"list": 0, "installations": 0}
    real_list, real_installations = ProjectIdentityRegistry.list, openclaw_integration.list_installations

    def counted_list(self):
        calls["list"] += 1
        return real_list(self)

    def counted_installations(*args, **kwargs):
        calls["installations"] += 1
        return real_installations(*args, **kwargs)

    monkeypatch.setattr(history_import.ProjectIdentityRegistry, "list", counted_list)
    monkeypatch.setattr(openclaw_integration, "list_installations", counted_installations)
    sessions = [{"provider": "codex", "external_session_id": f"s{index}", "agent_id": "codex",
                 "workspace": str(projects[index % 2]), "messages": []} for index in range(200)]

    result = import_histories(projects[0], sessions, consent=True, dry_run=True)

    assert result["selected"] == 100 and len(result["ambiguous"]) == 100
    assert result["ambiguous"][0]["suggested_project"] == projects[1].name
    assert calls == {"list": 1, "installations": 1}


def test_preview_reuses_an_unchanged_transcript_and_rereads_a_changed_one(tmp_path, monkeypatch):
    import json as _json
    from graphtyn.core import history_stream

    transcript = tmp_path / "session.jsonl"
    line = {"sessionId": "s1", "type": "user", "message": {"role": "user", "content": "hola"},
            "cwd": str(tmp_path)}
    transcript.write_text(_json.dumps(line) + "\n", encoding="utf-8")
    parsed = []
    real = history_stream._preview_jsonl_uncached
    monkeypatch.setattr(history_stream, "_preview_jsonl_uncached",
                        lambda *args: parsed.append(args[0]) or real(*args))
    monkeypatch.setattr(history_stream, "_PREVIEW_CACHE", {})

    first = history_stream.preview_jsonl(transcript, "claude")
    first["sessions"][0]["workspace"] = "annotated by the caller"
    second = history_stream.preview_jsonl(transcript, "claude")
    assert len(parsed) == 1
    assert second["sessions"][0]["workspace"] != "annotated by the caller"
    assert second["sessions"][0]["message_count"] == 1

    with transcript.open("a", encoding="utf-8") as stream:
        stream.write(_json.dumps({**line, "message": {"role": "assistant", "content": "qué tal"},
                                  "type": "assistant"}) + "\n")
    third = history_stream.preview_jsonl(transcript, "claude")
    assert len(parsed) == 2
    assert third["sessions"][0]["message_count"] == 2
    assert third["sessions"][0]["fingerprint"] != second["sessions"][0]["fingerprint"]


def _claude_transcript_with_request_copy(path: Path) -> Path:
    turn = {"sessionId": "s-1", "cwd": "/work/app"}
    rows = [
        {**turn, "type": "user", "uuid": "u1", "timestamp": "2026-12-06T18:14:20Z",
         "message": {"role": "user", "content": "Revisa la licencia de los efectos"}},
        {**turn, "type": "assistant", "uuid": "a1", "timestamp": "2026-12-06T18:14:26Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "La licencia permite uso comercial."}]}},
        # Claude Code logs the request it sent: earlier turns again, without id or time.
        {"type": "api-request-blob", "sessionId": "s-1", "hash": "h1",
         "message": {"role": "user", "content": "Revisa la licencia de los efectos"}},
        {"type": "api-request-blob", "sessionId": "s-1", "hash": "h2",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "La licencia permite uso comercial."}]}},
        # A message typed while Claude was still working exists only as this attachment.
        {**turn, "type": "attachment", "uuid": "q1", "timestamp": "2026-12-06T18:15:00Z",
         "attachment": {"type": "queued_command", "prompt": "Y revisa también la de las fuentes",
                        "commandMode": "prompt"}},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_claude_request_copies_are_not_read_as_new_messages(tmp_path):
    from graphtyn.core.history_stream import preview_jsonl

    path = _claude_transcript_with_request_copy(tmp_path / "s-1.jsonl")

    [session] = parse_history_file(path, "claude")
    assert [(m["role"], m["content"]) for m in session.messages] == [
        ("user", "Revisa la licencia de los efectos"),
        ("assistant", "La licencia permite uso comercial."),
        ("user", "Y revisa también la de las fuentes"),
    ]
    assert all(m["metadata"].get("occurred_at") for m in session.messages)
    assert session.messages[-1]["metadata"]["source_message_id"] == "q1"
    assert preview_jsonl(path, "claude")["sessions"][0]["message_count"] == 3
