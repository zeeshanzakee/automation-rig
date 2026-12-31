from copy import deepcopy
from dataclasses import replace

import pytest

from engine.planning import (
    derive_milestone_closures,
    evaluate_definition_of_ready,
    load_planning_baseline,
    validate_planning_baseline,
)


@pytest.fixture
def baseline():
    return load_planning_baseline()


def _target(backlog, task_id="RIG-0004.7"):
    for package in backlog["items"]:
        for task in package.get("subtasks", []):
            if task["id"] == task_id:
                return task
    raise AssertionError(f"missing test task {task_id}")


def test_duplicate_backlog_id_is_rejected(baseline):
    backlog = deepcopy(baseline.backlog)
    backlog["items"].append(deepcopy(backlog["items"][0]))

    issues = validate_planning_baseline(replace(baseline, backlog=backlog))

    assert "duplicate_id" in {issue.code for issue in issues}


def test_missing_task_link_is_rejected(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["acceptance_criteria_refs"] = ["AC-MISSING"]

    result = evaluate_definition_of_ready(
        replace(baseline, backlog=backlog), "RIG-0004.7",
        evidence_check=lambda _item, _root: True,
    )

    assert result.dor_passed is False
    assert result.dispatchable is False
    assert result.outcome == "rejected"
    assert "planning_baseline_invalid" in result.blockers
    assert any(issue.code == "missing_link" for issue in result.issues)


def test_dependency_cycle_is_rejected(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["dependencies"] = ["RIG-0004.4"]
    _target(backlog, "RIG-0004.4")["dependencies"] = ["RIG-0004.7"]

    issues = validate_planning_baseline(replace(baseline, backlog=backlog))

    assert "cycle" in {issue.code for issue in issues}


def test_proposed_item_can_pass_dor_but_is_not_dispatchable(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["status"] = "proposed"

    result = evaluate_definition_of_ready(
        replace(baseline, backlog=backlog), "RIG-0004.7",
        evidence_check=lambda _item, _root: True,
    )

    assert result.dor_passed is True
    assert result.dispatchable is False
    assert result.outcome == "not_dispatchable"
    assert result.status == "proposed"


def test_verified_dependency_is_satisfied_without_reading_evidence(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["status"] = "ready"

    def unexpected(*_args, **_kwargs):
        raise AssertionError("planning must not read dependency evidence")

    result = evaluate_definition_of_ready(
        replace(baseline, backlog=backlog),
        "RIG-0004.7",
        evidence_check=unexpected,
    )

    assert result.dor_passed is True
    assert result.dispatchable is True
    assert result.blocked is False
    assert _target(backlog, "RIG-0004.4")["status"] == "verified"


def test_verified_status_is_preserved_when_its_evidence_is_stale(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["status"] = "verified"

    result = evaluate_definition_of_ready(
        replace(baseline, backlog=backlog),
        "RIG-0004.7",
        evidence_check=lambda *_: False,
    )

    assert result.status == "verified"
    assert result.dor_passed is True
    assert result.dispatchable is False
    assert result.outcome == "verified"
    assert "verified_evidence_stale" not in result.blockers
    assert _target(backlog)["status"] == "verified"


def test_live_planning_baseline_and_task_links_validate(baseline):
    assert validate_planning_baseline(baseline) == []
    assert validate_planning_baseline(baseline, target_task_id="RIG-0004.7") == []


def test_all_canonical_milestone_closures_match_transitive_task_graph(baseline):
    closures, issues = derive_milestone_closures(baseline.backlog, baseline.milestones)

    assert issues == []
    assert validate_planning_baseline(baseline) == []
    assert closures["MS-0.2"] == tuple(sorted(set(closures["MS-0.2"])))
    for task_id in ("RIG-0002.3", "RIG-0002.4", "RIG-0004.6", "RIG-0004.13"):
        assert task_id in closures["MS-0.2"]


def test_milestone_closure_is_exact_transitive_and_sorted():
    backlog = {"items": [{
        "id": "PKG", "status": "proposed", "subtasks": [
            {"id": "LEAF-A", "status": "proposed", "dependencies": ["LEAF-C"]},
            {"id": "LEAF-B", "status": "proposed", "dependencies": []},
        ],
    }, {"id": "LEAF-C", "status": "verified", "dependencies": ["LEAF-D"]},
        {"id": "LEAF-D", "status": "verified", "dependencies": []}]}
    milestones = {"items": [{"id": "MS-X", "backlog_refs": ["PKG"]}]}

    closures, issues = derive_milestone_closures(backlog, milestones)

    assert issues == []
    assert closures["MS-X"] == ("LEAF-A", "LEAF-B", "LEAF-C", "LEAF-D", "PKG")


def test_milestone_closure_rejects_cycles_and_missing_references():
    backlog = {"items": [
        {"id": "A", "status": "proposed", "dependencies": ["B"]},
        {"id": "B", "status": "proposed", "dependencies": ["A"]},
    ]}
    milestones = {"items": [{"id": "MS-X", "backlog_refs": ["A", "MISSING"]}]}

    _closures, issues = derive_milestone_closures(backlog, milestones)

    assert {issue.code for issue in issues} == {"milestone_dependency_cycle", "milestone_task_missing"}


def test_stale_stored_closure_is_rejected(baseline):
    milestones = deepcopy(baseline.milestones)
    item = next(value for value in milestones["items"] if value["id"] == "MS-0.2")
    item["dependency_closure_refs"].remove("RIG-0004.13")

    issues = validate_planning_baseline(replace(baseline, milestones=milestones))

    assert any(issue.code == "milestone_closure_mismatch" and issue.reference == "MS-0.2" for issue in issues)


def test_dependency_projection_must_match_authoritative_backlog(baseline):
    dependencies = deepcopy(baseline.dependencies)
    row = next(item for item in dependencies["items"] if item["backlog_ref"] == "RIG-0004.13")
    row["depends_on"] = []

    issues = validate_planning_baseline(replace(baseline, dependencies=dependencies))

    assert any(issue.code == "dependency_catalog_mismatch" and issue.reference == "RIG-0004.13" for issue in issues)


def test_dor_rejects_scope_escape(baseline):
    backlog = deepcopy(baseline.backlog)
    _target(backlog)["files_to_modify"] = ["../outside.py"]

    result = evaluate_definition_of_ready(replace(baseline, backlog=backlog), "RIG-0004.7")

    assert result.dor_passed is False
    assert any(issue.code == "source_scope_unsafe" for issue in result.issues)


def _scope_checked_baseline(baseline):
    backlog = deepcopy(baseline.backlog)
    task = _target(backlog, "RIG-0004.10")
    paths = list(task["files_to_modify"])
    task["scope_consistency_required"] = True
    task["approved_scope"] = list(task["scope"])
    task["acceptance_criteria_edit_paths"] = {
        reference: list(paths) for reference in task["acceptance_criteria_refs"]
    }
    task["scope_corrections"] = []
    return replace(baseline, backlog=backlog)


def test_acceptance_criteria_scope_map_covers_exact_permitted_paths(baseline):
    candidate = _scope_checked_baseline(baseline)

    issues = validate_planning_baseline(candidate, target_task_id="RIG-0004.10")

    assert issues == []


def test_acceptance_criterion_required_file_outside_scope_blocks_readiness(baseline):
    candidate = _scope_checked_baseline(baseline)
    task = _target(candidate.backlog, "RIG-0004.10")
    criterion = task["acceptance_criteria_refs"][0]
    task["acceptance_criteria_edit_paths"][criterion].append("engine/dispatch.py")

    issues = validate_planning_baseline(candidate, target_task_id="RIG-0004.10")

    mismatch = [issue for issue in issues if issue.code == "acceptance_scope_mismatch"]
    assert mismatch
    assert criterion in mismatch[0].message
    assert "engine/dispatch.py" in mismatch[0].message


def test_extra_unrelated_edit_scope_is_rejected(baseline):
    candidate = _scope_checked_baseline(baseline)
    task = _target(candidate.backlog, "RIG-0004.10")
    task["scope"].append("README.md")
    task["files_to_modify"].append("README.md")

    issues = validate_planning_baseline(candidate, target_task_id="RIG-0004.10")

    assert any(issue.code == "extra_scope_path" and issue.reference == "README.md" for issue in issues)


def test_explicit_approved_scope_correction_is_accepted_and_missing_approval_denied(baseline):
    candidate = _scope_checked_baseline(baseline)
    task = _target(candidate.backlog, "RIG-0004.10")
    criterion = task["acceptance_criteria_refs"][0]
    path = "engine/dispatch.py"
    task["scope"].append(path)
    task["files_to_modify"].append(path)
    task["acceptance_criteria_edit_paths"][criterion].append(path)
    correction = {"criterion_ref": criterion, "paths": [path], "approval_ref": "human-approved-scope-correction"}
    task["scope_corrections"].append(correction)

    assert validate_planning_baseline(candidate, target_task_id="RIG-0004.10") == []

    del correction["approval_ref"]
    issues = validate_planning_baseline(candidate, target_task_id="RIG-0004.10")
    assert any(issue.code == "scope_correction_unapproved" for issue in issues)


def test_assurance_checkpoint_and_release_are_loaded_from_canonical_catalogues(baseline):
    milestones = {item["id"]: item for item in baseline.milestones["items"]}
    releases = {item["version"]: item for item in baseline.releases["items"]}
    assure = milestones["MS-0.1.1-ASSURE"]
    self_checkpoint = milestones["MS-0.1.1-SELF"]
    autonomous = milestones["MS-0.2"]

    assert set(assure["backlog_refs"]).issubset(assure["dependency_closure_refs"])
    assert "MS-0.1.1-ASSURE" in releases["0.1.1"]["milestone_refs"]
    for task_id in ("RIG-0007.7", "RIG-0007.8", "RIG-0007.9"):
        assert task_id not in self_checkpoint["backlog_refs"]
        assert task_id not in self_checkpoint["dependency_closure_refs"]
        active = task_id == "RIG-0007.9"
        assert (task_id in autonomous["backlog_refs"]) == active
        assert (task_id in autonomous["dependency_closure_refs"]) == active
