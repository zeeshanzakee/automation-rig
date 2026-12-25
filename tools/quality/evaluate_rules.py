"""Trusted adapter for deterministic, evidence-backed quality evaluation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from engine.quality import evaluate_quality_gate
from engine.evidence import source_fingerprint
from engine.regression import validate_candidate_test_run
from engine.regression import _approved, trusted_approval_store
from engine.runtime_paths import shared_state_root
from engine.permissions import PermissionDecision

ROOT = Path(__file__).resolve().parents[2]


def _read_evidence(root: Path, reference: str, task_id: str) -> Mapping[str, Any] | None:
    relative = PurePosixPath(reference)
    if (relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts)
            or len(relative.parts) < 5 or relative.parts[:2] != ("rig-build", "builds")
            or relative.parts[3] != "evidence" or relative.suffix != ".json"):
        return None
    candidate = root
    try:
        for part in relative.parts:
            candidate = candidate / part
            if candidate.is_symlink():
                return None
        canonical = candidate.resolve(strict=True)
        canonical.relative_to(root)
        if not canonical.is_file():
            return None
        value = json.loads(canonical.read_text())
    except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(value, Mapping) or value.get("task_id") != task_id:
        return None
    return value


def _evidence_has_successful_outcome(artifact: Mapping[str, Any]) -> bool:
    """Reject caller-asserted checks when their referenced artifact failed."""
    successful = {"passed", "verified_current_source"}
    if artifact.get("verification_status") not in successful:
        return False
    if "status" in artifact and artifact.get("status") not in successful:
        return False
    result = artifact.get("result")
    if result is not None:
        if not isinstance(result, Mapping) or result.get("outcome") != "passed":
            return False
        if result.get("exit_code", 0) != 0:
            return False
        if any(result.get(field, 0) != 0 for field in ("failed_count", "blocked_count", "skipped_count")):
            return False
    return True


def assessment_fingerprint(request: Mapping, artifacts: Mapping[str, bytes]) -> str:
    """Bind an existing approval to the exact checks and evidence it endorses."""
    scope = {key: value for key, value in request.items() if key != "assessment_approval_ref"}
    value = {"request": scope, "evidence_sha256": {
        ref: hashlib.sha256(data).hexdigest() for ref, data in artifacts.items()
    }}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _authenticated_assessment(root: Path, request: Mapping, context: object, artifacts: Mapping):
    if not isinstance(context, Mapping):
        return None
    expected = {"resource": "approval_store", "path": str(shared_state_root(root) / "state/approvals.db"),
                "workspace_id": "rig-build", "action": "quality.assess"}
    scopes = context.get("_trusted_permission_scopes")
    check = context.get("_trusted_permission_check")
    if not isinstance(scopes, Mapping) or scopes.get("approval.read") != expected or not callable(check):
        return None
    try:
        decision = check("approval.read", expected)
        if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
            return None
        store = trusted_approval_store(root)
        ref = request.get("assessment_approval_ref")
        approval = store.lookup(ref) if store and isinstance(ref, str) else None
        if (not _approved(approval, action="quality.assess", principal=request["evaluator"],
                          fingerprint=assessment_fingerprint(request, artifacts))
                or approval["approved_by"] == request["implementer"]
                or approval["source_fingerprint"] != request["current_source_fingerprint"]
                or approval["target_fingerprint"] != request["current_source_fingerprint"]
                or approval["resource"] != {"resource": "quality_assessment", "task_id": request["task_id"]}):
            return None
        return store
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return None


def run(payload: object, context: object) -> dict[str, Any]:
    return _run(payload, context, ROOT.resolve())


def _run(payload: object, context: object, root: Path, verified_merge_identity: str | None = None) -> dict[str, Any]:
    """Evaluate using a stable caller-selected trusted workspace."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("request"), Mapping):
        return _failure("rejected", "quality_request_invalid", None, [])
    request = payload["request"]
    trusted_root = root
    if "source_root" in request:
        try:
            supplied = Path(request["source_root"])
            if not supplied.is_absolute() or supplied.resolve(strict=True) != supplied or not supplied.is_dir():
                raise ValueError("invalid_source_root")
            scopes = context.get("_trusted_permission_scopes", {})
            check_permission = context.get("_trusted_permission_check")
            # Candidate mode requires an explicit scope pinned by the dispatcher.
            fs_scope = scopes.get("filesystem.read", {})
            evidence_scope = scopes.get("evidence.read", {})
            if (fs_scope.get("path") != str(supplied)
                    and fs_scope.get("source_root") != str(supplied)):
                raise ValueError("source_read_scope_mismatch")
            if evidence_scope.get("source_root") != str(supplied):
                raise ValueError("evidence_read_scope_mismatch")
            for permission, scope in (("filesystem.read", fs_scope), ("evidence.read", evidence_scope)):
                decision = check_permission(permission, scope)
                if not isinstance(decision, PermissionDecision) or not decision.allowed:
                    raise ValueError("candidate_read_denied")
            root = supplied
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
            return _failure("denied", "quality_candidate_scope_invalid", request.get("task_id"), [])
    task_id = request.get("task_id")
    checks = request.get("checks")
    if not isinstance(task_id, str) or not isinstance(checks, list):
        return _failure("rejected", "quality_request_invalid", None, [])
    evidence_refs = sorted({check["evidence_ref"] for check in checks
                            if isinstance(check, Mapping) and isinstance(check.get("evidence_ref"), str)})
    if not evidence_refs or any(not isinstance(check, Mapping)
                                or not isinstance(check.get("evidence_ref"), str) for check in checks):
        return _failure("rejected", "quality_evidence_reference_invalid", task_id, evidence_refs)
    if "source_root" in request:
        try:
            allowed_refs = json.loads(evidence_scope["evidence_refs"])
            if not set(evidence_refs).issubset(set(allowed_refs)) or evidence_scope.get("task_id") != task_id:
                raise ValueError("evidence_reference_scope_mismatch")
        except (KeyError, ValueError, TypeError):
            return _failure("denied", "quality_candidate_scope_invalid", task_id, evidence_refs)
    by_reference = {reference: _read_evidence(root, reference, task_id) for reference in evidence_refs}
    if any(value is None for value in by_reference.values()):
        return _failure("blocked", "quality_evidence_missing_or_invalid", task_id, evidence_refs)
    for check in checks:
        if not isinstance(check, Mapping):
            return _failure("rejected", "quality_request_invalid", task_id, evidence_refs)
        artifact = by_reference[check["evidence_ref"]]
        # A merge identity check can reference the same genuine Noah capture
        # already required by the mandatory tests check. "captured" is its
        # valid on-disk status, not an independently assessed generic artifact.
        # Revalidate the actual capture rather than accepting a status label.
        merge_capture = (verified_merge_identity is not None
                         and check.get("summary") == verified_merge_identity
                         and check.get("check_id") == "merge_identity"
                         and check.get("category") == "other"
                         and check.get("mandatory") is True
                         and any(isinstance(c, Mapping) and c.get("category") == "tests"
                                 and c.get("mandatory") is True
                                 and c.get("evidence_ref") == check["evidence_ref"]
                                 and c.get("source_fingerprint") == check.get("source_fingerprint")
                                 for c in checks))
        if "source_root" in request and (check.get("category") == "tests" or merge_capture):
            # Actual Noah capture, including JUnit bytes and counts; a generic
            # caller assertion cannot stand in for a candidate test record.
            if (artifact.get("actor") != "Noah" or validate_candidate_test_run(
                    root, trusted_root, task_id, artifact, source=source_fingerprint(root)
                    ).get("status") != "eligible"):
                return _failure("blocked", "quality_candidate_test_evidence_invalid", task_id, evidence_refs)
        elif not _evidence_has_successful_outcome(artifact):
            return _failure("blocked", "quality_evidence_outcome_unsuccessful", task_id, evidence_refs)
        fingerprint = artifact.get("source_fingerprint")
        if (not isinstance(fingerprint, Mapping)
                or fingerprint.get("digest") != check.get("source_fingerprint")):
            return _failure("blocked", "quality_evidence_fingerprint_mismatch", task_id, evidence_refs)
    # Reject malformed/self-evaluated/nonwaivable requests before accessing trust state.
    evaluation = evaluate_quality_gate(request)
    if evaluation["status"] in {"passed", "accepted_exception"} or request.get("exceptions"):
        try:
            artifacts = {ref: (root / ref).read_bytes() for ref in evidence_refs}
            # Do not authenticate bytes different from those whose outcomes we checked.
            if any(json.loads(artifacts[ref]) != by_reference[ref] for ref in evidence_refs):
                return _failure("blocked", "quality_evidence_changed", task_id, evidence_refs)
            if source_fingerprint(root)["digest"] != request.get("current_source_fingerprint"):
                return _failure("blocked", "quality_source_mismatch", task_id, evidence_refs)
            store = _authenticated_assessment(trusted_root, request, context, artifacts)
        except (OSError, RuntimeError, ValueError, TypeError):
            store = None
        if store is None:
            return _failure("denied", "quality_assessment_not_authenticated", task_id, evidence_refs)
        evaluation = evaluate_quality_gate(request, approval_store=store)
    return {
        "status": evaluation["status"], "outcome": evaluation["status"],
        "reason_code": evaluation["reason_code"], "task_id": task_id,
        "evidence_refs": evidence_refs, "agent_id": "quality",
        "skill_id": "quality.evaluate_gate", "evaluation": evaluation,
    }


def _failure(status: str, reason: str, task_id: str | None,
             evidence_refs: list[str]) -> dict[str, Any]:
    result = {
        "status": status, "reason_code": reason, "task_id": task_id,
        "source_fingerprint": None, "mandatory_results": [], "advisories": [],
        "accepted_exceptions": [],
    }
    return {
        "status": status, "outcome": status, "reason_code": reason,
        "task_id": task_id, "evidence_refs": evidence_refs,
        "agent_id": "quality", "skill_id": "quality.evaluate_gate", "evaluation": result,
    }
