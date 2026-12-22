"""Resolve the shared operational state location outside Git worktrees."""

from __future__ import annotations

import os
import hashlib
from pathlib import Path
import re
from engine.platform_support import is_windows, is_link_or_reparse, portable_component


def shared_state_root(repository_root: str | Path) -> Path:
    repo = Path(repository_root).resolve()
    configured = os.environ.get("AUTOMATION_RIG_STATE_DIR")
    if configured:
        candidate = Path(configured).expanduser()
        if not candidate.is_absolute():
            raise ValueError("shared_state_path_must_be_absolute")
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        if xdg:
            base = Path(xdg).expanduser()
        elif is_windows():
            local = os.environ.get("LOCALAPPDATA")
            base = Path(local).expanduser() if local else Path.home() / "AppData" / "Local"
        else:
            base = Path.home() / ".local" / "state"
        candidate = base / "automation-rig"
    if not candidate.is_absolute():
        raise ValueError("shared_state_path_must_be_absolute")
    if is_windows() and any(is_link_or_reparse(p) for p in (candidate, *candidate.parents)):
        raise ValueError("state_namespace_symlink")
    resolved = candidate.resolve(strict=False)
    if resolved.is_relative_to(repo) or any(
        (parent / ".git").exists() or (parent / ".git").is_symlink()
        for parent in (resolved, *resolved.parents)
    ):
        raise ValueError("shared_state_must_be_outside_worktree")
    return resolved


def shared_state_database(repository_root: str | Path) -> Path:
    return _state_path(shared_state_root(repository_root), "state", "rig.db")


def _state_path(root: Path, *parts: str) -> Path:
    """Keep namespaces separate by declining to follow links below the state root."""
    path = root
    for part in parts:
        path = path / part
        if is_link_or_reparse(path):
            raise ValueError("state_namespace_symlink")
    return path


def candidate_state_root(repository_root: str | Path, candidate_id: str) -> Path:
    """Return an isolated candidate namespace, never the authoritative ledger."""
    if (not isinstance(candidate_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", candidate_id) is None
            or not portable_component(candidate_id)):
        raise ValueError("candidate_id_invalid")
    # Case-insensitive NTFS paths must not alias distinct exact candidate IDs.
    namespace = (candidate_id + "--" + hashlib.sha256(candidate_id.encode("utf-8")).hexdigest()
                 if is_windows() else candidate_id)
    return _state_path(shared_state_root(repository_root), "candidates", namespace)


def candidate_state_database(repository_root: str | Path, candidate_id: str) -> Path:
    return _state_path(candidate_state_root(repository_root, candidate_id), "state", "rig.db")


def runtime_grant_path(repository_root: str | Path) -> Path:
    """One trusted inventory per checkout; no inheritance from candidate source."""
    repo = Path(repository_root).resolve()
    checkout_key = hashlib.sha256(os.fsencode(repo)).hexdigest()
    return _state_path(shared_state_root(repo), "permissions", checkout_key, "runtime-grants.json")
