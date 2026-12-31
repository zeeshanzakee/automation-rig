"""Operator-requested, protected local SQLite snapshots and isolated restore.

Restore always creates a new file, never replaces a live database. No grants
are provisioned, no service is started and no application pointer is moved.
"""
from __future__ import annotations
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from engine import local_mac, local_records
from engine.registry import ROOT


def _directory(database):
    base = database.parent
    if (base.resolve(strict=True) != base or base.stat().st_uid != os.getuid()
            or base.stat().st_mode & 0o077):
        raise ValueError("private_app_directory_required")
    directory = base / "recovery"
    directory.mkdir(mode=0o700, exist_ok=True)
    if (directory.resolve(strict=True) != directory or directory.stat().st_uid != os.getuid()
            or directory.stat().st_mode & 0o077):
        raise ValueError("private_recovery_directory_required")
    return directory


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _identity(db, workspace):
    generation, revision = local_records.current(db)
    if not generation or local_records.bundle(db, revision).get("workspace") != workspace:
        raise ValueError("wrong_workspace_or_empty")
    local_records.health(db, revision)
    return dict(workspace=workspace, generation=generation, revision=revision,
                records=db.execute("SELECT COUNT(*) FROM entries").fetchone()[0])


def _snapshot(source, workspace, directory, prefix, expected=None):
    fd, raw = tempfile.mkstemp(dir=directory, prefix=".pending-")
    target = Path(raw)
    os.close(fd)
    try:
        with local_records.database(source) as db:
            original = _identity(db, workspace)
            if expected and _sha(source) != expected:
                raise ValueError("snapshot_changed")
            with closing(sqlite3.connect(target)) as out:
                db.backup(out)
                out.execute("PRAGMA trusted_schema=OFF")
                if _identity(out, workspace) != original:
                    raise ValueError("snapshot_readback_mismatch")
                if not local_records.same_rows(db, out, "SELECT * FROM entries ORDER BY id"):
                    raise ValueError("record_readback_mismatch")
        with target.open("rb") as stream:
            os.fsync(stream.fileno())
        sha = _sha(target)
        final = directory / (prefix + sha + ".sqlite3")
        try:
            os.link(target, final)
        except FileExistsError:
            with local_records.database(final) as saved:
                if _sha(final) != sha or _identity(saved, workspace) != original:
                    raise ValueError("snapshot_collision") from None
        target.unlink()
        folder = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        return dict(**original, sha256=sha, file=final.name, live_database_changed=False)
    finally:
        target.unlink(missing_ok=True)


def backup(root, workspace):
    db = local_mac.location(root, workspace)
    return _snapshot(db, workspace, _directory(db), "backup-")


def restore_copy(root, workspace, sha):
    if not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("invalid_digest")
    directory = _directory(local_mac.location(root, workspace))
    snapshot = directory / ("backup-" + sha + ".sqlite3")
    if any(Path(str(snapshot)+suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("unexpected_database_sidecar")
    return _snapshot(snapshot, workspace, directory, "restored-", sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    parser.add_argument("--restore-copy", metavar="BACKUP_SHA256")
    args = parser.parse_args()
    result = (restore_copy(ROOT, args.workspace, args.restore_copy) if args.restore_copy is not None
              else backup(ROOT, args.workspace))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
