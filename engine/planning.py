"""Deterministic planning baseline validation and Definition of Ready checks."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping

from engine.backlog import (
    BacklogIssue,
    dependency_is_satisfied, dependency_hold_is_recheckable,
    evidence_is_current,
    flatten_items,
    validate_backlog,
)

ROOT = Path(__file__).resolve().parents[1]
_SAFE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
_STRUCTURAL_ID = re.compile(r"\bSD-\d{3}\b")


@dataclass(frozen=True)
class PlanningBaseline:
    backlog: Mapping[str, Any]
    requirements: Mapping[str, Any]
    epics: Mapping[str, Any]
    dependencies: Mapping[str, Any]
    milestones: Mapping[str, Any]
    releases: Mapping[str, Any]
    acceptance_criteria: Mapping[str, Any]
    test_specifications: Mapping[str, Any]
    architecture_ids: frozenset[str]


@dataclass(frozen=True)
class PlanningIssue:
    code: str
    reference: str
    message: str


@dataclass(frozen=True)
class ReadinessResult:
    task_id: str
    status: str
    dor_passed: bool
    dispatchable: bool
    blockers: tuple[str, ...] = ()
    issues: tuple[PlanningIssue, ...] = ()

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def outcome(self) -> str:
        if self.issues:
            return "rejected"
        if self.blocked:
            return "blocked"
        if self.status == "proposed":
            return "not_dispatchable"
        if self.status == "verified":
            return "verified"
        return "dispatchable" if self.dispatchable else "not_dispatchable"


def load_planning_baseline(repo_root: str | Path = ROOT) -> PlanningBaseline:
    root = Path(repo_root).resolve()

    def read(relative: str) -> Mapping[str, Any]:
        value = json.loads((root / relative).read_text())
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise ValueError(f"invalid planning document: {relative}")
        return value

    decisions = (root / "governance/decisions/README.md").read_text()
    extensions = json.loads((root / "rig-build/architecture/approved-extensions.json").read_text())
    architecture_ids = set(_STRUCTURAL_ID.findall(decisions))
    architecture_ids.update(
        item["id"] for item in extensions.get("items", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    )
    return PlanningBaseline(
        backlog=read("rig-build/backlog.json"),
        requirements=read("rig-build/requirements/functional.json"),
        epics=read("rig-build/delivery/epics.json"),
        dependencies=read("rig-build/delivery/dependencies.json"),
        milestones=read("rig-build/delivery/milestones.json"),
        releases=read("rig-build/delivery/releases.json"),
        acceptance_criteria=read("rig-build/requirements/acceptance_criteria.json"),
        test_specifications=read("rig-build/requirements/test_specifications.json"),
        architecture_ids=frozenset(architecture_ids),
    )


def _catalog(document: Mapping[str, Any], name: str) -> tuple[dict[str, dict[str, Any]], list[PlanningIssue]]:
    result: dict[str, dict[str, Any]] = {}
    issues: list[PlanningIssue] = []
    for index, item in enumerate(document.get("items", [])):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            issues.append(PlanningIssue("missing_id", f"{name}[{index}]", "item requires a string ID"))
            continue
        identifier = item["id"]
        if identifier in result:
            issues.append(PlanningIssue("duplicate_id", identifier, f"duplicate {name} ID"))
        else:
            result[identifier] = item
    return result, issues


def derive_milestone_closures(
    backlog: Mapping[str, Any], milestones: Mapping[str, Any],
) -> tuple[dict[str, tuple[str, ...]], list[PlanningIssue]]:
    """Derive each milestone's exact transitive task closure deterministically."""
    tasks = {
        item["id"]: item
        for item in flatten_items(dict(backlog))
        if isinstance(item.get("id"), str)
    }
    closures: dict[str, tuple[str, ...]] = {}
    issues: list[PlanningIssue] = []
    for milestone in milestones.get("items", []):
        if not isinstance(milestone, Mapping) or not isinstance(milestone.get("id"), str):
            continue
        milestone_id = milestone["id"]
        roots = milestone.get("backlog_refs")
        if not isinstance(roots, list):
            issues.append(PlanningIssue("milestone_backlog_refs_invalid", milestone_id, "milestone backlog_refs must be a list"))
            closures[milestone_id] = ()
            continue
        closure: set[str] = set()
        visiting: set[str] = set()

        def visit(task_id: object) -> None:
            if not isinstance(task_id, str) or task_id not in tasks:
                issues.append(PlanningIssue("milestone_task_missing", str(task_id), f"unknown task referenced by milestone {milestone_id}"))
                return
            if task_id in visiting:
                issues.append(PlanningIssue("milestone_dependency_cycle", task_id, f"dependency cycle in milestone {milestone_id}"))
                return
            if task_id in closure:
                return
            visiting.add(task_id)
            task = tasks[task_id]
            if task.get("status") == "cancelled":
                visiting.remove(task_id)
                return
            closure.add(task_id)
            children = task.get("subtasks", [])
            if isinstance(children, list):
                for child in children:
                    visit(child.get("id") if isinstance(child, Mapping) else None)
            dependencies = task.get("dependencies", [])
            if isinstance(dependencies, list):
                for dependency in dependencies:
                    visit(dependency)
            visiting.remove(task_id)

        for root in roots:
            visit(root)
        closures[milestone_id] = tuple(sorted(closure))
    return closures, issues


def _scope_issues(
    item: Mapping[str, Any],
    repo_root: Path,
    *,
    enforce_scope_coverage: bool = False,
    acceptance_criteria: Mapping[str, Any] | None = None,
) -> list[PlanningIssue]:
    issues: list[PlanningIssue] = []
    scopes = item.get("scope")
    modifications = item.get("files_to_modify")
    if not isinstance(scopes, list) or not scopes or not isinstance(modifications, list) or not modifications:
        return [PlanningIssue("source_scope_missing", str(item.get("id", "")), "scope and files_to_modify must be non-empty lists")]

    normalized_scopes: list[str] = []
    for scope in scopes:
        if not isinstance(scope, str) or not scope:
            issues.append(PlanningIssue("source_scope_invalid", str(item.get("id", "")), "scope entries must be non-empty paths"))
            continue
        candidate = Path(scope)
        if candidate.is_absolute() or ".." in candidate.parts:
            issues.append(PlanningIssue("source_scope_unsafe", scope, "scope must stay within the workspace"))
            continue
        normalized_scopes.append(scope.rstrip("/"))
        current = repo_root
        for part in candidate.parts:
            current = current / part
            if current.is_symlink():
                issues.append(PlanningIssue("source_scope_unsafe", scope, "symlinked source scope is not allowed"))
                break

    if item.get("scope_consistency_required") is True:
        task_id = str(item.get("id", ""))
        references = item.get("acceptance_criteria_refs")
        mapping = item.get("acceptance_criteria_edit_paths")
        if not isinstance(references, list) or not references or not isinstance(mapping, Mapping):
            issues.append(PlanningIssue(
                "acceptance_scope_map_missing", task_id,
                "task must declare acceptance_criteria_edit_paths for every linked criterion",
            ))
        else:
            expected_references = set(references)
            if set(mapping) != expected_references:
                missing = sorted(expected_references - set(mapping))
                extra = sorted(set(mapping) - expected_references)
                for reference in missing:
                    issues.append(PlanningIssue(
                        "acceptance_scope_map_missing", str(reference),
                        f"criterion {reference} has no permitted edit paths",
                    ))
                for reference in extra:
                    issues.append(PlanningIssue(
                        "acceptance_scope_map_extra", str(reference),
                        f"criterion {reference} is not linked by task {task_id}",
                    ))
            mapped_paths: set[str] = set()
            for reference in references:
                criterion = (acceptance_criteria or {}).get(reference)
                if criterion is None or criterion.get("backlog_ref") != task_id:
                    issues.append(PlanningIssue(
                        "acceptance_scope_criterion_invalid", str(reference),
                        f"criterion {reference} is not a valid criterion for task {task_id}",
                    ))
                    continue
                paths = mapping.get(reference)
                if not isinstance(paths, list) or not paths:
                    issues.append(PlanningIssue(
                        "acceptance_scope_map_missing", str(reference),
                        f"criterion {reference} must map to at least one permitted edit path",
                    ))
                    continue
                for filename in paths:
                    if not isinstance(filename, str) or not filename:
                        issues.append(PlanningIssue(
                            "acceptance_scope_path_invalid", str(reference),
                            f"criterion {reference} contains an invalid edit path",
                        ))
                        continue
                    mapped_paths.add(filename.rstrip("/"))
                    if filename not in modifications or filename.rstrip("/") not in normalized_scopes:
                        issues.append(PlanningIssue(
                            "acceptance_scope_mismatch", str(reference),
                            f"criterion {reference} requires {filename}, which is not an exact permitted edit path",
                        ))
            normalized_modifications = {
                value.rstrip("/") for value in modifications if isinstance(value, str)
            }
            for filename in sorted(set(normalized_scopes) - normalized_modifications):
                issues.append(PlanningIssue(
                    "extra_scope_path", filename,
                    f"scope path {filename} is not an exact permitted edit path",
                ))
            if mapped_paths != normalized_modifications:
                for filename in sorted(normalized_modifications - mapped_paths):
                    issues.append(PlanningIssue(
                        "extra_scope_path", filename,
                        f"permitted edit path {filename} is not required by a linked acceptance criterion",
                    ))
                for filename in sorted(mapped_paths - normalized_modifications):
                    issues.append(PlanningIssue(
                        "acceptance_scope_mismatch", filename,
                        f"required edit path {filename} is absent from files_to_modify",
                    ))
            approved_scope = item.get("approved_scope")
            if not isinstance(approved_scope, list) or not approved_scope:
                issues.append(PlanningIssue(
                    "approved_scope_missing", task_id,
                    "scope consistency requires the original approved scope",
                ))
                approved_paths: set[str] = set()
            else:
                approved_paths = {
                    value.rstrip("/") for value in approved_scope
                    if isinstance(value, str) and value
                }
            corrections = item.get("scope_corrections", [])
            if not isinstance(corrections, list):
                issues.append(PlanningIssue(
                    "scope_correction_invalid", task_id,
                    "scope_corrections must be a list",
                ))
            else:
                for correction in corrections:
                    if not isinstance(correction, Mapping):
                        issues.append(PlanningIssue(
                            "scope_correction_invalid", task_id,
                            "each scope correction must be an object",
                        ))
                        continue
                    reference = correction.get("criterion_ref")
                    paths = correction.get("paths")
                    approval_ref = correction.get("approval_ref")
                    if (reference not in expected_references or not isinstance(paths, list)
                            or not paths or not isinstance(approval_ref, str) or not approval_ref):
                        issues.append(PlanningIssue(
                            "scope_correction_unapproved", str(reference or task_id),
                            "scope correction requires a linked criterion, paths and explicit approval reference",
                        ))
                    elif any(path not in mapped_paths for path in paths):
                        issues.append(PlanningIssue(
                            "scope_correction_invalid", str(reference),
                            "scope correction paths must be covered by the criterion map",
                        ))
                    elif any(path.rstrip("/") in approved_paths for path in paths):
                        issues.append(PlanningIssue(
                            "scope_correction_invalid", str(reference),
                            "scope correction must identify a path outside the original approved scope",
                        ))
            corrected_paths = {
                path.rstrip("/")
                for correction in corrections if isinstance(correction, Mapping)
                for path in correction.get("paths", []) if isinstance(path, str)
            } if isinstance(corrections, list) else set()
            for filename in sorted(mapped_paths - approved_paths - corrected_paths):
                issues.append(PlanningIssue(
                    "scope_correction_unapproved", filename,
                    f"edit path {filename} is outside the original approved scope and has no approved correction",
                ))
            for filename in sorted(corrected_paths - (mapped_paths - approved_paths)):
                issues.append(PlanningIssue(
                    "scope_correction_invalid", filename,
                    f"approved scope correction path {filename} is not a new required edit path",
                ))

    for filename in modifications:
        if not isinstance(filename, str) or not filename:
            issues.append(PlanningIssue("source_scope_invalid", str(item.get("id", "")), "files_to_modify entries must be non-empty paths"))
            continue
        candidate = Path(filename)
        if candidate.is_absolute() or ".." in candidate.parts:
            issues.append(PlanningIssue("source_scope_unsafe", filename, "modified paths must stay within the workspace"))
            continue
        normalized = filename.rstrip("/")
        if enforce_scope_coverage and not any(
            normalized == scope or normalized.startswith(scope + "/")
            for scope in normalized_scopes
        ):
            issues.append(PlanningIssue("source_scope_mismatch", filename, "modified path is outside declared scope"))
        current = repo_root
        for part in candidate.parts:
            current = current / part
            if current.is_symlink():
                issues.append(PlanningIssue("source_scope_unsafe", filename, "symlinked modified path is not allowed"))
                break
    return issues


def validate_planning_baseline(
    baseline: PlanningBaseline,
    repo_root: str | Path = ROOT,
    target_task_id: str | None = None,
) -> list[PlanningIssue]:
    """Validate linked planning records, task scope, and dependency structure.

    With ``target_task_id`` set, validate that leaf's cross-record links and source
    scope plus the global backlog identity/dependency graph. Without it, check
    links and scopes for every implementation leaf.
    """
    issues: list[PlanningIssue] = []
    catalogs = {}
    for name in ("requirements", "epics", "dependencies", "milestones", "releases", "acceptance_criteria", "test_specifications"):
        catalog, catalog_issues = _catalog(getattr(baseline, name), name)
        catalogs[name] = catalog
        issues.extend(catalog_issues)
    task_catalog = {item.get("id"): item for item in flatten_items(dict(baseline.backlog)) if isinstance(item.get("id"), str)}
    for backlog_issue in validate_backlog(baseline.backlog):
        code = "cycle" if backlog_issue.code == "dependency_cycle" else backlog_issue.code
        issues.append(PlanningIssue(code, backlog_issue.path, backlog_issue.message))

    releases_by_version = {item.get("version"): item for item in catalogs["releases"].values()}
    requirements = catalogs["requirements"]
    epics = catalogs["epics"]
    dependency_catalog = catalogs["dependencies"]
    milestones = catalogs["milestones"]
    criteria = catalogs["acceptance_criteria"]
    tests = catalogs["test_specifications"]
    root = Path(repo_root).resolve()

    derived_closures, closure_issues = derive_milestone_closures(
        baseline.backlog, baseline.milestones,
    )
    issues.extend(closure_issues)
    for milestone_id, milestone in milestones.items():
        stored = milestone.get("dependency_closure_refs")
        expected = derived_closures.get(milestone_id, ())
        if not isinstance(stored, list) or stored != list(expected):
            stored_values = set(stored) if isinstance(stored, list) else set()
            expected_values = set(expected)
            missing = sorted(expected_values - stored_values)
            extra = sorted(stored_values - expected_values)
            issues.append(PlanningIssue(
                "milestone_closure_mismatch", milestone_id,
                f"stored closure differs from canonical transitive closure (missing={missing}, extra={extra})",
            ))

    if target_task_id is not None and target_task_id not in task_catalog:
        issues.append(PlanningIssue("missing_link", target_task_id, "task does not exist in backlog"))

    dependency_by_task: dict[str, Mapping[str, Any]] = {}
    for dependency_record in dependency_catalog.values():
        task_reference = dependency_record.get("backlog_ref")
        if not isinstance(task_reference, str) or task_reference not in task_catalog:
            issues.append(PlanningIssue("missing_link", str(task_reference), "dependency catalog points to an unknown backlog task"))
            continue
        if task_reference in dependency_by_task:
            issues.append(PlanningIssue("duplicate_id", task_reference, "multiple dependency records point to one backlog task"))
        dependency_by_task[task_reference] = dependency_record
    for task_reference, task in task_catalog.items():
        task_dependencies = task.get("dependencies", [])
        record = dependency_by_task.get(task_reference)
        if task_dependencies:
            if record is None:
                issues.append(PlanningIssue("missing_link", task_reference, "task dependencies are absent from delivery/dependencies.json"))
            elif not isinstance(record.get("depends_on"), list) or any(not isinstance(dep, str) for dep in record.get("depends_on", [])):
                issues.append(PlanningIssue("dependency_catalog_invalid", task_reference, "dependency catalog depends_on must be a list of task IDs"))
            elif sorted(record["depends_on"]) != sorted(task_dependencies):
                issues.append(PlanningIssue("dependency_catalog_mismatch", task_reference, "dependency catalog differs from authoritative backlog dependencies"))
        elif record is not None:
            record_dependencies = record.get("depends_on", [])
            if not isinstance(record_dependencies, list) or record_dependencies:
                issues.append(PlanningIssue("dependency_catalog_mismatch", task_reference, "dependency catalog adds dependencies absent from the backlog"))

    release_milestone_links = {
        milestone_id
        for release in catalogs["releases"].values()
        for milestone_id in release.get("milestone_refs", [])
        if isinstance(milestone_id, str)
    }
    for milestone_id, milestone in milestones.items():
        release_id = milestone.get("release_ref")
        release = next((row for row in catalogs["releases"].values() if row.get("id") == release_id), None)
        release_milestones = release.get("milestone_refs") if release is not None else None
        if not isinstance(release_milestones, list) or milestone_id not in release_milestones:
            issues.append(PlanningIssue("missing_link", milestone_id, "milestone/release link is not reciprocal"))
        exit_criteria = milestone.get("exit_criteria", [])
        if not isinstance(exit_criteria, list):
            issues.append(PlanningIssue("milestone_exit_criteria_invalid", milestone_id, "exit_criteria must be a list"))
            exit_criteria = []
        for criterion_id in exit_criteria:
            if criterion_id not in criteria:
                issues.append(PlanningIssue("missing_link", str(criterion_id), f"unknown exit criterion on milestone {milestone_id}"))
    for milestone_id in release_milestone_links:
        if milestone_id not in milestones:
            issues.append(PlanningIssue("missing_link", milestone_id, "release points to an unknown milestone"))

    for current_task_id, task in task_catalog.items():
        if target_task_id is not None and current_task_id != target_task_id:
            continue
        task_id = current_task_id
        if task.get("type") != "implementation" or task.get("status") == "cancelled":
            continue
        if task.get("subtasks"):
            issues.append(PlanningIssue("not_leaf", task_id, "implementation work must reference a leaf task"))

        requirement_refs = task.get("requirement_refs", [])
        if not isinstance(requirement_refs, list) or not requirement_refs:
            issues.append(PlanningIssue("missing_link", task_id, "task requires requirement references"))
            requirement_refs = []
        for reference in requirement_refs:
            requirement = requirements.get(reference)
            if requirement is None:
                issues.append(PlanningIssue("missing_link", str(reference), f"unknown requirement linked from {task_id}"))
            else:
                if requirement.get("design_status") != "approved":
                    issues.append(PlanningIssue("requirement_unapproved", str(reference), f"requirement for {task_id} is not approved"))
                if task_id not in requirement.get("backlog_refs", []):
                    issues.append(PlanningIssue("missing_link", str(reference), f"requirement does not link back to {task_id}"))

        epic_id = task.get("epic_ref")
        epic = epics.get(epic_id)
        if epic is None:
            issues.append(PlanningIssue("missing_link", str(epic_id), f"unknown epic linked from {task_id}"))
        elif task_id not in epic.get("backlog_refs", []) or not set(requirement_refs).issubset(set(epic.get("requirement_refs", []))):
            issues.append(PlanningIssue("missing_link", str(epic_id), f"epic does not link task and its requirements: {task_id}"))

        milestone_id = task.get("milestone_ref")
        milestone = milestones.get(milestone_id)
        if milestone is None:
            issues.append(PlanningIssue("missing_link", str(milestone_id), f"unknown milestone linked from {task_id}"))
        elif task_id not in milestone.get("backlog_refs", []):
            issues.append(PlanningIssue("missing_link", str(milestone_id), f"milestone does not link to {task_id}"))

        release = releases_by_version.get(task.get("release"))
        if release is None:
            issues.append(PlanningIssue("missing_link", str(task.get("release")), f"unknown release linked from {task_id}"))
        elif milestone_id not in release.get("milestone_refs", []):
            issues.append(PlanningIssue("missing_link", str(task.get("release")), f"release does not link to milestone {milestone_id}"))

        architecture_refs = task.get("architecture_refs", [])
        if not isinstance(architecture_refs, list):
            issues.append(PlanningIssue("missing_link", task_id, "architecture_refs must be a list"))
        else:
            for reference in architecture_refs:
                if reference not in baseline.architecture_ids:
                    issues.append(PlanningIssue("missing_link", str(reference), f"unknown architecture reference linked from {task_id}"))

        acceptance_refs = task.get("acceptance_criteria_refs", [])
        if not isinstance(acceptance_refs, list) or not acceptance_refs:
            issues.append(PlanningIssue("missing_link", task_id, "task requires acceptance criteria references"))
            acceptance_refs = []
        for reference in acceptance_refs:
            criterion = criteria.get(reference)
            if criterion is None or criterion.get("backlog_ref") != task_id:
                issues.append(PlanningIssue("missing_link", str(reference), f"acceptance criterion is missing or linked to another task: {task_id}"))
            elif criterion.get("requirement_ref") not in requirement_refs:
                issues.append(PlanningIssue("missing_link", str(reference), f"acceptance criterion requirement is not linked from {task_id}"))

        test_refs = task.get("test_refs", [])
        if not isinstance(test_refs, list) or not test_refs:
            issues.append(PlanningIssue("missing_link", task_id, "task requires test references"))
            test_refs = []
        required_tests = task.get("required_tests", [])
        if not isinstance(required_tests, list):
            issues.append(PlanningIssue("missing_link", task_id, "required_tests must be a list"))
            required_tests = []
        if any(not isinstance(ref, str) for ref in test_refs) or len(test_refs) != len(set(test_refs)):
            issues.append(PlanningIssue("duplicate_or_invalid_test_ref", task_id, "test_refs must be unique strings"))
            test_refs = [ref for ref in test_refs if isinstance(ref, str)]
        linked_test_refs = list(test_refs)
        for reference in required_tests:
            if isinstance(reference, str) and reference.startswith("TST-") and reference not in linked_test_refs:
                issues.append(PlanningIssue("missing_link", reference, f"required test is not listed in test_refs: {task_id}"))
                linked_test_refs.append(reference)
        for reference in linked_test_refs:
            test = tests.get(reference)
            if test is None or test.get("backlog_ref") != task_id:
                issues.append(PlanningIssue("missing_link", str(reference), f"test is missing or linked to another task: {task_id}"))
            elif test.get("acceptance_criteria_ref") not in acceptance_refs or test.get("requirement_ref") not in requirement_refs:
                issues.append(PlanningIssue("missing_link", str(reference), f"test requirement/criterion link is inconsistent: {task_id}"))

        issues.extend(_scope_issues(
            task, root, enforce_scope_coverage=target_task_id is not None,
            acceptance_criteria=criteria,
        ))

    return issues


def evaluate_definition_of_ready(
    baseline: PlanningBaseline,
    task_id: str,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] = evidence_is_current,
    permission_check: Callable[[str, object], bool] | None = None,
) -> ReadinessResult:
    """Evaluate readiness and dispatchability without editing backlog records."""
    tasks = {item.get("id"): item for item in flatten_items(dict(baseline.backlog)) if isinstance(item.get("id"), str)}
    task = tasks.get(task_id)
    if task is None:
        issue = PlanningIssue("missing_link", task_id, "task does not exist in backlog")
        return ReadinessResult(task_id, "missing", False, False, ("task_missing",), (issue,))

    issues = validate_planning_baseline(baseline, repo_root, task_id)
    blockers: list[str] = []
    if any("acceptance_graph_v1" in item for item in tasks.values()):
        from engine.obligation_graph import gate_graph, structural_issue
        try:
            graph = gate_graph(tasks, baseline.milestones["items"], baseline.releases["items"])
            issue = structural_issue(graph, task_id)
            if issue:
                issues.append(PlanningIssue(issue["code"], task_id, " -> ".join(issue["path"])))
        except (KeyError, TypeError, ValueError, AttributeError):
            issues.append(PlanningIssue("invalid_gate_graph", task_id, "Invalid acceptance prerequisite declaration"))
    dor = task.get("definition_of_ready")
    if task.get("design_approval") != "approved_intent":
        blockers.append("design_not_approved")
    if not isinstance(dor, dict) or not isinstance(dor.get("required"), list) or not dor.get("required"):
        blockers.append("dor_fields_missing")
    elif any(not isinstance(entry, str) or not entry.strip() for entry in dor["required"]):
        blockers.append("dor_fields_invalid")
    if isinstance(dor, dict) and dor.get("status") not in {"local_validation_required", "passed"}:
        blockers.append("dor_status_invalid")
    if not isinstance(task.get("preconditions"), list) or not task.get("preconditions"):
        blockers.append("preconditions_missing")
    elif any(not isinstance(entry, str) or not entry.strip() for entry in task["preconditions"]):
        blockers.append("preconditions_invalid")
    if not isinstance(task.get("required_permissions_review"), str) or not task.get("required_permissions_review"):
        blockers.append("permission_review_missing")
    required_permissions = task.get("required_permissions", [])
    if not isinstance(required_permissions, list):
        blockers.append("permission_requirements_invalid")
        required_permissions = []
    for permission in required_permissions:
        if permission_check is None or not permission_check(permission, task):
            blockers.append("permission_unavailable")
            break

    for dependency_id in task.get("dependencies", []):
        dependency = tasks.get(dependency_id)
        if dependency is None:
            blockers.append("dependency_missing")
        elif not dependency_is_satisfied(dependency):
            blockers.append("dependency_not_verified")

    status = task.get("status", "unknown")
    if issues:
        blockers.append("planning_baseline_invalid")
    if status not in {"proposed", "ready", "verified"} and not dependency_hold_is_recheckable(task):
        blockers.append("task_not_ready")

    blockers = list(dict.fromkeys(blockers))
    dor_passed = not blockers
    dispatchable = dor_passed and status == "ready" and task.get("dispatchable") is True and not task.get("subtasks")
    return ReadinessResult(
        task_id=task_id,
        status=status,
        dor_passed=dor_passed,
        dispatchable=dispatchable,
        blockers=tuple(blockers),
        issues=tuple(issues),
    )
