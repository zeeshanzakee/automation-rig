"""Trusted read-only selector for David's SELF development milestone."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from engine.delivery import select_next_item
from engine.backlog import flatten_items
from engine.planning import load_planning_baseline
from engine.registry import ROOT


def _trace() -> dict[str, Any]:
    return {
        "agent_id": "delivery",
        "display_name": "David",
        "tool_id": "delivery.select_next_self",
        "ai_invocations": 0,
        "repository_mutations": 0,
    }


def _showcase_candidate(baseline: object, milestone: Mapping[str, Any]) -> str | None:
    """Select a separately allocated showcase task, never grant execution authority.

    The canonical milestone membership stays unchanged. Only after all other
    SELF leaves are verified may an explicitly allocated ready leaf be considered.
    An absent, malformed or inconsistent allocation fails closed to no work.
    """
    tasks = {item["id"]: item for item in flatten_items(baseline.backlog)}
    closure = milestone.get("dependency_closure_refs", [])
    showcase = tasks.get("RIG-0020.3")
    if not isinstance(closure, list) or "RIG-0020.3" not in closure or not isinstance(showcase, Mapping):
        return None
    if showcase.get("status") != "proposed":
        return None
    if any(task_id not in tasks or (not tasks[task_id].get("subtasks") and tasks[task_id].get("status") != "verified")
           for task_id in closure if task_id != "RIG-0020.3"):
        return None
    preparation = showcase.get("authorised_preparation")
    if not isinstance(preparation, Mapping) or preparation.get("execution_authorised") is not False:
        return None
    allocation = preparation.get("selection_allocation")
    if not isinstance(allocation, Mapping) or allocation.get("status") != "operator_approved_selection_only":
        return None
    task_id = allocation.get("task_id")
    if not isinstance(task_id, str) or task_id in closure or task_id != preparation.get("candidate_task_id"):
        return None
    task = tasks.get(task_id)
    if not isinstance(task, Mapping) or task.get("status") != "ready" or task.get("subtasks"):
        return None
    if (allocation.get("milestone_id") != task.get("milestone_ref")
            or task.get("milestone_ref") != preparation.get("candidate_target_milestone_retained")
            or allocation.get("edit_scope") != task.get("files_to_modify")
            or not isinstance(allocation.get("approval_ref"), str) or not allocation["approval_ref"]):
        return None
    return task_id


def run(payload: object, context: object) -> dict[str, Any]:
    """Prefer SELF closure; consider a separately allocated showcase leaf only after it is otherwise complete."""
    del context
    if not isinstance(payload, Mapping) or payload.get("workspace_id") != "rig-build" or payload.get("milestone_id") != "MS-0.1.1-SELF":
        return {
            "status": "rejected", "selected": None, "exclusions": [],
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "invalid_selection_scope"},
        }
    root = Path(ROOT).resolve()
    try:
        baseline = load_planning_baseline(root)
    except (OSError, ValueError):
        return {
            "status": "rejected", "selected": None, "exclusions": [],
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "planning_baseline_unavailable"},
        }
    milestone = next((item for item in baseline.milestones.get("items", []) if item.get("id") == payload["milestone_id"]), None)
    if milestone is None:
        return {
            "status": "rejected", "selected": None, "exclusions": [],
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "milestone_not_found"},
        }
    result = select_next_item(baseline, candidate_task_ids=milestone.get("dependency_closure_refs", []), repo_root=root)
    if result.selected is None and result.reason_code == "no_eligible_task":
        allocated = _showcase_candidate(baseline, milestone)
        if allocated is not None:
            result = select_next_item(baseline, candidate_task_ids=[allocated], repo_root=root)
    selected = result.selected
    exclusions = [{"task_id": item.task_id, "reason": item.reason} for item in result.excluded]
    if selected is None and result.reason_code != "no_eligible_task":
        return {
            "status": "rejected", "selected": None, "exclusions": exclusions,
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": result.reason_code},
        }
    return {
        "status": "selected" if selected else "no_work",
        "selected": selected,
        "exclusions": exclusions,
        "dependency_requirements": selected.get("dependencies", []) if selected else [],
        "trace": _trace(),
        "error": None,
    }
