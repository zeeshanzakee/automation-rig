"""Shared runs and human endorsements are reused without rerunning tests."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from engine.approvals import ApprovalStore
from engine.backlog import evidence_is_current, task_is_eligible
from engine.evidence import source_fingerprint
from engine.regression import (
    accepted_independent_review, assemble_full_regression, historical_acceptance_index,
    load_approved_regression, reviewed_scope_digest, assess_integrated_regression,
)


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def _approval(ref, action, principal, artifact, source, scope):
    return {
        "approval_ref": ref, "action": action, "approval_kind": "workflow_continuation",
        "principal": principal, "approved_by": "human-operator", "resource": scope,
        "fingerprint": _hash(artifact), "source_fingerprint": source["digest"],
        "target_fingerprint": source["digest"], "rationale": "Disposable authorized evidence fixture",
        "created_at": "2020-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
    }


@pytest.fixture
def records(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "src.py").write_text("stable = True\n")
    state = tmp_path / "trusted" / "state"
    state.mkdir(parents=True)
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state.parent))
    store = ApprovalStore(state / "approvals.db")
    folder = root / "rig-build/builds/REGRESSION/evidence"
    folder.mkdir(parents=True)
    tasks, criteria, tests, accepted = [], [], [], {}
    for index in (1, 2):
        task_id, ac_id, test_id = f"RIG-1000.{index}", f"AC-{index}", f"TST-{index}"
        history = _json(folder / f"history{index}.json", {"task_id": task_id, "verification_status": "historically passed"})
        refs = {"evidence_ref": history.relative_to(root).as_posix(), "evidence_sha256": _hash(history)}
        accepted[task_id] = {**refs, "pending_gates": [], "independent_assessment_required": False}
        tasks.append({
            "id": task_id, "parent_id": "RIG-1000", "title": task_id, "status": "verified",
            "evidence_status": "verified_current_source", "evidence_ref": refs["evidence_ref"],
            "acceptance_criteria_refs": [ac_id], "test_refs": [test_id], "scope": ["src.py"],
        })
        criteria.append({"id": ac_id, "backlog_ref": task_id})
        tests.append({
            "id": test_id, "backlog_ref": task_id, "acceptance_criteria_ref": ac_id,
            "cases": [{"id": f"CASE-{index}", **({"pytest_node_id": "tests.test_demo::test_one"} if index == 1 else {})}],
        })
    requirements = root / "rig-build/requirements"
    _json(requirements / "acceptance_criteria.json", {"items": criteria})
    _json(requirements / "test_specifications.json", {"items": tests})
    junit = folder / "full.xml"
    junit.write_text('<testsuite tests="1"><testcase classname="tests.test_demo" name="test_one"/></testsuite>')
    junit_ref = junit.relative_to(root).as_posix()
    source = source_fingerprint(root)
    baseline = {
        "baseline_id": "REGRESSION-" + source["digest"], "source_fingerprint": source,
        "evidence_kind": "shared_regression_verification_baseline", "verification_status": "passed",
        "executed_tests": [{"id": "tests.test_demo::test_one", "outcome": "passed"}],
        "accepted_tasks": accepted, "coverage": {"acceptance_criteria": []},
        "execution": {
            "execution_kind": "full_regression", "environment_fingerprint": "a" * 64,
            "command": ["/usr/bin/python3", "-m", "pytest", "-q", f"--junitxml={junit_ref}"],
            "failed": 0, "skipped": 0, "passed": 1, "test_count": 1, "exit_code": 0,
            "test_execution_identity": {"runner": "pytest", "approval_provenance": "fixture run"},
            "collected_tests": ["tests.test_demo::test_one"], "junit_xml": junit_ref, "junit_sha256": _hash(junit),
        }
    }
    return root, store, folder, source, baseline, tasks, criteria, tests, junit


def _seal(root, store, folder, source, baseline):
    artifact = _json(folder / "baseline.json", baseline)
    approval = _approval("regression:" + source["digest"], "testing.execute", "testing", artifact, source, {
        "resource": "shared_regression", "profile": "full_regression",
        "environment_fingerprint": "a" * 64, "evidence_ref": artifact.relative_to(root).as_posix(),
    })
    assert store.record(approval).status == "stored"
    return artifact


@pytest.mark.parametrize("checkpoint", ["build", "release"])
def test_checkpoint_uses_full_run_without_revalidating_historical_tasks(records, monkeypatch, checkpoint):
    root, store, folder, source, baseline, tasks, *_ = records
    _seal(root, store, folder, source, baseline)
    # Deliberately remove historical artefacts: current integrated assurance
    # must use the comprehensive run, not each task's old mapping or evidence.
    for task in tasks:
        (root / task["evidence_ref"]).unlink()
    monkeypatch.setattr("engine.regression.RegressionBaseline.standing", lambda *args:
                        pytest.fail("checkpoint must not revalidate individual tasks"))
    result = assess_integrated_regression(root, checkpoint=checkpoint,
        mandatory_test_nodes=["tests.test_demo::test_one"], pending_gates=[], store=store)
    assert result["status"] == "passed"
    assert result["reason_code"] == "current_integrated_automated_assurance"
    assert result["baseline_id"] == baseline["baseline_id"]


@pytest.mark.parametrize("checkpoint", ["build", "release"])
@pytest.mark.parametrize("gate", ["manual_host_acceptance", "external_service", "independent_assessment"])
def test_comprehensive_run_does_not_discharge_separate_checkpoint_gates(records, checkpoint, gate):
    root, store, folder, source, baseline, *_ = records
    _seal(root, store, folder, source, baseline)
    result = assess_integrated_regression(root, checkpoint=checkpoint,
        mandatory_test_nodes=[], pending_gates=[gate], store=store)
    assert result["status"] == "blocked"
    assert result["reason_code"] == "mandatory_gate_pending"
    assert result["pending_gates"] == [gate]


def test_checkpoint_rejects_known_missing_mandatory_coverage(records):
    root, store, folder, source, baseline, *_ = records
    _seal(root, store, folder, source, baseline)
    result = assess_integrated_regression(root, checkpoint="build",
        mandatory_test_nodes=["tests.test_missing::test_security_boundary"], pending_gates=[], store=store)
    assert result["status"] == "blocked"
    assert result["reason_code"] == "mandatory_coverage_missing"
    assert result["missing_tests"] == ["tests.test_missing::test_security_boundary"]


@pytest.mark.parametrize("fault", ["unapproved", "wrong_id", "wrong_profile", "failed", "stale", "junit_tamper"])
def test_checkpoint_rejects_unusable_comprehensive_run(records, fault):
    root, store, folder, source, baseline, *_, junit = records
    if fault == "wrong_id":
        baseline["baseline_id"] = "REGRESSION-another-source"
    elif fault == "wrong_profile":
        baseline["execution"]["execution_kind"] = "unit"
    elif fault == "failed":
        baseline["execution"]["failed"] = 1
    if fault != "unapproved":
        _seal(root, store, folder, source, baseline)
    if fault == "stale":
        (root / "src.py").write_text("changed = True\n")
    elif fault == "junit_tamper":
        junit.write_text('<testsuite tests="1"><testcase classname="tests.test_demo" name="test_one"><failure/></testcase></testsuite>')
    result = assess_integrated_regression(root, checkpoint="release",
        mandatory_test_nodes=[], pending_gates=[], store=store)
    assert result["status"] == "blocked"
    assert result["reason_code"] == "trusted_current_full_regression_required"


def test_full_snapshot_reuses_two_historical_tasks_and_separates_missing_mapping(records, monkeypatch):
    root, store, folder, source, baseline, tasks, *_ = records
    assert load_approved_regression(root, source) is None
    refs = [root / task["evidence_ref"] for task in tasks]
    old_bytes = [ref.read_bytes() for ref in refs]
    _seal(root, store, folder, source, baseline)
    accepted = load_approved_regression(root, source)
    assert accepted.standing(tasks[0]).current_regression
    assert accepted.standing(tasks[1]).unmapped_cases == ("CASE-2",)
    tasks[0]["evidence_status"] = "stale"

    def unexpected_assurance_check(*_args, **_kwargs):
        raise AssertionError("dependency eligibility must not validate evidence or execute tests")

    monkeypatch.setattr(subprocess, "run", unexpected_assurance_check)
    deps = [f"RIG-1000.{i}" for i in (1, 2)]
    next_tasks = [
        {"id": f"RIG-1000.{i}", "title": f"next {i}", "parent_id": "RIG-1000", "status": "ready", "dependencies": deps}
        for i in (3, 4)
    ]
    backlog = {"items": [{"id": "RIG-1000", "title": "fixture", "status": "active",
                           "dispatchable": False, "subtasks": tasks + next_tasks}]}
    for task in next_tasks * 2:
        assert task_is_eligible(backlog, task["id"], root, evidence_check=unexpected_assurance_check)
    assert [ref.read_bytes() for ref in refs] == old_bytes


def test_checkpoint_assembles_and_reuses_validated_existing_run(records):
    root, store, folder, source, baseline, tasks, _, _, junit = records
    exact = {key: source[key] for key in ("digest", "files")}
    run = {
        "schema_version": "1.0.0", "verification_status": "passed",
        "task_id": "RIG-0007.15", "actor": "human", "interpreter": "/usr/bin/python3",
        "dependency_config_fingerprint": "b" * 64,
        "command": baseline["execution"]["command"],
        "started_at": "2026-12-10T00:00:00Z", "finished_at": "2026-12-10T00:00:01Z",
        "source_fingerprint": {**exact, "before": exact, "after": exact, "tested": exact},
        "result": {"exit_code": 0, "total_count": 1, "passed_count": 1, "failed_count": 0,
                   "blocked_count": 0, "skipped_count": 0, "outcome": "passed"},
        "junit_xml": {"path": junit.relative_to(root).as_posix(), "sha256": _hash(junit)},
        "environment": {"python": "3", "platform": "fixture", "working_directory": str(root)},
    }
    options = dict(
        collected_tests=baseline["execution"]["collected_tests"], environment_fingerprint="a" * 64,
        accepted_tasks=historical_acceptance_index(root, tasks), coverage=[],
        runner_identity=baseline["execution"]["test_execution_identity"],
    )
    assembled = assemble_full_regression(root, source, run, **options)
    _seal(root, store, folder, source, assembled)
    assert all(evidence_is_current(task, root) for task in tasks)
    with pytest.raises(ValueError, match="regression_scope_mismatch"):
        assemble_full_regression(root, source, run, **{**options, "collected_tests": ["tests.test_demo::absent"]})


@pytest.mark.parametrize("change", ["xml", "assessment", "profile", "skip", "inventory", "unstable_source", "node_identity"])
def test_full_regression_rejects_invalid_run(records, change):
    root, store, folder, source, baseline, tasks, _, _, junit = records
    if change == "profile":
        baseline["execution"]["execution_kind"] = "focused"
    elif change == "skip":
        baseline["execution"]["skipped"] = 1
    elif change == "inventory":
        baseline["execution"]["collected_tests"].clear()
    elif change == "node_identity":
        baseline["executed_tests"][0]["id"] = "tests.test_demo::different"
    artifact = _seal(root, store, folder, source, baseline)
    if change == "xml":
        junit.write_text("<testsuite/>")
    elif change == "assessment":
        artifact.write_bytes(artifact.read_bytes() + b" ")
    elif change == "unstable_source":
        (root / "other.py").write_text("material = True\n")
    assert not evidence_is_current(tasks[0], root)


@pytest.mark.parametrize("gate", ["external", "pending", "missing", "independent"])
def test_known_missing_or_nonautomated_gate_is_not_restored(records, gate):
    root, store, folder, _, baseline, tasks, criteria, tests, _ = records
    if gate == "external":
        criteria[0]["verification_mode"] = "manual_external"
        _json(root / "rig-build/requirements/acceptance_criteria.json", {"items": criteria})
    elif gate == "pending":
        baseline["accepted_tasks"][tasks[0]["id"]]["pending_gates"] = ["manual"]
    elif gate == "independent":
        baseline["accepted_tasks"][tasks[0]["id"]]["independent_assessment_required"] = True
    else:
        tests[0]["cases"][0]["pytest_node_id"] = "tests.test_demo::test_not_run"
        _json(root / "rig-build/requirements/test_specifications.json", {"items": tests})
    source = baseline["source_fingerprint"] = source_fingerprint(root)
    baseline["baseline_id"] = "REGRESSION-" + source["digest"]
    _seal(root, store, folder, source, baseline)
    assert not evidence_is_current(tasks[0], root)
    assert evidence_is_current(tasks[1], root)


def test_independent_review_carries_forward_only_with_same_material_scope(records, monkeypatch):
    root, store, folder, source, _, tasks, criteria, tests, _ = records
    monkeypatch.setattr("engine.planning.load_planning_baseline", lambda _root: SimpleNamespace(
        requirements={"items": []}, acceptance_criteria={"items": criteria}, test_specifications={"items": tests},
    ))
    review = _json(folder / "review.json", {
        "source_fingerprint": source["digest"], "reviewer": "independent-reviewer", "implementer": "implementer",
        "tasks": [{"task_id": task["id"], "verdict": "accepted", "scope_digest": reviewed_scope_digest(root, source, task)}
                  for task in tasks],
    })
    approval_ref = "review-fixture"
    approval = _approval(approval_ref, "quality.assess", "independent-reviewer", review, source, {
        "resource": "independent_assessment", "evidence_ref": review.relative_to(root).as_posix(),
    })
    assert store.record(approval).status == "stored"
    subprocess.run(["git", "-C", str(root), "symbolic-ref", "HEAD", "refs/heads/another-candidate"], check=True)
    (root / "unrelated.py").write_text("unrelated = True\n")
    for task in tasks:
        assert accepted_independent_review(root, source_fingerprint(root), task, approval_ref, store)
    changed = deepcopy(tasks[0])
    changed["required_permissions"] = ["filesystem.write"]
    assert not accepted_independent_review(root, source_fingerprint(root), changed, approval_ref, store)
    (root / "src.py").write_text("stable = False\n")
    assert not accepted_independent_review(root, source_fingerprint(root), tasks[0], approval_ref, store)


@pytest.mark.parametrize('checkpoint', ['build', 'release'])
def test_production_checkpoint_resolves_canonical_requirements(records, monkeypatch, checkpoint):
    from engine.regression import assess_release_checkpoint
    root, _, _, _, _, tasks, _, tests, _ = records
    policy = SimpleNamespace(
        releases={'items': [{'id': 'REL-fixture', 'milestone_refs': ['MS-fixture']}]},
        milestones={'items': [{'id': 'MS-fixture', 'backlog_refs': [tasks[0]['id']],
                               'required_gate_refs': ['MANUAL-fixture']}]},
        backlog={'items': [tasks[0]]}, test_specifications={'items': tests})
    tasks[0]['pending_verification_gates'] = ['independent-acceptance']
    monkeypatch.setattr('engine.planning.load_planning_baseline', lambda root: policy)
    _json(root / 'rig-build/requirements/quality-gates.json',
          {'items': [{'id': 'MANUAL-fixture', 'status': 'unverified'}]})
    calls = []
    def assess(*args, **kwargs):
        calls.append(kwargs)
        return {'status': 'blocked'}
    monkeypatch.setattr('engine.regression.assess_integrated_regression', assess)
    assert assess_release_checkpoint(root, checkpoint=checkpoint, release_id='REL-fixture')['status'] == 'blocked'
    assert calls[0]['mandatory_test_nodes'] == ['tests.test_demo::test_one']
    assert calls[0]['pending_gates'] == ['MANUAL-fixture', 'independent-acceptance']
    tasks[0].pop('pending_verification_gates')
    _json(root / 'rig-build/requirements/quality-gates.json',
          {'items': [{'id': 'MANUAL-fixture', 'status': 'verified'}]})
    assess_release_checkpoint(root, checkpoint=checkpoint, release_id='REL-fixture')
    assert calls[-1]['pending_gates'] == []
    assert calls[-1]['mandatory_test_nodes'] == ['tests.test_demo::test_one']
    assert assess_release_checkpoint(root, checkpoint=checkpoint, release_id='REL-unknown')['reason_code'] == 'canonical_checkpoint_policy_invalid'


def test_production_checkpoint_missing_policy_fails_closed(tmp_path):
    from engine.regression import assess_release_checkpoint
    assert assess_release_checkpoint(tmp_path, checkpoint='build', release_id='REL-missing')['status'] == 'blocked'


def test_production_checkpoint_enforces_coverage_and_pending_gates(records, monkeypatch):
    from engine.regression import assess_release_checkpoint
    root, _, _, _, _, tasks, _, tests, _ = records
    task = tasks[0]
    policy = SimpleNamespace(
        releases={'items': [{'id': 'REL-fixture', 'milestone_refs': ['MS-fixture']}]},
        milestones={'items': [{'id': 'MS-fixture', 'backlog_refs': [task['id']],
                               'required_gate_refs': ['NATIVE-host']}]},
        backlog={'items': [task]}, test_specifications={'items': tests})
    monkeypatch.setattr('engine.planning.load_planning_baseline', lambda root: policy)
    gate_file = root / 'rig-build/requirements/quality-gates.json'
    _json(gate_file, {'items': [{'id': 'NATIVE-host', 'status': 'unverified'}]})
    executed = set()
    monkeypatch.setattr('engine.regression.load_approved_regression',
                        lambda *a, **kw: SimpleNamespace(executed=executed))
    result = assess_release_checkpoint(root, checkpoint='release', release_id='REL-fixture')
    assert result['reason_code'] == 'mandatory_coverage_missing'
    assert result['missing_tests'] == ['tests.test_demo::test_one']
    executed.add('tests.test_demo::test_one')
    assert assess_release_checkpoint(root, checkpoint='release', release_id='REL-fixture')['reason_code'] == 'mandatory_gate_pending'
    _json(gate_file, {'items': [{'id': 'NATIVE-host', 'status': 'verified'}]})
    assert assess_release_checkpoint(root, checkpoint='build', release_id='REL-fixture')['status'] == 'passed'
    task['status'] = 'active'
    assert assess_release_checkpoint(root, checkpoint='build', release_id='REL-fixture')['pending_gates'] == [task['id']]
