from copy import deepcopy
from dataclasses import replace
import json

import pytest

from engine.delivery import (
    audit_traceability,
    delivery_status_summary,
    order_candidates,
    plan_milestone,
    select_next_item,
)
from engine.planning import load_planning_baseline
from engine.registry import ROOT
from engine.workflow import resolve_agent_skill_subset


@pytest.fixture
def baseline():
    return load_planning_baseline()


def _task(task_id, *, priority="P0", group="adam_bootstrap", release="0.1"):
    return {
        "id": task_id,
        "priority": priority,
        "priority_group": group,
        "release": release,
    }


def _backlog_task(backlog, task_id):
    for package in backlog["items"]:
        if package.get("id") == task_id:
            return package
        for task in package.get("subtasks", []):
            if task["id"] == task_id:
                return task
    raise AssertionError(f"missing test task {task_id}")


def test_ready_p0_precedes_p1():
    ordered = order_candidates(
        [_task("RIG-1000.1", priority="P1"), _task("RIG-1000.2", priority="P0")],
        ["adam_bootstrap", "self_development", "release_backlog"],
        {"0.1": 0},
    )

    assert [task["id"] for task in ordered] == ["RIG-1000.2", "RIG-1000.1"]


def test_group_precedes_release_then_stable_id():
    ordered = order_candidates(
        [
            _task("RIG-1000.3", group="self_development", release="0.1"),
            _task("RIG-1000.2", group="adam_bootstrap", release="0.1.1"),
            _task("RIG-1000.4", group="adam_bootstrap", release="0.1.1"),
        ],
        ["adam_bootstrap", "self_development", "release_backlog"],
        {"0.1": 0, "0.1.1": 1},
    )

    assert [task["id"] for task in ordered] == ["RIG-1000.2", "RIG-1000.4", "RIG-1000.3"]


def test_incomplete_dependency_is_excluded(baseline):
    backlog = deepcopy(baseline.backlog)
    _backlog_task(backlog, "RIG-0004.5")["status"] = "ready"
    _backlog_task(backlog, "RIG-0004.4")["status"] = "active"

    result = select_next_item(
        replace(baseline, backlog=backlog),
        candidate_task_ids=["RIG-0004.5"],
    )

    assert result.selected is None
    assert result.excluded[0].task_id == "RIG-0004.5"
    assert "dependency_not_verified" in result.excluded[0].reason


def test_parent_package_is_excluded(baseline):
    result = select_next_item(baseline, candidate_task_ids=["RIG-0004"])

    assert result.selected is None
    assert result.excluded == () or result.excluded[0].reason == "parent_or_non_leaf"
    assert any(item.reason == "parent_or_non_leaf" for item in result.excluded)


def test_verified_dependency_evidence_is_not_evaluated_during_selection(baseline):
    backlog = deepcopy(baseline.backlog)
    _backlog_task(backlog, "RIG-0004.5")["status"] = "ready"

    def unexpected(*_args, **_kwargs):
        raise AssertionError("selection must not read dependency evidence")

    result = select_next_item(
        replace(baseline, backlog=backlog),
        candidate_task_ids=["RIG-0004.5"],
        evidence_check=unexpected,
    )

    assert result.selected is not None
    assert result.selected["id"] == "RIG-0004.5"


def test_current_ready_leaf_is_selected_without_mutation(baseline):
    backlog = deepcopy(baseline.backlog)
    _backlog_task(backlog, "RIG-0004.5")["status"] = "ready"
    baseline = replace(baseline, backlog=backlog)
    original = deepcopy(baseline.backlog)

    # This test exercises ordering and mutation behavior; dependency evidence
    # freshness is covered independently above and is supplied as current here.
    result = select_next_item(baseline, evidence_check=lambda _item, _root: True)

    assert result.reason_code == "selected"
    assert result.selected["id"] == "RIG-0004.5"
    assert baseline.backlog == original


def test_generic_milestone_planner_selects_actual_ready_work_in_dependency_order(baseline):
    backlog = deepcopy(baseline.backlog)
    closure = next(m for m in baseline.milestones["items"] if m["id"] == "MS-0.1.1-ADAM")["dependency_closure_refs"]
    for task_id in closure:
        try:
            task = _backlog_task(backlog, task_id)
        except AssertionError:
            continue
        if not task.get("subtasks") and task.get("type") == "implementation":
            task["status"] = "verified"
    dependency = _backlog_task(backlog, "RIG-0004.4")
    dependent = _backlog_task(backlog, "RIG-0004.5")
    dependency.update(status="ready", dispatchable=True, priority="P0")
    dependent.update(status="ready", dispatchable=True, priority="P1")

    result = plan_milestone(
        replace(baseline, backlog=backlog), "MS-0.1.1-ADAM",
        authorized=True, evidence_check=lambda *_: True,
        permission_check=lambda *_: True,
    )

    assert result.reason_code == "selected"
    assert result.selected["id"] == "RIG-0004.4"


def test_generic_milestone_planner_distinguishes_authorization_and_support(baseline):
    assert plan_milestone(baseline, "MS-0.1.1-ADAM").reason_code == "missing_authorization"
    assert plan_milestone(baseline, "MS-DOES-NOT-EXIST", authorized=True).reason_code == "unsupported_milestone"


def test_generic_milestone_planner_classifies_blocked_and_proposed_work(baseline):
    backlog = deepcopy(baseline.backlog)
    closure = next(m for m in baseline.milestones["items"] if m["id"] == "MS-0.1.1-ADAM")["dependency_closure_refs"]
    for task_id in closure:
        try:
            task = _backlog_task(backlog, task_id)
        except AssertionError:
            continue
        if not task.get("subtasks") and task.get("type") == "implementation":
            task["status"] = "verified"
    dependency = _backlog_task(backlog, "RIG-0004.4")
    dependent = _backlog_task(backlog, "RIG-0004.5")
    dependency["status"] = "active"
    dependent.update(status="ready", dispatchable=True)
    blocked = plan_milestone(
        replace(baseline, backlog=backlog), "MS-0.1.1-ADAM",
        authorized=True, evidence_check=lambda task, _root: task.get("id") != "RIG-0004.4",
        permission_check=lambda *_: True,
    )
    assert blocked.reason_code == "blocked"

    dependency["status"] = "verified"
    dependent["status"] = "proposed"
    proposed = plan_milestone(
        replace(baseline, backlog=backlog), "MS-0.1.1-ADAM",
        authorized=True, evidence_check=lambda *_: True,
        permission_check=lambda *_: True,
    )
    assert proposed.reason_code == "proposed"


def test_proposed_assurance_milestone_is_assessable_but_not_completed(baseline):
    milestones = deepcopy(baseline.milestones)
    next(item for item in milestones["items"] if item["id"] == "MS-0.1.1-ASSURE")["status"] = "proposed"
    baseline = replace(baseline, milestones=milestones)
    result = plan_milestone(baseline, "MS-0.1.1-ASSURE", authorized=True)
    summary = delivery_status_summary(baseline, evidence_check=lambda *_: True)
    assure = next(item for item in summary["milestones"] if item["id"] == "MS-0.1.1-ASSURE")

    assert result.reason_code == "proposed"
    assert summary["status"] == "current"
    assert assure["delivery_status"] == "proposed"
    assert assure["accepted"] is False


def test_delivery_counts_all_leaves_by_authoritative_lifecycle(baseline):
    from engine.backlog import flatten_items

    def unexpected(*_args, **_kwargs):
        raise AssertionError("lifecycle projection must not read evidence")

    summary = delivery_status_summary(baseline, evidence_check=unexpected)
    leaves = [task for task in flatten_items(baseline.backlog) if not task.get("subtasks")]

    assert summary["overall"]["total"] == len(leaves)
    assert summary["implementation_overall"]["total"] == sum(task.get("type") == "implementation" for task in leaves)
    assert summary["overall"]["verified"] == sum(task["status"] == "verified" for task in leaves)
    assert summary["overall"]["stale"] == 0
    assert summary["overall"]["blocked"] == sum(task["status"] == "blocked" for task in leaves)
    for counts, scope in (
        (summary["overall"], leaves),
        (summary["implementation_overall"], [t for t in leaves if t.get("type") == "implementation"]),
    ):
        assert counts.get("cancelled", 0) == sum(t["status"] == "cancelled" for t in scope)
        assert counts["blocked"] == sum(t["status"] == "blocked" for t in scope)
        assert counts["total"] == sum(value for key, value in counts.items() if key != "total")


def test_milestone_plan_preserves_mixed_lifecycle_counts_and_reasons(baseline):
    from engine.delivery import format_read_only_plan

    backlog = deepcopy(baseline.backlog)
    states = {
        "RIG-0007.13": "verified", "RIG-0005.23": "blocked",
        "RIG-0004.14": "active", "RIG-0001.45": "ready",
        "RIG-0007.14": "proposed",
        "RIG-0007.15": "proposed", "RIG-0004.15": "proposed",
        "RIG-0004.16": "proposed", "RIG-0017.4": "proposed",
    }
    for task_id, state in states.items():
        _backlog_task(backlog, task_id)["status"] = state
    milestone_id = "MS-0.1.1-ASSURE"
    result = plan_milestone(
        replace(baseline, backlog=backlog), milestone_id,
        authorized=True, evidence_check=lambda *_: False,
    )
    plan = format_read_only_plan({
        "status": result.reason_code, "counts": result.counts,
        "exclusions": [vars(item) for item in result.excluded],
    }, milestone_id=milestone_id)

    assert plan["status"] == "blocked"
    assert plan["preflight"]["milestone_id"] == milestone_id
    assert plan["counts"] == {
        "total": 9, "verified": 1, "proposed": 5, "ready": 1, "active": 1,
        "blocked": 1, "stale": 0, "done": 0,
    }
    reasons = {item["task_id"]: item["reason"] for item in plan["exclusions"]}
    assert reasons["RIG-0007.13"] == "verified"
    assert reasons["RIG-0007.14"] == "proposed"
    assert reasons["RIG-0005.23"] == "blocked"
    assert reasons["RIG-0004.14"] == "active"
    assert reasons["RIG-0001.45"] == "not_dispatchable"


def test_delivery_status_does_not_read_current_source_or_evidence(baseline, monkeypatch):
    import engine.delivery as module

    monkeypatch.setattr(module, "evidence_is_current", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("delivery projection must not validate evidence")
    ))

    result = delivery_status_summary(baseline)

    assert result["status"] == "current"


def test_david_tool_selects_authorized_milestone_and_traces_zero_ai(monkeypatch):
    from types import SimpleNamespace
    import tools.delivery.select_next as tool_module

    baseline = SimpleNamespace(milestones={"items": [{"id": "MS-0.1.1-ADAM", "dependency_closure_refs": ["RIG-0005.15"]}]})
    task = {"id": "RIG-0005.15", "milestone_ref": "MS-0.1.1", "dependencies": ["RIG-0005.8"]}
    monkeypatch.setattr(tool_module, "load_planning_baseline", lambda _root: baseline)
    monkeypatch.setattr(tool_module, "plan_milestone", lambda _baseline, _milestone, **kwargs: SimpleNamespace(
        selected=task, reason_code="selected", excluded=(), counts={}
    ))
    scopes = {
        "backlog.read": {"resource": "backlog", "workspace_id": "rig-build"},
        "delivery.plan": {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
    }
    result = tool_module.run({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"}, {"_trusted_permission_scopes": scopes})

    assert result["status"] == "selected"
    assert result["selected"]["milestone_ref"] == "MS-0.1.1"
    assert result["trace"] == {
        "agent_id": "delivery", "display_name": "David", "tool_id": "delivery.select_next",
        "ai_invocations": 0, "repository_mutations": 0,
    }
    assert result["error"] is None


def test_david_tool_returns_no_work_with_exclusions(monkeypatch):
    from types import SimpleNamespace
    import tools.delivery.select_next as tool_module

    monkeypatch.setattr(tool_module, "load_planning_baseline", lambda _root: SimpleNamespace(
        milestones={"items": [{"id": "MS-0.1.1-ADAM", "dependency_closure_refs": ["RIG-0001"]}]}
    ))
    monkeypatch.setattr(tool_module, "plan_milestone", lambda *args, **kwargs: SimpleNamespace(
        selected=None, reason_code="no_eligible_task", counts={}, excluded=(SimpleNamespace(task_id="RIG-0001", reason="parent_or_non_leaf"),)
    ))

    scopes = {
        "backlog.read": {"resource": "backlog", "workspace_id": "rig-build"},
        "delivery.plan": {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
    }
    result = tool_module.run({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"}, {"_trusted_permission_scopes": scopes})

    assert result["status"] == "no_work"
    assert result["selected"] is None
    assert result["exclusions"] == [{"task_id": "RIG-0001", "reason": "parent_or_non_leaf"}]


def test_david_tool_reports_missing_milestone_authorization():
    import tools.delivery.select_next as tool_module

    result = tool_module.run({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"}, {})

    assert result["status"] == "missing_authorization"
    assert result["error"]["code"] == "missing_authorization"


def test_delivery_agent_resolves_only_verified_read_only_skill():
    agent = json.loads((ROOT / "agents/delivery.json").read_text())

    result = resolve_agent_skill_subset(agent, ROOT)

    assert result.status == "resolved"
    resolved = {skill["id"]: skill for skill in result.skills}
    resolved_ids = set(resolved)
    historical_skills = {"delivery.manage_backlog", "delivery.plan_self", "delivery.prepare_worktree"}
    activation_inventory = {
        "delivery.plan_session", "delivery.refine_source", "delivery.activate_story",
        "delivery.prepare_interpreter", "delivery.reconcile_story", "delivery.validate_traceability", "delivery.decompose", "delivery.record_proposals", "delivery.manage_plan", "delivery.resolve_dependencies", "delivery.assess_progress", "delivery.refine_readiness", "delivery.plan_source",
    }
    common_read_only_skills = {
        "common.read_artefact", "common.compare_artefacts", "common.validate_contract",
        "common.retrieve_context", "common.retrieve_knowledge",
    }
    assert historical_skills <= resolved_ids
    assert resolved_ids - historical_skills == activation_inventory | common_read_only_skills | {"common.consult"}
    assert [b["tool"]["id"] for b in resolved["common.consult"]["bindings"]] == ["ai.interpret"]
    assert "common.persist_artefact" not in resolved_ids
    assert [binding["tool"]["id"] for binding in resolved["delivery.prepare_worktree"]["bindings"]] == ["git.worktree"]
    assert [binding["tool"]["id"] for binding in resolved["delivery.manage_backlog"]["bindings"]] == ["delivery.select_next"]
    assert [binding["tool"]["id"] for binding in resolved["delivery.plan_self"]["bindings"]] == ["delivery.select_next_self"]


def _traceability_documents(*, status="verified", test_refs=None, cases=None):
    task = {
        "id": "RIG-9000.1", "title": "Traceable task", "status": status,
        "requirement_refs": ["REQ-9000"], "acceptance_criteria_refs": ["AC-RIG-9000.1"],
        "test_refs": ["TST-RIG-9000.1"] if test_refs is None else test_refs,
    }
    return (
        {"items": [task], "restoration_records": [{"id": "CR-900", "status": "outstanding"}]},
        {"items": [{"id": "REQ-9000", "backlog_refs": ["RIG-9000.1"]}]},
        {"items": [{"id": "AC-RIG-9000.1", "backlog_ref": "RIG-9000.1"}]},
        {"items": [{"id": "TST-RIG-9000.1", "backlog_ref": "RIG-9000.1",
                     "acceptance_criteria_ref": "AC-RIG-9000.1",
                     "cases": cases if cases is not None else [{"id": "TST-RIG-9000.1-01", "pytest_node_id": "tests.test_example::test_case"}]}]},
    )


def test_traceability_reports_missing_test_mapping_and_requirement_without_leaf():
    backlog, requirements, criteria, tests = _traceability_documents(test_refs=[])
    requirements["items"].append({"id": "REQ-9001", "backlog_refs": []})

    report = audit_traceability(backlog, requirements, criteria, tests)

    categories = {gap["category"] for gap in report["gaps"]}
    assert "missing_test_mapping" in categories
    assert "requirement_without_leaf" in categories
    assert report["lifecycle_mutations"] == 0


def test_traceability_distinguishes_missing_automated_coverage_from_external_gate():
    backlog, requirements, criteria, tests = _traceability_documents(cases=[
        {"id": "TST-RIG-9000.1-01", "pytest_node_id": "tests.test_example::test_missing"},
        {"id": "TST-RIG-9000.1-02", "execution_kind": "external"},
    ])

    report = audit_traceability(backlog, requirements, criteria, tests)

    categories = [gap["category"] for gap in report["gaps"]]
    assert "missing_automated_coverage" in categories
    assert "manual_or_external_gate" in categories
    assert "not_verified" in categories


def test_traceability_keeps_proposed_ideas_unapproved_and_reports_restoration_debt():
    backlog, requirements, criteria, tests = _traceability_documents(status="proposed")
    before = json.loads(json.dumps(backlog))

    report = audit_traceability(backlog, requirements, criteria, tests)

    assert report["proposed_items"] == ["RIG-9000.1"]
    assert report["outstanding_restoration_refs"] == ["CR-900"]
    assert backlog == before


def test_traceability_accepts_exact_passing_current_baseline(tmp_path):
    from hashlib import sha256

    source = tmp_path / "source.py"
    source.write_text("pass\n")
    backlog, requirements, criteria, tests = _traceability_documents()
    digest = sha256(source.read_bytes()).hexdigest()
    baseline = {
        "verification_status": "passed",
        "source_fingerprint": {"files": {"source.py": digest}, "digest": sha256(json.dumps({"source.py": digest}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()},
        "execution": {"failed": 0, "passed": 1, "test_count": 1, "skipped": 0},
        "executed_tests": [{"id": "tests.test_example::test_case", "outcome": "passed"}],
        "coverage": {"acceptance_criteria": [{
            "test_case_ref": "TST-RIG-9000.1-01", "test_spec_ref": "TST-RIG-9000.1",
            "executed_test_id": "tests.test_example::test_case", "outcome": "passed",
        }]},
    }

    report = audit_traceability(backlog, requirements, criteria, tests,
                                regression_baseline=baseline, repo_root=tmp_path,
                                evidence_check=lambda _item, _root: True)

    assert report["baseline_status"] == "current_passed"
    assert report["status"] == "complete"

    baseline["source_fingerprint"]["digest"] = "0" * 64
    stale = audit_traceability(backlog, requirements, criteria, tests,
                               regression_baseline=baseline, repo_root=tmp_path,
                               evidence_check=lambda _item, _root: True)
    assert stale["baseline_status"] == "unavailable_or_stale"
