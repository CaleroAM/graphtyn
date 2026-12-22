"""Credentials pasted in a conversation must not reach the store; ordinary code must survive."""
import json

import pytest

from graphtyn.core.history_import import ProjectIdentityRegistry, import_histories
from graphtyn.core.secret_redaction import redact_secrets
from graphtyn.core.shared_memory import SharedMemoryStore

KEY = "abcdEFGH1234567890abcdEFGH12"


@pytest.mark.parametrize("template", [
    "4. vendor_api_{key} </USER_REQUEST>",
    'VENDOR_KEY="{key}" python3 - <<EOF',
    "export VENDOR_API_KEY={key}",
    '"x-api-key": "{key}"',
    '{{\\"x-api-key\\": \\"{key}\\"}}',
    "clientSecret: '{key}'",
    "https://example.test/cb?access_token={key}",
    "AWS_SECRET_ACCESS_KEY={key}",
    "Authorization: Basic {key}",
    '"Authorization": "Token {key}"',
    "glpat-{key}",
    "DB_PASSWORD={key}",
])
def test_credentials_are_redacted(template):
    text, count = redact_secrets(template.format(key=KEY))
    assert KEY not in text and "[REDACTED]" in text and count >= 1


@pytest.mark.parametrize("text", [
    "access_token = self.load()",
    "API_TOKEN = os.environ['API_TOKEN']",
    "next_token = previous_token",
    "if access_token == expected_value:",
    "access_token: string",
    "DB_PASSWORD=$DB_PASS_FILE",
    "cache_key = user_profile",
    "'sort_key': 'created_at_descending'",
    "test_api_returns_redacted_values",
    "max_tokens=100000",
    "VENDOR_API_KEY=[REDACTED]",
    '"ClientRequestToken": "99999aa9-99aa-4a9a-9a99-99aa99aa99aa"',
    "AGE_PUBLIC_KEY=age1abcdefgh1234567890abcdefgh",
    "user ALL=(ALL) NOPASSWD: /usr/bin/true",
    "let key = PrivateKey::generate_ed25519()",
])
def test_ordinary_code_is_kept(text):
    assert redact_secrets(text) == (text, 0)


@pytest.mark.parametrize("template", [
    "El token del gateway (de `config.json`):\n\n```\n{key}\n```\n\nY si el panel lo pide...",
    "La clave de la API es `{key}`, guárdala.",
    "Here is the password:\n{key}",
    "- **Port:** `18789`\n- **Token:** `{key}`",
    "| Port | `443` |\n| Token | `{key}` |",
])
def test_a_key_pasted_alone_after_a_credential_word_is_redacted(template):
    text, count = redact_secrets(template.format(key=KEY))
    assert KEY not in text and "[REDACTED]" in text and count >= 1


@pytest.mark.parametrize("text", [
    f"The commit hash for the token fix:\n```\n{KEY}\n```",
    f"Build output:\n```\n{KEY}\n```",
    "The token parser lives in:\n`graphtyn/core/secret_redaction.py`",
    "Rotate the key:\n`test_secret_redaction_value_is_long`",
    f"public key:\n{KEY}",
    f"* **Mensajes clave**: `{KEY}` y `{KEY}`",
    f"La clave sintética permanece (sesión `{KEY}`)",
    f"Crea el token y avísame cuando crees **`{KEY}`**",
])
def test_lone_values_without_a_credential_context_are_kept(text):
    assert redact_secrets(text) == (text, 0)


def test_short_human_passwords_are_redacted_in_environment_variables():
    assert redact_secrets("DB_PASSWORD=hunter2") == ("DB_PASSWORD=[REDACTED]", 1)


def test_imported_conversation_leaves_no_key_in_the_database(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    result = import_histories(project, [{
        "provider": "codex", "agent_id": "codex", "external_session_id": "s1", "source": "s1.jsonl",
        "workspace": str(project), "task": f"Configura vendor_api_{KEY}", "fingerprint": "f1",
        "messages": [{"role": "user", "content": f"Usa vendor_api_{KEY} para el servidor"},
                     {"role": "assistant", "content": f'Listo: VENDOR_KEY="{KEY}" configurado'}],
    }], consent=True)
    assert len(result["imported"]) == 1
    store = SharedMemoryStore(project)
    for path in store.db_path.parent.glob(store.db_path.name + "*"):
        assert KEY.lower().encode() not in path.read_bytes().lower(), path.name


def _bootstrap(monkeypatch, capsys, sessions, *arguments):
    from graphtyn import cli, cli_memory
    monkeypatch.setattr(cli_memory, "discover_histories", lambda *args, **kwargs: {
        "ok": True, "sessions": [dict(row) for row in sessions], "count": len(sessions), "projects": [],
        "errors": [], "warnings": [], "excluded": [], "excluded_count": 0})
    monkeypatch.setattr("sys.argv", ["graphtyn", "memory", "bootstrap", *arguments])
    cli.main()
    return json.loads(capsys.readouterr().out)


def _session(name, workspace):
    return {"provider": "codex", "agent_id": "codex", "external_session_id": name, "source": f"{name}.jsonl",
            "workspace": workspace, "task": f"vendor_api_{KEY}", "fingerprint": name, "message_count": 1,
            "messages": [{"role": "user", "content": "texto de la conversación"}]}


def test_bootstrap_preview_matches_the_import_and_writes_nothing(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("GRAPHTYN_HOME", str(home))
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir(), other.mkdir()
    ProjectIdentityRegistry().register(other)
    before = {path: path.read_bytes() for path in home.rglob("*") if path.is_file()}
    sessions = [_session("mine", str(project)), _session("theirs-1", str(other)),
                _session("theirs-2", str(other)), _session("unknown", None)]

    preview = _bootstrap(monkeypatch, capsys, sessions, "--path", str(project))

    assert [row["external_session_id"] for row in preview["sessions"]] == ["mine"]
    assert (preview["count"], preview["pending_count"], preview["discovered_count"]) == (1, 3, 4)
    assert {row["workspace"]: row["sessions"] for row in preview["pending"]} == {str(other): 2, None: 1}
    assert KEY not in json.dumps(preview) and "texto de la conversación" not in json.dumps(preview)
    assert {path: path.read_bytes() for path in home.rglob("*") if path.is_file()} == before
    assert list(project.iterdir()) == []

    applied = _bootstrap(monkeypatch, capsys, sessions, "--path", str(project), "--apply", "--consent")
    assert [row["external_session_id"] for row in applied["imported"]] == ["mine"]
    assert len(applied["ambiguous"]) == preview["pending_count"]


def test_bootstrap_archive_preview_lists_every_session(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRAPHTYN_HOME", str(tmp_path / "home"))
    archive = tmp_path / "archive"
    archive.mkdir()
    sessions = [_session("a", str(tmp_path / "x")), _session("b", None)]
    preview = _bootstrap(monkeypatch, capsys, sessions, "--archive-all", "--path", str(archive))
    assert preview["count"] == 2 and preview["pending"] == []
