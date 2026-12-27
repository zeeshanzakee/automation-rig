"""Append-only local storage for action-bound human approval decisions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker
from engine.state import ExecutionRecord, ExecutionStateStore

ROOT = Path(__file__).resolve().parents[1]
APPROVAL_SCHEMA = json.loads((ROOT / "contracts/approval.v1.schema.json").read_text())
Draft202012Validator.check_schema(APPROVAL_SCHEMA)
_VALIDATOR = Draft202012Validator(APPROVAL_SCHEMA, format_checker=FormatChecker())


@dataclass(frozen=True)
class ApprovalStoreResult:
    status: str
    reason_code: str
    approval_ref: str | None = None
    record_digest: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "approval_ref": self.approval_ref,
            "record_digest": self.record_digest,
        }


@dataclass(frozen=True)
class ApprovalTransitionResult:
    status: str
    reason_code: str
    execution: Mapping[str, Any] | None = None
    side_effects: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "reason_code": self.reason_code,
            "execution": dict(self.execution) if self.execution is not None else None,
            "side_effects": self.side_effects,
        }


def wait_for_approval(
    state_store: ExecutionStateStore,
    *,
    execution_id: str,
    step_id: str,
    approval_ref: str,
    principal: str,
    action: str,
    resource: Mapping[str, str],
    fingerprint: str,
    source_fingerprint: str,
    target_fingerprint: str,
) -> ApprovalTransitionResult:
    """Persist a waiting checkpoint; no step tool or external effect is run."""
    if (not all(isinstance(value, str) and value.strip() for value in
                (execution_id, step_id, approval_ref, principal, action, fingerprint,
                 source_fingerprint, target_fingerprint))
            or not isinstance(resource, Mapping) or not resource
            or any(not isinstance(key, str) or not isinstance(value, str) or not value for key, value in resource.items())):
        return ApprovalTransitionResult("rejected", "approval_request_invalid")
    try:
        checkpoint = {
            "state": "waiting_approval", "approval_status": "pending", "approval_ref": approval_ref,
            "principal": principal, "action": action, "resource": dict(resource),
            "fingerprint": fingerprint, "source_fingerprint": source_fingerprint,
            "target_fingerprint": target_fingerprint,
        }
        execution = state_store.checkpoint_waiting_approval(execution_id, step_id, checkpoint)
        return ApprovalTransitionResult("pending", "waiting_approval", execution.to_dict())
    except (OSError, RuntimeError, TypeError, ValueError):
        return ApprovalTransitionResult("failed", "approval_checkpoint_unavailable")


def reject_approval(
    state_store: ExecutionStateStore,
    *,
    execution_id: str,
    step_id: str,
    rejected_by: str,
) -> ApprovalTransitionResult:
    """Stop only the waiting step when a human explicitly rejects it."""
    try:
        execution = state_store.reject_waiting_approval(execution_id, step_id, approved_by=rejected_by)
        return ApprovalTransitionResult("stopped", "approval_rejected", execution.to_dict())
    except ValueError as exc:
        reason = str(exc) if str(exc) in {"approver_required", "self_approval", "step_not_waiting_for_approval",
                                          "execution_not_waiting_for_approval", "unknown_execution"} else "approval_rejection_failed"
        return ApprovalTransitionResult("rejected", reason)
    except (OSError, RuntimeError, TypeError):
        return ApprovalTransitionResult("failed", "approval_rejection_failed")


def resume_after_approval(
    state_store: ExecutionStateStore,
    approval_store: "ApprovalStore",
    *,
    execution_id: str,
    step_id: str,
    principal: str,
    action: str,
    resource: Mapping[str, str],
    fingerprint: str,
    source_fingerprint: str,
    target_fingerprint: str,
    revalidate: Any,
    now: datetime | None = None,
) -> ApprovalTransitionResult:
    """Return eligibility only after matching approval and caller revalidation.

    This does not invoke the step. Any later tool call still goes through the
    normal dispatcher and permission evaluator.
    """
    try:
        execution = state_store.get_execution(execution_id)
        if execution is None:
            return ApprovalTransitionResult("denied", "unknown_execution")
        step = next((item for item in execution.steps if item.get("step_id") == step_id), None)
        checkpoint = step.get("checkpoint") if isinstance(step, Mapping) else None
        if (not isinstance(checkpoint, Mapping) or checkpoint.get("state") != "waiting_approval"
                or checkpoint.get("approval_status") != "pending"):
            return ApprovalTransitionResult("denied", "step_not_waiting_for_approval", execution.to_dict())
        context = {
            "principal": principal, "action": action, "resource": dict(resource),
            "fingerprint": fingerprint, "source_fingerprint": source_fingerprint,
            "target_fingerprint": target_fingerprint,
        }
        stored_context = {key: checkpoint.get(key) for key in context}
        if stored_context != context:
            refreshed = dict(checkpoint)
            refreshed.update(context)
            refreshed["approval_ref"] = f"reapproval:{execution_id}:{step_id}"
            refreshed["approval_status"] = "pending"
            execution = state_store.checkpoint_waiting_approval(execution_id, step_id, refreshed)
            return ApprovalTransitionResult("pending", "reapproval_required", execution.to_dict())
        approval_ref = checkpoint.get("approval_ref")
        approval = approval_store.lookup(approval_ref) if isinstance(approval_ref, str) else None
        if approval is None:
            return ApprovalTransitionResult("pending", "approval_pending", execution.to_dict())
        if (approval.get("principal") != principal or approval.get("action") != action
                or approval.get("resource") != dict(resource) or approval.get("fingerprint") != fingerprint
                or approval.get("approval_kind") != "workflow_continuation"
                or approval.get("source_fingerprint") != source_fingerprint
                or approval.get("target_fingerprint") != target_fingerprint
                or approval.get("approval_ref") != approval_ref
                or approval.get("approved_by") == principal):
            return ApprovalTransitionResult("denied", "approval_context_mismatch", execution.to_dict())
        try:
            expires_at = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
            instant = now or datetime.now(timezone.utc)
            if expires_at.tzinfo is None or instant.tzinfo is None:
                return ApprovalTransitionResult("denied", "approval_invalid", execution.to_dict())
            if instant >= expires_at:
                return ApprovalTransitionResult("denied", "approval_expired", execution.to_dict())
        except (KeyError, AttributeError, TypeError, ValueError):
            return ApprovalTransitionResult("denied", "approval_invalid", execution.to_dict())
        if not callable(revalidate):
            return ApprovalTransitionResult("denied", "revalidation_unavailable", execution.to_dict())
        try:
            still_current = revalidate()
        except Exception:
            still_current = False
        if still_current is not True:
            return ApprovalTransitionResult("pending", "reapproval_required", execution.to_dict())
        approval_digest = hashlib.sha256(json.dumps(dict(approval), sort_keys=True, separators=(",", ":"),
                                                   ensure_ascii=True).encode("utf-8")).hexdigest()
        resume_checkpoint = {
            "state": "approval_resume", "approval_status": "approved", "approval_ref": approval_ref,
            "approval_digest": approval_digest, "source_fingerprint": source_fingerprint,
            "target_fingerprint": target_fingerprint,
        }
        resumed = state_store.start_step(execution_id, step_id, idempotent=True, checkpoint=resume_checkpoint)
        return ApprovalTransitionResult("eligible", "approval_matched_revalidated", resumed.to_dict())
    except (OSError, RuntimeError, TypeError, ValueError):
        return ApprovalTransitionResult("failed", "approval_resume_failed")


class ApprovalStore:
    """Read-only-compatible ApprovalLookup with immutable record insertion."""

    def __init__(self, database_path: str | os.PathLike[str], *, read_only: bool = False) -> None:
        supplied = Path(database_path)
        self._read_only = read_only
        if not supplied.is_absolute() or ".." in supplied.parts or supplied.is_symlink():
            raise ValueError("approval_store_path_invalid")
        try:
            parent_input = supplied.parent
            current = Path(parent_input.anchor)
            for part in parent_input.parts[1:]:
                current = current / part
                if current.is_symlink():
                    raise ValueError("approval_store_path_invalid")
            parent = parent_input.resolve(strict=True)
            if not parent.is_dir() or supplied.name in {"", ".", ".."}:
                raise ValueError("approval_store_path_invalid")
            self._path = parent / supplied.name
            if self._path.exists() and (self._path.is_symlink() or not self._path.is_file()):
                raise ValueError("approval_store_path_invalid")
            if not self._path.exists():
                if read_only:
                    raise ValueError("approval_store_unavailable")
                descriptor = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            if self._path.stat().st_mode & 0o077:
                raise ValueError("approval_store_permissions_invalid")
            if not read_only:
                self._ensure_schema()
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            raise ValueError("approval_store_unavailable") from exc

    def record(self, value: object) -> ApprovalStoreResult:
        """Human insertion cannot create an agent endorsement."""
        if isinstance(value, Mapping) and value.get("approval_kind") == "delegated_quality":
            return ApprovalStoreResult("rejected", "delegated_receipt_required")
        return self._record(value)

    def record_delegated(self, value: object) -> ApprovalStoreResult:
        """Trusted owner-side coordinator only; validate parent and durable receipt."""
        if not isinstance(value, Mapping) or value.get("approval_kind") != "delegated_quality":
            return ApprovalStoreResult("rejected", "delegated_record_invalid")
        from engine.autonomous_goal import validate_delegated_record
        if not validate_delegated_record(self, value, self._path.parent / "rig.db"):
            return ApprovalStoreResult("rejected", "delegated_receipt_required")
        return self._record(value)

    def _record(self, value: object) -> ApprovalStoreResult:
        """Insert one immutable decision."""
        if self._read_only:
            return ApprovalStoreResult("rejected", "approval_store_read_only")
        if not isinstance(value, Mapping):
            return ApprovalStoreResult("rejected", "approval_invalid")
        record = dict(value)
        if list(_VALIDATOR.iter_errors(record)):
            return ApprovalStoreResult("rejected", "approval_invalid")
        if record["principal"] == record["approved_by"]:
            return ApprovalStoreResult("rejected", "self_approval")
        try:
            canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO approvals (approval_ref, payload_json, record_sha256) VALUES (?, ?, ?)",
                    (record["approval_ref"], canonical, digest),
                )
            return ApprovalStoreResult("stored", "approval_recorded", record["approval_ref"], digest)
        except sqlite3.IntegrityError:
            return ApprovalStoreResult("rejected", "approval_reference_exists")
        except (OSError, sqlite3.Error, TypeError, ValueError):
            return ApprovalStoreResult("failed", "approval_store_unavailable")

    def lookup(self, approval_ref: str) -> Mapping[str, Any] | None:
        """Return a verified immutable record for the permission evaluator."""
        if not isinstance(approval_ref, str) or not approval_ref:
            return None
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT payload_json, record_sha256 FROM approvals WHERE approval_ref = ?",
                    (approval_ref,),
                ).fetchone()
            if row is None:
                return None
            payload, expected_digest = row
            if not isinstance(payload, str) or not isinstance(expected_digest, str):
                return None
            actual_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            if actual_digest != expected_digest:
                return None
            value = json.loads(payload)
            if (not isinstance(value, dict) or value.get("approval_ref") != approval_ref
                    or list(_VALIDATOR.iter_errors(value))):
                return None
            if value.get("approval_kind") == "delegated_quality":
                from engine.autonomous_goal import validate_delegated_record
                if not validate_delegated_record(self, value, self._path.parent / "rig.db"):
                    return None
            return value
        except (OSError, sqlite3.Error, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
            return None

    def _connect(self) -> sqlite3.Connection:
        if self._path.is_symlink() or self._path.stat().st_mode & 0o077:
            raise sqlite3.OperationalError("approval store path changed")
        address = self._path.as_uri() + "?mode=ro" if self._read_only else self._path
        connection = sqlite3.connect(address, uri=self._read_only, timeout=5, isolation_level="IMMEDIATE")
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA trusted_schema = OFF")
        return connection

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS approvals ("
                "approval_ref TEXT PRIMARY KEY NOT NULL, "
                "payload_json TEXT NOT NULL, "
                "record_sha256 TEXT NOT NULL CHECK(length(record_sha256) = 64))"
            )
            connection.execute(
                "CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals "
                "BEGIN SELECT RAISE(ABORT, 'approval_records_are_immutable'); END"
            )
            connection.execute(
                "CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals "
                "BEGIN SELECT RAISE(ABORT, 'approval_records_are_immutable'); END"
            )
