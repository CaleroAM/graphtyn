"""Check what historical messages cite against the project as it is now.

A captured message keeps saying what was true when it was written. When it names a file, a
``file:line`` or a commit, the project can be asked whether those still hold: the file may have been
deleted or changed by later commits, the line may be past the end of the file, and the commit may not
belong to this repository. The checks only annotate; they never hide or rewrite a message.

Paths are resolved against the project folder. A path that never existed here (for example one from
another project) is not reported, because nothing shows it ever belonged to this project; neither is a
missing bare file name, which as often names another project's or a generated file. A hexadecimal
string counts as a commit only next to a word such as "commit" or "merge". Without git
a missing file cannot be told apart from such a path, so only files that still exist are checked.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable

_EXTENSIONS = ("py|pyi|ts|tsx|js|jsx|mjs|cjs|json|jsonl|toml|ya?ml|md|txt|sh|nix|rs|go|rb|php|java|kt|"
               "c|h|cc|cpp|hpp|cs|swift|scala|sql|html|css|scss|vue|svelte|lua|ini|cfg")
_CITATION = re.compile(
    r"(?<![\w/.~-])((?:~/|/)?(?:[\w.@+-]+/)*[\w.@+-]+\.(?:" + _EXTENSIONS + r"))(?::(\d+)(?:-\d+)?)?(?![\w/-])")
_COMMIT = re.compile(r"(?<![\w/.:-])([0-9a-f]{7,40})(?![\w-])(?!\.\w)")
# Hex identifiers are common (context IDs, digests); a hash counts as a commit only next to a commit word.
_COMMIT_CUE = re.compile(r"(?:commit|sha|merge|rev|head|cherry|rebase|revert|fusi[oó]n|fusion)\w*\W{0,12}$",
                         re.IGNORECASE)
_HISTORY_DEPTH = 20
POLICY_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "MEMORY.md")


def citations(text: str) -> tuple[list[tuple[str, int | None]], list[str]]:
    """Files (with an optional line) and commit-like hashes a text names, in order, without repeats."""
    files: dict[tuple[str, int | None], None] = {}
    spans = []
    for match in _CITATION.finditer(text or ""):
        line = int(match.group(2)) if match.group(2) else None
        files[(match.group(1).rstrip("."), line)] = None
        spans.append(match.span())
    commits: dict[str, None] = {}
    for match in _COMMIT.finditer(text or ""):
        value = match.group(1)
        inside_path = any(start <= match.start() < end for start, end in spans)
        cue = _COMMIT_CUE.search(text[max(0, match.start() - 40):match.start()])
        if cue and not inside_path and re.search(r"[a-f]", value) and re.search(r"\d", value):
            commits[value] = None
    return list(files), list(commits)


class FreshnessChecker:
    """Answers, with cached git calls, whether citations still hold in one project folder."""

    def __init__(self, workspace: Path, *, time_budget: float | None = 1.5):
        self.workspace = Path(workspace).expanduser().resolve()
        self.deadline = None if time_budget is None else time.monotonic() + time_budget
        self._history: dict[str, list[tuple[float, str, str]]] = {}
        self._commits: dict[str, bool] = {}
        self._lines: dict[str, int] = {}
        head = self._git("rev-parse", "--short", "HEAD")
        self.head = head or None
        self.git = head is not None
        self.exhausted = False

    def _git(self, *args: str) -> str | None:
        try:
            result = subprocess.run(["git", *args], cwd=self.workspace, text=True, capture_output=True,
                                    timeout=3, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    def _in_time(self) -> bool:
        if self.deadline is not None and time.monotonic() > self.deadline:
            self.exhausted = True
        return not self.exhausted

    def _relative(self, cited: str) -> str | None:
        path = Path(cited).expanduser()
        if path.is_absolute():
            try:
                return path.resolve().relative_to(self.workspace).as_posix()
            except (ValueError, OSError):
                return None  # outside this project
        parts = path.parts
        if len(parts) > 1 and parts[0] == self.workspace.name and not (self.workspace / path).exists():
            path = Path(*parts[1:])  # "project/file.md" written from the parent folder
        if ".." in path.parts:
            return None
        return path.as_posix()

    def _file_history(self, relative: str) -> list[tuple[float, str, str]]:
        if relative not in self._history:
            output = self._git("log", f"-n{_HISTORY_DEPTH}", "--format=%ct%x09%h%x09%s", "--", relative) or ""
            entries = []
            for row in output.splitlines():
                stamp, _, rest = row.partition("\t")
                short, _, subject = rest.partition("\t")
                if stamp.isdigit():
                    entries.append((float(stamp), short, subject[:80]))
            self._history[relative] = entries
        return self._history[relative]

    def _line_count(self, path: Path) -> int:
        key = str(path)
        if key not in self._lines:
            try:
                with path.open("rb") as handle:
                    self._lines[key] = sum(1 for _ in handle)
            except OSError:
                self._lines[key] = 0
        return self._lines[key]

    def _known_commit(self, value: str) -> bool:
        if value not in self._commits:
            self._commits[value] = self._git("cat-file", "-e", f"{value}^{{commit}}") is not None
        return self._commits[value]

    def check(self, text: str, written_at: float | None, *, compare_history: bool = True) -> dict[str, Any] | None:
        """What changed since ``written_at`` among the files and commits ``text`` cites.

        ``compare_history=False`` checks only existence and line ranges, for documents that describe
        the present rather than a past moment.
        """
        files, commits = citations(text)
        changed: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        out_of_range: list[str] = []
        unchanged = 0
        seen: set[str] = set()
        for cited, line in files:
            if not self._in_time():
                break
            relative = self._relative(cited)
            if relative is None:
                continue
            path = self.workspace / relative
            history = self._file_history(relative) if self.git else []
            if not path.is_file():
                # A bare file name ("CHANGELOG.md") is too often another project's or a generated file.
                if history and "/" in relative and relative not in seen:  # tracked here once, gone now
                    missing.append({"file": relative, "removed_or_moved_in": f"{history[0][1]} {history[0][2]}"})
                seen.add(relative)
                continue
            if line is not None and line > self._line_count(path):
                out_of_range.append(f"{relative}:{line}")
            if relative in seen:
                continue
            seen.add(relative)
            if not compare_history or written_at is None:
                unchanged += 1
                continue
            if self.git:
                later = [entry for entry in history if entry[0] > written_at]
                if later:
                    count = len(later)
                    changed.append({"file": relative,
                                    "commits_since": f"{count}+" if count == _HISTORY_DEPTH else count,
                                    "latest": f"{later[0][1]} {later[0][2]}"})
                    continue
            else:
                try:
                    if path.stat().st_mtime > written_at:
                        changed.append({"file": relative, "modified_after": True})
                        continue
                except OSError:
                    continue
            unchanged += 1
        unknown = [value for value in commits if self.git and self._in_time() and not self._known_commit(value)]
        if not (changed or missing or out_of_range or unknown or unchanged):
            return None
        result: dict[str, Any] = {"unchanged_files": unchanged}
        if changed:
            result["changed_since"] = changed
        if missing:
            result["missing_files"] = missing
        if out_of_range:
            result["lines_past_end"] = out_of_range
        if unknown:
            result["commits_not_in_repo"] = unknown
        return result


def _written_at(item: dict[str, Any]) -> float | None:
    # An imported message without a source timestamp carries its import time, which says nothing
    # about when it was written; comparing against it would hide every later change.
    if item.get("timestamp_basis") not in (None, "source"):
        return None
    try:
        return float(item.get("occurred_at"))
    except (TypeError, ValueError):
        return None


def annotate_context(result: dict[str, Any], workspace: Path, *, time_budget: float = 1.5) -> None:
    """Add ``evidence_check`` to the historical messages a context result returns."""
    checker = FreshnessChecker(workspace, time_budget=time_budget)
    annotated = 0
    for field, keys in (("source_messages", ("content",)), ("recent_activity", ("user_prompt", "assistant_update"))):
        for item in result.get(field) or []:
            text = "\n".join(str(item.get(key) or "") for key in keys)
            found = checker.check(text, _written_at(item))
            if found:
                item["evidence_check"] = found
                annotated += 1
    if annotated or checker.exhausted:
        result["evidence_freshness"] = {
            "checked_against": checker.head or "working folder (no git)",
            "annotated_messages": annotated, "complete": not checker.exhausted,
            "guidance": ("evidence_check compares what a message cites with the project now; a changed or "
                         "missing file means the message may no longer describe it. Verify before stating it."),
        }


def _issues(found: dict[str, Any] | None) -> bool:
    return bool(found and any(key != "unchanged_files" for key in found))


def freshness_report(store: Any, workspace: Path, *, examples: int = 20,
           policy_files: Iterable[str] = POLICY_FILES) -> dict[str, Any]:
    """Read-only report of what the project's memory cites that no longer holds."""
    workspace = Path(workspace).expanduser().resolve()
    checker = FreshnessChecker(workspace, time_budget=None)
    started = time.perf_counter()
    report: dict[str, Any] = {"ok": True, "workspace": str(workspace),
                              "checked_against": checker.head or "working folder (no git)", "read_only": True}
    with store._connect() as conn:
        rows = conn.execute("""SELECT id, agent_id, role, content, metadata_json, created_at FROM messages
            WHERE content LIKE '%.%' ORDER BY created_at""").fetchall()
        memories = conn.execute("""SELECT * FROM memories WHERE status NOT IN ('deleted','quarantined')""").fetchall()
    counts = {"messages": 0, "messages_citing": 0, "messages_with_issues": 0, "changed_since": 0,
              "missing_files": 0, "lines_past_end": 0, "commits_not_in_repo": 0}
    samples = []
    for row in rows:
        counts["messages"] += 1
        try:
            written = float(json.loads(row["metadata_json"] or "{}").get("occurred_at"))
        except (TypeError, ValueError, AttributeError):
            written = float(row["created_at"])
        found = checker.check(row["content"] or "", written)
        if not found:
            continue
        counts["messages_citing"] += 1
        if not _issues(found):
            continue
        counts["messages_with_issues"] += 1
        for key in ("changed_since", "missing_files", "lines_past_end", "commits_not_in_repo"):
            counts[key] += bool(found.get(key))
        if len(samples) < examples:
            samples.append({"message_id": row["id"], "agent_id": row["agent_id"], "role": row["role"],
                            "written_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(written)),
                            "excerpt": " ".join(str(row["content"]).split())[:140], **found})
    report["messages"] = {**counts, "examples": samples}
    stale_memories = []
    for row in memories:
        item = store._row(row)
        stale_files = store._stale_files(item)
        if stale_files:
            stale_memories.append({"memory_id": item["id"], "title": str(item.get("title") or "")[:100],
                                   "agent_id": item.get("agent_id"), "stale_files": stale_files})
    report["memories"] = {"checked": len(memories), "stale": len(stale_memories),
                          "examples": stale_memories[:examples]}
    documents = []
    for name in policy_files:
        path = workspace / name
        if not path.is_file():
            continue
        found = checker.check(path.read_text(encoding="utf-8", errors="replace"), None, compare_history=False)
        documents.append({"file": name, "issues": _issues(found), **(found or {"unchanged_files": 0})})
    report["documents"] = documents
    report["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    report["guidance"] = ("Nothing was changed. A changed file means the message may be out of date, not that it "
                          "is wrong; open it with memory_message_window and check the source before acting.")
    return report
