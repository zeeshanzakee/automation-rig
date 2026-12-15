"""Candidate release readiness and isolated rollback rehearsal helpers."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from typing import Any, Callable, Mapping

from engine.defects import _approval_matches
from engine.registry import ROOT


def _digest(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _canonical_digest(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(dict(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_candidate_manifest(
    *,
    release_id: str,
    source_fingerprint: str,
    test_evidence_refs: list[str],
    migration_refs: list[str],
    stable_baseline_fingerprint: str,
    approval_requirements: list[str],
    gate_evidence_ref: str | None = None,
    evidence_fingerprints: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, fingerprinted candidate manifest without promotion."""
    if (not isinstance(release_id, str) or not release_id.strip()
            or not _digest(source_fingerprint) or not _digest(stable_baseline_fingerprint)
            or not isinstance(test_evidence_refs, list) or not test_evidence_refs
            or any(not isinstance(ref, str) or not ref.strip() for ref in test_evidence_refs)
            or not isinstance(migration_refs, list)
            or any(not isinstance(ref, str) or not ref.strip() for ref in migration_refs)
            or not isinstance(approval_requirements, list) or not approval_requirements
            or any(not isinstance(permission, str) or not permission.strip() for permission in approval_requirements)
            or (gate_evidence_ref is not None and (not isinstance(gate_evidence_ref, str) or not gate_evidence_ref.strip()))
            or (evidence_fingerprints is not None and not isinstance(evidence_fingerprints, Mapping))
            or (evidence_fingerprints is not None and any(
                not isinstance(reference, str) or not reference.strip() or not _digest(fingerprint)
                for reference, fingerprint in evidence_fingerprints.items()
            ))):
        raise ValueError("candidate_manifest_invalid")
    body = {
        "schema_version": "1.0.0", "release_id": release_id,
        "source_fingerprint": source_fingerprint,
        "test_evidence_refs": sorted(set(test_evidence_refs)),
        "migration_refs": sorted(set(migration_refs)),
        "stable_baseline_fingerprint": stable_baseline_fingerprint,
        "approval_requirements": sorted(set(approval_requirements)),
        "gate_evidence_ref": gate_evidence_ref,
        "evidence_fingerprints": dict(sorted((evidence_fingerprints or {}).items())),
    }
    return {**body, "candidate_fingerprint": _canonical_digest(body)}


def evaluate_candidate_promotion_readiness(
    candidate: object,
    gate_evidence: object,
    *,
    approval_store: Any,
    principal: str,
    approval_ref: str | None,
    stable_state: Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate promotion prerequisites; this function never changes stable state."""
    stable_before = _canonical_digest(stable_state) if isinstance(stable_state, Mapping) else None
    if (not isinstance(candidate, Mapping) or not isinstance(stable_state, Mapping)
            or not isinstance(principal, str) or not principal.strip()):
        return {"status": "rejected", "reason_code": "candidate_readiness_input_invalid",
                "stable_unchanged": True}
    candidate_fingerprint = candidate.get("candidate_fingerprint")
    source_fingerprint = candidate.get("source_fingerprint")
    target_fingerprint = candidate.get("stable_baseline_fingerprint")
    release_id = candidate.get("release_id")
    if (not isinstance(release_id, str) or not _digest(candidate_fingerprint)
            or not _digest(source_fingerprint) or not _digest(target_fingerprint)):
        return {"status": "rejected", "reason_code": "candidate_manifest_invalid", "stable_unchanged": True}
    if (not isinstance(gate_evidence, Mapping)
            or gate_evidence.get("status") != "passed"
            or gate_evidence.get("source_fingerprint") != source_fingerprint
            or gate_evidence.get("target_fingerprint") != target_fingerprint
            or gate_evidence.get("candidate_fingerprint") != candidate_fingerprint):
        return {"status": "not_ready", "reason_code": "quality_gate_missing_or_stale",
                "stable_unchanged": stable_before == _canonical_digest(stable_state)}
    if not isinstance(approval_ref, str) or not approval_ref.strip():
        return {"status": "not_ready", "reason_code": "release_promotion_approval_required",
                "stable_unchanged": stable_before == _canonical_digest(stable_state)}
    resource = {"resource": "candidate_release", "release_id": release_id,
                "candidate_fingerprint": candidate_fingerprint}
    try:
        approval = approval_store.lookup(approval_ref)
    except Exception:
        approval = None
    accepted, reason = _approval_matches(
        approval, approval_ref=approval_ref, principal=principal, action="release.prepare",
        resource=resource, fingerprint=candidate_fingerprint,
        source_fingerprint=source_fingerprint, target_fingerprint=target_fingerprint,
        approval_kind="release_promotion", now=now or datetime.now(timezone.utc),
    )
    if accepted:
        from engine.regression import assess_release_checkpoint
        assurance = assess_release_checkpoint(ROOT, checkpoint="release", release_id=release_id)
        if assurance["status"] != "passed" or assurance.get("source_fingerprint") != source_fingerprint:
            return {"status": "not_ready", "reason_code": "integrated_regression_required", "stable_unchanged": True}
    return {
        "status": "ready" if accepted else "not_ready",
        "reason_code": "candidate_ready_for_separate_approval" if accepted else reason,
        "candidate_fingerprint": candidate_fingerprint,
        "stable_unchanged": stable_before == _canonical_digest(stable_state),
    }


def rehearse_rollback(
    baseline_state: Mapping[str, Any],
    candidate_state: Mapping[str, Any],
    *,
    health_check: Callable[[Path], bool],
) -> dict[str, Any]:
    """Apply candidate state and restore baseline entirely inside a temp workspace."""
    if (not isinstance(baseline_state, Mapping) or not isinstance(candidate_state, Mapping)
            or not callable(health_check)):
        return {"status": "rejected", "reason_code": "rollback_rehearsal_input_invalid",
                "restored_baseline": False}
    try:
        baseline_bytes = json.dumps(dict(baseline_state), sort_keys=True, separators=(",", ":")).encode("utf-8")
        candidate_bytes = json.dumps(dict(candidate_state), sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        return {"status": "rejected", "reason_code": "rollback_state_not_serializable",
                "restored_baseline": False}
    baseline_digest = hashlib.sha256(baseline_bytes).hexdigest()
    try:
        with tempfile.TemporaryDirectory(prefix="rig-release-rollback-") as temporary:
            workspace = Path(temporary)
            active = workspace / "active-state.json"
            active.write_bytes(baseline_bytes)
            active.write_bytes(candidate_bytes)
            try:
                healthy = health_check(active) is True
            except Exception:
                healthy = False
            # A rehearsal must always end at the exact baseline, even when the
            # candidate passes health checks; it never promotes persistent state.
            active.write_bytes(baseline_bytes)
            restored = hashlib.sha256(active.read_bytes()).hexdigest() == baseline_digest
    except OSError:
        return {"status": "failed", "reason_code": "rollback_rehearsal_unavailable",
                "restored_baseline": False}
    return {"status": "passed" if restored else "failed",
            "reason_code": "rollback_restored_baseline" if restored else "rollback_restore_mismatch",
            "health_check_passed": healthy, "restored_baseline": restored,
            "baseline_fingerprint": baseline_digest}
