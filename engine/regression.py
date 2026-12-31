"""Read a stable-approved full regression and reuse it across task decisions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from xml.etree import ElementTree as ET

from engine.approvals import ApprovalStore
from engine.evidence import validate_recorded_test_run
from engine.runtime_paths import shared_state_root

_PROFILE = "full_regression"
_HASH = re.compile(r"[0-9a-f]{64}")
_UNTESTED = {"untested", "missing", "missing_mandatory", "not_covered", "failed", "blocked", "skipped"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_digest(value: object) -> str:
    return _digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def _artifact(root: Path, reference: object, suffix: str) -> bytes:
    if not isinstance(reference, str) or "\x00" in reference:
        raise ValueError("evidence_reference_invalid")
    path = PurePosixPath(reference)
    if (path.is_absolute() or ".." in path.parts or len(path.parts) != 5
            or path.parts[:2] != ("rig-build", "builds") or path.parts[3] != "evidence"
            or path.suffix != suffix):
        raise ValueError("evidence_reference_invalid")
    candidate = root / path
    if candidate.resolve(strict=True) != candidate:
        raise ValueError("evidence_symlink")
    return candidate.read_bytes()


def _approved(approval: object, *, action: str, principal: str, fingerprint: str) -> bool:
    if not isinstance(approval, Mapping):
        return False
    try:
        expiry = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
        created = datetime.fromisoformat(approval["created_at"].replace("Z", "+00:00"))
        valid_time = created <= datetime.now(timezone.utc) < expiry
    except (KeyError, AttributeError, ValueError, TypeError):
        return False
    return (valid_time and (approval.get("approval_kind") == "workflow_continuation"
            or (approval.get("approval_kind") == "delegated_quality" and action == "quality.assess" and principal == "quality"))
            and approval.get("action") == action and approval.get("principal") == principal
            and approval.get("approved_by") not in {None, "", principal}
            and approval.get("fingerprint") == fingerprint)


def trusted_approval_store(root: Path) -> ApprovalStore | None:
    try:
        return ApprovalStore(shared_state_root(root) / "state/approvals.db", read_only=True)
    except (OSError, ValueError):
        return None


def canonical_test_node(node: str) -> str:
    """Match pytest file node IDs to their JUnit module/class identities.

    Only canonical relative Python paths are translated. Parameters and
    complete module/class names remain significant; never match by basename.
    """
    module, sep, tail = node.partition("::")
    if sep and re.fullmatch(r"tests/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py", module):
        name, bracket, params = tail.partition("[")
        parts = name.split("::")
        if all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in parts):
            return ".".join([module[:-3].replace("/", "."), *parts[:-1]]) + "::" + parts[-1] + bracket + params
    return node


def _passing_nodes(xml: bytes) -> set[str]:
    doc = ET.fromstring(xml)
    suites = [doc] if doc.tag == "testsuite" else list(doc.findall("testsuite"))
    if not suites or doc.tag not in {"testsuite", "testsuites"}:
        raise ValueError("junit_invalid")
    passed: set[str] = set()
    for suite in suites:
        cases = suite.findall("testcase")
        if (int(suite.attrib["tests"]) != len(cases)
                or any(int(suite.get(key, "0")) != 0 for key in ("failures", "errors", "skipped"))):
            raise ValueError("junit_not_passing")
        for case in cases:
            if any(case.find(tag) is not None for tag in ("failure", "error", "skipped")):
                raise ValueError("junit_not_passing")
            module, name = case.get("classname"), case.get("name")
            if not module or not name or f"{module}::{name}" in passed:
                raise ValueError("junit_identity_invalid")
            passed.add(f"{module}::{name}")
    return passed


def validate_candidate_test_run(root: Path, policy_root: Path, task_id: str, evidence: object,
                                *, source: Mapping) -> dict:
    """Validate actual passing mandatory pytest identities against trusted policy.

    Candidate-authored requirements cannot define their own acceptance scope.
    This bounded automated gate is deliberately strict: no skips or unmapped
    cases. Separately authorised non-automated assurance remains separate.
    """
    from engine.backlog import flatten_items

    def blocked(code: str, **details) -> dict:
        return {"status": "blocked", "reason_code": code, **details}

    if not isinstance(evidence, Mapping) or evidence.get("task_id") != task_id:
        return blocked("test_task_identity_invalid")
    validation = validate_recorded_test_run(evidence, repo_root=root, current_source_fingerprint=source)
    if validation.get("status") != "eligible":
        return validation
    if evidence["result"]["skipped_count"]:
        return blocked("mandatory_test_skipped")
    try:
        policy = policy_root.resolve(strict=True)
        def catalogue(relative):
            path = policy / relative
            if path.resolve(strict=True) != path:
                raise ValueError("policy_path_invalid")
            return json.loads(path.read_text())
        tasks = [t for t in flatten_items(catalogue("rig-build/backlog.json")) if t.get("id") == task_id]
        if len(tasks) != 1 or tasks[0].get("subtasks"):
            return blocked("mandatory_test_scope_invalid")
        task = tasks[0]
        refs = task.get("test_refs")
        criteria = task.get("acceptance_criteria_refs")
        if (task.get("status") == "cancelled" or not isinstance(refs, list) or not refs
                or not all(isinstance(x, str) for x in refs) or len(set(refs)) != len(refs)
                or not isinstance(criteria, list) or not criteria or len(set(criteria)) != len(criteria)):
            return blocked("mandatory_test_scope_invalid")
        spec_rows = catalogue("rig-build/requirements/test_specifications.json")["items"]
        nodes, unmapped = set(), []
        for ref in refs:
            matching = [row for row in spec_rows if row.get("id") == ref]
            if len(matching) != 1:
                return blocked("mandatory_test_scope_invalid")
            spec = matching[0]
            if (spec.get("backlog_ref") != task_id or spec.get("acceptance_criteria_ref") not in criteria
                    or not isinstance(spec.get("cases"), list) or not spec["cases"]):
                return blocked("mandatory_test_scope_invalid")
            for case in spec["cases"]:
                node = case.get("pytest_node_id")
                if (case.get("verification_mode", "automated") != "automated"
                        or case.get("execution_kind") not in (None, _PROFILE)
                        or not isinstance(node, str) or "::" not in node):
                    unmapped.append(case["id"])
                else:
                    nodes.add(node)
        if unmapped or not nodes:
            return blocked("mandatory_test_mapping_missing", cases=sorted(set(unmapped)))
        junit = _artifact(root.resolve(strict=True), evidence["junit_xml"]["path"], ".xml")
        if _digest(junit) != evidence["junit_xml"]["sha256"]:
            return blocked("junit_xml_hash_mismatch")
        passed = _passing_nodes(junit)
        if len(passed) != evidence["result"]["passed_count"]:
            return blocked("mandatory_test_counts_mismatch")
        missing = sorted(node for node in nodes if canonical_test_node(node) not in passed)
        if missing:
            return blocked("mandatory_test_nodes_missing", missing=missing)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        return blocked("mandatory_test_evidence_invalid")
    return {"status": "eligible", "reason_code": "current_passing_mandatory_tests"}


def historical_acceptance_index(stable_root: Path, leaves: list[dict]) -> dict[str, dict]:
    """Snapshot accepted leaves from the stable catalogue without updating them."""
    accepted = {}
    for task in leaves:
        if task.get("status") != "verified" or task.get("subtasks"):
            continue
        ref = task.get("evidence_ref") or task.get("implementation_evidence_ref")
        try:
            data = _artifact(stable_root, ref, ".json")
            if json.loads(data).get("task_id") != task["id"]:
                continue
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        accepted[task["id"]] = {
            "evidence_ref": ref, "evidence_sha256": _digest(data),
            "pending_gates": task.get("pending_verification_gates", []),
            "independent_assessment_required": task.get("independent_assessment_required", False),
            "assessment_approval_ref": task.get("independent_assessment_approval_ref"),
        }
    return accepted


def assemble_full_regression(
    root: Path, source: Mapping, recorded_run: dict, *,
    collected_tests: list[str], environment_fingerprint: str,
    accepted_tasks: dict, coverage: list[dict], runner_identity: dict,
) -> dict:
    """Build the existing shared baseline artifact from actual execution records.

    A stable operator endorses the resulting bytes, source and profile through
    ApprovalStore before the planner may consume them.
    """
    validation = validate_recorded_test_run(
        recorded_run, repo_root=root, current_source_fingerprint=source,
    )
    if validation["status"] != "eligible" or recorded_run["result"]["skipped_count"]:
        raise ValueError("regression_run_not_passing")
    junit = recorded_run["junit_xml"]
    nodes = _passing_nodes(_artifact(root, junit["path"], ".xml"))
    argv = recorded_run["command"]
    if (len(argv) != 5 or not Path(argv[0]).is_absolute()
            or argv[1:] != ["-m", "pytest", "-q", f"--junitxml={junit['path']}"]
            or not nodes or len(nodes) != len(collected_tests) or nodes != {canonical_test_node(n) for n in collected_tests}
            or not _HASH.fullmatch(environment_fingerprint)):
        raise ValueError("regression_scope_mismatch")
    return {
        "baseline_id": "REGRESSION-" + source["digest"],
        "evidence_kind": "shared_regression_verification_baseline", "verification_status": "passed",
        "source_fingerprint": source, "accepted_tasks": accepted_tasks,
        "coverage": {"acceptance_criteria": coverage},
        "executed_tests": [{"id": node, "outcome": "passed"} for node in sorted(nodes)],
        "execution": {
            "execution_kind": _PROFILE, "environment_fingerprint": environment_fingerprint,
            "test_execution_identity": runner_identity, "command": argv,
            "collected_tests": sorted(nodes), "junit_xml": junit["path"], "junit_sha256": junit["sha256"],
            "test_count": len(nodes), "passed": len(nodes), "failed": 0, "skipped": 0, "exit_code": 0,
        },
    }


@dataclass(frozen=True)
class RegressionStanding:
    historical_acceptance: bool
    current_regression: bool
    reason: str
    unmapped_cases: tuple[str, ...] = ()


@dataclass(frozen=True)
class RegressionBaseline:
    """An exact full run fetched once per planning snapshot."""

    root: Path
    source: Mapping
    executed: frozenset[str]
    acceptance: Mapping
    tests: Mapping
    accepted_tasks: Mapping
    mappings: Mapping
    store: ApprovalStore

    def standing(self, task: Mapping) -> RegressionStanding:
        entry = self.accepted_tasks.get(task.get("id"))
        historical = task.get("status") == "verified" and isinstance(entry, Mapping)
        if not historical:
            return RegressionStanding(False, False, "historical_acceptance_required")
        ref = task.get("evidence_ref") or task.get("implementation_evidence_ref")
        try:
            history_data = _artifact(self.root, ref, ".json")
            if ref != entry["evidence_ref"] or _digest(history_data) != entry["evidence_sha256"]:
                return RegressionStanding(False, False, "historical_evidence_mismatch")
            history = json.loads(history_data)
            if (history.get("task_id") != task.get("id")
                    or history.get("status") in _UNTESTED
                    or history.get("verification_status") in _UNTESTED
                    or ("result" in history and history["result"].get("outcome") != "passed")):
                return RegressionStanding(False, False, "historical_evidence_unsuccessful")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return RegressionStanding(False, False, "historical_evidence_unavailable")
        if entry.get("pending_gates") != []:
            return RegressionStanding(True, False, "mandatory_gate_pending")
        required = entry.get("independent_assessment_required")
        if type(required) is not bool:
            return RegressionStanding(True, False, "assurance_applicability_unknown")
        if required:
            if history.get("recognition_kind") == "historical_story_refinement":
                from engine.refinement import refinement_acceptance_matches
                accepted = (entry.get("assessment_approval_ref") == history.get("approval_ref")
                            and refinement_acceptance_matches(self.root, task, history, self.store))
            else:
                accepted = accepted_independent_review(
                    self.root, self.source, task, entry.get("assessment_approval_ref"), self.store,
                )
            if not accepted:
                return RegressionStanding(True, False, "independent_assessment_pending")
        criteria = task.get("acceptance_criteria_refs")
        specs = task.get("test_refs")
        if not isinstance(criteria, list) or not criteria or not isinstance(specs, list) or not specs:
            return RegressionStanding(True, False, "verification_scope_unknown")
        for ref in criteria:
            row = self.acceptance.get(ref)
            if not row or row.get("backlog_ref") != task["id"]:
                return RegressionStanding(True, False, "criterion_invalid")
            if row.get("verification_mode", "automated") != "automated":
                return RegressionStanding(True, False, "non_automated_gate")
        unmapped = []
        for ref in specs:
            spec = self.tests.get(ref)
            if (not spec or spec.get("backlog_ref") != task["id"] or not spec.get("cases")
                    or spec.get("acceptance_criteria_ref") not in criteria):
                return RegressionStanding(True, False, "test_scope_invalid")
            for case in spec["cases"]:
                case_id = case["id"]
                mapped = self.mappings.get(case_id)
                if (case.get("verification_mode", "automated") != "automated"
                        or case.get("execution_kind") not in (None, _PROFILE)):
                    return RegressionStanding(True, False, "separate_execution_profile_required")
                if (case.get("coverage_status") in _UNTESTED or
                        (mapped and mapped.get("outcome") != "passed")):
                    return RegressionStanding(True, False, "mandatory_coverage_missing")
                node = case.get("pytest_node_id")
                if mapped:
                    mapped_node = mapped.get("executed_test_id")
                    if (mapped.get("test_spec_ref") != ref or not isinstance(mapped_node, str)
                            or canonical_test_node(mapped_node) not in self.executed or (node and canonical_test_node(node) != canonical_test_node(mapped_node))):
                        return RegressionStanding(True, False, "mandatory_coverage_missing")
                    node = mapped_node
                if not node:
                    unmapped.append(case_id)
                elif canonical_test_node(node) not in self.executed:
                    return RegressionStanding(True, False, "mandatory_coverage_missing")
        return RegressionStanding(True, True, "applicable_full_regression", tuple(sorted(set(unmapped))))


def load_approved_regression(root: Path, source: Mapping, *, store=None) -> RegressionBaseline | None:
    """Resolve the existing regression artifact through a source-keyed stable approval."""
    try:
        if store is None:
            store = trusted_approval_store(root)
        approval_ref = "regression:" + source["digest"]
        approval = store.lookup(approval_ref) if store else None
        if not approval:
            return None
        scope = approval["resource"]
        reference = scope["evidence_ref"]
        if set(scope) != {"resource", "evidence_ref", "profile", "environment_fingerprint"}:
            return None
        if scope["resource"] != "shared_regression" or scope["profile"] != _PROFILE:
            return None
        data = _artifact(root, reference, ".json")
        if (not _approved(approval, action="testing.execute", principal="testing", fingerprint=_digest(data))
                or approval["source_fingerprint"] != source["digest"]
                or approval["target_fingerprint"] != source["digest"]):
            return None
        baseline = json.loads(data)
        if (baseline["baseline_id"] != "REGRESSION-" + source["digest"]
                or baseline["evidence_kind"] != "shared_regression_verification_baseline"
                or baseline["verification_status"] != "passed"
                or baseline["source_fingerprint"] != source):
            return None
        execution = baseline["execution"]
        environment_id = scope["environment_fingerprint"]
        if (execution["execution_kind"] != _PROFILE or execution["environment_fingerprint"] != environment_id
                or not _HASH.fullmatch(environment_id)
                or execution["failed"] != 0 or execution["skipped"] != 0
                or execution["exit_code"] != 0
                or not execution["test_execution_identity"]["approval_provenance"]
                or execution["test_execution_identity"]["runner"] != "pytest"):
            return None
        # Unfiltered pytest invocation, collection inventory and JUnit must all
        # agree. The stable approval authenticates the recorded execution.
        junit_ref = execution["junit_xml"]
        argv = execution["command"]
        if (not isinstance(argv, list) or len(argv) != 5 or not Path(argv[0]).is_absolute()
                or argv[1:] != ["-m", "pytest", "-q", f"--junitxml={junit_ref}"]):
            return None
        xml = _artifact(root, junit_ref, ".xml")
        if _digest(xml) != execution["junit_sha256"]:
            return None
        nodes = _passing_nodes(xml)
        rows = baseline["executed_tests"]
        collected = execution["collected_tests"]
        if (not nodes or len(nodes) != execution["passed"] or len(nodes) != execution["test_count"]
                or len(nodes) != len(rows) or len(nodes) != len(collected)
                or {canonical_test_node(n) for n in collected} != nodes or {canonical_test_node(row["id"]) for row in rows if row["outcome"] == "passed"} != nodes):
            return None
        catalogues = []
        for name in ("acceptance_criteria", "test_specifications"):
            values = json.loads((root / f"rig-build/requirements/{name}.json").read_bytes())["items"]
            catalogue = {value["id"]: value for value in values}
            if len(catalogue) != len(values):
                return None
            catalogues.append(catalogue)
        mappings = baseline["coverage"]["acceptance_criteria"]
        by_case = {row["test_case_ref"]: row for row in mappings}
        if len(by_case) != len(mappings) or not isinstance(baseline["accepted_tasks"], dict):
            return None
        return RegressionBaseline(root, source, frozenset(nodes), *catalogues,
                                  baseline["accepted_tasks"], by_case, store)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        return None


def assess_integrated_regression(
    root: Path, *, checkpoint: str, mandatory_test_nodes: list[str],
    pending_gates: list[str], store=None,
) -> dict:
    """Assess one build/release checkpoint without reading historical task evidence.

    The stable checkpoint caller supplies its concrete mandatory coverage and
    unresolved non-automated gates. A full run cannot satisfy those separate gates.
    This reads existing evidence only; it never runs tests or changes lifecycle.
    """
    from engine.evidence import source_fingerprint

    if (checkpoint not in {"build", "release"}
            or not isinstance(mandatory_test_nodes, list) or not isinstance(pending_gates, list)
            or any(not isinstance(node, str) or not node for node in mandatory_test_nodes)
            or any(not isinstance(gate, str) or not gate for gate in pending_gates)):
        return {"status": "rejected", "reason_code": "checkpoint_scope_invalid"}
    try:
        source = source_fingerprint(root)
        baseline = load_approved_regression(root, source, store=store)
    except (OSError, RuntimeError, ValueError, TypeError):
        baseline = None
    if baseline is None:
        return {"status": "blocked", "reason_code": "trusted_current_full_regression_required",
                "checkpoint": checkpoint, "pending_gates": sorted(set(pending_gates))}
    missing = sorted({n for n in mandatory_test_nodes if canonical_test_node(n) not in baseline.executed})
    gates = sorted(set(pending_gates))
    return {
        "status": "blocked" if missing or gates else "passed",
        "reason_code": "mandatory_coverage_missing" if missing else (
            "mandatory_gate_pending" if gates else "current_integrated_automated_assurance"),
        "checkpoint": checkpoint, "source_fingerprint": source["digest"],
        "baseline_id": "REGRESSION-" + source["digest"],
        "missing_tests": missing, "pending_gates": gates,
    }


def reviewed_scope_digest(root: Path, source: Mapping, task: Mapping) -> str:
    """Compute material task scope from task data and exact reviewed files."""
    from engine.planning import load_planning_baseline

    scopes = task["scope"]
    if not scopes or not all(isinstance(path, str) and path for path in scopes):
        raise ValueError("review_scope_invalid")
    paths = {
        entry["path"]: entry for entry in source["entries"]
        if entry["path"] in {"governance/constitution.md", "governance/decisions/README.md"}
        or any(entry["path"] == scope.rstrip("/") or entry["path"].startswith(scope.rstrip("/") + "/")
               for scope in scopes if scope != "rig-build/backlog.json")
    }
    if not paths:
        raise ValueError("review_scope_unavailable")
    baseline = load_planning_baseline(root)
    refs = {
        name: [row for row in getattr(baseline, name)["items"] if row["id"] in task.get(field, [])]
        for name, field in (
            ("requirements", "requirement_refs"), ("acceptance_criteria", "acceptance_criteria_refs"),
            ("test_specifications", "test_refs"),
        )
    }
    material = {key: value for key, value in task.items()
                if key not in {"status", "evidence_ref", "evidence_status", "implementation_evidence_ref"}}
    return _json_digest({"task": material, "files": paths, "linked_records": refs})


def accepted_independent_review(root: Path, source: Mapping, task: Mapping, approval_ref, store) -> bool:
    """Validate one task verdict in an operator-endorsed independent review batch."""
    if not isinstance(approval_ref, str) or not approval_ref:
        return False
    try:
        approval = store.lookup(approval_ref)
        scope = approval["resource"]
        data = _artifact(root, scope["evidence_ref"], ".json")
        review = json.loads(data)
        if (scope.get("resource") != "independent_assessment"
                or not _approved(approval, action="quality.assess", principal=review["reviewer"], fingerprint=_digest(data))
                or not review["reviewer"] or not review["implementer"]
                or review["reviewer"] == review["implementer"]
                or approval["approved_by"] == review["implementer"]
                or review["source_fingerprint"] != approval["source_fingerprint"]
                or approval["target_fingerprint"] != approval["source_fingerprint"]):
            return False
        verdicts = [entry for entry in review["tasks"] if entry["task_id"] == task["id"]]
        return len(verdicts) == 1 and verdicts[0]["verdict"] == "accepted" and (
            verdicts[0]["scope_digest"] == reviewed_scope_digest(root, source, task)
        )
    except (OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError):
        return False


def assess_release_checkpoint(root: Path, *, checkpoint: str, release_id: str, store=None, policy_root: Path | None = None) -> dict:
    """Resolve mandatory scope from canonical delivery records at the trusted root.

    Explicit case nodes are coverage requirements, not historical task refreshes.
    Unaccepted implementation and required quality/manual gates remain blockers.
    Missing policy fails closed; caller input cannot replace canonical requirements.
    """
    from engine.backlog import flatten_items
    from engine.planning import load_planning_baseline, derive_milestone_closures

    try:
        policy = root if policy_root is None else policy_root
        baseline = load_planning_baseline(policy)
        if policy_root is not None and store is None:
            store = trusted_approval_store(policy)
            if store is None:
                return {"status": "blocked", "reason_code": "trusted_approval_store_unavailable", "checkpoint": checkpoint}
        releases = [r for r in baseline.releases['items'] if r['id'] == release_id]
        if len(releases) != 1 or not releases[0]['milestone_refs']:
            raise ValueError('release_policy_missing')
        milestones = {m['id']: m for m in baseline.milestones['items']}
        closures, issues = derive_milestone_closures(baseline.backlog, baseline.milestones)
        if issues:
            raise ValueError('release_policy_invalid')
        tasks = {t['id']: t for t in flatten_items(dict(baseline.backlog))}
        gate_path = policy / 'rig-build/requirements/quality-gates.json'
        if gate_path.is_symlink():
            raise ValueError('release_policy_invalid')
        gates = {g['id']: g for g in json.loads(gate_path.read_text())['items']}
        nodes, pending, task_ids = set(), set(), set()
        for mid in releases[0]['milestone_refs']:
            milestone = milestones[mid]
            task_ids.update(closures[mid])
            for gid in milestone.get('required_gate_refs', []):
                if gates[gid]['status'] != 'verified':
                    pending.add(gid)
        for tid in task_ids:
            task = tasks[tid]
            if task['status'] != 'verified':
                pending.add(tid)
            extra = task.get('pending_verification_gates', [])
            if not isinstance(extra, list) or any(not isinstance(g, str) or not g for g in extra):
                raise ValueError('release_policy_invalid')
            pending.update(extra)
        for spec in baseline.test_specifications['items']:
            if spec.get('backlog_ref') in task_ids:
                for case in spec['cases']:
                    if 'pytest_node_id' in case:
                        node = case['pytest_node_id']
                        if not isinstance(node, str) or '::' not in node:
                            raise ValueError('release_policy_invalid')
                        nodes.add(node)
        return assess_integrated_regression(root, checkpoint=checkpoint,
            mandatory_test_nodes=sorted(nodes), pending_gates=sorted(pending), store=store)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {'status': 'blocked', 'reason_code': 'canonical_checkpoint_policy_invalid',
                'checkpoint': checkpoint}
