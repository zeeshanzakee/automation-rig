"""Bounded scoped filesystem primitives. No generic access to protected state."""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from pathlib import Path

from engine.permissions import PermissionDecision, check_filesystem_scope
from engine.publish_preflight import SECRET, suspicious_path

MAX_BYTES = 1024 * 1024
MAX_ENTRIES = 1000
_PROTECTED = {".git", ".rig", ".ssh", ".codex", "runtime", "__pycache__",
              ".venv", "node_modules", ".local", "state", "permissions"}


def safe_target(payload, *, write=False):
    """Resolve only a bounded relative POSIX path, never follow symlink ancestors."""
    root = Path(payload["workspace_root"])
    name = payload["path"]
    if (not root.is_absolute() or not root.is_dir() or root.resolve(strict=True) != root
            or any(part.casefold() in {".git", ".rig", ".ssh", ".codex", ".venv", "runtime", "permissions"} for part in root.parts)):
        raise ValueError("invalid_workspace")
    parts = name.split("/")
    if (not name or chr(92) in name or ":" in name or any(p in {"", ".", ".."} for p in parts)
            or name.startswith("/") or any(p.casefold() in _PROTECTED for p in parts)
            or any(p.startswith(".rig-write-") or p.endswith(".rig-write-lock") for p in parts)
            or suspicious_path(name.casefold())):
        raise ValueError("protected_or_invalid_path")
    if write and (len(parts) < 2 or parts[0] not in {"artefacts", "artifacts"}):
        raise ValueError("use_domain_specific_writer")
    target = root
    for part in parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("symlink_denied")
    decision = check_filesystem_scope(target, workspace_root=root, grant_root=root,
                                      operation="filesystem.write" if write else "filesystem.read")
    if not decision.allowed or target.resolve(strict=False) != target:
        raise ValueError("outside_workspace")
    return root, target


def permission_scopes(payload, permissions):
    try:
        _, target = safe_target(payload, write="filesystem.write" in permissions)
        return {p: {"resource": "filesystem", "path": str(target)} for p in permissions}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return None


def _authorize(payload, context, permissions, *, write=False):
    root, target = safe_target(payload, write=write)
    scopes = context.get("_trusted_permission_scopes", {})
    check = context.get("_trusted_permission_check")
    for permission in permissions:
        scope = {"resource": "filesystem", "path": str(target)}
        if scopes.get(permission) != scope or not callable(check):
            raise ValueError("missing_trusted_permission")
        result = check(permission, scope)
        if not isinstance(result, PermissionDecision) or not result.allowed or result.reason_code != "allowed":
            raise ValueError("permission_denied")
    return root, target


def _read(target):
    st = target.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_BYTES:
        raise ValueError("unsupported_or_oversize_file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(target, flags)
    with os.fdopen(fd, "rb") as stream:
        actual = os.fstat(stream.fileno())
        if (not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1
                or (actual.st_dev, actual.st_ino) != (st.st_dev, st.st_ino)):
            raise ValueError("changed_file")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or SECRET.search(data):
        raise ValueError("oversize_or_sensitive_content")
    return data


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _reject():
    # Never echo paths, content, exception messages, or private values.
    return {"status": "rejected", "reason": "filesystem_policy_or_operation_failed"}


def read(payload, context):
    try:
        _, target = _authorize(payload, context, ["filesystem.read"])
        data = _read(target)
        return {"status": "ok", "text": data.decode("utf-8"), "sha256": _digest(data), "bytes": len(data)}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return _reject()


def metadata(payload, context):
    try:
        _, target = _authorize(payload, context, ["filesystem.read"])
        st = target.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            return {"status": "ok", "kind": "file", "bytes": st.st_size}
        if stat.S_ISDIR(st.st_mode):
            return {"status": "ok", "kind": "directory", "bytes": 0}
        return _reject()
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return _reject()


def discover(payload, context):
    try:
        _, target = _authorize(payload, context, ["filesystem.discover"])
        if not target.is_dir():
            return _reject()
        entries = []
        with os.scandir(target) as iterator:
            for n, entry in enumerate(iterator, 1):
                if n > MAX_ENTRIES:
                    return _reject()  # no silently incomplete snapshot
                try:
                    safe_target({**payload, "path": payload["path"] + "/" + entry.name})
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_nlink == 1:
                        entries.append({"name": entry.name, "kind": "file"})
                    elif entry.is_dir(follow_symlinks=False):
                        entries.append({"name": entry.name, "kind": "directory"})
                except (OSError, ValueError):
                    continue
        return {"status": "ok", "entries": sorted(entries, key=lambda item: item["name"])}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return _reject()


def atomic_write(payload, context):
    """Only artefacts, with explicit preimage and a cooperating-writer lock.

    No automatic creation of directories, deletion, general source writes or
    authoritative record updates. External writers must obey the same lock;
    OS isolation remains authoritative for adversarial filesystem races.
    """
    lock = temporary = None
    try:
        perms = ["filesystem.read", "filesystem.write", "filesystem.create"]
        _, target = _authorize(payload, context, perms, write=True)
        from tools.core.common import canonical
        data = canonical(payload["data"]) + b"\n"
        if len(data) > MAX_BYTES or SECRET.search(data) or not target.parent.is_dir():
            return _reject()
        candidate_lock = target.with_name("." + target.name + ".rig-write-lock")
        fd = os.open(candidate_lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        lock = candidate_lock
        os.close(fd)
        expected = payload["expected_sha256"]
        current = _digest(_read(target)) if target.exists() else None
        if current != expected:
            return {"status": "rejected", "reason": "preimage_conflict"}
        if current == _digest(data):
            return {"status": "ok", "sha256": current, "bytes": len(data), "changed": False}
        fd, name = tempfile.mkstemp(prefix=".rig-write-", dir=target.parent)
        temporary = Path(name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Re-authorize and recheck the exact preimage immediately before effect.
        _, checked = _authorize(payload, context, perms, write=True)
        if checked != target or (_digest(_read(target)) if target.exists() else None) != expected:
            return {"status": "rejected", "reason": "preimage_conflict"}
        if expected is None:
            os.link(temporary, target)  # do not overwrite a concurrent creation
        else:
            os.replace(temporary, target)
            temporary = None
        return {"status": "ok", "sha256": _digest(data), "bytes": len(data), "changed": True}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return _reject()
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if lock is not None:
            lock.unlink(missing_ok=True)
