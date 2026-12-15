"""Trusted read-only planner for an explicitly authorized milestone."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from engine.delivery import plan_milestone
from engine.planning import load_planning_baseline
from engine.permissions import PermissionDecision
from engine.registry import ROOT


def _trace() -> dict[str, Any]:
    return {
        "agent_id": "delivery",
        "display_name": "David",
        "tool_id": "delivery.select_next",
        "ai_invocations": 0,
        "repository_mutations": 0,
    }


def run(payload: object, context: object) -> dict[str, Any]:
    """Plan only after dispatcher verified exact backlog and milestone scopes."""
    if not isinstance(payload, Mapping) or payload.get("workspace_id") != "rig-build" or not isinstance(payload.get("milestone_id"), str):
        return {
            "status": "rejected", "selected": None, "exclusions": [], "counts": {},
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "invalid_selection_scope"},
        }
    milestone_id = payload["milestone_id"]
    scopes = context.get("_trusted_permission_scopes") if isinstance(context, Mapping) else None
    expected_scopes = {
        "backlog.read": {"resource": "backlog", "workspace_id": "rig-build"},
        "delivery.plan": {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": milestone_id},
    }
    if "source_root" in payload:
        for scope in expected_scopes.values():
            scope["source_root"] = payload["source_root"]
    if not isinstance(scopes, Mapping) or any(scopes.get(key) != value for key, value in expected_scopes.items()):
        return {
            "status": "missing_authorization", "selected": None, "exclusions": [], "counts": {},
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "missing_authorization"},
        }
    root = Path(payload.get("source_root", ROOT)).resolve()
    try:
        baseline = load_planning_baseline(root)
    except (OSError, ValueError):
        return {
            "status": "rejected", "selected": None, "exclusions": [], "counts": {},
            "dependency_requirements": [], "trace": _trace(),
            "error": {"code": "planning_baseline_unavailable"},
        }
    trusted_check = context.get("_trusted_permission_check")

    def task_permission_check(permission: str, task: object) -> bool:
        if not callable(trusted_check) or not isinstance(task, Mapping):
            return False
        task_id = task.get("id")
        if not isinstance(task_id, str):
            return False
        decision = trusted_check(permission, {
            "resource": "task", "workspace_id": "rig-build",
            "task_id": task_id, "milestone_id": milestone_id,
        })
        return isinstance(decision, PermissionDecision) and decision.allowed and decision.reason_code == "allowed"

    result = plan_milestone(
        baseline, milestone_id, authorized=True, repo_root=root,
        permission_check=task_permission_check,
        candidate_task_ids=payload.get("candidate_task_ids"),
    )
    selected = result.selected
    exclusions = [{"task_id": item.task_id, "reason": item.reason} for item in result.excluded]
    statuses = {
        "no_eligible_task": "no_work",
        "missing_authorization": "missing_authorization",
        "unsupported_milestone": "unsupported_milestone",
        "planning_baseline_invalid": "rejected",
    }
    status = "selected" if selected else statuses.get(
        result.reason_code, result.reason_code if result.reason_code in {"blocked", "proposed"} else "rejected",
    )
    return {
        "status": status,
        "selected": selected,
        "exclusions": exclusions,
        "counts": result.counts or {},
        "dependency_requirements": selected.get("dependencies", []) if selected else [],
        "trace": _trace(),
        "error": None if selected or status in {"no_work", "blocked", "proposed"} else {"code": result.reason_code},
    }
