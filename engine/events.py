"""Transactional SQLite outbox publication to a canonical central JSONL ledger."""

from __future__ import annotations

from datetime import datetime, timezone
from engine.platform_support import posix_locks
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from jsonschema import Draft202012Validator
from engine.runtime_paths import shared_state_database


_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts/event.v1.schema.json"
_SCHEMA = json.loads(_SCHEMA_PATH.read_text())
Draft202012Validator.check_schema(_SCHEMA)
_VALIDATOR = Draft202012Validator(_SCHEMA)


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def ensure_outbox(connection: sqlite3.Connection) -> None:
    # Share the established event sequence used by foundation.emit so a single
    # Last-Event-ID cursor can cover legacy and transactional events.
    connection.execute(
        "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)"
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS event_outbox (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            event_json TEXT NOT NULL,
            published_at TEXT
        )"""
    )


def enqueue_event(
    connection: sqlite3.Connection,
    event_type: str,
    project_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Add a central event to the caller's active SQLite transaction."""
    if not isinstance(payload, Mapping):
        raise ValueError("event_payload_must_be_object")
    payload_json = _canonical_json(dict(payload))
    event_id = str(uuid4())
    timestamp = datetime.now(timezone.utc).isoformat()
    ensure_outbox(connection)
    row = connection.execute(
        "SELECT MAX(sequence) AS outbox_max FROM event_outbox"
    ).fetchone()
    outbox_max = int(row["outbox_max"] or 0)
    row = connection.execute("SELECT MAX(seq) AS event_max FROM events").fetchone()
    sequence = max(outbox_max, int(row["event_max"] or 0)) + 1
    connection.execute("INSERT INTO events(seq,body) VALUES (?,?)", (sequence, "{}"))
    connection.execute(
        "INSERT INTO event_outbox(sequence,event_id,event_json) VALUES (?,?,?)",
        (sequence, event_id, "{}"),
    )
    correlation = payload.get("correlation_id") or payload.get("execution_id")
    if (not isinstance(correlation, str) or not 1 <= len(correlation) <= 128
            or any(not (ch.isalnum() or ch in "._:-") for ch in correlation)):
        correlation = event_id
    event = {
        "sequence": sequence,
        "event_id": event_id,
        "event_schema_version": "1.0.0",
        "correlation_id": correlation,
        "timestamp": timestamp,
        "event_type": event_type,
        "project_id": project_id,
        "visibility": "central",
        "payload": json.loads(payload_json),
    }
    for field in ("execution_id", "workflow_id", "workspace_id", "task_id", "actor_id"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            event[field] = value
    errors = list(_VALIDATOR.iter_errors(event))
    if errors:
        connection.execute("DELETE FROM event_outbox WHERE sequence = ?", (event["sequence"],))
        raise ValueError("event_contract_invalid")
    event_json = _canonical_json(event)
    connection.execute(
        "UPDATE event_outbox SET event_json = ? WHERE sequence = ?",
        (event_json, event["sequence"]),
    )
    connection.execute("UPDATE events SET body = ? WHERE seq = ?", (event_json, event["sequence"]))
    return event


def _readonly_event_connection(root: str | Path) -> sqlite3.Connection | None:
    database = shared_state_database(root)
    if not database.is_file():
        return None
    uri = f"{database.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def event_watermark(root: str | Path) -> int:
    """Return the latest persisted shared event sequence without creating state."""
    connection = _readonly_event_connection(root)
    if connection is None:
        return 0
    try:
        row = connection.execute("SELECT MAX(seq) AS watermark FROM events").fetchone()
        return int(row["watermark"] or 0)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return 0
        raise
    finally:
        connection.close()


def read_event_page(
    root: str | Path,
    after: int,
    *,
    scope: str | None = None,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int, int | None, int]:
    """Read a bounded persisted page and apply project visibility server-side.

    The returned cursor is the last scanned global sequence, including events
    excluded from a scoped feed, so pagination cannot stall on other projects.
    """
    if not isinstance(after, int) or isinstance(after, bool) or after < 0:
        raise ValueError("invalid_event_cursor")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("invalid_event_page_limit")
    connection = _readonly_event_connection(root)
    if connection is None:
        return [], after, None, after
    try:
        try:
            watermark_row = connection.execute("SELECT MAX(seq) AS watermark, MIN(seq) AS oldest FROM events").fetchone()
            watermark = int(watermark_row["watermark"] or 0)
            oldest = int(watermark_row["oldest"]) if watermark_row["oldest"] is not None else None
            rows = connection.execute(
                "SELECT seq,body FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                (after, limit),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return [], after, None, after
            raise
        scanned = int(rows[-1]["seq"]) if rows else after
        output: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            try:
                event = json.loads(row["body"])
                event_id = event["event_id"]
                sequence = event["sequence"]
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise ValueError("event_store_corrupt") from exc
            if sequence != row["seq"]:
                raise ValueError("event_sequence_mismatch")
            if event_id in seen:
                continue
            seen.add(event_id)
            if scope is not None:
                if event.get("project_id") != scope or event.get("visibility") != "workspace":
                    continue
                if event.get("event_type") not in {"workspace.created", "backlog.updated", "requirements.updated"}:
                    continue
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                event = {
                    **event,
                    "payload": {key: value for key, value in payload.items() if key in {"status", "path"} and isinstance(value, str)},
                }
            output.append(event)
        return output, scanned, oldest, watermark
    finally:
        connection.close()


def read_recent_events(
    root: str | Path,
    *,
    scope: str | None = None,
    limit: int = 50,
    through: int | None = None,
) -> list[dict[str, Any]]:
    """Return a bounded tail suitable for a snapshot projection."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("invalid_event_page_limit")
    connection = _readonly_event_connection(root)
    if connection is None:
        return []
    try:
        if through is None:
            rows = connection.execute("SELECT seq,body FROM events ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = connection.execute("SELECT seq,body FROM events WHERE seq <= ? ORDER BY seq DESC LIMIT ?", (through, limit)).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    finally:
        connection.close()
    # Reuse the exact server-side projection rules; reverse to ascending order.
    projected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in reversed(rows):
        event = json.loads(row["body"])
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or event_id in seen:
            continue
        seen.add(event_id)
        if scope is not None:
            if event.get("project_id") != scope or event.get("visibility") != "workspace":
                continue
            if event.get("event_type") not in {"workspace.created", "backlog.updated", "requirements.updated"}:
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            event = {**event, "payload": {k: v for k, v in payload.items() if k in {"status", "path"} and isinstance(v, str)}}
        projected.append(event)
    return projected


def _read_ledger(fd: int) -> dict[str, str]:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    content = b"".join(chunks)
    if content and not content.endswith(b"\n"):
        # A process may die mid-write. Discard only the incomplete final record.
        complete = content.rsplit(b"\n", 1)[0] + b"\n" if b"\n" in content else b""
        os.ftruncate(fd, len(complete))
        os.fsync(fd)
        content = complete
    known: dict[str, str] = {}
    for line in content.splitlines():
        if not line:
            continue
        try:
            event = json.loads(line)
            event_id = event["event_id"]
            canonical = _canonical_json(event)
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("event_ledger_corrupt") from exc
        prior = known.get(event_id)
        if prior is not None and prior != canonical:
            raise ValueError("event_ledger_identity_conflict")
        known[event_id] = canonical
    return known


def _write_all(fd: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("event_ledger_write_failed")
        view = view[written:]


def _acknowledge(connection: sqlite3.Connection, sequence: int) -> None:
    connection.execute(
        "UPDATE event_outbox SET published_at = ? WHERE sequence = ? AND published_at IS NULL",
        (datetime.now(timezone.utc).isoformat(), sequence),
    )


def publish_pending(connection: sqlite3.Connection, ledger_path: str | Path) -> int:
    """Append pending events in sequence order, recovering append-before-ack crashes."""
    fcntl = posix_locks()
    ledger = Path(ledger_path)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ledger.with_name(ledger.name + ".lock")
    lock_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    lock_fd = os.open(lock_path, lock_flags, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        ledger_flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        ledger_fd = os.open(ledger, ledger_flags, 0o600)
        try:
            known = _read_ledger(ledger_fd)
            ensure_outbox(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    "SELECT sequence,event_id,event_json FROM event_outbox ORDER BY sequence"
                ).fetchall()
                published = 0
                for row in rows:
                    event = json.loads(row["event_json"])
                    if event["event_id"] != row["event_id"] or event["sequence"] != row["sequence"]:
                        raise ValueError("event_outbox_corrupt")
                    canonical = _canonical_json(event)
                    previous = known.get(row["event_id"])
                    if previous is not None and previous != canonical:
                        raise ValueError("event_ledger_identity_conflict")
                    if previous is None:
                        _write_all(ledger_fd, canonical.encode("utf-8") + b"\n")
                        os.fsync(ledger_fd)
                        known[row["event_id"]] = canonical
                    _acknowledge(connection, row["sequence"])
                    published += 1
                connection.commit()
                return published
            except Exception:
                connection.rollback()
                raise
        finally:
            os.close(ledger_fd)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def ledger_fingerprint(path: str | Path) -> str:
    """Small helper for deterministic audit evidence of the published ledger."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
