from datetime import datetime, timezone
import json
import subprocess
from pathlib import Path
import pytest
from jsonschema import Draft202012Validator

from engine.quality import QUALITY_SCHEMA, evaluate_quality_gate
from engine.dispatch import _load_schemas
from engine.registry import ROOT, validate_trusted_registration
from tools.quality import evaluate_rules as quality_tool
from engine.approvals import ApprovalStore
from engine.evidence import source_fingerprint
from engine.permissions import PermissionDecision


pytestmark = pytest.mark.unit

FINGERPRINT = "a" * 64


def _request(*, implementer="developer", evaluator="quality", categories=None, status="passed"):
    categories = categories or ["tests", "contracts", "traceability", "security", "permission", "architecture"]
    return {
        "task_id": "RIG-1000.1",
        "implementer": implementer,
        "evaluator": evaluator,
        "source_fingerprint": FINGERPRINT,
        "current_source_fingerprint": FINGERPRINT,
        "coverage_applicable": False,
        "checks": [
            {"check_id": f"check-{category}", "category": category, "mandatory": True,
             "status": status if category == "tests" else "passed",
             "source_fingerprint": FINGERPRINT, "evidence_ref": f"evidence/{category}.json",
             "summary": f"{category} evidence"}
            for category in categories
        ],
        "exceptions": [],
    }


def test_quality_gate_contract_is_valid_and_rejects_unknown_fields():
    Draft202012Validator.check_schema(QUALITY_SCHEMA)
    request = _request()
    request["unrecognized"] = True

    result = evaluate_quality_gate(request)

    assert result["status"] == "rejected"
    assert result["reason_code"] == "quality_request_invalid"


def test_stale_test_evidence_blocks_quality_gate():
    request = _request()
    request["checks"][0]["source_fingerprint"] = "b" * 64

    result = evaluate_quality_gate(request)

    assert result["status"] == "blocked"
    assert result["reason_code"] == "stale_evidence"


def test_implementer_cannot_evaluate_own_work():
    result = evaluate_quality_gate(_request(evaluator="developer"))

    assert result["status"] == "denied"
    assert result["reason_code"] == "independent_evaluator_required"


def test_nonwaivable_failure_cannot_be_accepted_as_exception():
    request = _request(status="passed")
    security_check = next(check for check in request["checks"] if check["category"] == "security")
    security_check["status"] = "failed"
    request["exceptions"] = [{
        "exception_id": "exception-1", "kind": "accepted", "check_id": security_check["check_id"],
        "summary": "security issue accepted", "approval_ref": "approval-1", "approved_by": "human",
        "expires_at": "2026-12-10T00:00:00Z", "restoration_ref": "RIG-1000.2",
    }]
    approval_store = type("Store", (), {"lookup": lambda self, ref: {
        "approval_ref": ref, "approval_kind": "risk_acceptance", "action": "quality.accept_exception",
        "principal": "developer", "resource": {"resource": "quality_exception", "task_id": request["task_id"],
        "check_id": security_check["check_id"], "source_fingerprint": FINGERPRINT},
        "fingerprint": FINGERPRINT, "source_fingerprint": FINGERPRINT,
        "target_fingerprint": FINGERPRINT, "approved_by": "human",
        "expires_at": "2026-12-10T00:00:00Z",
    }})()

    result = evaluate_quality_gate(request, approval_store=approval_store,
                                   now=datetime(2026, 12, 9, tzinfo=timezone.utc))

    assert result["status"] == "failed"
    assert result["reason_code"] == "nonwaivable_check_failed"


def test_all_mandatory_checks_pass_and_advisory_is_separate():
    request = _request()
    request["exceptions"] = [{
        "exception_id": "advisory-1", "kind": "advisory", "check_id": "check-tests",
        "summary": "Optional improvement", "approval_ref": None, "approved_by": None,
        "expires_at": None, "restoration_ref": None,
    }]

    result = evaluate_quality_gate(request)

    assert result["status"] == "passed"
    assert result["reason_code"] == "all_mandatory_checks_passed"
    assert len(result["advisories"]) == 1
    assert result["accepted_exceptions"] == []


def test_applicable_coverage_check_is_required():
    request = _request()
    request["coverage_applicable"] = True

    result = evaluate_quality_gate(request)

    assert result["status"] == "blocked"
    assert result["reason_code"] == "mandatory_check_missing"


def _tool_request(*, evidence_ref="rig-build/builds/RIG-1000/evidence/test.json",
                  source_fingerprint=FINGERPRINT, evaluator="quality"):
    request = _request(evaluator=evaluator)
    request["task_id"] = "RIG-1000.1"
    request["source_fingerprint"] = FINGERPRINT
    request["current_source_fingerprint"] = FINGERPRINT
    for check in request["checks"]:
        check["evidence_ref"] = evidence_ref
        check["source_fingerprint"] = source_fingerprint
    return request


def _endorse_tool_request(root, request, monkeypatch, **approval_changes):
    """Synthetic endorsement in a real disposable immutable approval store."""
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    state = root.parent / (root.name + "-quality-trusted")
    (state / "state").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state))
    fingerprint = source_fingerprint(root)["digest"]
    request["source_fingerprint"] = request["current_source_fingerprint"] = fingerprint
    artifacts = {}
    for check in request["checks"]:
        check["source_fingerprint"] = fingerprint
        ref = check["evidence_ref"]
        artifact = root / ref
        record = json.loads(artifact.read_text())
        record["source_fingerprint"] = {"digest": fingerprint}
        artifact.write_text(json.dumps(record))
        artifacts[ref] = artifact.read_bytes()
    request["assessment_approval_ref"] = "quality-fixture"
    approval = {
        "approval_ref": "quality-fixture", "approval_kind": "workflow_continuation",
        "action": "quality.assess", "principal": request["evaluator"], "approved_by": "human-operator",
        "resource": {"resource": "quality_assessment", "task_id": request["task_id"]},
        "source_fingerprint": fingerprint, "target_fingerprint": fingerprint,
        "fingerprint": quality_tool.assessment_fingerprint(request, artifacts),
        "rationale": "Synthetic unit-test endorsement only; not operational approval",
        "created_at": "2020-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
    }
    approval.update(approval_changes)
    assert ApprovalStore(state / "state/approvals.db").record(approval).status == "stored"
    scope = {"resource": "approval_store", "path": str(state / "state/approvals.db"),
             "workspace_id": "rig-build", "action": "quality.assess"}
    context = {"_trusted_permission_scopes": {"approval.read": scope},
               "_trusted_permission_check": lambda permission, actual:
                   PermissionDecision(permission == "approval.read" and actual == scope, "allowed")}
    return context


def test_quality_tool_candidate_binding_validates_inactive_and_default_denied():
    manifest = json.loads((ROOT / "tools/quality/manifests/evaluate_rules.json").read_text())
    manifest["status"] = "planned"  # validate a disposable pre-activation candidate

    evidence = validate_trusted_registration(manifest)

    assert evidence["validation_result"] == "passed"
    assert evidence["binding_id"] == "quality.evaluate_rules"
    assert evidence["active"] is False
    assert evidence["default_denied"] is True


def test_tool_returns_passed_gate_with_evidence_and_attribution(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    reference = "rig-build/builds/RIG-1000/evidence/test.json"
    path = tmp_path / reference
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task_id": "RIG-1000.1", "verification_status": "passed",
                                "source_fingerprint": {"digest": FINGERPRINT},
                                "result": {"outcome": "passed", "exit_code": 0,
                                           "failed_count": 0, "blocked_count": 0, "skipped_count": 0}}))

    request = _tool_request(evidence_ref=reference)
    context = _endorse_tool_request(tmp_path, request, monkeypatch)
    result = quality_tool.run({"request": request}, context)

    assert result["status"] == "passed"
    assert result["outcome"] == "passed"
    assert result["evidence_refs"] == [reference]
    assert result["agent_id"] == "quality"
    assert result["skill_id"] == "quality.evaluate_gate"


@pytest.mark.parametrize("fault", [
    "missing_approval", "forged_approval", "evaluator", "implementer", "check",
    "artifact", "source", "expired", "wrong_principal", "wrong_task", "wrong_target",
    "implementer_endorsement", "permission_revoked", "untrusted_context",
])
def test_quality_passing_claim_requires_authenticated_identity_and_bytes(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    request = _tool_request()
    artifact = tmp_path / request["checks"][0]["evidence_ref"]
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps({"task_id": request["task_id"], "verification_status": "passed",
                                    "source_fingerprint": {"digest": FINGERPRINT}}))
    changes = {
        "expired": {"expires_at": "2020-01-02T00:00:00Z"},
        "wrong_principal": {"principal": "other-evaluator"},
        "wrong_task": {"resource": {"resource": "quality_assessment", "task_id": "RIG-1000.2"}},
        "wrong_target": {"target_fingerprint": "b" * 64},
        "implementer_endorsement": {"approved_by": request["implementer"]},
    }.get(fault, {})
    context = _endorse_tool_request(tmp_path, request, monkeypatch, **changes)
    if fault == "missing_approval":
        request.pop("assessment_approval_ref")
    elif fault == "forged_approval":
        request["assessment_approval_ref"] = "invented"
    elif fault in {"evaluator", "implementer"}:
        request[fault] = "different-actor"
    elif fault == "check":
        request["checks"][0]["summary"] = "altered assertion"
    elif fault == "artifact":
        record = json.loads(artifact.read_text())
        record["unendorsed"] = "changed while still claiming passed"
        artifact.write_text(json.dumps(record))
    elif fault == "source":
        (tmp_path / "changed.py").write_text("changed = True\n")
    elif fault == "permission_revoked":
        context["_trusted_permission_check"] = lambda *args: PermissionDecision(False, "grant_missing")
    elif fault == "untrusted_context":
        context = {}
    result = quality_tool.run({"request": request}, context)
    assert result["status"] in {"denied", "blocked"}
    assert result["outcome"] != "passed"


def test_authenticated_binding_preserves_authorised_risk_acceptance(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    request = _tool_request()
    check = next(check for check in request["checks"] if check["category"] == "traceability")
    check["status"] = "failed"
    request["exceptions"] = [{"exception_id": "waivable-fixture", "kind": "accepted",
        "check_id": check["check_id"], "summary": "Synthetic approved exception with restoration",
        "approval_ref": "risk-fixture", "approved_by": "human-operator",
        "expires_at": "2099-01-01T00:00:00Z", "restoration_ref": "RIG-1000.2"}]
    artifact = tmp_path / check["evidence_ref"]
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps({"task_id": request["task_id"], "verification_status": "passed",
                                    "source_fingerprint": {"digest": FINGERPRINT}}))
    context = _endorse_tool_request(tmp_path, request, monkeypatch)
    fingerprint = request["source_fingerprint"]
    store = ApprovalStore(Path(context["_trusted_permission_scopes"]["approval.read"]["path"]))
    assert store.record({"approval_ref": "risk-fixture", "approval_kind": "risk_acceptance",
        "action": "quality.accept_exception", "principal": request["implementer"],
        "approved_by": "human-operator", "resource": {"resource": "quality_exception",
            "task_id": request["task_id"], "check_id": check["check_id"], "source_fingerprint": fingerprint},
        "fingerprint": fingerprint, "source_fingerprint": fingerprint, "target_fingerprint": fingerprint,
        "rationale": "Synthetic fixture only", "created_at": "2020-01-01T00:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z"}).status == "stored"
    result = quality_tool.run({"request": request}, context)
    assert result["status"] == "accepted_exception"
    assert result["evaluation"]["accepted_exceptions"][0]["restoration_ref"] == "RIG-1000.2"


def test_missing_evidence_and_stale_mandatory_test_are_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    reference = "rig-build/builds/RIG-1000/evidence/missing.json"
    missing = quality_tool.run({"request": _tool_request(evidence_ref=reference)}, {})
    assert (missing["status"], missing["reason_code"]) == ("blocked", "quality_evidence_missing_or_invalid")

    path = tmp_path / reference
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task_id": "RIG-1000.1", "verification_status": "passed",
                                "source_fingerprint": {"digest": "b" * 64}}))
    stale = quality_tool.run({"request": _tool_request(evidence_ref=reference)}, {})
    assert (stale["status"], stale["reason_code"]) == ("blocked", "quality_evidence_fingerprint_mismatch")


def test_tool_denies_self_evaluation_after_evidence_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    reference = "rig-build/builds/RIG-1000/evidence/test.json"
    path = tmp_path / reference
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task_id": "RIG-1000.1", "verification_status": "passed",
                                "source_fingerprint": {"digest": FINGERPRINT}}))

    result = quality_tool.run({"request": _tool_request(evidence_ref=reference, evaluator="developer")}, {})

    assert (result["status"], result["reason_code"]) == ("denied", "independent_evaluator_required")


def test_quality_tool_output_matches_registered_contract():
    schema = json.loads((ROOT / "contracts/quality-evaluate_rules-output.v1.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    result = quality_tool._failure("blocked", "quality_evidence_missing_or_invalid", "RIG-1000.1", [])
    _, registry = _load_schemas(ROOT)

    assert Draft202012Validator(schema, registry=registry).is_valid(result)
