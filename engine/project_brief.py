"""Compile explicit project outcomes and submit one separately authorised Adam request."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys

from engine.commissioned_inputs import canonical, digest
from engine.obligation_graph import (
    LEVELS, plan_waves, scope_files, review_refinement, stage_refinement, triage,
)
from engine.publish_preflight import SECRET
from tools.architecture import commission as architecture
from tools.workspace.discover import valid_workspace_id

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 131072
IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,79}")
AUTOMATED = re.compile(r"tests/(?:[A-Za-z0-9_]+/)*test_[A-Za-z0-9_]+\.py::(?:[A-Za-z_]\w*::)?test_[A-Za-z0-9_]+")
UNCLEAR = re.compile(r"\b(TBD|TODO|TBC|as appropriate|and so on|etc|as needed)\b", re.I)
FIELDS = {"id", "title", "description", "component", "kind", "depends_on", "files", "checks"}
BEHAVIOUR = {"story", "invocation"}
STAGES = ("plan", "provision", "requirements", "approve-requirement", "architecture", "propose",
          "approve-decision", "handoff", "decompose", "record", "schedule", "dependencies", "progress")


def _text(value, limit=2000):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value
            and all(ch.isprintable() for ch in value))


def _exact(row, required, optional=()):
    if not isinstance(row, dict) or not required <= row.keys() <= required.union(optional):
        raise ValueError("unexpected_or_missing_fields")


def _checks(outcome):
    checks = outcome["checks"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 64:
        raise ValueError("acceptance_criteria_required")
    cases = []
    for n, check in enumerate(checks, 1):
        _exact(check, {"criterion", "test", "polarity"}, {"level", "mode"})
        mode = check.get("mode", "automated")
        level = check.get("level", "story")
        if (not _text(check["criterion"]) or not _text(check["test"], 512)
                or mode not in ("automated", "manual", "external") or level not in LEVELS
                or check["polarity"] not in ("positive", "negative")):
            raise ValueError("invalid_acceptance_case")
        if mode == "automated" and (not AUTOMATED.fullmatch(check["test"])
                or check["test"].split("::")[0] not in outcome["files"]):
            raise ValueError("test_outside_declared_scope")
        cases.append({"id": outcome["id"] + "-AC-" + str(n), "criterion": check["criterion"],
                      "test": check["test"], "level": level, "polarity": check["polarity"],
                      "mode": mode, "evidence": "pending"})
    if len({c["criterion"].casefold() for c in cases}) != len(cases):
        raise ValueError("duplicate_criterion")
    return cases


def _outcome(value):
    _exact(value, FIELDS, {"priority", "resources", "worktree"})
    if (not _text(value["id"], 80) or not _text(value["component"], 80)
            or not IDENTIFIER.fullmatch(value["id"]) or not IDENTIFIER.fullmatch(value["component"])
            or not _text(value["title"], 256) or not _text(value["description"])
            or value.get("priority", "P1") not in ("P0", "P1", "P2", "P3")
            or value["kind"] not in ("cli", "library", "web", "storage", "service", "worker")):
        raise ValueError("invalid_outcome")
    scope_files(value["files"])
    if not isinstance(value["depends_on"], list) or any(not _text(k) or not IDENTIFIER.fullmatch(k) for k in value["depends_on"]):
        raise ValueError("invalid_dependency")
    if len(set(value["depends_on"])) != len(value["depends_on"]):
        raise ValueError("duplicate_dependency")
    cases = _checks(value)
    component = {"id": value["component"], "name": value["title"], "kind": value["kind"],
                 "requirement_refs": [value["id"]], "depends_on": value["depends_on"]}
    req = {"id": value["id"], "title": value["title"], "description": value["description"],
           "acceptance_criteria": [c["criterion"] for c in cases], "status": "proposed",
           "delivery_outcome_v1": deepcopy(value)}
    return req, component, cases


def _issues(value, cases):
    issues = []
    if UNCLEAR.search(value["title"]) or UNCLEAR.search(value["description"]) or any(UNCLEAR.search(c["criterion"]) for c in cases):
        issues.append("clarify_placeholder")
    if len({c["polarity"] for c in cases}) < 2:
        issues.append("review_missing_positive_or_negative_case")
    if len({c["level"] in BEHAVIOUR for c in cases}) > 1:
        issues.append("separate_essential_and_system_outcomes")
    return [{"requirement_id": value["id"], "code": code, "owner": "Mary"} for code in issues]


def _story(row, cases, design):
    component = row["component"]
    return {"files_to_modify": list(row["files"]), "required_tests": [c["test"] for c in cases if c["mode"] == "automated"],
            "required_gates": [c for c in cases if c["mode"] != "automated"],
            "acceptance_trace": cases, "priority": row.get("priority", "P1"),
            "resources": deepcopy(row.get("resources", [])), "worktree": deepcopy(row.get("worktree", [])),
            "interfaces": sorted(i["id"] for i in design["interfaces"]
                                 if component in (i["consumer"], i["provider"])),
            "expected_evidence": ["Exact source and test results for each acceptance case",
                                  "Independent assessment and applicable integration gates"]}


def bind_package(package, decision, selected):
    """Bind work to the approved document and decision at David's existing CAS boundary."""
    if not all("delivery_outcome_v1" in r for r in selected):
        raise ValueError("incomplete_outcome_trace")
    reqs = {r["id"]: r for r in selected}
    design = decision["proposal"]["design"]
    components = {c["id"]: c for c in design["components"]}
    covered = set()
    for story in package["subtasks"]:
        rid, = story["requirement_refs"]
        current = reqs[rid]
        raw = current["delivery_outcome_v1"]
        req, component, cases = _outcome(raw)
        if (_issues(raw, cases) or rid in covered or components[story["architecture_refs"][1]] != component
                or any(current.get(key) != value for key, value in req.items() if key != "status")
                or story["acceptance_criteria"] != req["acceptance_criteria"]):
            raise ValueError("delivery_trace_changed_or_ambiguous")
        covered.add(rid)
        story.update(_story(raw, cases, design), refinement_required=[
            "Confirm scope, implement tests and retain exact evidence", "Delivery readiness and authority"])
    if covered != set(reqs):
        raise ValueError("missing_outcome")
    plan_waves(package["subtasks"])
    return package


def plan_brief(document):
    """Check supplied data and return a reversible proposal. No project reads or grants."""
    raw = canonical(document)
    if len(raw) > MAX_BYTES or SECRET.search(raw):
        raise ValueError("invalid_brief_size_or_sensitive_input")
    _exact(document, {"version", "workspace_id", "title", "rationale", "alternatives", "tradeoffs",
                      "risks", "outcomes", "interfaces"}, {"capacity", "constraints"})
    wid = document["workspace_id"]
    outcomes = document["outcomes"]
    if (type(document["version"]) is not int or document["version"] != 1 or wid == "rig-build"
            or not valid_workspace_id(wid) or not _text(document["title"], 256)
            or not isinstance(outcomes, list) or not 1 <= len(outcomes) <= 30):
        raise ValueError("invalid_project_brief")
    if not _text(document["rationale"]) or any(
            not isinstance(document[k], list) or not all(_text(s, 1000) for s in document[k])
            for k in ("alternatives", "tradeoffs", "risks")):
        raise ValueError("invalid_design_text")
    rows = [_outcome(o) for o in outcomes]
    ids = [r["id"] for r, _, _ in rows]
    if len({rid.casefold() for rid in ids}) != len(ids) or len({c["id"].casefold() for _, c, _ in rows}) != len(rows):
        raise ValueError("duplicate_identity")
    design = {k: deepcopy(document[k]) for k in ("title", "rationale", "alternatives", "tradeoffs", "risks", "interfaces")}
    design["components"] = [c for _, c, _ in rows]
    constraints = deepcopy(document.get("constraints", {"max_components": 30, "required_protocols": [], "forbidden_component_kinds": []}))
    if (not architecture.valid_doc(ROOT, "architecture-design", design)
            or not architecture.valid_doc(ROOT, "architecture-constraints", constraints)):
        raise ValueError("invalid_design_or_constraints")
    empty = {"components": {"items": []}, "interfaces": {"items": []}}
    candidate = {"design": design, "constraints": constraints, "requirement_refs": ids}
    issues = (architecture.constraint_issues(candidate, empty) + architecture.dependency_issues(candidate, empty)
              + architecture.interface_issues(design)[0])
    seen = set()
    for value, (_, _, cases) in zip(outcomes, rows):
        issues.extend(_issues(value, cases))
        name = value["title"].casefold()
        if name in seen:
            issues.append({"code": "duplicate_title", "requirement_id": value["id"], "owner": "Mary"})
        seen.add(name)
    plan = {"brief_sha256": digest(document), "workspace_id": wid, "issues": issues,
            "dispatch_authorised": False, "provider_invocations": 0, "status": "needs_clarification" if issues else "proposed",
            "requirements": {"items": [r for r, _, _ in rows]}, "design": design, "constraints": constraints,
            "stories": [], "waves": [], "conflicts": [], "source": deepcopy(document)}
    if issues:
        return plan
    names = {name: f"PRJ-001.{n}" for n, name in enumerate(sorted(c["id"] for _, c, _ in rows), 1)}
    for value, (req, component, cases) in zip(outcomes, rows):
        plan["stories"].append({"id": names[component["id"]], "parent_id": "PRJ-001", "status": "proposed",
            "dispatchable": False, "title": "Implement " + value["title"], "requirement_refs": [req["id"]],
            "acceptance_criteria": req["acceptance_criteria"], "dependencies": [names[k] for k in component["depends_on"]],
            **_story(value, cases, design)})
    plan["waves"], plan["conflicts"] = plan_waves(plan["stories"], document.get("capacity", 1))
    return plan


def _difference(old, new):
    return {"added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "modified": sorted(k for k in new.keys() & old.keys() if canonical(old[k]) != canonical(new[k]))}


def amendment(original, proposed, expected_digest):
    """Compare two supplied briefs. Story numbers are projections, never stable requirement keys."""
    before = plan_brief(original)
    if _revision(expected_digest) != before["brief_sha256"]:
        raise ValueError("stale_original_brief")
    if before["issues"]:
        raise ValueError("unresolved_original_brief")
    after = plan_brief(proposed)
    if before["workspace_id"] != after["workspace_id"]:
        raise ValueError("amendment_workspace_changed")
    result = dict(workspace_id=before["workspace_id"], original_sha256=before["brief_sha256"],
                  proposed_sha256=after["brief_sha256"], issues=after["issues"],
                  dispatch_authorised=False, provider_invocations=0, approvals_carried_forward=False)
    if after["issues"]:
        return dict(result, status="needs_clarification")
    old, new = ({o["id"]: o for o in doc["outcomes"]} for doc in (original, proposed))
    outcomes = _difference(old, new)
    fields = {k: sorted(key for values in _difference(old[k], new[k]).values() for key in values)
              for k in outcomes["modified"]}
    previous, revised = ({s["requirement_refs"][0]: s for s in p["stories"]} for p in (before, after))
    checks = {}
    for key in sorted(old.keys() | new.keys()):
        # Match text since AC numbers are positional and may be reused after removals.
        prior, updated = ({c["criterion"].casefold(): c for c in stories.get(key, {}).get("acceptance_trace", [])}
                          for stories in (previous, revised))
        changed = [{"before": prior.get(k), "after": updated.get(k)}
                   for k in sorted(prior.keys() | updated.keys()) if prior.get(k) != updated.get(k)]
        if changed:
            checks[key] = changed
    old_edges, new_edges = ({i["id"]: i for i in doc["interfaces"]} for doc in (original, proposed))
    interfaces = _difference(old_edges, new_edges)
    changed_edges = {i for items in interfaces.values() for i in items}
    settings = sorted(k for k in (original.keys() | proposed.keys()) - {"interfaces", "outcomes"}
                      if canonical(original.get(k)) != canonical(proposed.get(k)))
    direct = {k for items in outcomes.values() for k in items}
    if settings:
        direct.update(old.keys() | new.keys())
    dependants = {}
    for rows, edges in ((old, old_edges), (new, new_edges)):
        names = {v["component"]: k for k, v in rows.items()}
        for rid, row in rows.items():
            for dependency in row["depends_on"]:
                dependants.setdefault(names[dependency], set()).add(rid)
        for key in changed_edges & edges.keys():
            direct.update(names[edges[key][side]] for side in ("consumer", "provider"))
    affected = direct.copy()
    pending = list(direct)
    while pending:
        for downstream in dependants.get(pending.pop(), ()):
            if downstream not in affected:
                pending.append(downstream)
                affected.add(downstream)
    # Keep the full wave plan visible. Unaffected prerequisites still require evidence.
    mapping = {rid: {"before": previous.get(rid, {}).get("id"), "after": revised.get(rid, {}).get("id")}
               for rid in sorted(old.keys() | new.keys())}
    return dict(result, status="review_required", changed=expected_digest != after["brief_sha256"],
                outcomes=outcomes, changed_fields=fields, changed_settings=settings, interfaces=interfaces,
                acceptance_changes=checks, direct=sorted(direct), downstream=sorted(affected - direct),
                story_mapping=mapping, reassess=[revised[k]["id"] for k in sorted(affected & revised.keys())],
                previous_waves=before["waves"], waves=after["waves"], conflicts=after["conflicts"])


def approval_request(document, request):
    """Describe the exact independent review requested. Never read or issue approval records."""
    wid = document["workspace_id"]
    fields = request.get("constraints", {})
    if "requirements_change" in fields:
        value = fields["requirements_change"]
        rid = value["change"]["requirement_id"]
        proposed = next(r for r in plan_brief(document)["requirements"]["items"] if r["id"] == rid)
        choice = {"workspace_id": wid, "requirement_id": rid, "target_status": "approved",
                  "expected_revision": value["expected_revision"], "requirement_sha256": digest(proposed)}
        action, resource = "requirements.transition", "requirement_transition"
    elif fields.get("architecture_request", {}).get("mode") == "approve":
        value = fields["architecture_request"]
        choice = architecture.approval_choice(wid, value["decision_id"], value["proposal"], value["expected_revision"])
        action, resource = "architecture.approve_decision", "architecture_decision"
    elif fields.get("delivery_request", {}).get("mode") == "record":
        value = fields["delivery_request"]
        choice = {"workspace_id": wid, **{k: value[k] for k in ("expected_revision", "decision_id",
                                                                  "decision_revision", "package_sha256")}}
        # This client targets reconciliation of its own new-project scaffold only.
        action, resource = "delivery.create_items", "project_backlog_reconciliation"
    else:
        return None
    return {"action": action, "resource": {"resource": resource, **choice}, "target_fingerprint": digest(choice),
            "source_fingerprint": choice["expected_revision"], "basis": "requested_only_verify_against_live_source"}


def recover_brief(plan):
    """Undo the in-memory projection only when neither input nor output has changed."""
    if canonical(plan_brief(plan["source"])) != canonical(plan):
        raise ValueError("edited_projection")
    return deepcopy(plan["source"])


def _ref(value):
    if not _text(value, 200) or "*" in value or SECRET.search(value.encode()):
        raise ValueError("explicit_approval_reference_required")
    return value


def _revision(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("exact_revision_required")
    return value


def stage_request(document, stage, *, requirements=None, inventory=None, decision=None, backlog=None,
                  package=None, approval=None, requirement=None, decision_id="ADR-001"):
    plan = plan_brief(document)
    if plan["issues"]:
        raise ValueError("clarification_required")
    wid = plan["workspace_id"]
    refs = [r["id"] for r in plan["requirements"]["items"]]
    if stage == "provision":
        request = {"workspace_id": wid, "intent": "new_project", "request_id": "brief-" + digest(document)}
        return {"request": request, "name": document["title"], "initial_requirements": plan["requirements"],
                "initial_backlog": {"items": [{"id": "PRJ-001", "title": document["title"], "status": "proposed",
                                               "requirement_refs": sorted(refs)}]}}
    if stage == "requirements":
        fields = {"requirements_input": plan["requirements"]}
    elif stage == "approve-requirement":
        if requirement not in refs:
            raise ValueError("unknown_requirement")
        fields = {"requirements_change": {"expected_revision": _revision(requirements), "approval_ref": _ref(approval),
                  "change": {"requirement_id": requirement, "target_status": "approved", "operation": "transition"}}}
    elif stage in ("architecture", "propose", "approve-decision", "handoff"):
        if not architecture.valid_name(decision_id):
            raise ValueError("invalid_decision")
        base = {"requirements_revision": _revision(requirements), "requirement_refs": refs}
        if stage == "handoff":
            value = {**base, "mode": "handoff", "decision_id": decision_id, "expected_revision": _revision(decision)}
        else:
            spec = {**base, "pattern_id": None, "design": plan["design"], "constraints": plan["constraints"]}
            if stage == "architecture":
                value = {**spec, "mode": "review", "question": None}
            else:
                accepted = stage == "approve-decision"
                value = {"mode": "approve" if accepted else "propose", "decision_id": decision_id,
                         "expected_revision": _revision(decision) if accepted else None,
                         "proposal": {**spec, "inventory_revision": _revision(inventory)},
                         "approval_ref": _ref(approval) if accepted else None}
        fields = {"architecture_request": value}
    elif stage in ("decompose", "record", "schedule", "dependencies", "progress"):
        value = {"mode": "plan" if stage == "schedule" else stage, "expected_revision": _revision(backlog)}
        if stage in ("decompose", "record"):
            if not architecture.valid_name(decision_id):
                raise ValueError("invalid_decision")
            value.update(decision_id=decision_id, decision_revision=_revision(decision))
        if stage == "record":
            value.update(package_sha256=_revision(package), approval_ref=_ref(approval))
        fields = {"delivery_request": value}
    else:
        raise ValueError("unknown_stage")
    return {"workspace_id": wid, "intent": "enhancement", "constraints": fields,
            "request_id": "brief-" + digest([plan["brief_sha256"], stage, fields])}


def trace_results(document, source_sha256, report):
    """Join supplied test identities to explicit cases. This report has no acceptance authority."""
    from collections import Counter
    from engine.regression import canonical_test_node

    plan = plan_brief(document)
    if (plan["issues"] or report.get("workspace_id") != plan["workspace_id"]
            or report.get("brief_sha256") != plan["brief_sha256"]
            or report["source_fingerprint"].get("digest") != _revision(source_sha256)):
        raise ValueError("trace_source_mismatch")
    executed = {}
    if not isinstance(report["executed_tests"], list):
        raise ValueError("invalid_test_record")
    for row in report["executed_tests"]:
        if not _text(row["id"], 1024) or row["outcome"] not in ("passed", "failed", "skipped", "error"):
            raise ValueError("invalid_test_record")
        executed.setdefault(canonical_test_node(row["id"]), []).append(row)
    counts = Counter(canonical_test_node(case["test"]) for story in plan["stories"]
                     for case in story["acceptance_trace"] if case["mode"] == "automated")
    result = {"status": "review_required", "basis": "supplied_test_metadata_only", "dispatch_authorised": False,
              "brief_sha256": plan["brief_sha256"], "source_sha256": source_sha256,
              "observed": [], "unresolved": [], "mandatory_gates": []}
    for story in plan["stories"]:
        for case in story["acceptance_trace"]:
            ref = {"story": story["id"], "requirement": story["requirement_refs"][0], "case": case["id"],
                   "mode": case["mode"], "planned": case["test"]}
            if case["mode"] != "automated":
                result["mandatory_gates"].append(ref)
                continue
            key = canonical_test_node(case["test"])
            matches = executed.get(key, [])
            if counts[key] > 1 or len(matches) > 1:
                result["unresolved"].append({**ref, "reason": "ambiguous_mapping"})
            elif not matches or matches[0]["outcome"] != "passed":
                result["unresolved"].append({**ref, "reason": matches[0]["outcome"] if matches else "missing"})
            else:
                result["observed"].append({**ref, "exact_node": matches[0]["id"]})
    return result


def _no_duplicate_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_keys")
    return result


def main(argv=None):
    from engine.adam_intake import preview_adam_request, submit_adam_request
    parser = argparse.ArgumentParser(description="Review a project brief on stdin. Grants and approvals are never issued here.")
    parser.add_argument("stage", choices=(*STAGES, "amend", "recover", "refine", "review-split", "triage", "trace"))
    for field in ("requirements", "inventory", "decision", "backlog", "package", "approval", "requirement"):
        parser.add_argument("--" + field)
    parser.add_argument("--decision-id", default="ADR-001")
    parser.add_argument("--submit", metavar="PREVIEW_SHA256")
    args = vars(parser.parse_args(argv))
    stage, submit = args.pop("stage"), args.pop("submit")
    try:
        if submit is not None and stage in ("plan", "amend", "recover", "refine", "review-split", "triage", "trace"):
            raise ValueError("projection_only")
        limit = 32 * MAX_BYTES if stage == "recover" else MAX_BYTES
        if stage == "amend":
            limit = 3 * MAX_BYTES
        if stage in ("review-split", "triage", "trace"):
            limit = 16 * 1024 * 1024
        data = sys.stdin.buffer.read(limit + 1)
        if len(data) > limit:
            raise ValueError("input_limit")
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_pairs)
        if stage == "recover":
            print(json.dumps(recover_brief(doc), indent=2))
            return 0
        if stage == "amend":
            _exact(doc, {"original", "proposed", "expected_digest"})
            result = amendment(**doc)
        elif stage == "trace":
            _exact(doc, {"document", "source_sha256", "report"})
            result = trace_results(**doc)
        elif stage == "refine":
            _exact(doc, {"task", "allocations", "expected_digest"})
            if SECRET.search(data):
                raise ValueError("sensitive_input")
            result = stage_refinement(**doc)
        elif stage == "triage":
            _exact(doc, {"backlog", "task_ids"}, {"previous", "capacity", "milestones", "releases"})
            result = triage(**doc)
        elif stage == "review-split":
            _exact(doc, {"backlog", "proposal", "current_sha256"}, {"milestones", "releases"})
            result = review_refinement(**doc)
        elif stage == "plan":
            result = plan_brief(doc)
        else:
            request = stage_request(doc, stage, **args)
            result = preview_adam_request(request)
            if result.get("status") == "preview":
                approval = approval_request(doc, request)
                if approval:
                    result["independent_review"] = approval
                result["preview_sha256"] = digest([request, result])
                if submit is not None:
                    if _revision(submit) != result["preview_sha256"]:
                        raise ValueError("stale_preview")
                    result = submit_adam_request(request)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] in {"preview", "proposed", "provisioned", "needs_confirmation", "independent_review_required", "review_required",
                    "requirements_updated", "architecture_updated", "architecture_handed_off",
                    "delivery_planned", "delivery_updated"} else 2
    except (TypeError, KeyError, ValueError, OSError, RecursionError, AttributeError) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch(r"[a-z_]{2,80}", str(exc)) else "invalid_brief_revision_or_request"
        print(json.dumps({"status": "blocked", "reason_code": code}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
