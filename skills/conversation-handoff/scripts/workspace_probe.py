"""Adaptive workspace git and Antigravity brain directory prober."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

_IGNORED_BRAIN_DIRS = {".system_generated", ".user_uploaded", "scratch"}
_DRAFT_PREFIX = "handoff_"
_DRAFT_SUFFIX = "_draft.md"


def _run_git(cwd: Path, args: list[str], timeout: float = 3.0) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def probe_git(cwd: Path) -> dict[str, Any] | None:
    """Return compact git state if cwd is inside a git repo, else None."""
    inside = _run_git(cwd, ["rev-parse", "--is-inside-work-tree"])
    if inside != "true":
        return None

    repo_root = _run_git(cwd, ["rev-parse", "--show-toplevel"]) or str(cwd)
    branch = _run_git(cwd, ["rev-parse", "--abbrev-ref", "HEAD"]) or "detached"
    head_short = _run_git(cwd, ["rev-parse", "--short", "HEAD"]) or "unborn"

    status_raw = _run_git(cwd, ["status", "--porcelain"]) or ""
    dirty_lines = [ln for ln in status_raw.splitlines() if ln.strip()]
    overflow = max(0, len(dirty_lines) - 35)
    dirty_files = dirty_lines[:35]

    diff_stat = _run_git(cwd, ["diff", "--stat"]) or ""
    staged_stat = _run_git(cwd, ["diff", "--cached", "--stat"]) or ""
    commits_raw = _run_git(cwd, ["log", "-n", "5", "--oneline"]) or ""
    recent_commits = [ln for ln in commits_raw.splitlines() if ln.strip()]

    return {
        "repo_root": repo_root,
        "branch": branch,
        "head": head_short,
        "dirty_count": len(dirty_lines),
        "dirty_files": dirty_files,
        "dirty_overflow": overflow,
        "diff_stat": "\n".join(diff_stat.splitlines()[-15:]) if diff_stat else "",
        "staged_stat": "\n".join(staged_stat.splitlines()[-15:]) if staged_stat else "",
        "recent_commits": recent_commits,
    }


def _collect_dir_files(directory: Path, skip_drafts: bool = False) -> list[dict[str, Any]]:
    if not directory.exists() or not directory.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        if skip_drafts and entry.name.startswith(_DRAFT_PREFIX) and entry.name.endswith(_DRAFT_SUFFIX):
            continue
        try:
            size = entry.stat().st_size
        except OSError:
            size = 0
        items.append({"name": entry.name, "path": str(entry), "size_bytes": size})
    return items


def probe_brain_artifacts(brain_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Return non-empty artifact, upload, and scratch inventories for a conversation."""
    if not brain_dir.exists():
        return {}

    result: dict[str, list[dict[str, Any]]] = {}

    artifacts = [
        item
        for item in _collect_dir_files(brain_dir)
        if item["name"] not in _IGNORED_BRAIN_DIRS
        and not item["name"].endswith(".metadata.json")
    ]
    if artifacts:
        result["artifacts"] = artifacts

    uploads = _collect_dir_files(brain_dir / ".user_uploaded")
    if uploads:
        result["uploads"] = uploads

    scratch = _collect_dir_files(brain_dir / "scratch", skip_drafts=True)
    if scratch:
        result["scratch"] = scratch

    return result
