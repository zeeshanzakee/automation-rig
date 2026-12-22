"""Schema validation and guarded lifecycle transitions for requirements."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from engine.platform_support import posix_locks
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from jsonschema import Draft202012Validator

from engine.permissions import PermissionDecision

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS_SCHEMA = json.loads((ROOT / "contracts/requirements.v1.schema.json").read_text())
Draft202012Validator.check_schema(REQUIREMENTS_SCHEMA)
_REQUIREMENT_SCHEMA = REQUIREMENTS_SCHEMA["properties"]["items"]["items"]
_REQUIREMENT_VALIDATOR = Draft202012Validator(_REQUIREMENT_SCHEMA)

REQUIREMENT_STATUSES = frozenset({
    "proposed", "approved", "planned", "implemented", "verified",
    "rejected", "superseded", "retired",
})

_TRANSITIONS = {
    "proposed": frozenset({"approved", "rejected", "superseded", "retired"}),
    "approved": frozenset({"planned", "rejected", "superseded", "retired"}),
    "planned": frozenset({"implemented", "rejected", "superseded", "retired"}),
    "implemented": frozenset({"verified", "rejected", "superseded", "retired"}),
    "verified": frozenset({"superseded", "retired"}),
    "rejected": frozenset(),
    "superseded": frozenset(),
    "retired": frozenset(),
}
_APPROVAL_REQUIRED = frozenset({"approved", "verified"})

ApprovalCheck = Callable[[str, str, str], PermissionDecision]


@dataclass(frozen=True)
class TransitionResult:
    allowed: bool
    reason_code: str
    requirement: dict[str, Any] | None = None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class RequirementsUpdateResult:
    success: bool
    reason_code: str
    revision: str | None = None
    before_ref: str | None = None
    after_ref: str | None = None


def content_revision(content: bytes) -> str:
    """Return the compare-and-swap revision for exact file contents."""
    return hashlib.sha256(content).hexdigest()


@contextmanager
def _requirements_lock(path: Path):
    fcntl = posix_locks()
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _atomic_bytes(path: Path, content: bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _workspace_paths(workspace_root: str | Path, workspace_id: str, filename: str):
    supplied_root = Path(workspace_root)
    if supplied_root.is_symlink():
        raise ValueError("workspace_symlink")
    root = supplied_root.resolve(strict=True)
    manifest_path = root / "project.json"
    requirements_dir = root / "requirements"
    state_dir = root / ".rig"
    if manifest_path.is_symlink() or requirements_dir.is_symlink() or state_dir.is_symlink():
        raise ValueError("workspace_symlink")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("id") != workspace_id:
        raise ValueError("workspace_scope_mismatch")
    if (
        not isinstance(filename, str)
        or Path(filename).name != filename
        or filename in {"", ".", ".."}
        or not filename.endswith(".json")
    ):
        raise ValueError("invalid_requirements_path")
    target = requirements_dir / filename
    if target.is_symlink() or not target.is_file():
        raise ValueError("invalid_requirements_path")
    state_dir.mkdir(parents=True, exist_ok=True)
    history_dir = state_dir / "requirement-history"
    if history_dir.is_symlink():
        raise ValueError("workspace_symlink")
    history_dir.mkdir(parents=True, exist_ok=True)
    return target, state_dir / "requirements.lock", history_dir, state_dir / "requirements-history.jsonl"


def _archive_revision(history_dir: Path, content: bytes) -> str:
    revision = content_revision(content)
    path = history_dir / f"{revision}.json"
    if path.exists():
        if path.is_symlink() or path.read_bytes() != content:
            raise OSError("history archive conflict")
    else:
        _atomic_bytes(path, content)
    return f"sha256:{revision}"


def update_requirements(
    workspace_root: str | Path,
    workspace_id: str,
    filename: str,
    expected_revision: str,
    document: object,
    *, before_write: Callable[[], None] | None = None,
) -> RequirementsUpdateResult:
    """Atomically replace a workspace requirements document using CAS.

    Revisions hash exact current bytes. Each accepted change archives both
    versions and appends a durable history record containing their content
    references. A stale writer receives a conflict without changing either
    the document or history.
    """
    try:
        target, lock_path, history_dir, history_log = _workspace_paths(
            workspace_root, workspace_id, filename
        )
    except (OSError, ValueError, json.JSONDecodeError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "workspace_unavailable"
        return RequirementsUpdateResult(False, reason)

    if not isinstance(expected_revision, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_revision):
        return RequirementsUpdateResult(False, "invalid_revision")
    if list(Draft202012Validator(REQUIREMENTS_SCHEMA).iter_errors(document)):
        return RequirementsUpdateResult(False, "invalid_document")
    after_content = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()

    try:
        with _requirements_lock(lock_path):
            before_content = target.read_bytes()
            before_revision = content_revision(before_content)
            if before_revision != expected_revision:
                return RequirementsUpdateResult(False, "revision_conflict", before_revision)

            if before_write is not None:
                before_write()
            before_ref = _archive_revision(history_dir, before_content)
            after_ref = _archive_revision(history_dir, after_content)
            _atomic_bytes(target, after_content)
            record = {
                "workspace_id": workspace_id,
                "filename": filename,
                "before_ref": before_ref,
                "after_ref": after_ref,
            }
            try:
                if history_log.is_symlink():
                    raise OSError("history log symlink")
                fd = os.open(history_log, os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    payload = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
                    offset = 0
                    while offset < len(payload):
                        offset += os.write(fd, payload[offset:])
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                _atomic_bytes(target, before_content)
                raise
            return RequirementsUpdateResult(True, "updated", content_revision(after_content), before_ref, after_ref)
    except (OSError, ValueError):
        return RequirementsUpdateResult(False, "write_failed")


def read_requirements_history(
    workspace_root: str | Path, workspace_id: str
) -> list[dict[str, str]]:
    """Read workspace-local update records, rejecting corrupt or foreign rows."""
    try:
        supplied_root = Path(workspace_root)
        if supplied_root.is_symlink():
            raise ValueError("workspace_symlink")
        root = supplied_root.resolve(strict=True)
        state_dir = root / ".rig"
        manifest_path = root / "project.json"
        if state_dir.is_symlink() or manifest_path.is_symlink():
            raise ValueError("workspace_symlink")
        if json.loads(manifest_path.read_text()).get("id") != workspace_id:
            raise ValueError("workspace_scope_mismatch")
        path = state_dir / "requirements-history.jsonl"
        if not path.exists():
            return []
        if path.is_symlink():
            raise ValueError("workspace_symlink")
        rows = [json.loads(line) for line in path.read_text().splitlines() if line]
        if any(row.get("workspace_id") != workspace_id for row in rows):
            raise ValueError("workspace_scope_mismatch")
        return rows
    except (OSError, ValueError, json.JSONDecodeError, AttributeError) as exc:
        if isinstance(exc, ValueError) and str(exc) in {"workspace_symlink", "workspace_scope_mismatch"}:
            raise
        raise ValueError("history_unavailable") from exc


def validate_requirement(requirement: object) -> list[str]:
    """Return stable schema issues for one requirement item."""
    issues = []
    for error in _REQUIREMENT_VALIDATOR.iter_errors(requirement):
        path = ".".join(str(part) for part in error.absolute_path) or "$"
        issues.append(f"{path}: {error.message}")
    return sorted(issues)


def transition_requirement(
    requirement: object,
    target_status: str,
    *,
    trusted_approval_check: ApprovalCheck | None = None,
) -> TransitionResult:
    """Return a transitioned copy only when lifecycle and trust checks pass.

    The callback is a trusted host boundary. It must resolve ``approval_ref``
    against the approval store and return an allowed PermissionDecision only
    when the approval is valid for this requirement and transition. Caller
    supplied approver names are never trusted directly.
    """
    if not isinstance(requirement, Mapping):
        return TransitionResult(False, "invalid_requirement")
    current_status = requirement.get("status")
    if current_status not in REQUIREMENT_STATUSES or target_status not in REQUIREMENT_STATUSES:
        return TransitionResult(False, "unknown_status")

    issues = validate_requirement(requirement)
    if issues:
        return TransitionResult(False, "invalid_requirement", issues=tuple(issues))
    if target_status not in _TRANSITIONS[current_status]:
        return TransitionResult(False, "invalid_transition")

    if target_status == "verified" and not requirement.get("evidence_ref"):
        return TransitionResult(False, "evidence_required")
    if target_status in _APPROVAL_REQUIRED:
        approval_ref = requirement.get("approval_ref")
        if not isinstance(approval_ref, str) or not approval_ref:
            return TransitionResult(False, "approval_required")
        if not callable(trusted_approval_check):
            return TransitionResult(False, "approval_unavailable")
        try:
            decision = trusted_approval_check(approval_ref, requirement["id"], target_status)
        except Exception:
            return TransitionResult(False, "approval_unavailable")
        if not (
            isinstance(decision, PermissionDecision)
            and decision.allowed
            and decision.reason_code == "allowed"
        ):
            return TransitionResult(False, "approval_denied")

    transitioned = deepcopy(dict(requirement))
    transitioned["status"] = target_status
    output_issues = validate_requirement(transitioned)
    if output_issues:
        return TransitionResult(False, "invalid_requirement", issues=tuple(output_issues))
    return TransitionResult(True, "transition_allowed", requirement=transitioned)


def assess_engineering_context(repository, commit, story, approved_requirements,
                               approved_test_specs, authorized_paths, **limits):
    """Mary's read-only assessment: recommendations, never scope or backlog mutation.

    Inputs are supplied by trusted planning callers, including approved NFRs
    and exact already-authorised read paths. Reuse the discovery kernel;
    a missing or ambiguous reference remains a refinement finding.
    """
    from engine.context_discovery import discover_context
    return discover_context(repository, commit, story, approved_requirements,
                            approved_test_specs, authorized_paths, **limits)
