import json
from pathlib import Path
from threading import Barrier, Thread

from jsonschema import Draft202012Validator
import pytest

from engine.permissions import PermissionDecision
from engine.requirements import (
    content_revision,
    read_requirements_history,
    transition_requirement,
    update_requirements,
    validate_requirement,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts/requirements.v1.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def _requirement(**updates):
    value = {"id": "REQ-TEST-001", "title": "Test requirement", "status": "proposed"}
    value.update(updates)
    return value


def _trusted_approval(approval_ref, requirement_id, target_status):
    assert (approval_ref, requirement_id, target_status) == (
        "approval-test-001", "REQ-TEST-001", "approved"
    )
    return PermissionDecision(True, "allowed")


def test_proposed_to_approved_requires_and_accepts_trusted_approval():
    source = _requirement(approval_ref="approval-test-001")

    result = transition_requirement(
        source,
        "approved",
        trusted_approval_check=_trusted_approval,
    )

    assert result.allowed is True
    assert result.reason_code == "transition_allowed"
    assert result.requirement["status"] == "approved"
    assert validate_requirement(result.requirement) == []
    assert source["status"] == "proposed"


def test_proposed_to_verified_is_denied():
    result = transition_requirement(
        _requirement(evidence_ref="evidence/test.json", approval_ref="approval-test-001"),
        "verified",
        trusted_approval_check=lambda *_: PermissionDecision(True, "allowed"),
    )

    assert result.allowed is False
    assert result.reason_code == "invalid_transition"
    assert result.requirement is None


def test_unknown_requirement_status_is_rejected():
    result = transition_requirement(_requirement(status="draft"), "approved")

    assert result.allowed is False
    assert result.reason_code == "unknown_status"


def test_verified_requires_evidence_and_trusted_approval():
    requirement = _requirement(
        status="implemented",
        approval_ref="approval-test-001",
    )
    missing_evidence = transition_requirement(
        requirement,
        "verified",
        trusted_approval_check=lambda *_: PermissionDecision(True, "allowed"),
    )
    assert missing_evidence.reason_code == "evidence_required"

    requirement["evidence_ref"] = "evidence/REQ-TEST-001.json"
    denied = transition_requirement(
        requirement,
        "verified",
        trusted_approval_check=lambda *_: PermissionDecision(False, "approval_invalid"),
    )
    assert denied.reason_code == "approval_denied"

    allowed = transition_requirement(
        requirement,
        "verified",
        trusted_approval_check=lambda *_: PermissionDecision(True, "allowed"),
    )
    assert allowed.allowed is True
    assert allowed.requirement["status"] == "verified"
    assert list(VALIDATOR.iter_errors({"items": [allowed.requirement]})) == []


def test_requirements_contract_rejects_unknown_status_and_requires_verified_evidence():
    assert list(VALIDATOR.iter_errors({"items": [_requirement(status="draft")]}))
    assert list(VALIDATOR.iter_errors({"items": [_requirement(status="verified", approval_ref="approval-test-001")]}))


def _workspace(tmp_path, workspace_id="demo"):
    root = tmp_path / workspace_id
    (root / "requirements").mkdir(parents=True)
    (root / ".rig").mkdir()
    (root / "project.json").write_text(json.dumps({"id": workspace_id}))
    initial = {"items": [{"id": "REQ-001", "title": "Initial", "status": "proposed"}]}
    path = root / "requirements" / "intents.json"
    path.write_text(json.dumps(initial, indent=2) + "\n")
    return root, path, initial


def _replacement(title):
    return {"items": [{"id": "REQ-001", "title": title, "status": "proposed"}]}


def test_stale_revision_conflicts_without_changing_document_or_history(tmp_path):
    root, path, initial = _workspace(tmp_path)
    before = path.read_bytes()
    result = update_requirements(
        root, "demo", "intents.json", "0" * 64, _replacement("Changed")
    )

    assert (result.success, result.reason_code) == (False, "revision_conflict")
    assert path.read_bytes() == before
    assert read_requirements_history(root, "demo") == []


def test_concurrent_writers_use_compare_and_swap_without_lost_updates(tmp_path):
    root, path, _ = _workspace(tmp_path)
    revision = content_revision(path.read_bytes())
    barrier = Barrier(2)
    results = []

    def write(title):
        barrier.wait()
        results.append(update_requirements(root, "demo", "intents.json", revision, _replacement(title)))

    threads = [Thread(target=write, args=(title,)) for title in ("Writer A", "Writer B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert all(not thread.is_alive() for thread in threads)
    assert sorted(result.reason_code for result in results) == ["revision_conflict", "updated"]
    stored = json.loads(path.read_text())
    assert stored["items"][0]["title"] in {"Writer A", "Writer B"}
    assert len(read_requirements_history(root, "demo")) == 1


def test_invalid_change_is_rejected_without_mutating_workspace(tmp_path):
    root, path, _ = _workspace(tmp_path)
    before = path.read_bytes()
    result = update_requirements(
        root, "demo", "intents.json", content_revision(before), {"items": [{"id": ""}]}
    )

    assert (result.success, result.reason_code) == (False, "invalid_document")
    assert path.read_bytes() == before
    assert read_requirements_history(root, "demo") == []


def test_history_has_recoverable_before_and_after_content_refs(tmp_path):
    root, path, initial = _workspace(tmp_path)
    before = path.read_bytes()
    result = update_requirements(
        root, "demo", "intents.json", content_revision(before), _replacement("Changed")
    )

    assert result.success is True
    history = read_requirements_history(root, "demo")
    assert len(history) == 1
    record = history[0]
    archive = root / ".rig" / "requirement-history"
    before_snapshot = (archive / f"{record['before_ref'].removeprefix('sha256:')}.json").read_bytes()
    after_snapshot = (archive / f"{record['after_ref'].removeprefix('sha256:')}.json").read_bytes()
    assert json.loads(before_snapshot) == initial
    assert json.loads(after_snapshot) == json.loads(path.read_bytes())
    assert record["workspace_id"] == "demo"
    assert record["filename"] == "intents.json"


def test_workspace_scope_rejects_foreign_id_and_path_traversal(tmp_path):
    root, path, _ = _workspace(tmp_path)
    before = path.read_bytes()
    revision = content_revision(before)

    foreign = update_requirements(root, "other", "intents.json", revision, _replacement("Bad"))
    traversal = update_requirements(root, "demo", "../outside.json", revision, _replacement("Bad"))

    assert foreign.reason_code == "workspace_scope_mismatch"
    assert traversal.reason_code == "invalid_requirements_path"
    assert path.read_bytes() == before
    assert not (tmp_path / "outside.json").exists()


def test_history_reader_rejects_another_workspace(tmp_path):
    root, _, _ = _workspace(tmp_path)
    with pytest.raises(ValueError, match="workspace_scope_mismatch"):
        read_requirements_history(root, "other")
