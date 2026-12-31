"""Patch 32 owner decisions, denial tests and local integration checks."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from engine.backlog import (aggregate_parent_status, dependency_is_satisfied, flatten_items,
                            task_is_eligible, validate_backlog)
from engine.planning import load_planning_baseline, validate_planning_baseline, evaluate_definition_of_ready
from engine.registry import ROOT


def canonical():
    baseline = load_planning_baseline(ROOT)
    return baseline, {t['id']: t for t in flatten_items(baseline.backlog)}


def test_missing_mandatory_owner_blocks():
    from engine.workflow import validate_workflow
    flow = dict(id="probe", version="1.0.0", steps=[dict(
        id="test", depends_on=[], skill={"id": "common.validate_contract", "version": "1.0.0"},
        agent_id="absent", input_mapping={}, output_mapping={})])
    result = validate_workflow(flow)
    assert result.status == "blocked" and result.error["code"] == "skill_owner_unavailable"


def test_terminal_cancelled_is_neither_delivery_nor_execution():
    from engine.commissioning_audit import inspect_checkout
    from engine.backlog import _LEAF_TRANSITIONS
    base, tasks = canonical()
    assert not validate_planning_baseline(base, ROOT)
    assert not _LEAF_TRANSITIONS.get("cancelled") and not any(
        "cancelled" in options for options in _LEAF_TRANSITIONS.values())
    cancelled = {"RIG-0007.7", "RIG-0007.8"}
    assert cancelled.isdisjoint(row["id"] for row in inspect_checkout(ROOT)["items"])
    for m in base.milestones["items"]:
        assert cancelled.isdisjoint(m["dependency_closure_refs"])
        assert cancelled.isdisjoint(m["backlog_refs"])
        assert not {"AC-"+sid for sid in cancelled}.intersection(m["exit_criteria"])
    for sid in cancelled:
        task = tasks[sid]
        assert task["status"] == "cancelled" and task["dispatchable"] is False
        assert not dependency_is_satisfied(task) and not task_is_eligible(base.backlog, sid)
        task["dispatchable"] = True
        assert validate_backlog(base.backlog)
        task["dispatchable"] = False
    assert aggregate_parent_status(dict(subtasks=[tasks["RIG-0007.8"], {"status":"verified"}])) == "done"
    assert aggregate_parent_status(dict(subtasks=[tasks["RIG-0007.8"]])) != "done"
    tasks["RIG-0024.3"]["dependencies"].append("RIG-0007.8")
    assert "cancelled_dependency" in {i.code for i in validate_backlog(base.backlog)}


def test_recognition_is_independent_of_predecessor_status():
    from engine.refinement import _check_eligible
    base, tasks = canonical()
    task = tasks["RIG-0005.27"]
    assert tasks["RIG-0005.25"]["status"] == "proposed"
    assert not task_is_eligible(base.backlog, task["id"])
    assert _check_eligible(ROOT, base.backlog, task) is None
    with pytest.raises(ValueError):
        _check_eligible(ROOT, base.backlog, tasks["RIG-0007.7"])


def test_duplicate_links_fail_closed_before_provider():
    from engine.session_prepare import check_test_mappings
    from engine.self_build import build_coding_context
    base, tasks = canonical()
    item = tasks["RIG-0002.6"]
    item["test_refs"] *= 2
    assert {e.code for e in validate_planning_baseline(base)} >= {"duplicate_or_invalid_test_ref"}
    assert not evaluate_definition_of_ready(base, item['id']).dor_passed
    with pytest.raises(ValueError, match="duplicate"):
        check_test_mappings(base, item)
    with pytest.raises(ValueError, match="duplicate"):
        build_coding_context(item, base, [], [], ROOT, "a"*40, {})


def test_preflight_rejects_both_directions_of_overlap(tmp_path, monkeypatch):
    from engine.candidate_isolation import check_protected_roots
    monkeypatch.setenv("HOME",str(tmp_path))
    stable, state, candidate, auth = [tmp_path/n for n in ("rig", "state", "candidate", "auth")]
    assert stable in check_protected_roots(stable, [state], candidate=candidate, authentication_home=auth)
    for c in (stable, state/"inner", tmp_path, auth/"inner", tmp_path/".ssh"):
        with pytest.raises(ValueError, match="candidate_isolation_scope_invalid"):
            check_protected_roots(stable,[state], candidate=c, authentication_home=auth)
    for a in (state, tmp_path, stable/"auth", tmp_path/".codex"):
        with pytest.raises(ValueError, match="candidate_authentication_scope_invalid"):
            check_protected_roots(stable,[state], candidate=candidate, authentication_home=a)


def test_inventory_pin_cannot_be_substituted(monkeypatch):
    from engine.acceptance_run import approved_inventory
    monkeypatch.delenv("RIG_APPROVED_INVENTORY", raising=False)
    approved = approved_inventory(ROOT)
    assert len(approved) == 64
    monkeypatch.setenv("RIG_APPROVED_INVENTORY","1"*64)
    with pytest.raises(ValueError, match="wrong_inventory"):
        approved_inventory(ROOT)


def test_changeset_includes_committed_deletes_and_staged_paths(tmp_path):
    from engine.regression_impact import changed_paths
    def git(*args):
        subprocess.run(["git","-c","user.name=Test","-c","user.email=test@example.invalid",*args],
                       cwd=tmp_path, check=True, capture_output=True)
    git("init")
    (tmp_path/"old").write_text("a")
    git("add",".")
    git("commit","-m","initial")
    assert changed_paths(tmp_path)["paths"] == ["old"]
    git("mv","old","new")
    assert changed_paths(tmp_path)["basis"] == "index"
    git("commit","-m","change")
    assert changed_paths(tmp_path)["basis"] == "first_parent"
    assert changed_paths(tmp_path)["paths"] == ["new","old"]


def test_weekly_launchd_catchup_and_independent_trace(tmp_path, monkeypatch):
    import plistlib
    from datetime import datetime
    from engine.weekly_audit import launch_spec
    from engine.engineering_review import weekly
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve()/"state"))
    zone = "Australia/Melbourne"
    spec = launch_spec(ROOT, Path("/venv/bin/python"), zone)
    assert plistlib.loads(plistlib.dumps(spec))["ProgramArguments"][-3:] == ["tick", "--zone", zone]
    assert spec["RunAtLoad"] and spec["StartInterval"] == 3600
    def tick(when):
        return weekly(ROOT, "rig-build", zone=zone, now=datetime.fromisoformat(when))
    start = tick("2026-09-27T15:10:00+00:00")
    assert start["created_weeks"] == ["2026-09-28"]
    after = tick("2026-10-11T13:05:00+00:00")
    assert after["created_weeks"] == ["2026-10-05", "2026-10-12"]
    assert not tick("2026-10-11T14:15:00+00:00")["created_weeks"]
    checkpoint = after["current"]["checkpoint"]
    assert checkpoint["tests_executed"] is False and checkpoint["cases"]["declared_in_inventory"]
    assert all("RIG-0007.7" not in ids for ids in checkpoint["review"].values())


def test_criteria_only_review_survives_replanning_without_acceptance_or_refresh():
    from engine.quality_commission import story_review
    _, tasks = canonical()
    task = tasks["RIG-0005.27"]
    draft = story_review(task)
    sheet = draft["worksheet"]
    assert len(draft["open_criteria"]) == len(task["acceptance_criteria"])
    for row in sheet["judgments"]:
        row.update(verdict="passed", evidence=["private/evidence.xml"], rationale="Observed required behavior")
    reviewed = story_review(task,sheet)
    assert reviewed == story_review(task | {"dependencies":["unstarted"], "status":"blocked"}, sheet)
    assert not reviewed["open_criteria"] and not reviewed["acceptance_issued"]
    sheet["judgments"][0]["evidence"] = []
    with pytest.raises(ValueError,match="evidence_required"):
        story_review(task,sheet)
    with pytest.raises(ValueError,match="exact_story"):
        story_review(task,sheet | {"judgments":sheet["judgments"][1:]})
    with pytest.raises(ValueError):
        story_review(tasks["RIG-0007.8"])


def test_runtime_ledger_is_finite_bound_and_rechecked(tmp_path):
    from engine.state import CoordinationError, ExecutionStateStore
    from engine.workflow import execute_workflow
    db = tmp_path/"run.db"
    store = ExecutionStateStore(db)
    for operation in ("*", "delete", "administration"):
        with pytest.raises(CoordinationError):
            store.preflight_ledger(operation)
    first = store.begin_execution("one", {"task":"one"}, {})
    assert first == store.begin_execution("one", {"task":"one"}, {})
    store.database = tmp_path/"unapproved"
    outcome = execute_workflow({},permission_check=None,state_store=store,
                               idempotency_key="one",max_attempts=1,time_limit_seconds=5)
    assert outcome["status"] == "blocked" and outcome["error"]["code"] == "runtime_ledger_denied"
    assert not store.database.exists()
    store.database = db
    alias = tmp_path/"alias"
    alias.symlink_to(db)
    with pytest.raises(CoordinationError):
        ExecutionStateStore(alias)
    (tmp_path/"run.db-wal").symlink_to(tmp_path/"unapproved")
    with pytest.raises(CoordinationError):
        store.preflight_ledger("checkpoint")
    assert not (tmp_path/"unapproved").exists()
