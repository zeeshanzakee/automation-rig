"""Deterministic, read-only next-item selection for David's planning flow."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping

from engine.backlog import evidence_is_current, flatten_items
from engine.planning import (
    PlanningBaseline,
    ReadinessResult,
    derive_milestone_closures,
    evaluate_definition_of_ready,
    validate_planning_baseline,
)

ROOT = Path(__file__).resolve().parents[1]
_PRIORITY = re.compile(r"^P([0-9]+)$")


@dataclass(frozen=True)
class ExcludedCandidate:
    task_id: str
    reason: str


@dataclass(frozen=True)
class SelectionResult:
    selected: dict[str, Any] | None
    reason_code: str
    excluded: tuple[ExcludedCandidate, ...] = ()
    counts: Mapping[str, int] | None = None


def audit_traceability(
    backlog: Mapping[str, Any],
    requirements: Mapping[str, Any],
    acceptance_criteria: Mapping[str, Any],
    test_specifications: Mapping[str, Any],
    *,
    regression_baseline: Mapping[str, Any] | None = None,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] = evidence_is_current,
) -> dict[str, Any]:
    """Project exact backlog traceability gaps without changing lifecycle state.

    Missing links, absent automated execution, and manual/external gates are
    reported separately. A baseline contributes coverage only when it passed
    and its recorded source files still match the current repository.
    """
    documents = (backlog, requirements, acceptance_criteria, test_specifications)
    if any(not isinstance(document, Mapping) for document in documents):
        raise ValueError("traceability_documents_invalid")
    tasks = {item["id"]: item for item in flatten_items(dict(backlog)) if isinstance(item.get("id"), str)}
    requirement_items = requirements.get("items")
    criterion_items = acceptance_criteria.get("items")
    test_items = test_specifications.get("items")
    if not all(isinstance(items, list) for items in (requirement_items, criterion_items, test_items)):
        raise ValueError("traceability_items_invalid")
    requirement_map = {item.get("id"): item for item in requirement_items if isinstance(item, Mapping) and isinstance(item.get("id"), str)}
    criterion_map = {item.get("id"): item for item in criterion_items if isinstance(item, Mapping) and isinstance(item.get("id"), str)}
    test_map = {item.get("id"): item for item in test_items if isinstance(item, Mapping) and isinstance(item.get("id"), str)}

    gaps: list[dict[str, str]] = []

    def add(category: str, reference: str, related: str, detail: str) -> None:
        gaps.append({"category": category, "reference": reference, "related_reference": related, "detail": detail})

    for requirement_id, requirement in requirement_map.items():
        leaves = [tasks.get(reference) for reference in requirement.get("backlog_refs", []) if isinstance(reference, str)]
        leaves = [item for item in leaves if isinstance(item, Mapping) and not item.get("subtasks")]
        if not leaves:
            add("requirement_without_leaf", requirement_id, "", "Requirement has no linked implementation leaf.")
        for task in leaves:
            if requirement_id not in task.get("requirement_refs", []):
                add("backlog_link_mismatch", requirement_id, str(task.get("id", "")), "Requirement link is not reciprocal.")

    baseline_valid = False
    executed: dict[str, str] = {}
    coverage: dict[str, Mapping[str, Any]] = {}
    if isinstance(regression_baseline, Mapping) and regression_baseline.get("verification_status") == "passed":
        source = regression_baseline.get("source_fingerprint")
        files = source.get("files") if isinstance(source, Mapping) else None
        if isinstance(files, Mapping) and files:
            baseline_valid = True
            try:
                recorded_digest = hashlib.sha256(
                    json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
            except (TypeError, ValueError):
                recorded_digest = None
            if source.get("digest") != recorded_digest:
                baseline_valid = False
            root = Path(repo_root).resolve()
            for relative, expected in files.items():
                if relative == "rig-build/backlog.json":
                    continue
                candidate = root / str(relative)
                try:
                    candidate.resolve(strict=True).relative_to(root)
                    actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
                except (OSError, ValueError, RuntimeError):
                    baseline_valid = False
                    break
                if actual != expected:
                    baseline_valid = False
                    break
        execution = regression_baseline.get("execution")
        tests = regression_baseline.get("executed_tests")
        if not isinstance(execution, Mapping) or not isinstance(tests, list):
            baseline_valid = False
        else:
            executed = {item.get("id"): item.get("outcome") for item in tests if isinstance(item, Mapping) and isinstance(item.get("id"), str)}
            if (execution.get("failed") != 0 or execution.get("skipped", 0) != 0
                    or execution.get("test_count") != len(executed)
                    or execution.get("passed") != len(executed) or not executed
                    or any(value != "passed" for value in executed.values())):
                baseline_valid = False
        rows = regression_baseline.get("coverage", {}).get("acceptance_criteria", []) if isinstance(regression_baseline.get("coverage"), Mapping) else []
        if isinstance(rows, list):
            coverage = {row.get("test_case_ref"): row for row in rows if isinstance(row, Mapping) and isinstance(row.get("test_case_ref"), str)}

    for task_id, task in tasks.items():
        if task.get("subtasks"):
            continue
        criterion_ids = task.get("acceptance_criteria_refs", [])
        test_ids = task.get("test_refs", [])
        for requirement_id in task.get("requirement_refs", []):
            requirement = requirement_map.get(requirement_id)
            if requirement is None:
                add("missing_requirement_mapping", task_id, str(requirement_id), "Backlog item references an unknown requirement.")
            elif task_id not in requirement.get("backlog_refs", []):
                add("backlog_link_mismatch", task_id, str(requirement_id), "Backlog-to-requirement link is not reciprocal.")
        for criterion_id in criterion_ids:
            criterion = criterion_map.get(criterion_id)
            if criterion is None or criterion.get("backlog_ref") != task_id:
                add("missing_acceptance_mapping", task_id, str(criterion_id), "Acceptance criterion is missing or points to another task.")
        if not test_ids and criterion_ids:
            add("missing_test_mapping", task_id, "", "Acceptance criteria have no linked test specification.")
        for test_id in test_ids:
            test = test_map.get(test_id)
            if test is None or test.get("backlog_ref") != task_id:
                add("missing_test_mapping", task_id, str(test_id), "Test specification is missing or points to another task.")
                continue
            criterion_id = test.get("acceptance_criteria_ref")
            if criterion_id not in criterion_ids:
                add("missing_acceptance_test_mapping", task_id, str(test_id), "Test specification does not map to a task acceptance criterion.")
            for case in test.get("cases", []):
                if not isinstance(case, Mapping) or not isinstance(case.get("id"), str):
                    add("invalid_test_case_mapping", str(test_id), task_id, "Test case has no stable identifier.")
                    continue
                case_id = case["id"]
                verification_mode = case.get("verification_mode", criterion_map.get(criterion_id, {}).get("verification_mode", "automated"))
                if case.get("execution_kind") in {"external", "manual", "independent"} or verification_mode in {"manual_external", "manual", "independent", "external"}:
                    add("manual_or_external_gate", case_id, task_id, "Criterion requires separate manual, independent, or external evidence.")
                    continue
                row = coverage.get(case_id) if baseline_valid else None
                node_id = case.get("pytest_node_id")
                if row is None or row.get("test_spec_ref") != test_id or row.get("outcome") != "passed" or executed.get(row.get("executed_test_id")) != "passed":
                    category = "missing_automated_coverage" if isinstance(node_id, str) else "missing_test_mapping"
                    add(category, case_id, task_id, "No passing current-source executed test is mapped to this case.")

        if criterion_ids and test_ids and not evidence_check(task, repo_root):
            add("not_verified", task_id, "", "Links exist, but current evidence does not verify the task.")

    restorations = backlog.get("restoration_records", [])
    outstanding_restorations = [
        item.get("id") for item in restorations
        if isinstance(item, Mapping) and item.get("status") not in {"satisfied", "not_applicable"}
    ] if isinstance(restorations, list) else []
    proposed = sorted(task_id for task_id, task in tasks.items() if task.get("status") == "proposed")
    counts: dict[str, int] = {}
    for gap in gaps:
        counts[gap["category"]] = counts.get(gap["category"], 0) + 1
    return {
        "status": "gaps_found" if gaps else "complete",
        "baseline_status": "current_passed" if baseline_valid else "unavailable_or_stale",
        "gap_counts": counts,
        "gaps": gaps,
        "proposed_items": proposed,
        "outstanding_restoration_refs": sorted(reference for reference in outstanding_restorations if isinstance(reference, str)),
        "lifecycle_mutations": 0,
    }


def format_read_only_plan(selection: Mapping[str, Any], *, milestone_id: str) -> dict[str, Any]:
    """Render David's registered selector result as a stable, non-mutating plan."""
    status = selection.get("status")
    selected = selection.get("selected")
    context = {"workspace_id": "rig-build", "milestone_id": milestone_id}
    details = {"counts": selection.get("counts", {}), "exclusions": selection.get("exclusions", [])}
    if status != "selected" or not isinstance(selected, Mapping) or not isinstance(selected.get("id"), str):
        status = status if status in {"no_work", "blocked", "proposed", "unsupported_milestone", "missing_authorization"} else "rejected"
        return {
            **details,
            "status": status,
            "error": selection.get("error"),
            "selected_id": None,
            "selected": None,
            "dependency_reasons": [{"reason": "no_eligible_task_in_milestone_closure"}] if status == "no_work" else [],
            "preflight": {"status": status, "definition_of_ready": "not_applicable" if status == "no_work" else "not_passed", **context},
            "planned_workflow": {"status": "not_planned", "steps": []},
            "side_effects": {"source_writes": 0, "provider_calls": 0},
        }

    task = dict(selected)
    dependencies = task.get("dependencies")
    dependencies = dependencies if isinstance(dependencies, list) else []
    steps = task.get("implementation_steps")
    steps = steps if isinstance(steps, list) else []
    reasons = [
        {"task_id": dependency, "status": "satisfied", "reason": "verified_lifecycle_status"}
        for dependency in dependencies
        if isinstance(dependency, str)
    ]
    summary = {
        "id": task["id"],
        "title": task.get("title"),
        "status": task.get("status"),
        "dependencies": dependencies,
        "requirement_refs": task.get("requirement_refs", []),
    }
    return {
        **details,
        "status": "selected",
        "selected_id": task["id"],
        "selected": summary,
        "dependency_reasons": reasons,
        "preflight": {
            "status": "passed",
            "definition_of_ready": "passed_by_registered_selector",
            **context,
        },
        "planned_workflow": {"status": "plan_only", "steps": steps},
        "side_effects": {"source_writes": 0, "provider_calls": 0},
    }


def load_priority_groups(repo_root: str | Path = ROOT) -> tuple[str, ...]:
    """Read the approved group order from the planning baseline configuration."""
    path = Path(repo_root) / "rig-build/delivery/planning-baseline.json"
    value = json.loads(path.read_text())
    groups = value.get("priority_groups")
    if (
        not isinstance(groups, list)
        or not groups
        or any(not isinstance(group, str) or not group for group in groups)
        or len(set(groups)) != len(groups)
    ):
        raise ValueError("invalid_priority_groups")
    return tuple(groups)


def order_candidates(
    candidates: Iterable[Mapping[str, Any]],
    priority_groups: Iterable[str],
    release_sequence: Mapping[str, int],
) -> list[dict[str, Any]]:
    """Order already eligible leaves by priority, configured group, release, ID."""
    from engine.git_source_identity import priority_projection
    priorities = priority_projection.get()
    group_order = {group: index for index, group in enumerate(priority_groups)}
    ranked: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
    for candidate in candidates:
        task = dict(candidate)
        match = _PRIORITY.fullmatch(str(task.get("priority", "")))
        group = task.get("priority_group")
        release = task.get("release")
        task_id = task.get("id")
        override = priorities.get(task_id)
        if override is not None:
            proposed_match = _PRIORITY.fullmatch(override[0])
            if proposed_match is not None and override[1] in group_order:
                match, group = proposed_match, override[1]
        if match is None or group not in group_order or release not in release_sequence or not isinstance(task_id, str):
            continue
        rank = (int(match.group(1)), group_order[group], release_sequence[release], task_id)
        ranked.append((rank, task))
    return [task for _, task in sorted(ranked, key=lambda pair: pair[0])]


def plan_milestone(
    baseline: PlanningBaseline,
    milestone_id: str,
    *,
    authorized: bool = False,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] = evidence_is_current,
    permission_check: Callable[[str, object], bool] | None = None,
    candidate_task_ids: Iterable[str] | None = None,
) -> SelectionResult:
    """Select or classify work for one canonically defined, authorized milestone."""
    if not authorized:
        return SelectionResult(None, "missing_authorization")
    if not isinstance(milestone_id, str) or not milestone_id:
        return SelectionResult(None, "unsupported_milestone")
    milestone = next(
        (item for item in baseline.milestones.get("items", [])
         if isinstance(item, Mapping) and item.get("id") == milestone_id),
        None,
    )
    if milestone is None or milestone.get("status") not in {"planned", "proposed"}:
        return SelectionResult(None, "unsupported_milestone")
    issues = validate_planning_baseline(baseline, repo_root)
    if issues:
        return SelectionResult(
            None, "planning_baseline_invalid",
            tuple(ExcludedCandidate(issue.reference, issue.code) for issue in issues),
        )
    closures, closure_issues = derive_milestone_closures(baseline.backlog, baseline.milestones)
    if closure_issues:
        return SelectionResult(None, "planning_baseline_invalid")
    candidate_ids = closures.get(milestone_id, ())
    if candidate_task_ids is not None:
        allowed = set(candidate_task_ids)
        candidate_ids = tuple(task_id for task_id in candidate_ids if task_id in allowed)
    tasks = {item["id"]: item for item in flatten_items(dict(baseline.backlog))}
    counts = _delivery_counts(candidate_ids, tasks, repo_root, evidence_check)
    if milestone.get("status") == "proposed":
        exclusions = tuple(
            ExcludedCandidate(task_id, "milestone_proposed")
            for task_id in candidate_ids if tasks[task_id].get("status") == "ready"
        )
        return SelectionResult(None, "proposed", exclusions, counts)
    result = select_next_item(
        baseline,
        candidate_task_ids=candidate_ids,
        repo_root=repo_root,
        evidence_check=evidence_check,
        permission_check=permission_check,
    )
    reason = result.reason_code
    if reason == "no_eligible_task":
        if counts["blocked"] or counts["stale"] or counts["ready"] or counts["active"]:
            reason = "blocked"
        elif counts["proposed"]:
            reason = "proposed"
    return SelectionResult(result.selected, reason, result.excluded, counts)


_DELIVERY_STATES = ("verified", "proposed", "ready", "active", "blocked", "stale", "done")


def _delivery_counts(
    task_ids: Iterable[str],
    tasks: Mapping[str, Mapping[str, Any]],
    repo_root: str | Path,
    evidence_check: Callable[[object, str | Path], bool],
    *,
    implementation_only: bool = False,
) -> dict[str, int]:
    counts = {state: 0 for state in _DELIVERY_STATES}
    seen: set[str] = set()
    for task_id in task_ids:
        task = tasks.get(task_id)
        if not isinstance(task, Mapping) or task.get("subtasks") or task_id in seen:
            continue
        if implementation_only and task.get("type") != "implementation":
            continue
        seen.add(task_id)
        status = task.get("status")
        # Preserve the existing count shape for scopes without cancellations.
        # A cancelled leaf contributes to the historical total, never to blocked.
        if status == "cancelled":
            counts["cancelled"] = counts.get("cancelled", 0) + 1
        elif status in counts:
            counts[status] += 1
        else:
            counts["blocked"] += 1
    counts["total"] = len(seen)
    return counts


def delivery_status_summary(
    baseline: PlanningBaseline,
    *,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] | None = None,
) -> dict[str, Any]:
    """Derive current delivery projections without changing lifecycle records."""
    closures, closure_issues = derive_milestone_closures(baseline.backlog, baseline.milestones)
    if closure_issues or validate_planning_baseline(baseline, repo_root):
        return {"status": "invalid_baseline", "overall": {}, "milestones": [], "releases": []}
    if evidence_check is None:
        evidence_check = evidence_is_current

    tasks = {item["id"]: item for item in flatten_items(dict(baseline.backlog))}
    all_ids = [task_id for task_id, task in tasks.items() if not task.get("subtasks")]
    overall = _delivery_counts(all_ids, tasks, repo_root, evidence_check)
    milestone_rows = []
    release_milestones: dict[str, set[str]] = {}
    for milestone in baseline.milestones.get("items", []):
        milestone_id = milestone["id"]
        closure = closures[milestone_id]
        counts = _delivery_counts(closure, tasks, repo_root, evidence_check)
        if milestone.get("status") == "proposed":
            status = "proposed"
        elif counts["blocked"] or counts["stale"]:
            status = "blocked"
        elif counts["total"] and counts["verified"] == counts["total"]:
            status = "ready_for_review"
        elif counts["ready"] or counts["active"] or counts["verified"]:
            status = "in_progress"
        else:
            status = "not_started"
        from engine.backlog import milestone_is_accepted
        accepted = milestone_is_accepted(repo_root, milestone_id, baseline=baseline)
        if accepted:
            status = "accepted"
        milestone_rows.append({
            "id": milestone_id,
            "title": milestone.get("title", milestone_id),
            "catalogue_status": milestone.get("status"),
            "delivery_status": status,
            "accepted": accepted,
            "counts": counts,
            "implementation_counts": _delivery_counts(closure, tasks, repo_root, evidence_check, implementation_only=True),
        })
        release_id = milestone.get("release_ref")
        if isinstance(release_id, str):
            release_milestones.setdefault(release_id, set()).update(closure)
    release_rows = []
    release_catalog = {item.get("id"): item for item in baseline.releases.get("items", [])}
    for release_id, release in release_catalog.items():
        counts = _delivery_counts(sorted(release_milestones.get(release_id, set())), tasks, repo_root, evidence_check)
        release_rows.append({"id": release_id, "title": release.get("title", release_id), "counts": counts})
    return {
        "status": "current", "overall": overall,
        "implementation_overall": _delivery_counts(all_ids, tasks, repo_root, evidence_check, implementation_only=True),
        "milestones": milestone_rows, "releases": release_rows,
    }


def _release_sequence(baseline: PlanningBaseline) -> dict[str, int]:
    result: dict[str, int] = {}
    for index, item in enumerate(baseline.releases.get("items", [])):
        version = item.get("version")
        if isinstance(version, str) and version not in result:
            result[version] = index
    return result


def select_next_item(
    baseline: PlanningBaseline,
    *,
    candidate_task_ids: Iterable[str] | None = None,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] = evidence_is_current,
    permission_check: Callable[[str, object], bool] | None = None,
) -> SelectionResult:
    """Select the highest-ranked ready leaf without mutating or dispatching it."""
    issues = validate_planning_baseline(baseline, repo_root)
    if issues:
        excluded = tuple(
            ExcludedCandidate(issue.reference, issue.code)
            for issue in issues
        )
        return SelectionResult(None, "planning_baseline_invalid", excluded)
    try:
        priority_groups = load_priority_groups(repo_root)
    except (OSError, json.JSONDecodeError, ValueError):
        return SelectionResult(None, "priority_groups_invalid")

    tasks = {item["id"]: item for item in flatten_items(dict(baseline.backlog))}
    if candidate_task_ids is None:
        candidate_ids = list(tasks)
    else:
        candidate_ids = list(candidate_task_ids)
    excluded: list[ExcludedCandidate] = []
    eligible: list[dict[str, Any]] = []
    seen: set[str] = set()
    release_sequence = _release_sequence(baseline)

    for task_id in candidate_ids:
        if task_id in seen:
            excluded.append(ExcludedCandidate(str(task_id), "duplicate_candidate"))
            continue
        seen.add(task_id)
        task = tasks.get(task_id)
        if task is None:
            excluded.append(ExcludedCandidate(str(task_id), "unknown_task"))
            continue
        if task.get("subtasks"):
            excluded.append(ExcludedCandidate(task_id, "parent_or_non_leaf"))
            continue
        if task.get("status") != "ready":
            status = task.get("status")
            reason = str(status)
            if status == "proposed" and task.get("type") == "implementation":
                readiness = evaluate_definition_of_ready(baseline, task_id, repo_root, evidence_check, permission_check)
                if readiness.blockers:
                    reason += "," + ",".join(readiness.blockers)
            excluded.append(ExcludedCandidate(task_id, reason))
            continue
        if task.get("type") != "implementation":
            excluded.append(ExcludedCandidate(task_id, "non_implementation_leaf"))
            continue
        if task.get("dispatchable") is not True:
            excluded.append(ExcludedCandidate(task_id, "not_dispatchable"))
            continue

        readiness: ReadinessResult = evaluate_definition_of_ready(
            baseline,
            task_id,
            repo_root,
            evidence_check,
            permission_check,
        )
        if not readiness.dispatchable:
            excluded.append(ExcludedCandidate(task_id, ",".join(readiness.blockers) or readiness.outcome))
            continue
        if task.get("priority_group") not in priority_groups:
            excluded.append(ExcludedCandidate(task_id, "priority_group_unconfigured"))
            continue
        priority_match = _PRIORITY.fullmatch(str(task.get("priority", "")))
        if priority_match is None:
            excluded.append(ExcludedCandidate(task_id, "priority_unconfigured"))
            continue
        if task.get("release") not in release_sequence:
            excluded.append(ExcludedCandidate(task_id, "release_unconfigured"))
            continue
        eligible.append(task)

    ordered = order_candidates(eligible, priority_groups, release_sequence)
    if not ordered:
        return SelectionResult(None, "no_eligible_task", tuple(excluded))
    return SelectionResult(deepcopy(ordered[0]), "selected", tuple(excluded))
