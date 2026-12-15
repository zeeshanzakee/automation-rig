import hashlib
import json
from pathlib import Path
import subprocess

from jsonschema import Draft202012Validator
import pytest

from engine.backlog import (
    aggregate_parent_status,
    flatten_items,
    _shared_regression_covers,
    _safe_file,
    dependency_is_satisfied,
    evidence_is_current,
    task_is_eligible,
    update_task_status,
    validate_backlog,
)
from engine.evidence import source_fingerprint

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts/backlog.v1.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def test_build_root_gitkeep_is_safe_source_for_exact_fingerprint_validation():
    assert _safe_file(ROOT, "rig-build/builds/.gitkeep") == ROOT / "rig-build/builds/.gitkeep"
    assert _safe_file(ROOT, "rig-build/builds/OTHER/.gitkeep") is None


def _task(task_id, *, status="proposed", dependencies=None, parent_id=None, evidence_ref=None):
    task = {
        "id": task_id,
        "title": task_id,
        "status": status,
        "dependencies": dependencies or [],
        "dispatchable": True,
    }
    if parent_id:
        task["parent_id"] = parent_id
    if evidence_ref:
        task["evidence_ref"] = evidence_ref
        task["evidence_status"] = "verified_current_source"
    return task


def _backlog(*items):
    return {"items": list(items)}


def _seal_shared_baseline(root, baseline, *, baseline_id="REGRESSION-TEST"):
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    tests = baseline["executed_tests"]
    test_ids = [entry["id"] for entry in tests]
    count = len(test_ids)
    supplied_runs = baseline.get("executions", [])
    run_id = supplied_runs[0].get("execution_id", "run-full") if supplied_runs else "run-full"
    execution_kind = supplied_runs[0].get("execution_kind", "comprehensive_regression") if supplied_runs else "comprehensive_regression"
    junit_ref = "rig-build/builds/RIG-1000/evidence/junit.xml"
    junit = root / junit_ref
    junit.parent.mkdir(parents=True, exist_ok=True)
    cases = "".join(
        f'<testcase classname="tests.test_baseline" name="test_case_{index}"/>'
        for index in range(count)
    )
    junit.write_text(f'<testsuites><testsuite tests="{count}" failures="0" errors="0" skipped="0">{cases}</testsuite></testsuites>')
    identity = {"runner": "pytest", "host": "isolated-test-host",
                "approval_provenance": "isolated deterministic fixture", "execution_id": run_id}
    run = {
        "execution_id": run_id, "execution_kind": execution_kind, "verification_status": "passed",
        "test_count": count, "passed": count, "failed": 0, "skipped": 0,
        "executed_tests": tests, "junit_xml": junit_ref,
        "junit_sha256": hashlib.sha256(junit.read_bytes()).hexdigest(),
        "execution_identity": identity,
    }
    baseline.update({
        "baseline_id": baseline_id,
        "execution": {"command": ["python", "-m", "pytest", "-q"], "interpreter": "isolated-test-python",
                       "test_count": count, "passed": count, "failed": 0, "skipped": 0,
                       "test_execution_identity": identity},
        "executions": [run],
    })
    fingerprint = source_fingerprint(root)["files"]
    digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    baseline["source_fingerprint"] = {"digest": digest, "files": fingerprint}
    baseline_ref = "rig-build/builds/RIG-1000/evidence/baseline.json"
    baseline_path = root / baseline_ref
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(json.dumps(baseline))
    return {
        "baseline_id": baseline_id, "baseline_ref": baseline_ref, "source_digest": digest,
        "covered_test_refs": [], "covered_acceptance_criteria_refs": [],
    }


def _package(*children, status="proposed"):
    return {
        "id": "RIG-1000",
        "title": "Package",
        "status": status,
        "dispatchable": False,
        "subtasks": list(children),
    }


def test_duplicate_nested_id_is_rejected():
    duplicate_a = _task("RIG-1000.1", parent_id="RIG-1000")
    duplicate_b = _task("RIG-1000.1", parent_id="RIG-1000")

    issues = validate_backlog(_backlog(_package(duplicate_a, duplicate_b)))

    assert "duplicate_id" in {issue.code for issue in issues}


def test_dependency_cycle_is_rejected():
    first = _task("RIG-1000.1", dependencies=["RIG-1000.2"], parent_id="RIG-1000")
    second = _task("RIG-1000.2", dependencies=["RIG-1000.1"], parent_id="RIG-1000")

    issues = validate_backlog(_backlog(_package(first, second)))

    assert "dependency_cycle" in {issue.code for issue in issues}


def test_unknown_dependency_is_rejected():
    child = _task("RIG-1000.1", dependencies=["RIG-9999.1"], parent_id="RIG-1000")

    issues = validate_backlog(_backlog(_package(child)))

    assert "unknown_dependency" in {issue.code for issue in issues}


def test_backlog_classification_and_proposed_milestone_are_backward_compatible():
    item = _task("RIG-1000.1", parent_id="RIG-1000")
    item.update({
        "classification": "technical_debt",
        "target_milestone": "MS-0.1.1-SELF",
        "target_allocation_status": "proposed",
        "target_allocation_rationale": "Proposed for operator reprioritisation.",
    })

    errors = list(VALIDATOR.iter_errors(_backlog(_package(item))))

    assert errors == []


def test_deferred_defect_requires_severity_history_and_risk_acceptance():
    item = _task("RIG-1000.1", parent_id="RIG-1000")
    item.update({
        "classification": "defect",
        "defect_record": {
            "severity": "S4",
            "priority": "P3",
            "signature": "bounded workflow defect fixture",
            "scope": ["tests/test_backlog.py"],
            "affected_refs": ["RIG-1000.1"],
            "evidence_refs": ["rig-build/builds/RIG-0012/evidence/deferred-defect-fixture.json"],
            "impact": "A bounded non-critical workflow is affected.",
            "reproduction": "Run the linked deterministic reproduction case.",
            "disposition": "deferred",
            "risk_acceptance": {
                "approval_ref": "APR-TEST-1",
                "accepted_by": "human-operator",
                "rationale": "Temporary bounded acceptance.",
                "review_trigger": "Before the target milestone gate.",
                "expires_at": "2027-01-01T00:00:00Z",
            },
            "history": [{"at": "2026-12-08T00:00:00Z", "action": "deferred", "note": "Approved test fixture."}],
            "remediation_requirements": ["Resolve and verify before expiry."],
        },
    })

    errors = list(VALIDATOR.iter_errors(_backlog(_package(item))))

    assert errors == []


def test_defect_without_required_history_and_acceptance_is_rejected():
    item = _task("RIG-1000.1", parent_id="RIG-1000")
    item.update({"classification": "defect", "defect_record": {"severity": "S4"}})

    errors = list(VALIDATOR.iter_errors(_backlog(_package(item))))

    assert errors


@pytest.mark.parametrize("field", ["severity", "history", "risk_acceptance"])
def test_deferred_defect_rejects_each_missing_required_control(field):
    item = _task("RIG-1000.1", parent_id="RIG-1000")
    record = {
        "severity": "S4",
        "priority": "P3",
        "signature": "bounded workflow defect fixture",
        "scope": ["tests/test_backlog.py"],
        "affected_refs": ["RIG-1000.1"],
        "evidence_refs": ["rig-build/builds/RIG-0012/evidence/deferred-defect-fixture.json"],
        "impact": "A bounded non-critical workflow is affected.",
        "reproduction": "Run the linked deterministic reproduction case.",
        "disposition": "deferred",
        "risk_acceptance": {
            "approval_ref": "APR-TEST-1",
            "accepted_by": "human-operator",
            "rationale": "Temporary bounded acceptance.",
            "review_trigger": "Before the target milestone gate.",
            "expires_at": "2027-01-01T00:00:00Z",
        },
        "history": [{"at": "2026-12-08T00:00:00Z", "action": "deferred", "note": "Approved test fixture."}],
        "remediation_requirements": ["Resolve and verify before expiry."],
    }
    del record[field]
    item.update({"classification": "defect", "defect_record": record})

    errors = list(VALIDATOR.iter_errors(_backlog(_package(item))))

    assert errors


def test_backlog_restoration_history_is_canonical_and_links_to_work():
    item = _task("RIG-1000.1", parent_id="RIG-1000")
    item["restoration_refs"] = ["CR-005"]
    backlog = _backlog(_package(item))
    backlog["restoration_records"] = [{
        "id": "CR-005",
        "title": "Controlled registration",
        "record_type": "restoration",
        "definition": "Preserve trusted tool registration controls.",
        "status": "outstanding",
        "backlog_refs": ["RIG-1000.1"],
        "evidence_refs": [],
        "target_milestones": ["MS-0.1.1-SELF"],
        "reconciliation": "The linked leaf remains proposed.",
        "source": "human-supplied historical definition",
    }]

    assert validate_backlog(backlog) == []


def test_backlog_rejects_dangling_restoration_references():
    backlog = _backlog(_package(_task("RIG-1000.1", parent_id="RIG-1000")))
    backlog["restoration_records"] = [{
        "id": "CR-005",
        "title": "Controlled registration",
        "record_type": "restoration",
        "definition": "Preserve trusted tool registration controls.",
        "status": "outstanding",
        "backlog_refs": ["RIG-9999.1"],
        "evidence_refs": [],
        "target_milestones": [],
        "reconciliation": "Not reconciled.",
        "source": "human-supplied historical definition",
    }]

    assert "unknown_restoration_backlog_ref" in {issue.code for issue in validate_backlog(backlog)}


def _record_passing_evidence(root, evidence_ref, task_id):
    manifest = source_fingerprint(root)
    source = {key: manifest[key] for key in ("digest", "files")}
    evidence_path = root / evidence_ref
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    junit = evidence_path.with_suffix(".xml")
    junit.write_text('<testsuite tests="1" errors="0" failures="0" skipped="0"><testcase classname="tests.test_example" name="test_ok"/></testsuite>')
    evidence = {
        "schema_version": "1.0.0", "task_id": task_id, "actor": "human",
        "command": ["python", "-m", "pytest"], "interpreter": "python",
        "dependency_config_fingerprint": "a" * 64,
        "started_at": "2026-12-10T00:00:00Z", "finished_at": "2026-12-10T00:01:00Z",
        "verification_status": "passed",
        "source_fingerprint": {**source, "before": source, "after": source, "tested": source},
        "result": {
            "outcome": "passed", "exit_code": 0, "total_count": 1, "passed_count": 1,
            "failed_count": 0, "blocked_count": 0, "skipped_count": 0,
        },
        "junit_xml": {
            "path": junit.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(junit.read_bytes()).hexdigest(),
        },
        "environment": {"python": "3", "platform": "test", "working_directory": str(root)},
    }
    evidence_path.write_text(json.dumps(evidence))


def _write_verified_evidence(tmp_path):
    root = tmp_path
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    source = root / "src.py"
    source.write_text("version = 1\n")
    evidence_ref = "rig-build/builds/RIG-1000/evidence/evidence.json"
    _record_passing_evidence(root, evidence_ref, "RIG-1000.1")
    dependency = _task(
        "RIG-1000.1",
        status="verified",
        parent_id="RIG-1000",
        evidence_ref=evidence_ref,
    )
    dependency["evidence_status"] = "verified_current_source"
    return root, source, dependency


def test_verified_child_satisfies_dependency_after_source_change_and_without_regression(tmp_path):
    root, source, dependency = _write_verified_evidence(tmp_path)
    consumer = _task("RIG-1000.2", dependencies=["RIG-1000.1"], parent_id="RIG-1000")
    backlog = _backlog(_package(dependency, consumer))

    assert evidence_is_current(dependency, root) is True
    source.write_text("version = 2\n")
    assert evidence_is_current(dependency, root) is False
    assert dependency_is_satisfied(dependency, root) is True
    assert task_is_eligible(backlog, "RIG-1000.2", root) is True


def test_unverified_child_does_not_satisfy_dependency_with_passing_evidence(tmp_path):
    root, _source, dependency = _write_verified_evidence(tmp_path)
    assert evidence_is_current(dependency, root) is True

    dependency["status"] = "active"

    assert dependency_is_satisfied(dependency, root) is False


def test_dependency_evaluation_neither_reads_historical_evidence_nor_runs_tests(tmp_path, monkeypatch):
    root, _source, dependency = _write_verified_evidence(tmp_path)
    consumer = _task("RIG-1000.2", dependencies=["RIG-1000.1"], parent_id="RIG-1000")
    backlog = _backlog(_package(dependency, consumer))

    def unexpected(*_args, **_kwargs):
        raise AssertionError("dependency evaluation must not read evidence or execute tests")

    monkeypatch.setattr("engine.backlog.evidence_is_current", unexpected)
    monkeypatch.setattr(subprocess, "run", unexpected)

    assert task_is_eligible(backlog, "RIG-1000.2", root) is True
    assert task_is_eligible(backlog, "RIG-1000.2", root) is True


def test_current_evidence_can_reuse_one_verified_source_manifest(tmp_path, monkeypatch):
    root, _source, dependency = _write_verified_evidence(tmp_path)
    manifest = source_fingerprint(root)

    def unexpected_rescan(_root):
        raise AssertionError("source manifest should be reused")

    monkeypatch.setattr("engine.backlog.source_fingerprint", unexpected_rescan)

    assert evidence_is_current(dependency, root, source_manifest=manifest) is True


@pytest.mark.parametrize("verification_status", ["failed", "blocked", "incomplete", "captured", "skipped"])
def test_unsuccessful_or_unfinished_evidence_is_never_current(tmp_path, verification_status):
    root, _source, task = _write_verified_evidence(tmp_path)
    evidence = json.loads((root / task["evidence_ref"]).read_text())
    evidence["verification_status"] = verification_status
    (root / task["evidence_ref"]).write_text(json.dumps(evidence))

    assert evidence_is_current(task, root) is False


def test_historical_evidence_requires_a_valid_shared_baseline(tmp_path):
    root, _source, task = _write_verified_evidence(tmp_path)
    evidence = json.loads((root / task["evidence_ref"]).read_text())
    evidence["verification_status"] = "historically passed"
    (root / task["evidence_ref"]).write_text(json.dumps(evidence))

    assert evidence_is_current(task, root) is False


@pytest.mark.parametrize("defect", ["bare", "failed", "skipped", "changed_xml"])
def test_passing_label_requires_successful_test_provenance(tmp_path, defect):
    root, _source, task = _write_verified_evidence(tmp_path)
    record = root / task["evidence_ref"]
    evidence = json.loads(record.read_text())
    assert evidence_is_current(task, root)

    if defect == "bare":
        del evidence["result"]
    elif defect == "failed":
        evidence["result"].update(outcome="failed", exit_code=1, passed_count=0, failed_count=1)
    elif defect == "skipped":
        evidence["result"].update(passed_count=0, skipped_count=1)
    else:
        (root / evidence["junit_xml"]["path"]).write_text('<testsuite tests="1"/>')
    record.write_text(json.dumps(evidence))

    assert not evidence_is_current(task, root)


def test_verified_task_accepts_covered_current_shared_regression_without_rewriting_history(tmp_path):
    root = tmp_path
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    source = root / "src.py"
    source.write_text("version = 1\n")
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()
    baseline = {
        "evidence_kind": "shared_regression_verification_baseline",
        "verification_status": "passed",
        "executed_tests": [{"id": "tests.test_state::test_one", "outcome": "passed"}],
        "coverage": {
            "acceptance_criteria_refs": ["AC-RIG-1000.1"],
            "acceptance_criteria": [
                {"test_case_ref": "TST-RIG-1000.1-01", "test_spec_ref": "TST-RIG-1000.1", "executed_test_id": "tests.test_state::test_one", "outcome": "passed"},
            ],
        },
    }
    evidence_ref = "rig-build/builds/RIG-1000/evidence/historical.json"
    evidence = root / evidence_ref
    evidence.parent.mkdir(parents=True, exist_ok=True)
    (root / "rig-build/requirements").mkdir(parents=True)
    (root / "rig-build/requirements/functional.json").write_text(json.dumps({"items": [{"id": "REQ-1000.1"}]}))
    (root / "rig-build/requirements/acceptance_criteria.json").write_text(json.dumps({"items": [
        {"id": "AC-RIG-1000.1", "backlog_ref": "RIG-1000.1"},
        {"id": "AC-RIG-1000.2", "backlog_ref": "RIG-1000.2"},
    ]}))
    (root / "rig-build/requirements/test_specifications.json").write_text(json.dumps({"items": [
        {"id": "TST-RIG-1000.1", "backlog_ref": "RIG-1000.1", "acceptance_criteria_ref": "AC-RIG-1000.1", "cases": [{"id": "TST-RIG-1000.1-01"}]},
        {"id": "TST-RIG-1000.2", "backlog_ref": "RIG-1000.2", "acceptance_criteria_ref": "AC-RIG-1000.2", "cases": [{"id": "TST-RIG-1000.2-01"}]},
    ]}))
    reference = _seal_shared_baseline(root, baseline)
    reference["covered_test_refs"] = ["TST-RIG-1000.1"]
    reference["covered_acceptance_criteria_refs"] = ["AC-RIG-1000.1"]
    evidence.write_text(json.dumps({
        "task_id": "RIG-1000.1", "verification_status": "historically passed",
        "source_fingerprint": {"files": {"old.py": "b" * 64}},
        "shared_regression_baselines": [reference],
    }))
    task = _task("RIG-1000.1", status="verified", parent_id="RIG-1000", evidence_ref=evidence_ref)
    task.update(evidence_status="verified_current_source", test_refs=["TST-RIG-1000.1"], acceptance_criteria_refs=["AC-RIG-1000.1"])
    assert _shared_regression_covers(root, task, json.loads(evidence.read_text())["shared_regression_baselines"][0])
    assert evidence_is_current(task, root)
    assert json.loads(evidence.read_text())["source_fingerprint"]["files"] == {"old.py": "b" * 64}
    report = root / reference["baseline_ref"]
    baseline = json.loads(report.read_text())
    baseline["coverage"]["acceptance_criteria_refs"].append("AC-RIG-1000.2")
    baseline["coverage"]["acceptance_criteria"].append({"test_case_ref": "TST-RIG-1000.2-01", "test_spec_ref": "TST-RIG-1000.2", "executed_test_id": "tests.test_state::test_one", "outcome": "passed"})
    report.write_text(json.dumps(baseline))
    second_baseline_ref = dict(json.loads(evidence.read_text())["shared_regression_baselines"][0])
    second_baseline_ref["covered_test_refs"] = ["TST-RIG-1000.2"]
    second_baseline_ref["covered_acceptance_criteria_refs"] = ["AC-RIG-1000.2"]
    second_evidence_ref = "rig-build/builds/RIG-1000/evidence/historical-second.json"
    second = root / second_evidence_ref
    second.write_text(json.dumps({"task_id": "RIG-1000.2", "verification_status": "historically passed", "source_fingerprint": {"files": {"old2.py": "c" * 64}}, "shared_regression_baselines": [second_baseline_ref]}))
    second_task = _task("RIG-1000.2", status="verified", parent_id="RIG-1000", evidence_ref=second_evidence_ref)
    second_task.update(evidence_status="verified_current_source", test_refs=["TST-RIG-1000.2"], acceptance_criteria_refs=["AC-RIG-1000.2"])
    assert evidence_is_current(second_task, root)


def test_shared_regression_rejects_missing_case_and_stale_source(tmp_path):
    root = tmp_path
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    source = root / "src.py"
    source.write_text("version = 1\n")
    (root / "rig-build/requirements").mkdir(parents=True)
    for name, document in (
        ("functional", {"items": [{"id": "REQ-1000.1"}]}),
        ("acceptance_criteria", {"items": [{"id": "AC-RIG-1000.1", "backlog_ref": "RIG-1000.1"}]}),
        ("test_specifications", {"items": [{"id": "TST-RIG-1000.1", "backlog_ref": "RIG-1000.1", "acceptance_criteria_ref": "AC-RIG-1000.1", "cases": [{"id": "TST-RIG-1000.1-01"}, {"id": "TST-RIG-1000.1-02"}]}]}),
    ):
        (root / f"rig-build/requirements/{name}.json").write_text(json.dumps(document))
    baseline = {
        "evidence_kind": "shared_regression_verification_baseline", "verification_status": "passed",
        "executed_tests": [{"id": "tests.test_state::test_one", "outcome": "passed"}],
        "coverage": {"acceptance_criteria_refs": ["AC-RIG-1000.1"], "acceptance_criteria": [
            {"test_case_ref": "TST-RIG-1000.1-01", "test_spec_ref": "TST-RIG-1000.1", "executed_test_id": "tests.test_state::test_one", "outcome": "passed"},
        ]},
    }
    reference = _seal_shared_baseline(root, baseline)
    reference["covered_test_refs"] = ["TST-RIG-1000.1"]
    reference["covered_acceptance_criteria_refs"] = ["AC-RIG-1000.1"]
    task = {"id": "RIG-1000.1", "test_refs": ["TST-RIG-1000.1"], "acceptance_criteria_refs": ["AC-RIG-1000.1"]}
    assert not _shared_regression_covers(root, task, reference)
    source.write_text("version = 2\n")
    baseline["coverage"]["acceptance_criteria"].append({"test_case_ref": "TST-RIG-1000.1-02", "test_spec_ref": "TST-RIG-1000.1", "executed_test_id": "tests.test_state::test_one", "outcome": "passed"})
    (root / reference["baseline_ref"]).write_text(json.dumps(baseline))
    assert not _shared_regression_covers(root, task, reference)


@pytest.mark.parametrize("verification_mode", ["manual", "independent", "external", "unknown"])
def test_shared_regression_never_revalidates_non_automatable_criteria(tmp_path, verification_mode):
    root = tmp_path
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    source = root / "src.py"
    source.write_text("version = 1\n")
    (root / "rig-build/requirements").mkdir(parents=True)
    for name, document in (
        ("functional", {"items": [{"id": "REQ-1000.1"}]}),
        ("acceptance_criteria", {"items": [{"id": "AC-RIG-1000.1", "backlog_ref": "RIG-1000.1", "verification_mode": verification_mode}]}),
        ("test_specifications", {"items": [{"id": "TST-RIG-1000.1", "backlog_ref": "RIG-1000.1", "acceptance_criteria_ref": "AC-RIG-1000.1", "cases": [{"id": "TST-RIG-1000.1-01"}]}]}),
    ):
        (root / f"rig-build/requirements/{name}.json").write_text(json.dumps(document))
    baseline = {
        "evidence_kind": "shared_regression_verification_baseline", "verification_status": "passed",
        "executed_tests": [{"id": "tests.test_state::test_one", "outcome": "passed"}],
        "coverage": {"acceptance_criteria_refs": ["AC-RIG-1000.1"], "acceptance_criteria": [
            {"test_case_ref": "TST-RIG-1000.1-01", "test_spec_ref": "TST-RIG-1000.1", "executed_test_id": "tests.test_state::test_one", "outcome": "passed"},
        ]},
    }
    reference = _seal_shared_baseline(root, baseline)
    reference["covered_test_refs"] = ["TST-RIG-1000.1"]
    reference["covered_acceptance_criteria_refs"] = ["AC-RIG-1000.1"]
    task = {"id": "RIG-1000.1", "test_refs": ["TST-RIG-1000.1"], "acceptance_criteria_refs": ["AC-RIG-1000.1"]}
    assert not _shared_regression_covers(root, task, reference)


def test_shared_regression_requires_declared_execution_profile_for_profiled_cases(tmp_path):
    root = tmp_path
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    source = root / "src.py"
    source.write_text("version = 1\n")
    (root / "rig-build/requirements").mkdir(parents=True)
    documents = {
        "functional": {"items": [{"id": "REQ-1000.1"}]},
        "acceptance_criteria": {"items": [{"id": "AC-RIG-1000.1", "backlog_ref": "RIG-1000.1"}]},
        "test_specifications": {"items": [{"id": "TST-RIG-1000.1", "backlog_ref": "RIG-1000.1", "acceptance_criteria_ref": "AC-RIG-1000.1", "cases": [{"id": "TST-RIG-1000.1-01", "execution_kind": "unit_marker"}]}]},
    }
    for name, document in documents.items():
        (root / f"rig-build/requirements/{name}.json").write_text(json.dumps(document))
    baseline = {
        "evidence_kind": "shared_regression_verification_baseline", "verification_status": "passed",
        "executed_tests": [{"id": "tests.test_state::test_one", "outcome": "passed"}],
        "executions": [{"execution_id": "run-unit", "execution_kind": "unit_marker", "verification_status": "passed", "executed_tests": [{"id": "tests.test_state::test_one", "outcome": "passed"}]}],
        "coverage": {"acceptance_criteria_refs": ["AC-RIG-1000.1"], "acceptance_criteria": [
            {"test_case_ref": "TST-RIG-1000.1-01", "test_spec_ref": "TST-RIG-1000.1", "executed_test_id": "tests.test_state::test_one", "outcome": "passed", "execution_kind": "unit_marker", "execution_ref": "run-unit"},
        ]},
    }
    reference = _seal_shared_baseline(root, baseline)
    reference["covered_test_refs"] = ["TST-RIG-1000.1"]
    reference["covered_acceptance_criteria_refs"] = ["AC-RIG-1000.1"]
    task = {"id": "RIG-1000.1", "test_refs": ["TST-RIG-1000.1"], "acceptance_criteria_refs": ["AC-RIG-1000.1"]}
    assert _shared_regression_covers(root, task, reference)
    baseline_path = root / reference["baseline_ref"]
    saved_baseline = json.loads(baseline_path.read_text())
    incomplete = json.loads(json.dumps(saved_baseline))
    incomplete["source_fingerprint"]["files"].pop("src.py")
    incomplete_files = incomplete["source_fingerprint"]["files"]
    incomplete["source_fingerprint"]["digest"] = hashlib.sha256(
        json.dumps(incomplete_files, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    baseline_path.write_text(json.dumps(incomplete))
    assert not _shared_regression_covers(root, task, reference)
    baseline_path.write_text(json.dumps(saved_baseline))
    wrong_identity = dict(reference, baseline_id="REGRESSION-WRONG")
    assert not _shared_regression_covers(root, task, wrong_identity)
    saved = json.loads(baseline_path.read_text())
    saved["execution"]["skipped"] = 1
    baseline_path.write_text(json.dumps(saved))
    assert not _shared_regression_covers(root, task, reference)
    baseline_path.write_text(json.dumps(baseline))
    junit_path = root / baseline["executions"][0]["junit_xml"]
    junit_path.write_text("<testsuites/>")
    assert not _shared_regression_covers(root, task, reference)
    junit_path.write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.test_example" name="test_ok"/></testsuite></testsuites>')
    baseline["coverage"]["acceptance_criteria"][0]["execution_ref"] = "missing-run"
    baseline_path.write_text(json.dumps(baseline))
    assert not _shared_regression_covers(root, task, reference)


def test_parent_aggregation_uses_authoritative_child_lifecycle_without_evidence_reads():
    children = [
        _task("RIG-1000.1", status="verified", parent_id="RIG-1000"),
        _task("RIG-1000.2", status="verified", parent_id="RIG-1000"),
    ]
    parent = _package(*children, status="active")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("parent aggregation must not validate evidence")

    assert aggregate_parent_status(parent, evidence_check=unexpected) == "done"
    assert parent["status"] == "active"


def test_top_level_status_vocabulary_remains_unchanged_and_packages_are_not_dispatchable():
    assert list(VALIDATOR.iter_errors(_backlog({"id": "RIG-2000", "title": "bad status", "status": "verified"})))
    parent = _package(_task("RIG-1000.1", parent_id="RIG-1000"))
    parent["dispatchable"] = True
    assert list(VALIDATOR.iter_errors(_backlog(parent)))


def test_current_backlog_has_valid_nested_identity_and_dependency_graph():
    backlog = json.loads((ROOT / "rig-build/backlog.json").read_text())

    assert validate_backlog(backlog) == []


def _write_mutable_backlog(root, *, parent_status="active", child_status="proposed", second_status=None):
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / "backlog.json").write_text(json.dumps(_backlog(_package(
        _task("RIG-1000.1", status=child_status, parent_id="RIG-1000"),
        *([] if second_status is None else [_task("RIG-1000.2", status=second_status, parent_id="RIG-1000")]),
        status=parent_status,
    )), indent=2) + "\n")
    return root / "backlog.json"


def test_stale_revision_conflicts_without_overwriting_manual_edit(tmp_path):
    path = _write_mutable_backlog(tmp_path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    manual = json.loads(path.read_text())
    manual["items"][0]["title"] = "Manual edit"
    path.write_text(json.dumps(manual, indent=2) + "\n")
    before = path.read_bytes()

    result = update_task_status(tmp_path, "RIG-1000.1", "ready", expected, repo_root=tmp_path)

    assert (result.success, result.reason_code) == (False, "revision_conflict")
    assert path.read_bytes() == before
    assert json.loads(path.read_text())["items"][0]["title"] == "Manual edit"


def test_incomplete_child_prevents_parent_completion_without_write(tmp_path):
    path = _write_mutable_backlog(tmp_path, child_status="verified", second_status="proposed")
    before = path.read_bytes()
    revision = hashlib.sha256(before).hexdigest()

    result = update_task_status(tmp_path, "RIG-1000", "done", revision, repo_root=tmp_path)

    assert (result.success, result.reason_code) == (False, "children_incomplete_or_stale")
    assert path.read_bytes() == before


def _verified_artifact(root, task_id):
    source = root / "implementation.py"
    source.write_text("value = 1\n")
    evidence_ref = f"rig-build/builds/RIG-1000/evidence/{task_id}.json"
    _record_passing_evidence(root, evidence_ref, task_id)
    return evidence_ref


def test_valid_transition_with_current_evidence_is_persisted(tmp_path):
    path = _write_mutable_backlog(tmp_path, child_status="active")
    evidence_ref = _verified_artifact(tmp_path, "RIG-1000.1")
    revision = hashlib.sha256(path.read_bytes()).hexdigest()

    result = update_task_status(
        tmp_path, "RIG-1000.1", "verified", revision,
        evidence_ref=evidence_ref, repo_root=tmp_path,
    )

    assert result.success is True
    assert result.reason_code == "updated"
    updated = json.loads(path.read_text())
    child = updated["items"][0]["subtasks"][0]
    assert child["status"] == "verified"
    assert child["evidence_status"] == "verified_current_source"
    assert child["evidence_ref"] == evidence_ref


def test_failed_verification_does_not_write_without_fresh_evidence(tmp_path):
    path = _write_mutable_backlog(tmp_path, child_status="active")
    before = path.read_bytes()
    revision = hashlib.sha256(before).hexdigest()

    result = update_task_status(tmp_path, "RIG-1000.1", "verified", revision, repo_root=tmp_path)

    assert (result.success, result.reason_code) == (False, "evidence_invalid_or_stale")
    assert path.read_bytes() == before


def test_parent_status_is_not_automatically_overwritten_when_child_changes(tmp_path):
    path = _write_mutable_backlog(tmp_path, parent_status="active", child_status="active")
    evidence_ref = _verified_artifact(tmp_path, "RIG-1000.1")
    revision = hashlib.sha256(path.read_bytes()).hexdigest()

    result = update_task_status(
        tmp_path, "RIG-1000.1", "verified", revision,
        evidence_ref=evidence_ref, repo_root=tmp_path,
    )

    assert result.success is True
    assert json.loads(path.read_text())["items"][0]["status"] == "active"


@pytest.fixture
def milestone_workspace(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from types import SimpleNamespace
    from engine import backlog as api
    from engine.approvals import ApprovalStore
    root = tmp_path / 'candidate'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    for relative in ['rig-build/requirements', 'rig-build/delivery', 'rig-build/architecture']:
        target = root / relative
        target.mkdir(parents=True)
        for path in (ROOT / relative).glob('*.json'):
            shutil.copyfile(path, target / path.name)
    (root / 'governance/decisions').mkdir(parents=True)
    shutil.copyfile(ROOT / 'governance/decisions/README.md', root / 'governance/decisions/README.md')
    shutil.copyfile(ROOT / 'rig-build/backlog.json', root / 'rig-build/backlog.json')
    (root / 'src.py').write_text('candidate = True\n')
    state = tmp_path / 'trusted'
    (state / 'state').mkdir(parents=True)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(state))
    store = ApprovalStore(state / 'state/approvals.db')
    nodes = set(api._milestone_acceptance_scope(root, 'MS-0.1.1-ASSURE')[1])
    monkeypatch.setattr(api, 'load_approved_regression', lambda *a, **kw: SimpleNamespace(executed=nodes))
    return root, store, nodes


def _endorse_milestone(root, store, **changes):
    from engine.backlog import milestone_acceptance_request
    approval_request = milestone_acceptance_request(root, 'MS-0.1.1-ASSURE', store=store)
    assert approval_request['status'] == 'ready_for_approval', approval_request
    decision = approval_request['decision']
    approval = {'approval_ref': decision['approval_ref'], 'principal': 'delivery', 'action': 'quality.assess',
        'approval_kind': 'workflow_continuation', 'resource': approval_request['resource'],
        'fingerprint': approval_request['fingerprint'], 'source_fingerprint': decision['source_fingerprint'],
        'target_fingerprint': decision['source_fingerprint'], 'approved_by': 'human-operator',
        'rationale': 'Disposable milestone acceptance fixture only',
        'created_at': '2020-01-01T00:00:00Z', 'expires_at': '2099-01-01T00:00:00Z'}
    approval.update(changes)
    result = store.record(approval)
    assert result.status == ('rejected' if approval['approved_by'] == 'delivery' else 'stored')
    return decision


def test_milestone_acceptance_records_immutable_decision_without_source_or_release_change(milestone_workspace):
    from engine.backlog import record_milestone_acceptance, milestone_is_accepted
    from engine.evidence import source_fingerprint
    root, store, _ = milestone_workspace
    decision = _endorse_milestone(root, store)
    before = source_fingerprint(root)
    releases = (root / 'rig-build/delivery/releases.json').read_bytes()
    result = record_milestone_acceptance(root, decision['milestone_id'], store=store)
    assert result['status'] == 'accepted', result
    assert source_fingerprint(root) == before
    assert (root / 'rig-build/delivery/releases.json').read_bytes() == releases
    assert milestone_is_accepted(root, decision['milestone_id'], store=store)
    assert record_milestone_acceptance(root, decision['milestone_id'], store=store)['reason_code'] == 'already_recorded'
    path = root / decision['evidence_ref']
    path.write_text('{}')
    assert not milestone_is_accepted(root, decision['milestone_id'], store=store)
    assert record_milestone_acceptance(root, decision['milestone_id'], store=store)['reason_code'] == 'acceptance_conflict'


@pytest.mark.parametrize('fault', ['missing', 'expired', 'future', 'self', 'scope', 'source'])
def test_milestone_acceptance_requires_scoped_human_approval(milestone_workspace, fault):
    from engine.backlog import record_milestone_acceptance
    root, store, _ = milestone_workspace
    if fault != 'missing':
        _endorse_milestone(root, store, **{
            'expired': {'expires_at': '2020-01-02T00:00:00Z'},
            'future': {'created_at': '2098-01-01T00:00:00Z'},
            'self': {'approved_by': 'delivery'}, 'scope': {'resource': {'resource': 'other'}},
            'source': {'source_fingerprint': '0'*64}}[fault])
    result = record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)
    assert result['status'] == 'blocked'
    assert not list((root / 'rig-build/builds').glob('*/evidence/acceptance-*.json'))


@pytest.mark.parametrize('fault', ['task', 'pending', 'gate', 'coverage', 'baseline', 'unknown'])
def test_milestone_acceptance_checks_canonical_work_and_current_checkpoint(milestone_workspace, monkeypatch, fault):
    from engine import backlog as api
    root, store, nodes = milestone_workspace
    if fault in {'task', 'pending'}:
        path = root / 'rig-build/backlog.json'
        b = json.loads(path.read_text())
        task = next(t for t in flatten_items(b) if t['id'] == 'RIG-0007.13')
        if fault == 'task': task['status'] = 'active'
        else: task['pending_verification_gates'] = ['external-acceptance']
        path.write_text(json.dumps(b))
    if fault == 'gate':
        path = root / 'rig-build/delivery/milestones.json'
        data = json.loads(path.read_text())
        next(m for m in data['items'] if m['id'] == 'MS-0.1.1-ASSURE')['required_gate_refs'] = ['PER-001']
        path.write_text(json.dumps(data))
    if fault == 'coverage': nodes.clear()
    if fault == 'baseline': monkeypatch.setattr(api, 'load_approved_regression', lambda *a, **kw: None)
    mid = 'MS-UNKNOWN' if fault == 'unknown' else 'MS-0.1.1-ASSURE'
    assert api.record_milestone_acceptance(root, mid, store=store)['status'] == 'blocked'


def test_historical_milestone_acceptance_survives_unrelated_changes_but_not_reopened_work(milestone_workspace):
    from engine.backlog import record_milestone_acceptance, milestone_is_accepted
    root, store, _ = milestone_workspace
    _endorse_milestone(root, store)
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'accepted'
    (root / 'src.py').write_text('unrelated = True\n')
    assert milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)
    path = root / 'rig-build/backlog.json'; b = json.loads(path.read_text())
    next(t for t in flatten_items(b) if t['id'] == 'RIG-0007.13')['status'] = 'active'
    path.write_text(json.dumps(b))
    assert not milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)


def test_accepted_milestone_projection_reads_scoped_evidence_not_historical_tests(milestone_workspace, monkeypatch):
    from engine.backlog import record_milestone_acceptance
    from engine.planning import load_planning_baseline
    from engine.delivery import delivery_status_summary
    root, store, _ = milestone_workspace
    _endorse_milestone(root, store)
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'accepted'
    def no_history(*args, **kwargs):
        pytest.fail('historical task evidence must not be revalidated')
    monkeypatch.setattr('engine.backlog.evidence_is_current', no_history)
    data = delivery_status_summary(load_planning_baseline(root), repo_root=root, evidence_check=no_history)
    row = next(m for m in data['milestones'] if m['id'] == 'MS-0.1.1-ASSURE')
    assert row['accepted'] is True
    assert row['delivery_status'] == 'accepted'
    assert row['catalogue_status'] == 'planned'
    assert not next(m for m in data['milestones'] if m['id'] == 'MS-0.1.1-SELF')['accepted']


def test_expiry_blocks_new_transition_but_does_not_erase_historical_acceptance(milestone_workspace):
    from engine.backlog import record_milestone_acceptance, milestone_is_accepted
    root, store, _ = milestone_workspace
    decision = _endorse_milestone(root, store, expires_at='2020-01-02T00:00:00Z')
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'blocked'
    # Synthetic immutable historical record, authorized while the fixture grant
    # was valid. No production acceptance or execution is represented here.
    path = root / decision['evidence_ref']; path.parent.mkdir(parents=True)
    path.write_text(json.dumps(decision))
    assert milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)


def test_milestone_rechecks_policy_under_lock(milestone_workspace, monkeypatch):
    from engine import backlog as api
    root, store, _ = milestone_workspace
    _endorse_milestone(root, store)
    original = api.milestone_acceptance_request
    calls = []
    def change_on_recheck(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(True)
        if len(calls) > 1:
            return {'status': 'blocked', 'reason_code': 'policy_changed'}
        return result
    monkeypatch.setattr(api, 'milestone_acceptance_request', change_on_recheck)
    assert api.record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['reason_code'] == 'milestone_scope_changed'


def test_milestone_acceptance_ignores_labels_and_execution_metadata_but_binds_criteria(milestone_workspace):
    from engine.backlog import record_milestone_acceptance, milestone_is_accepted
    root, store, _ = milestone_workspace
    _endorse_milestone(root, store)
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'accepted'
    p = root / 'rig-build/delivery/milestones.json'; data = json.loads(p.read_text())
    next(m for m in data['items'] if m['id'] == 'MS-0.1.1-ASSURE')['title'] = 'Display label changed'
    p.write_text(json.dumps(data))
    p = root / 'rig-build/requirements/acceptance_criteria.json'; data = json.loads(p.read_text())
    criterion = next(c for c in data['items'] if c['id'] == 'AC-RIG-0007.13')
    criterion['status'] = 'administrative_metadata'
    p.write_text(json.dumps(data))
    assert milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)
    criterion['criteria'].append('New mandatory criterion')
    p.write_text(json.dumps(data))
    assert not milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)


def test_milestone_transition_rejects_changed_source_and_symlink_output(milestone_workspace):
    from engine.backlog import record_milestone_acceptance
    root, store, _ = milestone_workspace
    decision = _endorse_milestone(root, store)
    directory = root / 'rig-build/builds/MS-0.1.1-ASSURE'
    elsewhere = root.parent / 'elsewhere'; elsewhere.mkdir()
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.symlink_to(elsewhere, target_is_directory=True)
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'blocked'
    assert not list(elsewhere.iterdir())
    directory.unlink()
    (root / 'src.py').write_text('changed_after_approval = True\n')
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'blocked'
    assert not (root / decision['evidence_ref']).exists()


def test_milestone_decision_contract_rejects_unsupported_fields(milestone_workspace):
    from engine.backlog import milestone_acceptance_request
    root, store, _ = milestone_workspace
    decision = milestone_acceptance_request(root, 'MS-0.1.1-ASSURE', store=store)['decision']
    schema = json.loads((ROOT / 'contracts/milestone.v1.schema.json').read_text())
    validator = Draft202012Validator(schema)
    assert not list(validator.iter_errors(decision))
    assert list(validator.iter_errors({**decision, 'promote': True}))


@pytest.mark.parametrize('affected_ref', ['RIG-0007.13', 'AC-RIG-0007.13'])
def test_milestone_cannot_hide_known_relevant_defect_behind_historical_acceptance(milestone_workspace, affected_ref):
    from engine.backlog import record_milestone_acceptance, milestone_is_accepted
    from test_defects import _defect_record
    root, store, _ = milestone_workspace
    _endorse_milestone(root, store)
    assert record_milestone_acceptance(root, 'MS-0.1.1-ASSURE', store=store)['status'] == 'accepted'
    path = root / 'rig-build/backlog.json'; b = json.loads(path.read_text())
    defect = _defect_record(); defect['affected_refs'] = [affected_ref]
    item = {'id': 'RIG-0001.99', 'parent_id': 'RIG-0001', 'title': 'Synthetic relevant defect',
            'classification': 'defect', 'status': 'active', 'defect_record': defect}
    next(t for t in b['items'] if t['id'] == 'RIG-0001')['subtasks'].append(item)
    path.write_text(json.dumps(b))
    assert not milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)
    defect['disposition'] = 'closed'
    path.write_text(json.dumps(b))
    assert not milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)
    item['status'] = 'verified'
    path.write_text(json.dumps(b))
    assert milestone_is_accepted(root, 'MS-0.1.1-ASSURE', store=store)
