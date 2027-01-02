"""Transactional SQLite persistence for resumable, idempotent executions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import os
import stat
from threading import get_ident
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from engine.events import enqueue_event, ensure_outbox, publish_pending
from engine.platform_support import posix_locks, NativePlatformUnavailable


_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS executions (
    execution_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    task_json TEXT NOT NULL,
    registry_versions_json TEXT NOT NULL,
    status TEXT NOT NULL,
    current_step TEXT,
    steps_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


# The same OS writer lock is shared by the runtime and direct registered
# workflow path. SQLite admissions persist across a killed controller.
_WRITERS = ContextVar("execution_writers", default=())
_ADMISSION = ContextVar("workflow_admission", default=None)


class CoordinationError(ValueError):
    """Stable, non-secret admission/writer refusal."""


@dataclass(frozen=True)
class WorkflowAdmission:
    """Trusted host policy, never accepted from agent or workflow JSON.

    The host verifies the workspace and its entire permitted effect scope
    before supplying this policy. No admission itself grants authority.
    """
    workspace_root: str
    max_parallel: int

    def validated(self) -> tuple[str, int]:
        if type(self.max_parallel) is not int or not 1 <= self.max_parallel <= 8:
            raise CoordinationError("invalid_concurrency_budget")
        try:
            if not isinstance(self.workspace_root, str):
                raise ValueError()
            path = Path(self.workspace_root)
            if (not path.is_absolute() or path != path.resolve(strict=True)
                    or not path.is_dir() or path == Path(path.anchor)):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise CoordinationError("invalid_admission_workspace") from None
        return str(path), self.max_parallel


def _inside_git_worktree(path: Path) -> bool:
    resolved = path.resolve(strict=False)
    return any((parent / ".git").exists() or (parent / ".git").is_symlink()
               for parent in (resolved, *resolved.parents))


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ExecutionRecord:
    schema_version: int
    execution_id: str
    idempotency_key: str
    task: dict[str, Any]
    registry_versions: dict[str, str]
    status: str
    current_step: str | None
    steps: list[dict[str, Any]]
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "execution_id": self.execution_id,
            "idempotency_key": self.idempotency_key,
            "task": self.task,
            "registry_versions": self.registry_versions,
            "status": self.status,
            "current_step": self.current_step,
            "steps": self.steps,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class ExecutionStateStore:
    """Persist execution identity and checkpoints in a caller-selected SQLite DB."""

    def __init__(self, database: str | Path):
        if Path(database).is_symlink():
            raise CoordinationError("runtime_ledger_denied")
        self.database = Path(database).resolve(strict=False)
        self._ledger_target = self.database
        if _inside_git_worktree(self.database):
            raise ValueError("execution_state_must_be_outside_worktree")
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.preflight_ledger("open")
        try:
            fd = os.open(self.database, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os,"O_NOFOLLOW",0), 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with self._connection() as connection:
            connection.execute(_CREATE_TABLE)
            connection.execute("""CREATE TABLE IF NOT EXISTS workflow_admissions (
                idempotency_key TEXT PRIMARY KEY, workspace_root TEXT,
                max_parallel INTEGER NOT NULL, request_fingerprint TEXT NOT NULL, owner TEXT NOT NULL,
                acquired_at TEXT NOT NULL
            )""")
            ensure_outbox(connection)

    def preflight_ledger(self, operation: str) -> None:
        """The host owns one store. No agent permission or request can redirect it."""
        try:
            # A reader may stat a SQLite sidecar while a writer unlinks it.
            # Repeat the entire check once, before connecting or issuing any SQL.
            for _ in range(2):
                if self._ledger_paths_valid(operation):
                    return
            raise CoordinationError("runtime_ledger_denied")
        except (OSError, RuntimeError):
            raise CoordinationError("runtime_ledger_denied") from None

    def _ledger_paths_valid(self, operation: str) -> bool:
        """Return False only for a disappearing POSIX sidecar. Unsafe paths raise."""
        if operation not in ("open", "checkpoint", "execution_writer") or self.database != self._ledger_target:
            raise CoordinationError("runtime_ledger_denied")
        if self.database.parent.resolve(strict=True) != self.database.parent:
            raise CoordinationError("runtime_ledger_denied")
        for suffix in ("", "-journal", "-shm", "-wal"):
            path = Path(str(self.database) + suffix)
            try:
                meta = path.lstat()
            except FileNotFoundError:
                if not suffix and operation != "open":
                    raise CoordinationError("runtime_ledger_denied")
                continue
            if (not stat.S_ISREG(meta.st_mode)
                    or (os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & 0o022))):
                raise CoordinationError("runtime_ledger_denied")
            if os.name == "posix" and suffix and meta.st_nlink == 0:
                return False
            if meta.st_nlink != 1:
                raise CoordinationError("runtime_ledger_denied")
        return True

    def _connect(self) -> sqlite3.Connection:
        self.preflight_ledger("checkpoint")
        connection = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def writer_owned(self, key: str) -> bool:
        return (str(self.database), key, os.getpid(), get_ident()) in _WRITERS.get()

    @contextmanager
    def execution_writer(self, key: str):
        """Nonblocking exact writer gate, including across separate processes.

        Retain the existing runtime lock filename. The OS releases a dead
        controller's lock; persisted step state is still reconciled separately.
        """
        if not isinstance(key, str) or not key.strip():
            raise CoordinationError("invalid_idempotency_key")
        self.preflight_ledger("execution_writer")
        if self.writer_owned(key):
            raise CoordinationError("runtime_writer_active")
        try:
            fcntl = posix_locks()
        except NativePlatformUnavailable:
            raise CoordinationError("platform_native_effects_unavailable") from None
        lock = self.database.parent / ("runtime-" + hashlib.sha256(key.encode()).hexdigest() + ".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError:
            raise CoordinationError("runtime_writer_unavailable") from None
        token = None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid != os.getuid() or info.st_nlink != 1):
                raise CoordinationError("runtime_writer_unavailable")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CoordinationError("runtime_writer_active") from None
            token = _WRITERS.set((*_WRITERS.get(), (str(self.database), key, os.getpid(), get_ident())))
            yield
        finally:
            if token is not None:
                _WRITERS.reset(token)
            os.close(fd)

    @contextmanager
    def workflow_admission(self, key: str, policy: WorkflowAdmission | None = None, *, request_fingerprint: str):
        """Reserve finite capacity in the existing runtime DB, then run sequential steps.

        No policy means conservative machine-local exclusivity. A trusted host
        can opt into disjoint canonical workspace roots; overlap always blocks.
        Nested registered skills share the current slot, not the parent's writer.
        A crashed/exceptional controller retains the exact reservation until
        that identity resumes under the same policy and the normal recovery gates.
        """
        if not self.writer_owned(key):
            raise CoordinationError("runtime_writer_required")
        if not isinstance(request_fingerprint, str) or len(request_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in request_fingerprint):
            raise CoordinationError("invalid_admission_fingerprint")
        if policy is not None and not isinstance(policy, WorkflowAdmission):
            raise CoordinationError("invalid_admission_policy")
        requested = policy.validated() if policy is not None else (None, 1)
        inherited = _ADMISSION.get()
        if inherited is not None:
            db, root_key, scope, limit, pid, thread = inherited
            if (db != str(self.database) or pid != os.getpid() or thread != get_ident()
                    or not self.writer_owned(root_key) or not key.startswith(root_key + ":skill:")
                    or (policy is not None and requested != (scope, limit))):
                raise CoordinationError("nested_admission_scope_mismatch")
            yield (scope, limit)
            return
        scope, limit = requested
        owner = uuid4().hex
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute("SELECT * FROM workflow_admissions").fetchall()
                previous = next((r for r in rows if r["idempotency_key"] == key), None)
                if previous is not None and ((previous["workspace_root"], previous["max_parallel"]) != requested
                        or previous["request_fingerprint"] != request_fingerprint):
                    raise CoordinationError("admission_identity_changed")
                others = [r for r in rows if r["idempotency_key"] != key]
                for row in others:
                    other = row["workspace_root"]
                    if (scope is None or other is None or Path(scope).is_relative_to(other)
                            or Path(other).is_relative_to(scope)):
                        raise CoordinationError("workspace_writer_active")
                # Every participating approved limit must be satisfied. A larger
                # budget from a later host cannot expand another host's limit.
                if len(others) >= min([limit, *(r["max_parallel"] for r in others)]):
                    raise CoordinationError("workflow_concurrency_budget_exhausted")
                connection.execute("""INSERT INTO workflow_admissions
                    (idempotency_key,workspace_root,max_parallel,request_fingerprint,owner,acquired_at)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO UPDATE SET
                    owner=excluded.owner, acquired_at=excluded.acquired_at""",
                    (key, scope, limit, request_fingerprint, owner, _now()))
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        token = _ADMISSION.set((str(self.database), key, scope, limit, os.getpid(), get_ident()))
        try:
            yield requested
        except BaseException:
            # Do not steal a crash-stale reservation using a timer or a new key.
            raise
        else:
            with self._connection() as connection:
                removed = connection.execute("DELETE FROM workflow_admissions WHERE idempotency_key=? AND owner=?",
                                             (key, owner)).rowcount
                if removed != 1:
                    raise CoordinationError("workflow_admission_changed")
        finally:
            _ADMISSION.reset(token)

    @staticmethod
    def _record(row: sqlite3.Row) -> ExecutionRecord:
        return ExecutionRecord(
            schema_version=1,
            execution_id=row["execution_id"],
            idempotency_key=row["idempotency_key"],
            task=json.loads(row["task_json"]),
            registry_versions=json.loads(row["registry_versions_json"]),
            status=row["status"],
            current_step=row["current_step"],
            steps=json.loads(row["steps_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def begin_execution(
        self,
        idempotency_key: str,
        task: Mapping[str, Any],
        registry_versions: Mapping[str, str],
    ) -> ExecutionRecord:
        """Create once per idempotency key; retries return the same execution."""
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a nonempty string")
        if not isinstance(task, Mapping) or not isinstance(registry_versions, Mapping):
            raise ValueError("task and registry_versions must be objects")
        task_json = _json(dict(task))
        versions = dict(registry_versions)
        if any(not isinstance(key, str) or not key or not isinstance(value, str) or not value for key, value in versions.items()):
            raise ValueError("registry_versions must map nonempty names to versions")
        versions_json = _json(versions)
        now = _now()
        execution_id = str(uuid4())

        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if row is not None:
                    if row["task_json"] != task_json or row["registry_versions_json"] != versions_json:
                        raise ValueError("idempotency_key_conflict")
                    record = self._record(row)
                    connection.commit()
                    return record
                connection.execute(
                    """INSERT INTO executions
                    (execution_id, idempotency_key, task_json, registry_versions_json,
                     status, current_step, steps_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'pending', NULL, '[]', ?, ?)""",
                    (execution_id, idempotency_key, task_json, versions_json, now, now),
                )
                enqueue_event(
                    connection,
                    "execution.created",
                    "rig-build",
                    {"execution_id": execution_id, "status": "pending"},
                )
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert row is not None
        return self._record(row)

    def record_event(self, event_type: str, payload: Mapping[str, Any], project_id: str = "rig-build") -> dict[str, Any]:
        """Persist an explicitly central-only event in its own transaction."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                event = enqueue_event(connection, event_type, project_id, payload)
                connection.commit()
                return event
            except Exception:
                connection.rollback()
                raise

    def recover_events(self, central_ledger: str | Path) -> int:
        """Publish committed outbox rows to the selected central JSONL ledger."""
        with self._connection() as connection:
            return publish_pending(connection, central_ledger)

    def get_execution(self, execution_id: str) -> ExecutionRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return self._record(row) if row is not None else None

    def get_execution_by_key(self, idempotency_key: str) -> ExecutionRecord | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
        return self._record(row) if row is not None else None

    def start_step(
        self,
        execution_id: str,
        step_id: str,
        *,
        idempotent: bool,
        checkpoint: Any = None,
    ) -> ExecutionRecord:
        if not isinstance(step_id, str) or not step_id.strip():
            raise ValueError("step_id must be a nonempty string")
        if not isinstance(idempotent, bool):
            raise ValueError("idempotent must be a boolean")
        return self._update_step(execution_id, step_id, "running", idempotent, checkpoint)

    def checkpoint_waiting_approval(
        self, execution_id: str, step_id: str, checkpoint: Mapping[str, Any]
    ) -> ExecutionRecord:
        """Persist an approval wait without running a tool or side effect."""
        if (not isinstance(step_id, str) or not step_id.strip()
                or not isinstance(checkpoint, Mapping)
                or checkpoint.get("state") != "waiting_approval"):
            raise ValueError("approval_checkpoint_invalid")
        checkpoint_value = dict(checkpoint)
        steps_json = None
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("SELECT * FROM executions WHERE execution_id = ?", (execution_id,)).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["current_step"] is not None or row["status"] in {"completed", "reconciliation_required"}:
                    raise ValueError("execution_not_waitable")
                steps = json.loads(row["steps_json"])
                step = next((item for item in steps if item["step_id"] == step_id), None)
                if step is None:
                    step = {"step_id": step_id, "status": "interrupted", "idempotent": True,
                            "checkpoint": checkpoint_value}
                    steps.append(step)
                else:
                    if step["status"] != "interrupted" or not step["idempotent"]:
                        raise ValueError("step_not_waiting_for_approval")
                    previous = step.get("checkpoint")
                    if not isinstance(previous, Mapping) or previous.get("state") != "waiting_approval":
                        raise ValueError("step_not_waiting_for_approval")
                    if dict(previous) == checkpoint_value:
                        connection.commit()
                        return self._record(row)
                    step["checkpoint"] = checkpoint_value
                steps_json = _json(steps)
                now = _now()
                connection.execute(
                    "UPDATE executions SET status='interrupted', current_step=NULL, steps_json=?, updated_at=? WHERE execution_id=?",
                    (steps_json, now, execution_id),
                )
                enqueue_event(connection, "execution.waiting_approval", "rig-build",
                              {"execution_id": execution_id, "step_id": step_id})
                updated = connection.execute("SELECT * FROM executions WHERE execution_id = ?", (execution_id,)).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def reject_waiting_approval(
        self, execution_id: str, step_id: str, *, approved_by: str
    ) -> ExecutionRecord:
        """Persist a human rejection as a non-resumable stopped step."""
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ValueError("approver_required")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("SELECT * FROM executions WHERE execution_id = ?", (execution_id,)).fetchone()
                if row is None or row["current_step"] is not None:
                    raise ValueError("execution_not_waiting_for_approval")
                steps = json.loads(row["steps_json"])
                step = next((item for item in steps if item["step_id"] == step_id), None)
                if step is None or step["status"] != "interrupted":
                    raise ValueError("step_not_waiting_for_approval")
                checkpoint = step.get("checkpoint")
                if not isinstance(checkpoint, dict) or checkpoint.get("state") != "waiting_approval":
                    raise ValueError("step_not_waiting_for_approval")
                if checkpoint.get("principal") == approved_by:
                    raise ValueError("self_approval")
                checkpoint.update({"approval_status": "rejected", "approved_by": approved_by.strip()})
                step["checkpoint"] = checkpoint
                now = _now()
                connection.execute(
                    "UPDATE executions SET status='interrupted', steps_json=?, updated_at=? WHERE execution_id=?",
                    (_json(steps), now, execution_id),
                )
                enqueue_event(connection, "execution.approval_rejected", "rig-build",
                              {"execution_id": execution_id, "step_id": step_id, "approved_by": approved_by.strip()})
                updated = connection.execute("SELECT * FROM executions WHERE execution_id = ?", (execution_id,)).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def complete_step(self, execution_id: str, step_id: str, checkpoint: Any) -> ExecutionRecord:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None or row["current_step"] != step_id:
                    raise ValueError("step_is_not_running")
                steps = json.loads(row["steps_json"])
                step = next((item for item in steps if item["step_id"] == step_id), None)
                if step is None or step["status"] != "running":
                    raise ValueError("step_is_not_running")
                step["status"] = "completed"
                step["checkpoint"] = checkpoint
                steps_json = _json(steps)
                now = _now()
                connection.execute(
                    """UPDATE executions SET status = 'running', current_step = NULL,
                    steps_json = ?, updated_at = ? WHERE execution_id = ?""",
                    (steps_json, now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.step_completed",
                    "rig-build",
                    {"execution_id": execution_id, "step_id": step_id},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def stop_execution(self, execution_id: str) -> ExecutionRecord:
        """Persist a bounded stop without pretending unfinished work succeeded."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["current_step"] is not None:
                    raise ValueError("running_step_must_be_interrupted")
                if row["status"] in {"completed", "reconciliation_required"}:
                    raise ValueError("execution_cannot_be_stopped")
                now = _now()
                connection.execute(
                    "UPDATE executions SET status = 'interrupted', updated_at = ? WHERE execution_id = ?",
                    (now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.interrupted",
                    "rig-build",
                    {"execution_id": execution_id, "status": "interrupted"},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def request_cancellation(self, execution_id: str) -> ExecutionRecord:
        """Persist a cooperative cancellation request without erasing live work."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["status"] in {"completed", "reconciliation_required"}:
                    raise ValueError("execution_cannot_be_cancelled")
                task = json.loads(row["task_json"])
                if task.get("cancel_requested") is True:
                    connection.commit()
                    return self._record(row)
                task["cancel_requested"] = True
                now = _now()
                status = row["status"] if row["current_step"] is not None else "interrupted"
                connection.execute(
                    "UPDATE executions SET task_json = ?, status = ?, updated_at = ? WHERE execution_id = ?",
                    (_json(task), status, now, execution_id),
                )
                enqueue_event(connection, "execution.cancel_requested", "rig-build",
                              {"execution_id": execution_id, "status": status})
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def request_pause(self, execution_id: str) -> ExecutionRecord:
        """Persist a cooperative pause request without interrupting active work."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["status"] in {"completed", "reconciliation_required"}:
                    raise ValueError("execution_cannot_be_paused")
                task = json.loads(row["task_json"])
                if task.get("cancel_requested") is True:
                    raise ValueError("cancellation_requested")
                if task.get("pause_requested") is True:
                    connection.commit()
                    return self._record(row)
                task["pause_requested"] = True
                now = _now()
                status = "interrupted" if row["current_step"] is None else row["status"]
                connection.execute(
                    "UPDATE executions SET task_json = ?, status = ?, updated_at = ? WHERE execution_id = ?",
                    (_json(task), status, now, execution_id),
                )
                enqueue_event(connection, "execution.pause_requested", "rig-build",
                              {"execution_id": execution_id, "status": status})
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def clear_pause_request(self, execution_id: str) -> ExecutionRecord:
        """Clear pause only for an idle interrupted execution before revalidation."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                task = json.loads(row["task_json"])
                if task.get("cancel_requested") is True:
                    raise ValueError("cancellation_requested")
                if (row["status"] != "interrupted" or row["current_step"] is not None
                        or task.get("pause_requested") is not True):
                    raise ValueError("execution_not_paused")
                task.pop("pause_requested", None)
                now = _now()
                connection.execute(
                    "UPDATE executions SET task_json = ?, updated_at = ? WHERE execution_id = ?",
                    (_json(task), now, execution_id),
                )
                enqueue_event(connection, "execution.pause_cleared", "rig-build",
                              {"execution_id": execution_id, "status": row["status"]})
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def complete_execution(self, execution_id: str) -> ExecutionRecord:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["current_step"] is not None:
                    raise ValueError("running_step_must_be_completed")
                if row["status"] == "reconciliation_required":
                    raise ValueError("execution_requires_reconciliation")
                if json.loads(row["task_json"]).get("cancel_requested") is True:
                    raise ValueError("cancellation_requested")
                now = _now()
                connection.execute(
                    "UPDATE executions SET status = 'completed', updated_at = ? WHERE execution_id = ?",
                    (now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.completed",
                    "rig-build",
                    {"execution_id": execution_id, "status": "completed"},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def reconcile_step(self, execution_id: str, step_id: str, evidence_ref: str) -> ExecutionRecord:
        """Record host-supplied reconciliation evidence for a stopped side effect."""
        if not isinstance(evidence_ref, str) or not evidence_ref.strip():
            raise ValueError("reconciliation_evidence_required")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None or row["status"] != "reconciliation_required" or row["current_step"] is not None:
                    raise ValueError("execution_does_not_require_reconciliation")
                steps = json.loads(row["steps_json"])
                step = next((item for item in steps if item["step_id"] == step_id), None)
                if step is None or step["status"] != "reconciliation_required" or step["idempotent"]:
                    raise ValueError("step_does_not_require_reconciliation")
                checkpoint = step.get("checkpoint")
                if not isinstance(checkpoint, dict):
                    checkpoint = {"previous_checkpoint": checkpoint}
                checkpoint["reconciled"] = True
                checkpoint["reconciliation_ref"] = evidence_ref
                step["checkpoint"] = checkpoint
                step["status"] = "interrupted"
                now = _now()
                connection.execute(
                    """UPDATE executions SET status = 'interrupted', steps_json = ?,
                    updated_at = ? WHERE execution_id = ?""",
                    (_json(steps), now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.step_reconciled",
                    "rig-build",
                    {"execution_id": execution_id, "step_id": step_id},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def save_checkpoint(self, execution_id: str, checkpoint: Any) -> ExecutionRecord:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None or row["current_step"] is None:
                    raise ValueError("execution_has_no_running_step")
                steps = json.loads(row["steps_json"])
                step = next(s for s in steps if s["step_id"] == row["current_step"])
                step["checkpoint"] = checkpoint
                _json(steps)
                now = _now()
                connection.execute(
                    "UPDATE executions SET steps_json = ?, updated_at = ? WHERE execution_id = ?",
                    (_json(steps), now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.checkpoint_saved",
                    "rig-build",
                    {"execution_id": execution_id, "step_id": row["current_step"]},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def interrupt_step(self, execution_id: str) -> ExecutionRecord:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None or row["current_step"] is None:
                    raise ValueError("execution_has_no_running_step")
                steps = json.loads(row["steps_json"])
                step = next(s for s in steps if s["step_id"] == row["current_step"])
                status = "interrupted" if step["idempotent"] else "reconciliation_required"
                step["status"] = status
                now = _now()
                connection.execute(
                    """UPDATE executions SET status = ?, current_step = NULL,
                    steps_json = ?, updated_at = ? WHERE execution_id = ?""",
                    (status, _json(steps), now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.step_interrupted",
                    "rig-build",
                    {"execution_id": execution_id, "step_id": row["current_step"], "status": status},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)

    def _update_step(
        self,
        execution_id: str,
        step_id: str,
        status: str,
        idempotent: bool,
        checkpoint: Any,
    ) -> ExecutionRecord:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                if row is None:
                    raise ValueError("unknown_execution")
                if row["status"] in {"completed", "reconciliation_required"}:
                    raise ValueError("execution_cannot_start_another_step")
                if row["current_step"] is not None:
                    raise ValueError("running_step_must_be_interrupted_before_restart")
                steps = json.loads(row["steps_json"])
                step = next((item for item in steps if item["step_id"] == step_id), None)
                if step is None:
                    steps.append({"step_id": step_id, "status": status, "idempotent": idempotent, "checkpoint": checkpoint})
                else:
                    if step["idempotent"] is not idempotent:
                        raise ValueError("step_idempotency_classification_conflict")
                    if step["status"] == "completed":
                        raise ValueError("completed_step_cannot_be_restarted")
                    if step["status"] == "running":
                        raise ValueError("running_step_must_be_interrupted_before_restart")
                    prior_checkpoint = step.get("checkpoint")
                    if isinstance(prior_checkpoint, Mapping):
                        if prior_checkpoint.get("approval_status") == "rejected":
                            raise ValueError("rejected_approval_step_cannot_resume")
                        if (prior_checkpoint.get("state") == "waiting_approval"
                                and (not isinstance(checkpoint, Mapping)
                                     or checkpoint.get("approval_status") != "approved"
                                     or checkpoint.get("approval_ref") != prior_checkpoint.get("approval_ref"))):
                            raise ValueError("approval_required_before_resume")
                    if step["status"] == "reconciliation_required":
                        raise ValueError("step_requires_reconciliation")
                    if not idempotent and not (
                        isinstance(prior_checkpoint, dict) and prior_checkpoint.get("reconciled") is True
                    ):
                        raise ValueError("step_requires_reconciliation")
                    if checkpoint is None:
                        checkpoint = prior_checkpoint
                    step.update(status=status, idempotent=idempotent, checkpoint=checkpoint)
                _json(steps)
                now = _now()
                connection.execute(
                    """UPDATE executions SET status = 'running', current_step = ?,
                    steps_json = ?, updated_at = ? WHERE execution_id = ?""",
                    (step_id, _json(steps), now, execution_id),
                )
                enqueue_event(
                    connection,
                    "execution.step_started",
                    "rig-build",
                    {"execution_id": execution_id, "step_id": step_id, "idempotent": idempotent},
                )
                updated = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
                ).fetchone()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        assert updated is not None
        return self._record(updated)
