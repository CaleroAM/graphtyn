"""Give an OpenCode benchmark run only the MCP servers its arm should have.

OpenCode 2.x ignores ``OPENCODE_CONFIG_CONTENT``, ``OPENCODE_CONFIG`` and ``OPENCODE_CONFIG_DIR``:
a run reads only the user's global config and an ``opencode.json`` in its working folder. A config
passed through the environment therefore never reached the run, and every server of the global
config (for example a Graphtyn entry registered for all projects) reached both arms. The run config
is now written to the working folder, with each global server the arm does not name turned off.
Older OpenCode versions still read the environment variable, which the callers keep setting.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def _servers(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mcp = config.get("mcp") or {}
    nested = mcp.get("servers") if isinstance(mcp.get("servers"), dict) else mcp
    return {name: entry for name, entry in nested.items() if isinstance(entry, dict)}


def global_servers(config_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """MCP servers of the user's global OpenCode config, in the format a project config accepts."""
    folder = config_dir or Path.home() / ".config" / "opencode"
    found: dict[str, dict[str, Any]] = {}
    for name in ("opencode.json", "opencode.jsonc"):
        try:
            config = json.loads((folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # missing, or JSONC with comments: nothing usable to switch off
        for server, entry in _servers(config).items():
            # A project entry overrides a global one only when it is complete; OpenCode 2.x
            # reports its own "disabled" key, project configs take "enabled".
            found[server] = {key: value for key, value in entry.items() if key not in {"disabled", "enabled"}}
    return found


def isolated_config(config: dict[str, Any], config_dir: Path | None = None) -> dict[str, Any]:
    """The run config plus every global MCP server it does not name, turned off.

    An entry the run names without a ``type`` (``{"enabled": false}``) is completed from the global
    one, since OpenCode 2.x ignores incomplete entries; one with no global server behind it is
    dropped, as it switches nothing off.
    """
    globals_ = global_servers(config_dir)
    named = {}
    for name, entry in _servers(config).items():
        if entry.get("type"):
            named[name] = entry
        elif globals_.get(name, {}).get("type"):
            named[name] = {**globals_[name], **entry}
    off = {name: {**entry, "enabled": False} for name, entry in globals_.items()
           if name not in named and entry.get("type")}
    return {**config, "mcp": {**off, **named}}


@contextmanager
def project_config(workspace: Path, config: dict[str, Any], config_dir: Path | None = None) -> Iterator[Path]:
    """Write ``opencode.json`` for one run and put back whatever the folder had before."""
    target = workspace / "opencode.json"
    previous = target.read_bytes() if target.is_file() else None
    target.write_text(json.dumps(isolated_config(config, config_dir), ensure_ascii=False), encoding="utf-8")
    try:
        yield target
    finally:
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            target.write_bytes(previous)
