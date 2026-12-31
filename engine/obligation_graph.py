"""Deterministic structural checks for planning. No status, evidence or grant writes."""
from __future__ import annotations

from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
import re

from engine.backlog import flatten_items, validate_backlog
from engine.commissioned_inputs import digest, safe_relative
from engine.platform_support import portable_component

LEVELS = ("story", "invocation", "integration", "milestone", "release_candidate", "deployed_release")
NODE = re.compile(r"(?:test|evidence|approval|activation|acceptance|integration):[A-Za-z0-9_./-]{1,160}")
PROTECTED = {"backlog.json", "project.json", "agents.md", "requirements", "architecture", ".rig",
             "governance", "rig-build", ".git", "config", "contracts/permissions.json"}


def _unique(values):
    return isinstance(values, list) and all(isinstance(v, str) and v and v.strip() == v for v in values) and len(set(values)) == len(values)


def scope_files(values):
    if not _unique(values) or not values or len(values) > 256:
        raise ValueError("edit_scope_required")
    normal = [p.casefold() for p in values]
    if len(set(normal)) != len(normal):
        raise ValueError("colliding_edit_scope")
    for p in normal:
        if (len(p) > 256 or not safe_relative(p) or p in PROTECTED or p.split("/")[0] in PROTECTED
                or any(not portable_component(x) or x.startswith(".") for x in p.split("/"))):
            raise ValueError("unsafe_edit_scope")
    return normal


def _scope_conflict(left, right):
    for key in ("files", "worktree"):
        for a, b in ((left, right), (right, left)):
            if set(a[key]).intersection(b[key + "_prefixes"]):
                return key
    for key in ("interfaces", "resources"):
        if set(left[key]).intersection(right[key]):
            return key
    return None


def _scope(row):
    result = {"files": scope_files(row["files_to_modify"])}
    for k in ("interfaces", "resources", "worktree"):
        values = row.get(k, [])
        if not _unique(values) or any(not safe_relative(v.casefold()) for v in values):
            raise ValueError("invalid_coordination_scope")
        result[k] = [v.casefold() for v in values]
    for k in ("files", "worktree"):
        prefixes = set()
        for path in result[k]:
            parts = path.split("/")
            prefixes.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
        result[k + "_prefixes"] = prefixes
    return result


def plan_waves(stories, capacity=1):
    """Estimate non-overlapping batches only. Runtime claims and host checks stay separate."""
    if type(capacity) is not int or not 1 <= capacity <= 32:
        raise ValueError("invalid_planning_capacity")
    rows = {row["id"]: row for row in stories}
    if len(rows) != len(stories):
        raise ValueError("duplicate_story")
    scopes = {i: _scope(r) for i, r in rows.items()}
    for r in rows.values():
        if not _unique(r["dependencies"]) or not set(r["dependencies"]) <= rows.keys():
            raise ValueError("invalid_dependency")
    pending = set(rows)
    waves, conflicts = [], []
    while pending:
        available = sorted((i for i in pending if not set(rows[i]["dependencies"]) & pending),
                           key=lambda i: (rows[i].get("priority", "P1"), i))
        if not available:
            raise ValueError("dependency_cycle")
        wave = []
        for i in available:
            for j in wave:
                reason = _scope_conflict(scopes[i], scopes[j])
                if reason:
                    conflicts.append({"deferred": i, "with": j, "reason": reason})
                    break
            else:
                if len(wave) < capacity:
                    wave.append(i)
        waves.append(wave)
        pending.difference_update(wave)
    return waves, conflicts


def gate_graph(tasks, milestones=(), releases=()):
    """Union declared gate prerequisites with actual story, package and closure edges.

    Gate nodes are explanatory. A declaration never fulfils an obligation.
    No attempt to guess prerequisite relationships from prose.
    """
    graph = {"story:" + k: ["story:" + d for d in row.get("dependencies", [])] +
             ["story:" + s["id"] for s in row.get("subtasks", [])] for k, row in tasks.items()}
    for m in milestones:
        closure = set(m["backlog_refs"]).union(m.get("dependency_closure_refs", []))
        graph["milestone:" + m["id"]] = ["story:" + i for i in sorted(closure)]
    for r in releases:
        graph["release:" + r["id"]] = ["milestone:" + i for i in r["milestone_refs"]]
    for k, row in tasks.items():
        if "acceptance_graph_v1" not in row:
            continue
        rules = row["acceptance_graph_v1"]
        if not isinstance(rules, dict) or set(rules) != {"requires", "producers"} or not _unique(rules["requires"]):
            raise ValueError("invalid_acceptance_graph")
        if not isinstance(rules["producers"], dict) or len(rules["producers"]) > 256:
            raise ValueError("invalid_acceptance_producers")
        graph["story:" + k].extend(rules["requires"])
        for node, deps in rules["producers"].items():
            if not NODE.fullmatch(node) or node in graph or not _unique(deps):
                raise ValueError("invalid_or_duplicate_producer")
            graph[node] = deps.copy()
    return graph


def structural_issue(graph, task_id):
    """Limit a finding to the selected task's reachable prerequisite graph."""
    stack, linked = ["story:" + task_id], {}
    while stack:
        node = stack.pop()
        if node in linked:
            continue
        if node not in graph:
            return {"code": "missing_gate_producer", "path": [node]}
        linked[node] = sorted(graph[node])
        stack.extend(reversed(linked[node]))
    try:
        TopologicalSorter(linked).prepare()
    except CycleError as exc:
        return {"code": "acceptance_gate_cycle", "path": list(reversed(exc.args[1]))}
    return None


def stage_refinement(task, allocations, expected_digest):
    """Propose a lossless decomposition of a reviewed task. Never perform a lifecycle write."""
    if expected_digest != digest(task):
        raise ValueError("stale_task")
    if (task.get("subtasks") or task["status"] not in ("proposed", "blocked") or
            not isinstance(allocations, list) or not allocations or not task.get("acceptance_criteria")):
        raise ValueError("non_refinable_task")
    original = task["acceptance_criteria"]
    if (not isinstance(original, list) or any(not isinstance(c, str) or not c.strip() for c in original)
            or not _unique(task.get("dependencies", [])) or len(allocations) > min(128, len(original))):
        raise ValueError("invalid_original_or_excessive_split")
    targets, transferred = [], set()
    for i, allocation in enumerate(allocations, 1):
        if set(allocation) != {"title", "level", "ordinals", "after"}:
            raise ValueError("invalid_allocation")
        title, level = allocation["title"], allocation["level"]
        if level not in LEVELS or not isinstance(title, str) or not title.strip():
            raise ValueError("invalid_allocation")
        indices = allocation["ordinals"]
        if (not isinstance(indices, list) or not indices or
                any(type(n) is not int or not 1 <= n <= len(original) for n in indices)
                or len(set(indices)) != len(indices) or transferred.intersection(indices)):
            raise ValueError("invalid_or_duplicate_obligation")
        after = allocation["after"]
        if (not isinstance(after, list) or any(type(n) is not int or not 1 <= n <= len(allocations) for n in after)
                or len(set(after)) != len(after)):
            raise ValueError("invalid_prerequisite")
        targets.append({"id": task["id"] + "." + str(i), "parent_id": task["id"], "title": title,
                        "status": "proposed", "dispatchable": False, "level": level,
                        "source_ordinals": list(indices), "acceptance_criteria": [original[n - 1] for n in indices],
                        "requirement_refs": deepcopy(task.get("requirement_refs", [])),
                        "inherited_test_obligations": deepcopy(task.get("test_refs", [])),
                        "inherited_acceptance_refs": deepcopy(task.get("acceptance_criteria_refs", [])),
                        "inherited_mandatory_gates": deepcopy(task.get("required_gates", [])),
                        "inherited_hold": deepcopy(task.get("readiness_hold")) if task["status"] == "blocked" else None,
                        "dependencies": list(task.get("dependencies", [])) + [task["id"] + "." + str(n) for n in after]})
        transferred.update(indices)
    missing = sorted(set(range(1, len(original) + 1)) - transferred)
    if missing:
        raise ValueError("unallocated_obligations:" + ",".join(map(str, missing)))
    try:
        TopologicalSorter({r["id"]: r["dependencies"] for r in targets}).prepare()
    except CycleError:
        raise ValueError("refinement_dependency_cycle") from None
    return {"origin": task["id"], "original_sha256": expected_digest, "proposed_children": targets,
            "unmodified_parent": deepcopy(task), "dispatch_authorised": False,
            "review_required": ["semantic sufficiency", "test and gate allocation", "dependent and milestone coverage"],
            "status": "proposed"}


def review_refinement(backlog, proposal, current_sha256, milestones=(), releases=()):
    """Re-evaluate a split against live in-memory data. Refuse collisions or drift."""
    if digest(backlog) != current_sha256:
        raise ValueError("backlog_changed")
    if validate_backlog(backlog):
        raise ValueError("backlog_invalid")
    rows = {r["id"]: r for r in flatten_items(backlog)}
    tid = proposal["origin"]
    task = rows[tid]
    if task != proposal["unmodified_parent"] or digest(task) != proposal["original_sha256"]:
        raise ValueError("original_changed")
    children = proposal["proposed_children"]
    if any(r["id"] in rows for r in children):
        raise ValueError("child_id_collision")
    allocations = []
    for r in children:
        after = [int(d.removeprefix(tid + ".")) for d in r["dependencies"] if d.startswith(tid + ".")]
        allocations.append({"title": r["title"], "level": r["level"], "ordinals": r["source_ordinals"], "after": after})
    if stage_refinement(task, allocations, digest(task)) != proposal:
        raise ValueError("refinement_changed")
    consumers = [k for k, r in rows.items() if tid in r.get("dependencies", [])]
    projected = deepcopy(backlog)
    parent = next(t for t in flatten_items(projected) if t["id"] == tid)
    parent.update(subtasks=deepcopy(children), dispatchable=False)
    if validate_backlog(projected):
        raise ValueError("invalid_projected_backlog")
    graph = gate_graph({r["id"]: r for r in flatten_items(projected)}, milestones, releases)
    issue = structural_issue(graph, tid)
    if issue:
        raise ValueError(issue["code"] + ":" + " -> ".join(issue["path"]))
    covers = [m["id"] for m in milestones if tid in set(m["backlog_refs"]).union(m.get("dependency_closure_refs", []))]
    transfers = {str(n): r["id"] for r in children for n in r["source_ordinals"]}
    return {"coverage": transfers, "milestones_for_review": covers, "projected_sha256": digest(projected),
            "source": current_sha256, "proposal": digest(proposal), "preserved": len(task["acceptance_criteria"]),
            "downstream_review": sorted(consumers), "status": "independent_review_required", "dispatch_authorised": False}


def triage(backlog, task_ids, previous=None, capacity=1, milestones=(), releases=()):
    """Diagnose explicit queue snapshots. Actual DoR, permissions and claims remain live checks."""
    from engine.backlog import dependency_hold_is_recheckable, dependency_is_satisfied

    if not _unique(task_ids) or not 1 <= len(task_ids) <= 100 or validate_backlog(backlog):
        raise ValueError("invalid_queue_snapshot")
    rows = {row["id"]: row for row in flatten_items(backlog)}
    if not set(task_ids) <= rows.keys():
        raise ValueError("unknown_candidate")
    graph = gate_graph(rows, milestones, releases)
    source = digest([backlog, task_ids, capacity, milestones, releases])
    findings, pending, candidates = [], {}, []
    for tid in task_ids:
        task = rows[tid]
        if dependency_is_satisfied(task) or task.get("status") == "cancelled":
            continue
        reasons = []
        issue = structural_issue(graph, tid)
        if issue:
            reasons.append({"owner": "Mary", **issue})
        if task.get("subtasks"):
            children = task["subtasks"]
            count = sum(dependency_is_satisfied(c) for c in children)
            reasons.append({"owner": "Mary", "code": "partial_package" if 0 < count < len(children)
                            else "review_package_children", "verified": count, "total": len(children)})
        waiting = [k for k in task.get("dependencies", []) if not dependency_is_satisfied(rows[k])]
        if waiting:
            pending[tid] = waiting
            reasons.append({"owner": "David", "code": "dependency_not_verified", "ids": waiting})
        if task.get("implementation_evidence_ref") and not task.get("evidence_ref"):
            reasons.append({"owner": "Mary", "code": "inspect_existing_evidence_before_new_work"})
        if task["status"] == "blocked" and not dependency_hold_is_recheckable(task):
            reasons.append({"owner": "David", "code": "retain_manual_or_unknown_hold"})
        elif task["status"] not in ("ready", "proposed", "blocked"):
            reasons.append({"owner": "David", "code": "lifecycle_not_selectable"})
        if not task.get("acceptance_criteria") or not task.get("requirement_refs"):
            reasons.append({"owner": "Mary", "code": "missing_requirement_or_criterion"})
        if not task.get("files_to_modify"):
            reasons.append({"owner": "David", "code": "missing_scope"})
        else:
            try:
                _scope(task)
            except (ValueError, TypeError, KeyError):
                reasons.append({"owner": "David", "code": "resolve_non_project_or_ambiguous_scope"})
        if reasons:
            findings.append({"id": tid, "reasons": reasons})
        else:
            # Satisfied dependencies stay in the original. Omit them only in the batch calculation.
            candidates.append({**task, "dependencies": []})
    waves, conflicts = plan_waves(candidates, capacity)
    signal = {"source_sha256": source, "candidate": waves[0][0] if waves else None}
    if previous == signal and signal["candidate"]:
        findings.append({"id": signal["candidate"], "reasons": [
            {"owner": "Mary", "code": "review_repeated_unchanged_selection"}]})
        candidates = [r for r in candidates if r["id"] != signal["candidate"]]
        waves, conflicts = plan_waves(candidates, capacity)
        signal["candidate"] = waves[0][0] if waves else None
    return {"status": "review_required", "next_review": signal, "referrals": findings, "pending": pending,
            "all_work_blocked": bool(findings) and not waves, "waves_for_review": waves,
            "conflicts": conflicts, "dispatch_authorised": False, "requires_live_readiness": True}
