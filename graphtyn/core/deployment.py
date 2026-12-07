"""Portable setup and service artifacts without machine-specific assumptions."""
from __future__ import annotations
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from .history_import import SourceOwnerConflict, default_sources, save_source
from .memory_scope import ensure_project_memory_scope
from .storage import data_home, secure_private_file, unsafe_project_root

DASHBOARD_URL = "http://127.0.0.1:9210"


def _save_discovered_source(row: dict[str, Any]) -> dict[str, Any]:
    """Register a discovered source without taking it from the project or agent that owns it."""
    try:
        return save_source(row["provider"], row["source"], label="setup discovery")
    except SourceOwnerConflict as conflict:
        return {"provider": conflict.provider, "source": conflict.source, **conflict.previous,
                "kept_owner": True}


def initialize_project(project: Path) -> dict[str, Any]:
    """Create project metadata and an idempotent gitignore entry."""
    project = project.expanduser().resolve()
    if reason := unsafe_project_root(project):
        raise ValueError(reason + "; indica la ruta del repositorio concreto")
    project.mkdir(parents=True, exist_ok=True)
    gitignore = project / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    from .project_integrations import ensure_project_identity
    identity = ensure_project_identity(project)
    return {"ok": True, "project": str(project),
            "metadata": str(project / ".graphtyn" / "graphtyn.json"),
            "project_id": identity["id"], "gitignore": str(gitignore),
            "gitignore_added": ".graphtyn/" not in existing.splitlines()}


def build_local_index(project: Path, *, respect_git: bool = True) -> dict[str, Any]:
    """Build and persist the deterministic index without requiring the daemon."""
    from .ast_parser import ASTParser
    from .index_scope import IndexScope
    from .storage import project_store_dir
    project = project.expanduser().resolve()
    index_dir = project_store_dir(data_home(), project)
    index_dir.mkdir(parents=True, exist_ok=True)
    graph = ASTParser().scan_directory(
        project, respect_git=respect_git, cache_path=index_dir / "structural_cache.json",
        scope=IndexScope.load(index_dir),
    )
    graph.setdefault("metadata", {}).update({
        "indexed_with": "onboarding_ast_pure", "status": "ok",
        "path": str(project), "respect_git": respect_git,
    })
    target, temporary = index_dir / "index.json", index_dir / "index.tmp"
    temporary.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)
    return {"ok": True, "nodes": len(graph.get("nodes", [])),
            "links": len(graph.get("links", [])), "index": str(target), "graph": graph}


def native_service_kind(system: str | None = None) -> str:
    current = (system or platform.system()).casefold()
    if current == "windows":
        return "windows"
    if current == "linux" and shutil.which("systemctl"):
        return "systemd"
    raise RuntimeError("no hay gestor nativo compatible; use --kind compose o graphtyn serve")


def _graphtyn_executable() -> str:
    name = "graphtyn.exe" if platform.system().casefold() == "windows" else "graphtyn"
    adjacent = Path(sys.executable).absolute().with_name(name)
    return str(adjacent) if adjacent.is_file() else (shutil.which("graphtyn") or "graphtyn")

def detect_environment(project: Path) -> dict[str, Any]:
    sources = []
    for provider, candidates in default_sources().items():
        for path in candidates:
            if path.exists(): sources.append({"provider": provider, "source": str(path)})
    return {"project": str(project.resolve()), "state_home": str(data_home()),
            "commands": {name: bool(shutil.which(name)) for name in ("docker", "ssh", "ollama", "git")},
            "sources": sources, "container": Path("/.dockerenv").exists(),
            "warnings": ([] if project.exists() else ["project_path_missing"])}

def apply_setup(project: Path, *, agents: list[str], sources: list[dict[str, str]],
                create_token: bool = True, tool_profile: str | None = None,
                memory_enabled: bool = False, memory_agents: list[str] | None = None) -> dict[str, Any]:
    from .agent_installer import install_agent, resolve_tool_profile
    from .project_integrations import ensure_project_identity, project_integration_status
    project = project.expanduser().resolve(); project.mkdir(parents=True, exist_ok=True)
    if reason := unsafe_project_root(project):
        raise ValueError(reason + "; indica la ruta del repositorio concreto")
    identity = ensure_project_identity(project)
    memory_scope = (ensure_project_memory_scope(project, agent_ids=memory_agents or agents)
                    if memory_enabled else None)
    resolved_profile = resolve_tool_profile(project, tool_profile, memory_enabled=memory_enabled)
    installed = install_agent(project, agents, tool_profile=resolved_profile) if agents else []
    configured = [_save_discovered_source(row) for row in sources]
    token_file = None
    if create_token:
        token_file = data_home() / "memory-tokens.json"
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(json.dumps({secrets.token_urlsafe(32): {"role": "admin", "projects": [str(project)]}}, indent=2), encoding="utf-8")
        secure_private_file(token_file)
    # Preserve the 0.6.0 `agents` mapping while exposing the deduplicated list
    # explicitly for newer clients.
    agent_files = {agent: installed for agent in agents}
    return {"ok": True, "project": str(project), "project_id": identity["id"],
            "tool_profile": resolved_profile, "memory_scope": memory_scope,
            "integrations": project_integration_status(project), "agents": agent_files,
            "platforms": agents, "files": installed, "sources": configured,
            "token_file": str(token_file) if token_file else None}

def service_artifact(project: Path, *, kind: str, output: Path, interval: float = 10,
                     watch: bool = False, host: str | list[str] | None = "127.0.0.1", port: int = 9210,
                     tokens_file: Path | None = None, embed_model: str | None = None,
                     ollama_host: str | None = None) -> Path:
    project, output = project.resolve(), output.expanduser().resolve()
    from .listen import LOOPBACK, listen_hosts
    hosts = listen_hosts(host)
    host_flags = " ".join(f"--host {item}" for item in hosts)
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("port debe estar entre 1 y 65535")
    tokens_file = tokens_file.expanduser().resolve() if tokens_file else None
    if any(item not in LOOPBACK for item in hosts) and not tokens_file:
        raise ValueError("un servicio expuesto fuera de loopback requiere --tokens-file")
    if tokens_file:
        try:
            token_entries = json.loads(tokens_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("--tokens-file debe existir y contener JSON válido") from None
        if not isinstance(token_entries, dict) or not token_entries:
            raise ValueError("--tokens-file debe contener al menos un token")
    embed_model = str(embed_model or "").strip()
    if embed_model and not re.fullmatch(r"[A-Za-z0-9._:/-]+", embed_model):
        raise ValueError("modelo de embeddings inválido")
    ollama_host = str(ollama_host or "").strip().rstrip("/")
    if ollama_host and not re.fullmatch(r"https?://[A-Za-z0-9._:\[\]-]+", ollama_host):
        raise ValueError("OLLAMA_HOST inválido")
    output.parent.mkdir(parents=True, exist_ok=True)
    if kind == "auto": kind = native_service_kind()
    environment = ""
    if tokens_file:
        environment += f"Environment=GRAPHTYN_MEMORY_TOKENS_FILE={tokens_file}\n"
    if embed_model:
        environment += f"Environment=GRAPHTYN_EMBED_MODEL={embed_model}\n"
    if ollama_host:
        environment += f"Environment=OLLAMA_HOST={ollama_host}\n"
    if kind == "systemd":
        # Do not resolve the interpreter symlink: virtualenv/pipx launchers live
        # beside sys.executable even when it points into Nix/store or /usr.
        executable = _graphtyn_executable()
        watch_flag = " --watch" if watch else ""
        content = f"""[Unit]\nDescription=Graphtyn persistent dashboard\nAfter=network-online.target\nWants=network-online.target\n\n[Service]\nType=simple\nEnvironment=GRAPHTYN_HOME={data_home()}\nEnvironment=GRAPHTYN_WATCH_INTERVAL={max(1.0, float(interval)):g}\n{environment}ExecStart=\"{executable}\" serve {host_flags} --port {port}{watch_flag} --path \"{project}\"\nRestart=on-failure\nRestartSec=3\nCPUWeight=20\nIOWeight=20\nNoNewPrivileges=true\nPrivateTmp=true\n\n[Install]\nWantedBy=default.target\n"""
    elif kind == "windows":
        executable = _graphtyn_executable()
        watch_flag = " --watch" if watch else ""
        windows_environment = ""
        if tokens_file: windows_environment += f'set "GRAPHTYN_MEMORY_TOKENS_FILE={tokens_file}"\r\n'
        if embed_model: windows_environment += f'set "GRAPHTYN_EMBED_MODEL={embed_model}"\r\n'
        if ollama_host: windows_environment += f'set "OLLAMA_HOST={ollama_host}"\r\n'
        content = (f'@echo off\r\nsetlocal\r\nset "GRAPHTYN_HOME={data_home()}"\r\n'
                   f'set "GRAPHTYN_WATCH_INTERVAL={max(1.0, float(interval)):g}"\r\n'
                   f'{windows_environment}'
                   f'"{executable}" serve {host_flags} --port {port}{watch_flag} --path "{project}"\r\n')
    elif kind == "compose":
        published = ", ".join(f'"{"127.0.0.1" if item in {"localhost", "::1"} else item}:{port}:{port}"' for item in hosts)
        secret_file = tokens_file or Path("./memory-tokens.json")
        optional_embedding = (f"      GRAPHTYN_EMBED_MODEL: {embed_model}\n" if embed_model else "")
        optional_ollama = (f"      OLLAMA_HOST: {ollama_host}\n" if ollama_host else "")
        content = f"""services:\n  graphtyn:\n    image: graphtyn:latest\n    command: [\"serve\",\"--host\",\"0.0.0.0\",\"--port\",\"{port}\",\"--path\",\"/workspace\",\"--watch\"]\n    ports: [{published}]\n    volumes:\n      - {project}:/workspace:ro\n      - graphtyn-state:/state\n    environment:\n      GRAPHTYN_HOME: /state\n      GRAPHTYN_MEMORY_TOKENS_FILE: /run/secrets/graphtyn_tokens\n{optional_embedding}{optional_ollama}    secrets: [graphtyn_tokens]\n    restart: unless-stopped\nsecrets:\n  graphtyn_tokens:\n    file: {secret_file}\nvolumes:\n  graphtyn-state:\n"""
    else: raise ValueError("kind debe ser auto, systemd, windows o compose")
    output.write_text(content, encoding="utf-8"); return output


def default_service_output(kind: str) -> Path:
    if kind == "auto": kind = native_service_kind()
    if kind == "systemd":
        return Path.home() / ".config" / "systemd" / "user" / "graphtyn-dashboard.service"
    if kind == "compose":
        return Path.cwd() / "compose.graphtyn.yml"
    if kind == "windows":
        appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return appdata / "Graphtyn" / "graphtyn-dashboard.cmd"
    raise ValueError("kind debe ser auto, systemd, windows o compose")


def manage_user_service(action: str, *, unit: str | None = None, kind: str = "auto",
                        artifact: Path | None = None, run=subprocess.run) -> dict[str, Any]:
    """Manage a native per-user service without requiring administrator rights."""
    if action not in {"enable", "start", "stop", "restart", "status", "uninstall"}:
        raise ValueError("acción de servicio inválida")
    if kind == "auto": kind = native_service_kind()
    if kind not in {"systemd", "windows"}:
        raise ValueError("la administración directa sólo admite systemd o windows")
    unit = unit or ("GraphtynDashboard" if kind == "windows" else "graphtyn-dashboard.service")
    unit_path = ((artifact or default_service_output("windows")) if kind == "windows"
                 else Path.home() / ".config" / "systemd" / "user" / unit)
    commands: list[list[str]] = []
    if kind == "windows" and action == "enable":
        commands = [["schtasks", "/Create", "/TN", unit, "/SC", "ONLOGON", "/TR", f'"{unit_path}"', "/F"],
                    ["schtasks", "/Run", "/TN", unit]]
    elif kind == "windows" and action == "uninstall":
        commands = [["schtasks", "/End", "/TN", unit], ["schtasks", "/Delete", "/TN", unit, "/F"]]
    elif kind == "windows" and action == "restart":
        commands = [["schtasks", "/End", "/TN", unit], ["schtasks", "/Run", "/TN", unit]]
    elif kind == "windows":
        verb = {"start": "/Run", "stop": "/End", "status": "/Query"}[action]
        commands = [["schtasks", verb, "/TN", unit]]
    elif action == "enable":
        commands = [["systemctl", "--user", "daemon-reload"],
                    ["systemctl", "--user", "enable", "--now", unit],
                    ["systemctl", "--user", "restart", unit]]
    elif action == "uninstall":
        commands = [["systemctl", "--user", "disable", "--now", unit],
                    ["systemctl", "--user", "daemon-reload"]]
    else:
        verb = "is-active" if action == "status" else action
        commands = [["systemctl", "--user", verb, unit]]
    outputs = []
    for command in commands:
        result = run(command, capture_output=True, text=True, check=False)
        outputs.append({"command": command, "returncode": result.returncode,
                        "stdout": result.stdout.strip(), "stderr": result.stderr.strip()})
        ignorable_stop = action in {"restart", "uninstall"} and kind == "windows" and command[1] == "/End"
        ignorable_disable = action == "uninstall" and kind == "systemd" and command[2] == "disable"
        if result.returncode and not (ignorable_stop or ignorable_disable):
            return {"ok": False, "action": action, "kind": kind, "unit": unit, "steps": outputs}
        if action == "uninstall" and ((kind == "systemd" and command[2] == "disable")
                                      or (kind == "windows" and command[1] == "/Delete")) and unit_path.exists():
            unit_path.unlink()
    return {"ok": True, "action": action, "kind": kind, "unit": unit, "steps": outputs,
            "dashboard": DASHBOARD_URL}

def rotate_token(*, role: str = "admin", projects: list[str] | None = None,
                 path: Path | None = None, keep_existing: bool = False) -> dict[str, Any]:
    if role not in {"reader", "writer", "admin"}: raise ValueError("rol inválido")
    target = path or data_home() / "memory-tokens.json"
    try: values = json.loads(target.read_text(encoding="utf-8")) if keep_existing else {}
    except (OSError, ValueError): values = {}
    token = secrets.token_urlsafe(32)
    values[token] = {"role": role, "projects": [str(Path(p).expanduser().resolve()) for p in projects or []]}
    target.parent.mkdir(parents=True, exist_ok=True); target.write_text(json.dumps(values, indent=2), encoding="utf-8"); secure_private_file(target)
    return {"ok": True, "token": token, "role": role, "projects": values[token]["projects"], "file": str(target)}
