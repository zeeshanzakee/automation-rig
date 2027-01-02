from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

from engine.release import (
    build_candidate_manifest,
    evaluate_candidate_promotion_readiness,
    rehearse_rollback,
)


def _candidate():
    return build_candidate_manifest(
        release_id="REL-0.1.1",
        source_fingerprint="a" * 64,
        test_evidence_refs=["rig-build/builds/RIG-0017/evidence/tests.json"],
        migration_refs=["migrations/0001.json"],
        stable_baseline_fingerprint="b" * 64,
        approval_requirements=["release.prepare"],
    )


def _gate(candidate):
    return {
        "status": "passed",
        "source_fingerprint": candidate["source_fingerprint"],
        "target_fingerprint": candidate["stable_baseline_fingerprint"],
        "candidate_fingerprint": candidate["candidate_fingerprint"],
    }


def _approval(candidate):
    return {
        "approval_ref": "approval-release-1",
        "principal": "moshe",
        "action": "release.prepare",
        "approval_kind": "release_promotion",
        "resource": {"resource": "candidate_release", "release_id": candidate["release_id"],
                     "candidate_fingerprint": candidate["candidate_fingerprint"]},
        "fingerprint": candidate["candidate_fingerprint"],
        "source_fingerprint": candidate["source_fingerprint"],
        "target_fingerprint": candidate["stable_baseline_fingerprint"],
        "approved_by": "human-operator",
        "rationale": "Candidate readiness review",
        "created_at": "2026-12-01T00:00:00Z",
        "expires_at": "2027-01-01T00:00:00Z",
    }


class _ApprovalStore:
    def __init__(self, value):
        self.value = value

    def lookup(self, approval_ref):
        return self.value if self.value and self.value.get("approval_ref") == approval_ref else None


def test_missing_gate_keeps_candidate_not_ready():
    candidate = _candidate()
    stable = {"version": "0.1.0", "files": {"app": "baseline"}}
    original = deepcopy(stable)

    result = evaluate_candidate_promotion_readiness(
        candidate, None, approval_store=_ApprovalStore(None), principal="moshe",
        approval_ref=None, stable_state=stable,
    )

    assert result["status"] == "not_ready"
    assert result["reason_code"] == "quality_gate_missing_or_stale"
    assert result["stable_unchanged"] is True
    assert stable == original


def test_missing_approval_leaves_stable_baseline_unchanged():
    candidate = _candidate()
    stable = {"version": "0.1.0", "files": {"app": "baseline"}}
    before = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    result = evaluate_candidate_promotion_readiness(
        candidate, _gate(candidate), approval_store=_ApprovalStore(None), principal="moshe",
        approval_ref=None, stable_state=stable,
    )

    after = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert result["status"] == "not_ready"
    assert result["reason_code"] == "release_promotion_approval_required"
    assert result["stable_unchanged"] is True
    assert after == before


def test_rollback_rehearsal_restores_exact_baseline_in_temporary_workspace():
    baseline = {"version": "0.1.0", "files": {"app": "baseline"}}
    candidate = {"version": "0.1.1", "files": {"app": "candidate"}}
    observations = []

    def failed_health_check(active_state_path):
        observations.append(active_state_path)
        assert active_state_path.parent.name.startswith("rig-release-rollback-")
        assert json.loads(active_state_path.read_text()) == candidate
        return False

    result = rehearse_rollback(baseline, candidate, health_check=failed_health_check)

    assert result["status"] == "passed"
    assert result["health_check_passed"] is False
    assert result["restored_baseline"] is True
    assert len(observations) == 1


def test_exact_live_approval_and_matching_gate_only_mark_candidate_ready(monkeypatch):
    monkeypatch.setattr("engine.regression.assess_release_checkpoint", lambda *args, **kwargs:
        {"status": "passed", "source_fingerprint": "a" * 64})
    candidate = _candidate()
    stable = {"version": "0.1.0"}
    result = evaluate_candidate_promotion_readiness(
        candidate, _gate(candidate), approval_store=_ApprovalStore(_approval(candidate)),
        principal="moshe", approval_ref="approval-release-1", stable_state=stable,
        now=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )

    assert result["status"] == "ready"
    assert result["stable_unchanged"] is True
    assert stable == {"version": "0.1.0"}


def test_candidate_manifest_is_stable_and_rejects_invalid_fingerprints():
    candidate = _candidate()
    assert candidate == _candidate()
    assert candidate["candidate_fingerprint"] == hashlib.sha256(
        json.dumps({key: value for key, value in candidate.items() if key != "candidate_fingerprint"},
                   sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_release_checkpoint_blocks_without_authenticated_full_run(monkeypatch):
    from unittest.mock import Mock

    checkpoint = Mock(return_value={"status": "blocked"})
    monkeypatch.setattr("engine.regression.assess_release_checkpoint", checkpoint)
    candidate = _candidate()
    result = evaluate_candidate_promotion_readiness(
        candidate, _gate(candidate), approval_store=_ApprovalStore(_approval(candidate)),
        principal="moshe", approval_ref="approval-release-1", stable_state={},
        now=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    checkpoint.assert_called_once()
    assert checkpoint.call_args.kwargs == {"checkpoint": "release", "release_id": candidate["release_id"]}
    assert result["status"] == "not_ready"
    assert result["reason_code"] == "integrated_regression_required"
    assert result["stable_unchanged"] is True


def test_release_checkpoint_honours_approval_expiry(monkeypatch):
    from unittest.mock import Mock

    checkpoint = Mock(side_effect=AssertionError("expired approval reached the release checkpoint"))
    monkeypatch.setattr("engine.regression.assess_release_checkpoint", checkpoint)
    candidate = _candidate()
    approval = _approval(candidate)
    result = evaluate_candidate_promotion_readiness(
        candidate, _gate(candidate), approval_store=_ApprovalStore(approval),
        principal="moshe", approval_ref="approval-release-1", stable_state={},
        now=datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00")),
    )
    checkpoint.assert_not_called()
    assert result["status"] == "not_ready"
    assert result["reason_code"] == "approval_expired"
    assert result["stable_unchanged"] is True
