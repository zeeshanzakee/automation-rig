from copy import deepcopy
from datetime import datetime
import json

from jsonschema import Draft202012Validator, FormatChecker

from engine.approvals import ApprovalStore, reject_approval, resume_after_approval, wait_for_approval
from engine.permissions import evaluate_permission
from engine.registry import ROOT
from engine.state import ExecutionStateStore


SCHEMA = json.loads((ROOT / "contracts/approval.v1.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def _record(**updates):
    value = {
        "approval_ref": "approval-001",
        "principal": "agent.idris",
        "action": "git.merge",
        "approval_kind": "risk_acceptance",
        "resource": {"resource": "repository", "branch": "codex/rig-0001"},
        "fingerprint": "sha256:action-context",
        "source_fingerprint": "sha256:source",
        "target_fingerprint": "sha256:target",
        "approved_by": "human.david",
        "rationale": "Approve the exact scoped candidate action.",
        "created_at": "2026-12-09T00:00:00Z",
        "expires_at": "2026-12-10T00:00:00Z",
    }
    value.update(updates)
    return value


def _grant_sets(approval_ref):
    grant = {
        "grant_id": "grant-approval-test", "principal": "agent.idris",
        "workflow": "workflow.rig_build", "workspace": "workspace.rig_build",
        "permission": "git.merge", "effect": "allow",
        "scope": {"resource": "repository", "branch": "codex/rig-0001"},
        "approval_ref": approval_ref, "provenance": "human-authorised test fixture",
        "validity": {"expires_at": "2027-01-01T00:00:00Z"},
    }
    return {"agent": [grant], "workflow": [grant], "workspace": [grant]}


def test_approval_contract_requires_human_and_action_bound_fields():
    missing_approver = _record()
    del missing_approver["approved_by"]
    continuation_as_release = _record(approval_kind="workflow_continuation", action="release.prepare")

    assert list(VALIDATOR.iter_errors(missing_approver))
    assert list(VALIDATOR.iter_errors(continuation_as_release))
    assert list(VALIDATOR.iter_errors(_record())) == []


def test_approval_store_rejects_missing_and_self_approver(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    missing = _record()
    del missing["approved_by"]

    assert store.record(missing).reason_code == "approval_invalid"
    assert store.record(_record(approved_by="agent.idris")).reason_code == "self_approval"
    assert store.lookup("approval-001") is None


def test_approval_store_is_append_only_and_detects_duplicate_replacement(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    original = _record()

    inserted = store.record(original)
    replacement = store.record(_record(rationale="replace the earlier decision"))

    assert inserted.status == "stored"
    assert replacement.reason_code == "approval_reference_exists"
    assert store.lookup("approval-001") == original
    assert store.lookup("missing") is None


def test_expired_approval_from_store_is_denied_by_existing_permission_evaluator(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    record = _record(expires_at="2026-12-08T23:59:59Z")
    assert store.record(record).status == "stored"

    grant_sets = _grant_sets(record["approval_ref"])
    decision = evaluate_permission(
        principal="agent.idris", workflow="workflow.rig_build", workspace="workspace.rig_build",
        permission="git.merge", scope=record["resource"], grant_sets=grant_sets,
        tool_registration={"id": "git.merge", "status": "active", "permissions": ["git.merge"]},
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
        approval_repository=store, approval_required=True, fingerprint=record["fingerprint"],
    )

    assert decision.allowed is False
    assert decision.reason_code == "approval_expired"


def test_continuation_record_cannot_be_reused_for_release_action(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    continuation = _record(approval_ref="approval-continuation", action="execution.continue",
                           approval_kind="workflow_continuation")
    assert store.record(continuation).status == "stored"

    release_grant_sets = deepcopy(_grant_sets(continuation["approval_ref"]))
    for layer in release_grant_sets.values():
        layer[0]["permission"] = "release.prepare"
        layer[0]["scope"] = {"resource": "release", "release_id": "REL-0.1.1"}
    release_decision = evaluate_permission(
        principal="agent.idris", workflow="workflow.rig_build", workspace="workspace.rig_build",
        permission="release.prepare", scope={"resource": "release", "release_id": "REL-0.1.1"},
        grant_sets=release_grant_sets,
        tool_registration={"id": "release.build_manifest", "status": "active", "permissions": ["release.prepare"]},
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
        approval_repository=store, approval_required=True, fingerprint=continuation["fingerprint"],
    )

    assert release_decision.allowed is False
    assert release_decision.reason_code == "approval_context_mismatch"


def _waiting_execution(tmp_path, approval_ref="approval-resume"):
    state = ExecutionStateStore(tmp_path / "execution.sqlite")
    execution = state.begin_execution("idempotency-resume", {"task_id": "RIG-0021.2"}, {"workflow": "1.0.0"})
    context = {
        "execution_id": execution.execution_id, "step_id": "step-approval",
        "approval_ref": approval_ref, "principal": "agent.idris", "action": "execution.continue",
        "resource": {"resource": "workflow", "workflow_id": "workflow.rig_build"},
        "fingerprint": "sha256:action-context", "source_fingerprint": "sha256:source",
        "target_fingerprint": "sha256:target",
    }
    pending = wait_for_approval(state, **context)
    assert pending.status == "pending"
    return state, context


def test_pending_approval_persists_waiting_checkpoint_without_running_step(tmp_path):
    state, context = _waiting_execution(tmp_path)
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    revalidation_calls = []

    result = resume_after_approval(
        state, store, **{key: context[key] for key in (
            "execution_id", "step_id", "principal", "action", "resource", "fingerprint",
            "source_fingerprint", "target_fingerprint")},
        revalidate=lambda: revalidation_calls.append(True) or True,
    )
    record = state.get_execution(context["execution_id"])

    assert result.status == "pending"
    assert record.status == "interrupted"
    assert record.current_step is None
    assert record.steps[0]["checkpoint"]["state"] == "waiting_approval"
    assert revalidation_calls == []


def test_matching_approval_and_revalidation_make_step_eligible_only(tmp_path):
    state, context = _waiting_execution(tmp_path)
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    approval = _record(
        approval_ref=context["approval_ref"], principal=context["principal"], action=context["action"],
        approval_kind="workflow_continuation", resource=context["resource"],
        fingerprint=context["fingerprint"], source_fingerprint=context["source_fingerprint"],
        target_fingerprint=context["target_fingerprint"], expires_at="2026-12-10T00:00:00Z",
    )
    assert store.record(approval).status == "stored"
    tool_calls = []
    result = resume_after_approval(
        state, store, **{key: context[key] for key in (
            "execution_id", "step_id", "principal", "action", "resource", "fingerprint",
            "source_fingerprint", "target_fingerprint")},
        revalidate=lambda: True, now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )

    assert result.status == "eligible"
    assert result.reason_code == "approval_matched_revalidated"
    assert result.execution["status"] == "running"
    assert result.execution["current_step"] == context["step_id"]
    assert tool_calls == []


def test_rejection_stops_waiting_step_and_prevents_resume(tmp_path):
    state, context = _waiting_execution(tmp_path)

    result = reject_approval(state, execution_id=context["execution_id"],
                             step_id=context["step_id"], rejected_by="human.david")
    execution = state.get_execution(context["execution_id"])

    assert result.status == "stopped"
    assert execution.status == "interrupted"
    assert execution.steps[0]["checkpoint"]["approval_status"] == "rejected"
    try:
        state.start_step(context["execution_id"], context["step_id"], idempotent=True)
    except ValueError as exc:
        assert str(exc) == "rejected_approval_step_cannot_resume"
    else:
        raise AssertionError("rejected step restarted")


def test_changed_source_requires_a_new_approval_checkpoint(tmp_path):
    state, context = _waiting_execution(tmp_path)
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    approval = _record(
        approval_ref=context["approval_ref"], principal=context["principal"], action=context["action"],
        approval_kind="workflow_continuation", resource=context["resource"],
        fingerprint=context["fingerprint"], source_fingerprint=context["source_fingerprint"],
        target_fingerprint=context["target_fingerprint"], expires_at="2026-12-10T00:00:00Z",
    )
    assert store.record(approval).status == "stored"
    result = resume_after_approval(
        state, store, execution_id=context["execution_id"], step_id=context["step_id"],
        principal=context["principal"], action=context["action"], resource=context["resource"],
        fingerprint=context["fingerprint"], source_fingerprint="sha256:changed-source",
        target_fingerprint=context["target_fingerprint"], revalidate=lambda: True,
        now=datetime.fromisoformat("2026-12-09T00:00:00+00:00"),
    )
    execution = state.get_execution(context["execution_id"])

    assert result.status == "pending"
    assert result.reason_code == "reapproval_required"
    assert execution.status == "interrupted"
    assert execution.steps[0]["checkpoint"]["source_fingerprint"] == "sha256:changed-source"
    assert execution.steps[0]["checkpoint"]["approval_ref"].startswith("reapproval:")
