"""David's review queue and lossless Rig Build proposals. No delivery or promotion."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from engine.backlog import flatten_items, dependency_hold_is_recheckable
from engine.cli import _permission_check
from engine.commissioned_inputs import digest
from engine.coordination import _agent
from engine.grants import LazyGrantStore
from engine.obligation_graph import stage_refinement, review_refinement, triage
from engine.planning import load_planning_baseline, derive_milestone_closures, validate_planning_baseline
from engine.registry import ROOT
from engine.regression import trusted_approval_store, _approved
from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore
from engine.workflow import execute_registered_skill

FLOW = "delivery.refinement"
WID = "rig-build"
FILES = {"backlog": "backlog.json", "requirements": "requirements/functional.json",
         "acceptance_criteria": "requirements/acceptance_criteria.json",
         "test_specifications": "requirements/test_specifications.json",
         "traceability": "requirements/traceability.json", "dependencies": "delivery/dependencies.json",
         "epics": "delivery/epics.json", "milestones": "delivery/milestones.json"}
MARY_SCOPE = dict(resource="requirements_input", workspace_id=WID, operation="check_gaps")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _invoke(actor, skill, payload, identity, grants, store):
    agent = _agent(dict(actor=actor, skill=skill))
    result = execute_registered_skill(
        agent, skill, payload, workflow_id=FLOW, state_store=store,
        permission_check=_permission_check(grants, actor, FLOW, WID),
        idempotency_key=digest([identity, actor, skill, payload]), max_attempts=1, time_limit_seconds=90)
    require(result.get("status") == "success", actor + "_review_unavailable")
    return result["output"]


def _mary(tasks, identity, grants, store):
    fields = ("id", "title", "description", "acceptance_criteria")
    rows = [{k: row[k] for k in fields if k in row} for row in tasks]
    return _invoke("requirements", "requirements.validate",
                   dict(workspace_id=WID, document={"items": rows}, required_nfr=[]), identity, grants, store)


def diagnose(base, queue, grants, store):
    """Recalculate waves without reissuing an unchanged or held selection."""
    require(set(queue) <= {"tasks", "previous", "capacity"}, "unknown_queue_field")
    tasks = {t["id"]: t for t in flatten_items(base.backlog)}
    previous = queue.get("previous")
    result = triage(base.backlog, queue["tasks"], capacity=queue.get("capacity", 1),
                    milestones=base.milestones["items"], releases=base.releases["items"])
    key = result["next_review"]["source_sha256"]
    held = []
    if previous and previous.get("source_sha256") == key:
        held = previous.get("referred", []) + ([previous["candidate"]] if previous["candidate"] else [])
        require(all(t in queue["tasks"] for t in held), "unknown_referral")
        held = list(dict.fromkeys(held))
        for tid in held:
            result["referrals"].append(dict(id=tid, reasons=[
                dict(owner="Mary", code="review_repeated_unchanged_selection")]))
        remaining = [t for t in queue["tasks"] if t not in held]
        other = triage(base.backlog, remaining, capacity=queue.get("capacity", 1),
                       milestones=base.milestones["items"], releases=base.releases["items"]) if remaining else {}
        waves = result["waves_for_review"] = other.get("waves_for_review", [])
        result["conflicts"] = other.get("conflicts", [])
        result["all_work_blocked"] = not waves
        result["next_review"]["candidate"] = waves[0][0] if waves else None
    result["next_review"]["referred"] = held
    referrals = []
    for row in result["referrals"]:
        task = tasks[row["id"]]
        if (task.get("status") == "blocked" and not dependency_hold_is_recheckable(task)
                or row["id"] == "RIG-0008.6"):
            continue
        if (result["all_work_blocked"] or any(r["owner"] == "Mary" or r["code"] == "dependency_not_verified"
                                              for r in row["reasons"])):
            referrals.append(row["id"])
    if referrals:
        try:
            result["mary"] = _mary([tasks[t] for t in sorted(set(referrals))], key, grants, store)
        except (ValueError, PermissionError, RuntimeError):
            result["mary"] = {"complete": False, "status": "review_unavailable"}
    result.update(activation_authorised=False, acceptance_issued=False)
    return result


def _one(rows, **fields):
    subset = [r for r in rows if all(r.get(k) == v for k, v in fields.items())]
    require(len(subset) == 1, "missing_or_ambiguous_link")
    return subset[0]


def _expand(values, old, new):
    return list(dict.fromkeys(y for x in values for y in (new if x == old else [x])))


def project(root, request):
    """Only exact copies of approved obligations can enter this path."""
    require(set(request) == {"task", "allocations", "downstream"}, "invalid_split_request")
    base = load_planning_baseline(root)
    require(not validate_planning_baseline(base, root), "invalid_baseline")
    rows = {r["id"]: r for r in flatten_items(base.backlog)}
    tid = request["task"]
    source = rows[tid]
    require(source.get("type") == "implementation" and source["status"] == "proposed"
            and not any(source.get(k) for k in ("restoration_mandatory", "defect_record", "claim",
                "readiness_hold", "story_refinement", "evidence_ref", "implementation_evidence_ref"))
            and tid not in {"RIG-0008.6", "RIG-0009.25", "RIG-0009.26", "RIG-0009.27"}
            and len(source["test_refs"]) == len(source["acceptance_criteria_refs"]) == 1,
            "explicit_preservation_review_required")
    specs = base.test_specifications["items"]
    spec = _one(specs, id=source["test_refs"][0])
    criteria = base.acceptance_criteria["items"]
    ac = _one(criteria, id=source["acceptance_criteria_refs"][0])
    require(ac["criteria"] == source["acceptance_criteria"], "criterion_text_mismatch")
    traces = json.loads((root/WID/FILES["traceability"]).read_bytes())
    trace = _one(traces["items"], backlog_ref=tid, test_ref=spec["id"], acceptance_criteria_ref=ac["id"],
                 requirement_ref=spec["requirement_ref"])
    cases = {c["id"]: c for c in spec["cases"]}
    require(len(cases) == len(spec["cases"]) and cases, "duplicate_or_missing_cases")
    allocations = deepcopy(request["allocations"])
    require(2 <= len(allocations) <= 32, "split_size")
    tests = [a.pop("tests") for a in allocations]
    require(all(isinstance(v, list) and v and len(v) == len(set(v)) for v in tests)
            and set().union(*tests) == set(cases), "test_obligation_lost")
    require(all(a["level"] == "story" and len(a["title"]) <= 180 for a in allocations), "invalid_child")
    plan = stage_refinement(source, allocations, digest(source))
    checked = review_refinement(base.backlog, plan, digest(base.backlog),
                                base.milestones["items"], base.releases["items"])
    downstream = request["downstream"]
    require(set(downstream) == set(checked["downstream_review"]), "incomplete_downstream_review")
    prefix = tid.split(".")[0] + "."
    seq = max(int(t[len(prefix):]) for t in rows if t.startswith(prefix) and t[len(prefix):].isdigit())
    ids = [prefix + str(seq+i+1) for i in range(len(allocations))]
    require(not set(ids).intersection(rows), "child_id_collision")
    children, mappings, coverage = [], {}, {}
    for i, (new, staged, picked) in enumerate(zip(ids, plan["proposed_children"], tests)):
        aid, test = "AC-"+new, "TST-"+new
        child = {k: deepcopy(v) for k, v in source.items() if not k.startswith("patch") and k not in {
            "commissioning_reconciliation", "outstanding_scope_reconciliation", "criterion_history",
            "operational_followup", "subtasks"}}
        deps = source.get("dependencies", []) + [ids[n-1] for n in allocations[i]["after"]]
        child.update(id=new, parent_id=tid, title=staged["title"], dependencies=deps,
                     acceptance_criteria=staged["acceptance_criteria"], acceptance_criteria_refs=[aid],
                     test_refs=[test], required_tests=_expand(source["required_tests"], spec["id"], [test]),
                     dispatchable=False, refinement_origin=dict(task=tid, ordinals=staged["source_ordinals"],
                                                               cases=picked, acceptance="unassessed"))
        children.append(child)
        mappings[new] = list(picked)
        for n in staged["source_ordinals"]:
            coverage[str(n)] = new
        common = dict(backlog_ref=new, title=child["title"])
        criteria.append(ac | common | dict(id=aid, criteria=child["acceptance_criteria"], status="unverified_current_source"))
        copied = [cases[c] | dict(id=f"{test}-{k:02}", source_case=c) for k, c in enumerate(picked, 1)]
        specs.append(spec | common | dict(id=test, cases=copied, acceptance_criteria_ref=aid,
                                          execution_status="not_run_current_source"))
        traces["items"].append(trace | common | dict(id="TR-"+new, acceptance_criteria_ref=aid, test_ref=test))
        base.dependencies["items"].append(common | dict(id="DEP-"+new, depends_on=deps))
    for consumer, ordinals in downstream.items():
        require(isinstance(ordinals, list) and ordinals and len(set(ordinals)) == len(ordinals)
                and all(type(n) is int and str(n) in coverage for n in ordinals), "invalid_consumer_scope")
        row = rows[consumer]
        require(row["status"] in ("proposed", "ready") or dependency_hold_is_recheckable(row),
                "consumer_in_progress_or_protected")
        row["dependencies"] = _expand(row["dependencies"], tid, [coverage[str(n)] for n in ordinals])
        _one(base.dependencies["items"], backlog_ref=consumer)["depends_on"] = row["dependencies"]
    for group in (base.requirements, base.epics, base.milestones):
        for record in group["items"]:
            if tid in record.get("backlog_refs", []):
                record["backlog_refs"] = _expand(record["backlog_refs"], tid, ids)
            for field in ("acceptance_criteria_refs", "exit_criteria"):
                if ac["id"] in record.get(field, []):
                    record[field] = _expand(record[field], ac["id"], ["AC-"+x for x in ids])
    source.update(type="refinement_parent", dispatchable=False, subtasks=children,
                  preservation=dict(original=plan["original_sha256"], ordinals=coverage, tests=mappings,
                                    downstream=downstream, scheduling_owner="delivery", criteria_owner="requirements"))
    closures, errors = derive_milestone_closures(base.backlog, base.milestones)
    require(not errors, "closure_failed")
    for record in base.milestones["items"]:
        record["dependency_closure_refs"] = list(closures[record["id"]])
    problems = validate_planning_baseline(base, root)
    if problems:
        raise ValueError("invalid_projection_" + problems[0].code)
    docs = {WID+"/"+p: (traces if k == "traceability" else getattr(base,k)) for k,p in FILES.items()}
    return docs, source, children


def _git(root, *args, data=None, index=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                             "-c", "user.name=Rig planning", "-c", "user.email=planning@localhost",
                             *args], cwd=root, env=env, input=data, capture_output=True, timeout=30)
    require(result.returncode == 0, "git_snapshot_or_transaction_conflict")
    return result.stdout.decode().strip()


def _baseline(root):
    head = _git(root, "rev-parse", "HEAD")
    require(_git(root, "rev-parse", "--show-toplevel") == str(root)
            and not _git(root, "status", "--porcelain", "--untracked-files=normal"), "clean_checkout_required")
    for name in (*FILES.values(), "delivery/releases.json", "architecture/approved-extensions.json"):
        path = root/WID/name
        require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 8_000_000
                and _git(root, "hash-object", "--no-filters", WID+"/"+name) ==
                _git(root, "rev-parse", head+":"+WID+"/"+name), "untrusted_planning_file")
    return head


def _snapshot(root, request):
    head = _baseline(root)
    documents, source, children = project(root, request)
    require(_baseline(root) == head, "concurrent_change")
    body = dict(version=1, base=head, task=source["id"], request=digest(request),
                coverage=source["preservation"], outputs={p: digest(d) for p,d in documents.items()})
    identity = digest(body)
    scope = dict(resource="refinement_candidate", workspace_id=WID, plan=identity, task=source["id"])
    ref = "refs/rig/refinements/"+identity
    authority = [dict(actor=actor, tool=tool, permission=p, scope=scope)
                 for actor,tool in (("delivery","delivery.create_items"),("development","git.commit"),
                                    ("requirements","requirements.apply_change"))
                 for p in _manifest(tool)["permissions"] if p != "requirements.transition"]
    return dict(**body, plan=identity, ref=ref, authority=authority, mary_validation=MARY_SCOPE,
                quality_resource=dict(resource="refinement_preservation", task=source["id"], plan=identity),
                acceptance_issued=False, dispatch_authorised=False), documents, source, children


def _manifest(tool):
    domain, name = tool.split(".")
    record = json.loads((ROOT/"tools"/domain/"manifests"/(name+".json")).read_bytes())
    require(record["id"] == tool and record["status"] == "active", "inactive_tool")
    return record


def _authorise(preview, approvals, grants, approval_ref):
    for request in preview["authority"]:
        check = _permission_check(grants, request["actor"], FLOW, WID)
        decision = check(dict(tool_registration=_manifest(request["tool"]),
                              permission=request["permission"], scope=request["scope"]))
        if not decision.allowed or decision.reason_code != "allowed":
            raise PermissionError("refinement_scope_denied")
    record = approvals.lookup(approval_ref) if approvals else None
    if not (_approved(record, action="quality.assess", principal="quality", fingerprint=preview["plan"])
            and record["resource"] == preview["quality_resource"]
            and record["approved_by"] not in ("requirements", "delivery", "development")
            and record.get("approval_ref") == approval_ref):
        raise PermissionError("independent_preservation_review_required")


def _reference(root, name):
    return _git(root, "for-each-ref", "--format=%(objectname)", name)


def transact(root, request, *, expected, approval_ref, grants, approvals, store, rollback=False):
    """Compare and swap only a private planning ref. No checkout, merge or native claim."""
    preview, docs, source, children = _snapshot(root, request)
    require(preview["plan"] == expected, "reviewed_plan_changed")
    _authorise(preview, approvals, grants, approval_ref)
    ref, head = preview["ref"], preview["base"]
    observed = _reference(root, ref)
    if not rollback:
        require(observed != head, "candidate_already_withdrawn")
        require(_mary(children, expected, grants, store)["complete"] is True, "requirements_incomplete")
        before = {str(n): ac for n,ac in enumerate(source["acceptance_criteria"], 1)}
        after = {str(n): ac for child in children for n,ac in
                 zip(child["refinement_origin"]["ordinals"], child["acceptance_criteria"], strict=True)}
        for role in ("delivery", "quality"):
            compared = _invoke(role, "common.compare_artefacts", {"left":before,"right":after},
                               expected, grants, store)
            require(compared.get("equal") is True, "criterion_loss")
    elif observed == head:
        return dict(status="withdrawn", ref=ref, commit=head)
    else:
        require(observed, "unknown_candidate")
    # Original files remain untouched. Write a temporary index and a single child tree.
    with TemporaryDirectory() as directory:
        index = Path(directory)/"index"
        _git(root, "read-tree", head, index=index)
        for path, doc in docs.items():
            data = (json.dumps(doc, indent=2, ensure_ascii=False)+"\n").encode()
            obj = _git(root, "hash-object", "-w", "--stdin", data=data)
            _git(root, "update-index", "--add", "--cacheinfo", "100644,"+obj+","+path, index=index)
        tree = _git(root, "write-tree", index=index)
    message = "Review refinement "+source["id"]+"\n\nPlan "+expected+"\nReview "+digest(approval_ref)
    if observed:
        require(_git(root, "show", "-s", "--format=%P%n%T%n%B", observed) == head+"\n"+tree+"\n"+message,
                "private_ref_conflict")
        if not rollback:
            return dict(status="recovered", ref=ref, commit=observed)
        target, action = head, "withdrawn"
    else:
        target, action = _git(root, "commit-tree", tree, "-p", head, "-m", message), "staged_for_review"
    require(_baseline(root) == head and _reference(root, ref) == observed, "concurrent_change")
    _authorise(preview, approvals, grants, approval_ref)
    update = f"update {ref} {target} {observed}" if observed else f"create {ref} {target}"
    transaction = f"start\nverify HEAD {head}\n{update}\nprepare\ncommit\n"
    _git(root, "update-ref", "--no-deref", "--create-reflog", "--stdin", data=transaction.encode())
    return dict(status=action, ref=ref, commit=target, dispatch_authorised=False, acceptance_issued=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("diagnose","preview","stage","withdraw"))
    parser.add_argument("--plan")
    parser.add_argument("--approval")
    args = parser.parse_args()
    data = sys.stdin.buffer.read(65537)
    require(len(data) <= 65536, "request_too_large")
    request = json.loads(data)
    if args.action == "preview":
        output = _snapshot(ROOT, request)[0]
    else:
        store = ExecutionStateStore(shared_state_database(ROOT))
        grants = LazyGrantStore(ROOT)
        if args.action == "diagnose":
            output = diagnose(load_planning_baseline(ROOT), request, grants, store)
        else:
            output = transact(ROOT, request, expected=args.plan, approval_ref=args.approval,
                              grants=grants, approvals=trusted_approval_store(ROOT), store=store,
                              rollback=args.action == "withdraw")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as e:
        raise SystemExit(str(e) if type(e) in (PermissionError, ValueError) and
                         re.fullmatch("[a-z_]+", str(e)) else "invalid_refinement_or_authority") from None
