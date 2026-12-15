"""Transactional SQLite persistence for resumable, idempotent executions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from engine.events import enqueue_event, ensure_outbox, publish_pending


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
        self.database = Path(database).resolve(strict=False)
        if _inside_git_worktree(self.database):
            raise ValueError("execution_state_must_be_outside_worktree")
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.execute(_CREATE_TABLE)
            ensure_outbox(connection)

    def _connect(self) -> sqlite3.Connection:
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
