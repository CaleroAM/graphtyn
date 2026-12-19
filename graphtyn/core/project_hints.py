"""Project evidence of imported sessions, resolved once per import.

A memory watcher re-imports every known session each cycle. Looking each one up read the project
registry, resolved every registered path and re-read the OpenClaw brain policy, so a watcher over a few
thousand sessions kept a CPU core busy. These answers depend on the space and the hint, not the session.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

ORIGIN_TTL = 900.0
_origins: dict[str, tuple[float, str]] = {}
_origins_lock = threading.Lock()


def git_origin(root: Path) -> str:
    """``remote.origin.url`` of a checkout, or "" outside one; remembered for 15 minutes.

    Every sync cycle registers its project identity, and each lookup started a ``git`` process.
    """
    key, now = str(root), time.monotonic()
    with _origins_lock:
        cached = _origins.get(key)
    if cached and cached[0] > now:
        return cached[1]
    try:
        value = subprocess.run(["git", "-C", key, "config", "--get", "remote.origin.url"],
                               capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:  # a missing or broken git only means "no remote", as before
        value = ""
    with _origins_lock:
        _origins[key] = (now + ORIGIN_TTL, value)
    return value


def brain_refusal(root: Path) -> str:
    """Why this space's OpenClaw brain refuses writes, or "" when it accepts them."""
    from .openclaw_integration import assert_agent_memory_enabled
    try:
        assert_agent_memory_enabled(root, None)
    except PermissionError as exc:
        return str(exc)
    return ""


def is_path_hint(hint: str) -> bool:
    return (hint.startswith("~") or Path(hint).is_absolute() or PurePosixPath(hint).is_absolute()
            or PureWindowsPath(hint).is_absolute())


def _owns_itself(folder: Path) -> bool:
    """A Git checkout or a folder with its own Graphtyn space: a parent project must not absorb it."""
    try:
        return ((folder / ".git").exists() or (folder / ".graphtyn" / "graphtyn.json").is_file()
                or (folder / ".graphtyn" / "memory-v2.db").is_file())
    except OSError:
        return False


class ProjectHints:
    """Registered projects by path and by name, memoized for one import."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self._owners: dict[str, dict[str, Any]] | None = None
        self._matches: dict[str, dict[str, Any] | None] = {}
        self._names: dict[str, dict[str, Any] | None] = {}

    def path_owner(self, hint: str) -> dict[str, Any] | None:
        """The project registered at this path or at its closest registered ancestor.

        The deepest registered folder wins, so a session in a registered subproject belongs to it and
        one elsewhere in the checkout belongs to the root. The walk stops at another Git checkout or at
        a folder with its own Graphtyn metadata or memory store: those are separate spaces even before
        they are registered, so their sessions stay unassigned instead of landing in the parent.
        """
        if hint in self._matches:
            return self._matches[hint]
        try:
            resolved = Path(hint).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            self._matches[hint] = None
            return None
        if self._owners is None:
            self._owners = {}
            for item in self._registry.list():
                for value in item.get("paths", []):
                    self._owners.setdefault(str(Path(value).expanduser().resolve()), item)
        owner = None
        for folder in (resolved, *resolved.parents):
            owner = self._owners.get(str(folder))
            if owner is not None or _owns_itself(folder):
                break
        self._matches[hint] = owner
        return owner

    def named(self, hint: str) -> dict[str, Any] | None:
        if hint not in self._names:
            self._names[hint] = self._registry.resolve(hint)
        return self._names[hint]
