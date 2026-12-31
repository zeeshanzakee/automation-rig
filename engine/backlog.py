"""Backlog structure, hierarchy, and evidence-aware dependency checks."""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from engine.platform_support import posix_locks
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping

from jsonschema import Draft202012Validator
from engine.evidence import _junit_counts, source_fingerprint, validate_recorded_test_run
from engine.regression import RegressionBaseline, load_approved_regression

ROOT = Path(__file__).resolve().parents[1]
BACKLOG_SCHEMA = json.loads((ROOT / "contracts/backlog.v1.schema.json").read_text())
Draft202012Validator.check_schema(BACKLOG_SCHEMA)
_VALIDATOR = Draft202012Validator(BACKLOG_SCHEMA)
_HASH = re.compile(r"^[0-9a-f]{64}$")
_LOAD_REGRESSION = object()


@dataclass(frozen=True)
class BacklogIssue:
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class BacklogMutationResult:
    success: bool
    reason_code: str
    revision: str | None = None
    item: dict[str, Any] | None = None


_LEAF_TRANSITIONS = {
    "proposed": {"ready", "blocked"},
    "ready": {"active", "blocked", "proposed"},
    "active": {"ready", "blocked", "verified"},
    "blocked": {"ready", "proposed"},
    "verified": {"active"},
}
_PACKAGE_TRANSITIONS = {
    "proposed": {"ready", "blocked"},
    "ready": {"active", "blocked", "proposed"},
    "active": {"ready", "blocked", "done"},
    "blocked": {"ready", "proposed"},
    "done": {"active"},
}


def _revision(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@contextmanager
def _backlog_lock(path: Path):
    fcntl = posix_locks()
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _atomic_write(path: Path, content: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def update_task_status(
    workspace_root: str | Path,
    task_id: str,
    target_status: str,
    expected_revision: str,
    *,
    evidence_ref: str | None = None,
    dependency_hold: bool = False,
    repo_root: str | Path = ROOT,
) -> BacklogMutationResult:
    """CAS-update one task lifecycle status in a workspace backlog.

    This updates only the selected task. Parent statuses are never silently
    rewritten; completing a parent requires an explicit transition after all
    children have fresh verified evidence.
    """
    supplied_root = Path(workspace_root)
    if supplied_root.is_symlink():
        return BacklogMutationResult(False, "workspace_symlink")
    try:
        root = supplied_root.resolve(strict=True)
        path = root / "backlog.json"
        state = root / ".rig"
        if path.is_symlink() or not path.is_file() or state.is_symlink():
            return BacklogMutationResult(False, "backlog_unavailable")
        if not isinstance(expected_revision, str) or not _HASH.fullmatch(expected_revision):
            return BacklogMutationResult(False, "invalid_revision")
        state.mkdir(parents=True, exist_ok=True)
        lock_path = state / "backlog.lock"
        with _backlog_lock(lock_path):
            before = path.read_bytes()
            current_revision = _revision(before)
            if current_revision != expected_revision:
                return BacklogMutationResult(False, "revision_conflict", current_revision)
            backlog = json.loads(before)
            if validate_backlog(backlog):
                return BacklogMutationResult(False, "invalid_current_backlog", current_revision)
            items = {item["id"]: item for item in flatten_items(backlog)}
            current = items.get(task_id)
            if current is None:
                return BacklogMutationResult(False, "unknown_task", current_revision)
            has_children = bool(current.get("subtasks"))
            transitions = _PACKAGE_TRANSITIONS if task_id in {item.get("id") for item in backlog["items"]} else _LEAF_TRANSITIONS
            if target_status not in transitions.get(current.get("status"), set()):
                return BacklogMutationResult(False, "invalid_transition", current_revision)
            if evidence_ref is not None and target_status != "verified":
                return BacklogMutationResult(False, "unexpected_evidence", current_revision)

            updated = json.loads(json.dumps(backlog))
            candidate_items = {item["id"]: item for item in flatten_items(updated)}
            candidate = candidate_items[task_id]
            candidate["status"] = target_status
            if dependency_hold:
                if (target_status != "blocked" or current.get("status") not in {"proposed","ready"}
                        or has_children or not current.get("dependencies")
                        or all(dependency_is_satisfied(items.get(dep)) for dep in current["dependencies"])):
                    return BacklogMutationResult(False, "invalid_dependency_hold", current_revision)
                candidate["readiness_hold"] = {"owner":"delivery","reason":"dependency_not_verified",
                                               "dependency_ids":sorted(current["dependencies"])}
            elif target_status != "blocked" or current.get("status") != "blocked":
                candidate.pop("readiness_hold", None)

            if evidence_ref is not None:
                candidate["evidence_ref"] = evidence_ref
            if target_status == "verified":
                if has_children:
                    return BacklogMutationResult(False, "parent_cannot_be_verified", current_revision)
                candidate["evidence_status"] = "verified_current_source"
                if not evidence_is_current(candidate, repo_root):
                    return BacklogMutationResult(False, "evidence_invalid_or_stale", current_revision)
            if target_status == "done":
                if not has_children or aggregate_parent_status(candidate, repo_root) != "done":
                    return BacklogMutationResult(False, "children_incomplete_or_stale", current_revision)
            if target_status == "ready" and not task_is_eligible(updated, task_id, repo_root):
                return BacklogMutationResult(False, "dependency_not_satisfied", current_revision)
            if validate_backlog(updated):
                return BacklogMutationResult(False, "invalid_update", current_revision)

            output = (json.dumps(updated, indent=2) + "\n").encode()
            try:
                _atomic_write(path, output)
            except OSError:
                return BacklogMutationResult(False, "write_failed", current_revision)
            return BacklogMutationResult(True, "updated", _revision(output), dict(candidate))
    except (OSError, json.JSONDecodeError, ValueError):
        return BacklogMutationResult(False, "backlog_unavailable")


def flatten_items(backlog: object) -> list[dict[str, Any]]:
    if not isinstance(backlog, dict) or not isinstance(backlog.get("items"), list):
        return []
    flattened: list[dict[str, Any]] = []

    def visit(items: list[object]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            flattened.append(item)
            children = item.get("subtasks", [])
            if isinstance(children, list):
                visit(children)

    visit(backlog["items"])
    return flattened


def validate_backlog(backlog: object) -> list[BacklogIssue]:
    """Validate schema, stable hierarchical identities, and dependency graph."""
    issues: list[BacklogIssue] = []
    for error in _VALIDATOR.iter_errors(backlog):
        path = ".".join(str(part) for part in error.absolute_path) or "$"
        issues.append(BacklogIssue("schema_invalid", path, error.message))
    if not isinstance(backlog, dict) or not isinstance(backlog.get("items"), list):
        return issues

    by_id: dict[str, dict[str, Any]] = {}

    def visit(items: list[object], parent_id: str | None = None, path: str = "items") -> None:
        for index, item in enumerate(items):
            item_path = f"{path}[{index}]"
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if isinstance(item_id, str):
                if item_id in by_id:
                    issues.append(BacklogIssue("duplicate_id", f"{item_path}.id", f"duplicate backlog ID: {item_id}"))
                else:
                    by_id[item_id] = item
                if parent_id is not None:
                    if item.get("parent_id") != parent_id:
                        issues.append(BacklogIssue("parent_id_mismatch", f"{item_path}.parent_id", "child parent_id must match its containing package"))
            children = item.get("subtasks", [])
            if isinstance(children, list):
                visit(children, item_id if isinstance(item_id, str) else parent_id, f"{item_path}.subtasks")

    visit(backlog["items"])

    restoration_ids: set[str] = set()
    records = backlog.get("restoration_records", [])
    if isinstance(records, list):
        for index, record in enumerate(records):
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                continue
            record_id = record["id"]
            if record_id in restoration_ids:
                issues.append(BacklogIssue("duplicate_restoration_id", f"restoration_records[{index}].id", f"duplicate restoration ID: {record_id}"))
            restoration_ids.add(record_id)
            for reference in record.get("backlog_refs", []):
                if reference not in by_id:
                    issues.append(BacklogIssue("unknown_restoration_backlog_ref", f"restoration_records[{index}].backlog_refs", f"unknown backlog reference: {reference}"))

    if restoration_ids:
        for item_id, item in by_id.items():
            for restoration_id in item.get("restoration_refs", []):
                if restoration_id not in restoration_ids:
                    issues.append(BacklogIssue("unknown_restoration_ref", f"{item_id}.restoration_refs", f"unknown restoration ID: {restoration_id}"))

    graph: dict[str, list[str]] = {}
    for item_id, item in by_id.items():
        dependencies = item.get("dependencies", [])
        if not isinstance(dependencies, list):
            continue
        graph[item_id] = []
        for dependency in dependencies:
            if dependency not in by_id:
                issues.append(BacklogIssue("unknown_dependency", f"{item_id}.dependencies", f"unknown dependency: {dependency}"))
            else:
                if item.get("status") != "cancelled" and by_id[dependency].get("status") == "cancelled":
                    issues.append(BacklogIssue("cancelled_dependency", item_id, "Reconcile cancelled prerequisite: " + dependency))
                graph[item_id].append(dependency)

    active: set[str] = set()
    visited: set[str] = set()

    def visit_dependencies(item_id: str) -> None:
        if item_id in active:
            issues.append(BacklogIssue("dependency_cycle", item_id, f"dependency cycle includes {item_id}"))
            return
        if item_id in visited:
            return
        active.add(item_id)
        for dependency in graph.get(item_id, []):
            visit_dependencies(dependency)
        active.remove(item_id)
        visited.add(item_id)

    for item_id in graph:
        visit_dependencies(item_id)
    return issues


def _safe_file(root: Path, relative: str) -> Path | None:
    root = root.resolve()
    candidate_path = Path(relative)
    if candidate_path.is_absolute() or ".." in candidate_path.parts or (len(candidate_path.parts) > 0 and candidate_path.parts[0] in {"", "."}):
        return None
    candidate = root / candidate_path
    current = root
    for part in candidate_path.parts:
        current = current / part
        if current.is_symlink():
            return None
    if candidate_path.parts == ("rig-build", "builds", ".gitkeep"):
        pass
    elif len(candidate_path.parts) >= 2 and candidate_path.parts[:2] == ("rig-build", "builds"):
        if len(candidate_path.parts) < 5 or candidate_path.parts[3] != "evidence":
            return None
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def evidence_is_current(
    item: object,
    repo_root: str | Path = ROOT,
    *,
    source_manifest: Mapping[str, Any] | None = None,
    regression: RegressionBaseline | None | object = _LOAD_REGRESSION,
) -> bool:
    """Check task evidence or a referenced, current shared regression baseline."""
    if not isinstance(item, dict) or item.get("status") != "verified":
        return False
    evidence_ref = item.get("evidence_ref") or item.get("implementation_evidence_ref")
    if not isinstance(evidence_ref, str):
        return False
    root = Path(repo_root).resolve()
    if regression is _LOAD_REGRESSION:
        try:
            if source_manifest is None:
                source_manifest = source_fingerprint(root)
            regression = load_approved_regression(root, source_manifest)
        except (OSError, RuntimeError, ValueError, TypeError):
            return False
    if isinstance(regression, RegressionBaseline):
        try:
            standing = regression.standing(item)
        except (KeyError, TypeError, ValueError):
            return False
        if item.get("id") in regression.accepted_tasks:
            return standing.historical_acceptance and standing.current_regression
    if item.get("evidence_status") != "verified_current_source":
        return False
    evidence_path = _safe_file(root, evidence_ref)
    if evidence_path is None:
        return False
    try:
        evidence = json.loads(evidence_path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(evidence, dict):
        return False
    verification_status = evidence.get("verification_status")
    if evidence.get("task_id") != item.get("id") or verification_status not in (
        "passed", "verified_current_source", "historically passed"
    ):
        return False
    if "status" in evidence and evidence["status"] not in ("passed", "verified_current_source"):
        return False
    # A recorded failed or incomplete run cannot borrow success from an
    # otherwise passing shared baseline.
    if "result" in evidence:
        result = evidence["result"]
        if (not isinstance(result, dict) or result.get("outcome") != "passed"
                or any(result.get(field) != 0 for field in (
                    "exit_code", "failed_count", "blocked_count", "skipped_count",
                ))):
            return False
    references = evidence.get("shared_regression_baselines", [])
    if isinstance(references, list) and references:
        if any(
            _shared_regression_covers(root, item, reference, source_manifest=source_manifest)
            for reference in references
        ):
            return True
    # Historical evidence can only be current through a validated shared
    # baseline. It must never fall back to matching an old file manifest.
    if verification_status == "historically passed":
        return False
    if not isinstance(evidence.get("result"), dict):
        return False
    try:
        current_fingerprint = source_manifest if source_manifest is not None else source_fingerprint(root)
    except (OSError, RuntimeError, ValueError, TypeError):
        return False
    validation = validate_recorded_test_run(
        evidence, repo_root=root, current_source_fingerprint=current_fingerprint,
    )
    return validation["status"] == "eligible" and evidence["result"]["passed_count"] > 0


def _shared_regression_covers(
    root: Path,
    item: Mapping[str, Any],
    reference: object,
    *,
    source_manifest: Mapping[str, Any] | None = None,
) -> bool:
    """Validate one shared run and its exact requirement/test/criterion mapping."""
    if not isinstance(reference, Mapping):
        return False
    baseline_id = reference.get("baseline_id")
    if not isinstance(baseline_id, str) or not baseline_id:
        return False
    baseline_ref = reference.get("baseline_ref")
    if not isinstance(baseline_ref, str):
        return False
    path = _safe_file(root, baseline_ref)
    if path is None:
        return False
    try:
        baseline = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    if (not isinstance(baseline, dict) or baseline.get("verification_status") != "passed"
            or baseline.get("baseline_id") != baseline_id
            or baseline.get("evidence_kind") != "shared_regression_verification_baseline"):
        return False
    source = baseline.get("source_fingerprint")
    files = source.get("files") if isinstance(source, dict) else None
    if not isinstance(files, dict) or not files:
        return False
    try:
        calculated_digest = hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    except (TypeError, ValueError):
        return False
    if source.get("digest") != calculated_digest:
        return False
    if source_manifest is None:
        try:
            current_files = source_fingerprint(root)["files"]
        except (OSError, RuntimeError, ValueError, TypeError):
            return False
    else:
        current_files = source_manifest.get("files")
        if not isinstance(current_files, dict):
            return False
    if files != current_files:
        return False
    if source_manifest is None:
        for relative, expected in files.items():
            if not isinstance(expected, str) or not _HASH.fullmatch(expected):
                return False
            if relative == "rig-build/backlog.json":
                continue
            source_file = _safe_file(root, relative)
            try:
                if source_file is None or hashlib.sha256(source_file.read_bytes()).hexdigest() != expected:
                    return False
            except OSError:
                return False
    if reference.get("source_digest") != source.get("digest"):
        return False
    requirements = json.loads((root / "rig-build/requirements/functional.json").read_text())
    acceptance = json.loads((root / "rig-build/requirements/acceptance_criteria.json").read_text())
    tests_doc = json.loads((root / "rig-build/requirements/test_specifications.json").read_text())
    requirements_by_id = {entry.get("id"): entry for entry in requirements.get("items", [])}
    acceptance_by_id = {entry.get("id"): entry for entry in acceptance.get("items", [])}
    tests_by_id = {entry.get("id"): entry for entry in tests_doc.get("items", [])}
    execution = baseline.get("execution")
    if not isinstance(execution, dict):
        return False
    top_identity = execution.get("test_execution_identity")
    if not isinstance(top_identity, dict):
        return False
    if (execution.get("failed") != 0
            or execution.get("skipped") != 0 or execution.get("passed", 0) <= 0
            or execution.get("test_count") != execution.get("passed")
            or top_identity.get("runner") != "pytest"
            or not isinstance(top_identity.get("execution_id"), str)
            or not top_identity.get("host")
            or not top_identity.get("approval_provenance")
            or not isinstance(execution.get("command"), list) or not execution.get("command")
            or not isinstance(execution.get("interpreter"), str) or not execution.get("interpreter")):
        return False
    executed_test_rows = baseline.get("executed_tests", [])
    if not isinstance(executed_test_rows, list):
        return False
    all_executed = {entry.get("id"): entry.get("outcome") for entry in executed_test_rows if isinstance(entry, dict)}
    if len(all_executed) != len(executed_test_rows):
        return False
    if any(outcome != "passed" for outcome in all_executed.values()) or not all_executed:
        return False
    if (execution.get("test_count") != len(all_executed)
            or execution.get("passed") != len(all_executed)):
        return False
    task_id = item.get("id")
    criteria = [criterion_id for criterion_id, criterion in acceptance_by_id.items() if criterion.get("backlog_ref") == task_id]
    required_test_ids = set(item.get("test_refs", []))
    covered = set(reference.get("covered_test_refs", []))
    coverage = baseline.get("coverage")
    if not isinstance(coverage, dict):
        return False
    coverage_rows = coverage.get("acceptance_criteria", [])
    test_map = {row.get("test_case_ref"): row for row in coverage_rows if isinstance(row, dict)} if isinstance(coverage_rows, list) else {}
    if not isinstance(coverage_rows, list) or len(test_map) != len(coverage_rows):
        return False
    executions = baseline.get("executions", [])
    if not isinstance(executions, list) or not executions:
        return False
    execution_by_id = {
        run.get("execution_id"): run for run in executions
        if isinstance(run, dict) and isinstance(run.get("execution_id"), str)
    } if isinstance(executions, list) else {}
    if len(execution_by_id) != len(executions):
        return False
    if top_identity.get("execution_id") not in execution_by_id:
        return False
    for run in executions:
        if not isinstance(run, dict):
            return False
        run_identity = run.get("execution_identity")
        if not isinstance(run_identity, dict):
            return False
        if (run.get("verification_status") != "passed"
                or not isinstance(run.get("execution_id"), str)
                or run.get("execution_id") != run_identity.get("execution_id")
                or run_identity.get("runner") != "pytest"
                or not run_identity.get("host")
                or not run_identity.get("approval_provenance")
                or run.get("failed") != 0 or run.get("skipped") != 0
                or run.get("test_count") != run.get("passed")):
            return False
        run_tests = run.get("executed_tests")
        run_test_ids = [entry.get("id") for entry in run_tests if isinstance(entry, dict)] if isinstance(run_tests, list) else []
        if (not isinstance(run_tests, list) or len(run_test_ids) != len(run_tests)
                or len(set(run_test_ids)) != len(run_test_ids)
                or len(run_test_ids) != run.get("test_count")
                or any(entry.get("outcome") != "passed" for entry in run_tests)
                or any(all_executed.get(test_id) != "passed" for test_id in run_test_ids)):
            return False
        junit_ref = run.get("junit_xml")
        junit_hash = run.get("junit_sha256")
        junit_path = _safe_file(root, junit_ref) if isinstance(junit_ref, str) else None
        if (junit_path is None or not isinstance(junit_hash, str) or not _HASH.fullmatch(junit_hash)):
            return False
        try:
            actual_hash = hashlib.sha256(junit_path.read_bytes()).hexdigest()
            counts = _junit_counts(junit_path)
        except OSError:
            return False
        if (actual_hash != junit_hash or counts is None
                or counts["total_count"] != run.get("test_count")
                or counts["passed_count"] != run.get("passed")
                or counts["failed_count"] != run.get("failed")
                or counts["skipped_count"] != run.get("skipped")):
            return False
    declared_test_ids = set()
    for test_id in required_test_ids:
        test_spec = tests_by_id.get(test_id)
        if not isinstance(test_spec, dict) or test_spec.get("backlog_ref") != task_id:
            continue
        declared_test_ids.add(test_id)
        case_definitions = {
            case.get("id"): case for case in test_spec.get("cases", [])
            if isinstance(case, dict) and isinstance(case.get("id"), str)
        }
        case_ids = set(case_definitions)
        # Baseline coverage maps concrete test-spec case IDs to pytest node IDs.
        mapped_cases = {
            row.get("test_case_ref") for row in test_map.values()
            if row.get("test_case_ref") in case_ids
            and row.get("test_spec_ref") == test_id
            and row.get("outcome") == "passed"
            and row.get("executed_test_id") in all_executed
            and all_executed.get(row.get("executed_test_id")) == "passed"
            and (
                not case_definitions[row.get("test_case_ref")].get("execution_kind")
                or (
                    row.get("execution_kind") == case_definitions[row.get("test_case_ref")].get("execution_kind")
                    and isinstance(execution_by_id.get(row.get("execution_ref")), dict)
                    and execution_by_id[row.get("execution_ref")].get("execution_kind") == row.get("execution_kind")
                    and execution_by_id[row.get("execution_ref")].get("verification_status") == "passed"
                    and any(
                        isinstance(run_test, dict)
                        and run_test.get("id") == row.get("executed_test_id")
                        and run_test.get("outcome") == "passed"
                        for run_test in execution_by_id[row.get("execution_ref")].get("executed_tests", [])
                    )
                )
            )
        }
        if not case_ids or not case_ids.issubset(mapped_cases) or test_id not in covered:
            return False
        covered_rows = [row for row in test_map.values() if row.get("test_case_ref") in case_ids]
        if any(row.get("outcome") != "passed" for row in covered_rows):
            return False
    if declared_test_ids != required_test_ids or covered != required_test_ids:
        return False
    declared_criteria = set(item.get("acceptance_criteria_refs", []))
    baseline_criteria = set(baseline.get("coverage", {}).get("acceptance_criteria_refs", []))
    requested_criteria = set(reference.get("covered_acceptance_criteria_refs", []))
    applicable_criteria = {
        criterion_id for criterion_id in declared_criteria
        if criterion_id in acceptance_by_id
        and acceptance_by_id[criterion_id].get("verification_mode", "automated") == "automated"
    }
    if (set(criteria) != declared_criteria or not requested_criteria
            or requested_criteria != applicable_criteria
            or not requested_criteria.issubset(baseline_criteria)):
        return False
    if any(criterion not in acceptance_by_id or acceptance_by_id[criterion].get("backlog_ref") != task_id for criterion in requested_criteria):
        return False
    if any(acceptance_by_id[criterion].get("verification_mode", "automated") != "automated" for criterion in requested_criteria):
        return False
    if any(test_id not in tests_by_id or tests_by_id[test_id].get("acceptance_criteria_ref") not in requested_criteria for test_id in required_test_ids):
        return False
    return True


def dependency_hold_is_recheckable(item: object) -> bool:
    if not isinstance(item, dict) or item.get("status") != "blocked" or item.get("type") != "implementation" or item.get("subtasks"):
        return False
    deps=item.get("dependencies")
    return (isinstance(deps,list) and bool(deps) and all(isinstance(x,str) for x in deps)
            and item.get("readiness_hold")=={"owner":"delivery","reason":"dependency_not_verified","dependency_ids":sorted(deps)})


def dependency_is_satisfied(item: object, repo_root: str | Path = ROOT) -> bool:
    """Return whether the authoritative backlog lifecycle accepts a dependency."""
    return isinstance(item, dict) and item.get("status") == "verified"


def task_is_eligible(
    backlog: object,
    task_id: str,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] | None = None,
) -> bool:
    """Return whether a proposed/ready task has structurally valid satisfied deps."""
    if validate_backlog(backlog):
        return False
    tasks = {item["id"]: item for item in flatten_items(backlog)}
    item = tasks.get(task_id)
    if item is None or item.get("status") not in {"proposed", "ready"}:
        return False
    return all(dependency_is_satisfied(tasks[dependency_id]) for dependency_id in item.get("dependencies", []))


def aggregate_parent_status(
    parent: object,
    repo_root: str | Path = ROOT,
    evidence_check: Callable[[object, str | Path], bool] = evidence_is_current,
) -> str:
    """Derive package status from its children without mutating the backlog."""
    if not isinstance(parent, dict):
        return "proposed"
    children = parent.get("subtasks")
    if not isinstance(children, list) or not children:
        return parent.get("status", "proposed")
    if any(not isinstance(child, dict) for child in children):
        return "blocked"
    statuses = [child.get("status") for child in children if child.get("status") != "cancelled"]
    if not statuses:
        return "blocked"  # No delivery to certify.
    if "blocked" in statuses:
        return "blocked"
    if "active" in statuses:
        return "active"
    if all(status == "verified" for status in statuses):
        return "done"
    if "verified" in statuses:
        return "active"
    if statuses and all(status in {"ready", "verified"} for status in statuses) and "ready" in statuses:
        return "ready"
    return "proposed"


def _milestone_acceptance_scope(root: Path, milestone_id: str, baseline=None):
    """Canonical closure and manual gates only; never historical task evidence."""
    from engine.planning import load_planning_baseline, derive_milestone_closures, validate_planning_baseline
    from engine.regression import _json_digest
    baseline = baseline or load_planning_baseline(root)
    if validate_planning_baseline(baseline, root):
        raise ValueError('planning_baseline_invalid')
    milestones = [m for m in baseline.milestones['items'] if m['id'] == milestone_id]
    if len(milestones) != 1 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]*', milestone_id):
        raise ValueError('milestone_missing')
    milestone = milestones[0]
    closures, issues = derive_milestone_closures(baseline.backlog, baseline.milestones)
    if issues or not milestone.get('exit_criteria') or milestone.get('status') != 'planned':
        raise ValueError('milestone_scope_invalid')
    tasks = {t['id']: t for t in flatten_items(dict(baseline.backlog))}
    rows = [tasks[tid] for tid in closures[milestone_id]]
    if not rows or any(t['status'] != 'verified' for t in rows):
        raise ValueError('milestone_work_unverified')
    criteria = {c['id']: c for c in baseline.acceptance_criteria['items']}
    for ref in milestone['exit_criteria']:
        if criteria[ref]['backlog_ref'] not in closures[milestone_id]:
            raise ValueError('milestone_exit_scope_invalid')
    gates = {}
    if milestone.get('required_gate_refs'):
        gates = {g['id']: g for g in json.loads((root / 'rig-build/requirements/quality-gates.json').read_text())['items']}
    if any(gates[g]['status'] != 'verified' for g in milestone.get('required_gate_refs', [])):
        raise ValueError('milestone_gate_pending')
    if any(t.get('pending_verification_gates') for t in rows):
        raise ValueError('milestone_gate_pending')
    # Open known defects affecting required work are separate from lifecycle standing.
    ids = set(closures[milestone_id])
    affected = ids | set(milestone['exit_criteria']) | {milestone_id, milestone.get('release_ref')}
    affected.update(r for t in rows for r in t.get('requirement_refs', []))
    affected.update(r for t in rows for r in t.get('test_refs', []))
    if any(t.get('classification') == 'defect'
           and (t.get('defect_record', {}).get('disposition') != 'closed'
                or t.get('status') not in {'verified', 'done'})
           and affected.intersection(t.get('defect_record', {}).get('affected_refs', [])) for t in tasks.values()):
        raise ValueError('milestone_defect_open')
    specs = [s for s in baseline.test_specifications['items'] if s.get('backlog_ref') in ids]
    nodes = sorted({c['pytest_node_id'] for s in specs for c in s.get('cases', []) if c.get('pytest_node_id')})
    # Bind acceptance requirements, not labels or historical execution metadata.
    select = lambda value, keys: {k: value[k] for k in keys if k in value}
    scope = {'milestone': select(milestone, ('id', 'release_ref', 'backlog_refs', 'exit_criteria',
                        'required_gate_refs', 'additional_exit_gate', 'kind')),
             'exit_criteria': [select(criteria[c], ('id', 'backlog_ref', 'requirement_ref', 'criteria'))
                               for c in milestone['exit_criteria']],
             'tasks': [{'id': t['id'], 'dependencies': t.get('dependencies', []),
                        'acceptance_criteria_refs': t.get('acceptance_criteria_refs', []),
                        'test_refs': t.get('test_refs', [])} for t in rows],
             'test_specifications': [select(s, ('id', 'backlog_ref', 'acceptance_criteria_ref',
                                               'cases', 'test_type', 'procedure')) for s in specs],
             'gates': [select(gates[g], ('id', 'backlog_refs', 'acceptance_criteria_refs'))
                       for g in milestone.get('required_gate_refs', [])]}
    return _json_digest(scope), nodes


def milestone_acceptance_request(repo_root: str | Path, milestone_id: str, *, store=None) -> dict:
    """Prepare exact bytes for human approval; no lifecycle or release mutation."""
    from engine.regression import _json_digest
    try:
        root = Path(repo_root).resolve(strict=True)
        scope, nodes = _milestone_acceptance_scope(root, milestone_id)
        source = source_fingerprint(root)
        regression = load_approved_regression(root, source, store=store)
        if regression is None or set(nodes) - regression.executed:
            return {'status': 'blocked', 'reason_code': 'integrated_regression_required'}
        ref = f'rig-build/builds/{milestone_id}/evidence/acceptance-{scope}.json'
        decision = {'schema_version': '1.0.0', 'milestone_id': milestone_id, 'scope_digest': scope,
                    'source_fingerprint': source['digest'], 'regression_approval_ref': 'regression:' + source['digest'],
                    'approval_ref': f'milestone:{milestone_id}:{scope}', 'evidence_ref': ref, 'status': 'accepted'}
        return {'status': 'ready_for_approval', 'decision': decision, 'fingerprint': _json_digest(decision),
                'resource': {'resource': 'milestone_acceptance', 'milestone_id': milestone_id, 'evidence_ref': ref}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {'status': 'blocked', 'reason_code': 'milestone_scope_or_gate_invalid'}


def _milestone_approval(decision: dict, store, *, now=None) -> bool:
    from engine.defects import _approval_matches, _timestamp
    from engine.regression import _json_digest
    from datetime import datetime, timezone
    try:
        approval = store.lookup(decision['approval_ref']) if store else None
        instant = now or datetime.now(timezone.utc)
        created = _timestamp(approval.get('created_at')) if approval else None
        if created is None or created > instant:
            return False
        okay, _ = _approval_matches(approval, approval_ref=decision['approval_ref'], principal='delivery',
            action='quality.assess', resource={'resource': 'milestone_acceptance',
                'milestone_id': decision['milestone_id'], 'evidence_ref': decision['evidence_ref']},
            fingerprint=_json_digest(decision), source_fingerprint=decision['source_fingerprint'],
            target_fingerprint=decision['source_fingerprint'], approval_kind='workflow_continuation',
            now=instant)
        return okay
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def record_milestone_acceptance(repo_root: str | Path, milestone_id: str, *, store=None) -> dict:
    """Record an approved transition through the existing locked evidence path.

    Authorized engine callers own capability checks. This API activates no tool,
    issues no approval, modifies no release and grants no operational authority.
    """
    from engine.regression import trusted_approval_store
    try:
        root = Path(repo_root).resolve(strict=True)
        store = store or trusted_approval_store(root)
        prepared = milestone_acceptance_request(root, milestone_id, store=store)
        if prepared['status'] != 'ready_for_approval':
            return prepared
        decision = prepared['decision']
        if not _milestone_approval(decision, store):
            return {'status': 'blocked', 'reason_code': 'milestone_approval_required'}
        # Serialize with authoritative backlog transitions; recheck policy, source
        # and approval under the same existing lock before writing evidence.
        state = root / 'rig-build/.rig'
        if state.is_symlink():
            raise ValueError('state_symlink')
        state.mkdir(exist_ok=True)
        with _backlog_lock(state / 'backlog.lock'):
            again = milestone_acceptance_request(root, milestone_id, store=store)
            if again != prepared or not _milestone_approval(decision, store):
                return {'status': 'blocked', 'reason_code': 'milestone_scope_changed'}
            path = root
            for part in Path(decision['evidence_ref']).parts:
                path = path / part
                if path.is_symlink():
                    raise ValueError('acceptance_symlink')
            path.parent.mkdir(parents=True, exist_ok=True)
            content = (json.dumps(decision, sort_keys=True, indent=2) + '\n').encode()
            if path.exists():
                if path.read_bytes() != content:
                    return {'status': 'blocked', 'reason_code': 'acceptance_conflict'}
                return {'status': 'accepted', 'reason_code': 'already_recorded', 'evidence_ref': decision['evidence_ref']}
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
            fd = os.open(path, flags, 0o600)
            with os.fdopen(fd, 'wb') as output:
                output.write(content); output.flush(); os.fsync(output.fileno())
            return {'status': 'accepted', 'reason_code': 'milestone_accepted', 'evidence_ref': decision['evidence_ref']}
    except (OSError, ValueError, KeyError, TypeError):
        return {'status': 'blocked', 'reason_code': 'milestone_acceptance_unavailable'}


def milestone_is_accepted(repo_root: str | Path, milestone_id: str, *, baseline=None, store=None) -> bool:
    """Read persisted lifecycle acceptance; unrelated source changes do not reopen it."""
    from datetime import datetime, timezone
    from engine.regression import trusted_approval_store
    try:
        root = Path(repo_root).resolve(strict=True)
        scope, _ = _milestone_acceptance_scope(root, milestone_id, baseline)
        ref = f'rig-build/builds/{milestone_id}/evidence/acceptance-{scope}.json'
        path = _safe_file(root, ref)
        if path is None:
            return False
        decision = json.loads(path.read_bytes())
        schema = json.loads((ROOT / 'contracts/milestone.v1.schema.json').read_text())
        if list(Draft202012Validator(schema).iter_errors(decision)) or decision['scope_digest'] != scope:
            return False
        if (decision['milestone_id'] != milestone_id or decision['evidence_ref'] != ref
                or decision['approval_ref'] != f'milestone:{milestone_id}:{scope}'
                or decision['regression_approval_ref'] != 'regression:' + decision['source_fingerprint']):
            return False
        store = store or trusted_approval_store(root)
        approval = store.lookup(decision['approval_ref']) if store else None
        # Authorization expiry limits recording a transition, not historical
        # lifecycle standing. Check the original immutable authorization instant.
        instant = datetime.fromisoformat(approval['created_at'].replace('Z', '+00:00'))
        if instant > datetime.now(timezone.utc):
            return False
        return _milestone_approval(decision, store, now=instant)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
