"""Run a bounded David plan through the registered workflow dispatcher.

The JSON document is untrusted. A plan digest never authorises itself. The
current delivery grants bind the exact project, workflow, plan and recipient.
Every tool still receives its own live, principal-specific permission checker.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from hashlib import sha256
import json
import os
import sys
import time
from uuid import uuid4

from engine import coordination as kernel
from engine.cli import _permission_check
from engine.commissioned_inputs import canonical, digest
from engine.foundation import discover
from engine.grants import LazyGrantStore
from engine.registry import ROOT
from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore


def validate(plan, payloads):
    kernel._check_plan(plan)
    registered = {v["id"] for _, v in discover(ROOT)}
    if plan["project"] not in registered or set(payloads) != {t["id"] for t in plan["tasks"]}:
        raise ValueError("unregistered_project_or_input")
    for task in plan["tasks"]:
        kernel._agent(task)
        value = payloads[task["id"]]
        if (not isinstance(value, dict) or value.get("workspace_id", plan["project"]) != plan["project"]
                or len(canonical(value)) > 262144 or kernel.SECRET.search(canonical(value))
                or digest(value) != task["input_sha256"]
                or any(ref["project"] not in registered for ref in task["references"])):
            raise ValueError("invalid_input_or_project")


def request_scope(plan, task=None, reference=None, *, source=False, recovery=None):
    scope = dict(resource="coordination_plan", project=plan["project"], workflow=plan["workflow"],
                 plan=digest(plan), policy=kernel.VERSION)
    if task:
        scope.update(task=task["id"], actor=task["actor"], instance=task["instance"],
                     skill=task["skill"], input_sha256=task["input_sha256"])
    if reference:
        scope.update(reference=digest(reference), source=reference["project"],
                     resource="coordination_export" if source else "coordination_import")
    if recovery:
        scope.update(resource="coordination_reconciliation", decision=digest(recovery))
    return scope


def preview(plan, payloads):
    validate(plan, payloads)
    scopes = [request_scope(plan)]
    for task in plan["tasks"]:
        scopes.append(request_scope(plan, task))
        for ref in task["references"]:
            scopes.extend(request_scope(plan, task, ref, source=flag) for flag in (False, True))
    return dict(plan=digest(plan), scopes=scopes, authority_issued=False,
                skill_permissions="independently checked at dispatch", provider_invocations=0)


def _granted(checker, operation, permission, scope):
    manifest = json.loads((ROOT/"tools"/"delivery"/"manifests"/(operation + ".json")).read_bytes())
    if manifest["id"] != "delivery." + operation or manifest["status"] != "active":
        return False
    result = checker(dict(tool_registration=manifest, permission=permission, scope=scope))
    return result.allowed is True and result.reason_code == "allowed"


def completion(database, ref):
    """Export one bounded, deterministic receipt. Never read project file paths."""
    history = kernel.replay(database, ref["project"], ref["workflow"], ref["task"])
    if history["history"][-1]["state"] != "completed":
        raise ValueError("upstream_incomplete")
    for seq, event in kernel._events(database, ref["project"], workflow=ref["workflow"],
                                     task=ref["task"], limit=10000):
        if event["reason"] == "completed" and event["instance"] == ref["instance"]:
            return canonical(dict(project=ref["project"], workflow=ref["workflow"], task=ref["task"],
                                  instance=ref["instance"], state="completed", sequence=seq,
                                  plan=history["plan"], evidence=event.get("evidence") or event.get("receipt")))
    raise ValueError("upstream_unavailable")


def _capacity():
    try:
        count = os.cpu_count()
        if not count:
            raise ValueError
        available = min(32, max(1, count - 1))
    except (OSError, ValueError):
        available = 0
    return {"at": int(time.time()), "slots": available}


def run(plan, payloads, *, store, grants, observe=_capacity, recovery=None):
    """One finite pass. No worker can install a grant or change David's plan."""
    from copy import deepcopy
    plan, payloads = deepcopy(plan), deepcopy(payloads)
    validate(plan, payloads)
    tasks = {row["id"]: row for row in plan["tasks"]}
    def check(actor, project):
        return _permission_check(grants, actor, plan["workflow"], project, repo_root=ROOT)

    def allow(request):
        task, ref = request["task"], request.get("reference")
        if request["action"] not in {"plan", "claim", "start", "query", "recover", "dependency", "read", "reconcile"}:
            return False
        if ref and not _granted(check("delivery", ref["project"]), "build_dependency_graph",
                                "backlog.read", request_scope(plan, task, ref, source=True)):
            return False
        rec = request.get("command") if request["action"] == "reconcile" else None
        return _granted(check("delivery", plan["project"]), "calculate_schedule", "delivery.plan",
                        request_scope(plan, task, ref, recovery=rec))

    def verify(request):
        if request["action"] == "dependency":
            ref = request["reference"]
            try:
                return sha256(completion(store.database, ref)).hexdigest() == ref["sha256"]
            except (OSError, ValueError, LookupError):
                return False
        if request["action"] != "reconcile":
            return False
        # A receipt is a separately authorised observation by Quality. It cannot execute rollback.
        actual = {key: request[key] for key in ("plan", "effect", "outcome", "receipt")}
        scope = request_scope(plan, request["task"], recovery=actual)
        from engine.regression import trusted_approval_store
        from engine.regression import _approved
        approvals = trusted_approval_store(ROOT)
        record = approvals.lookup("coordination-" + request["receipt"]) if approvals else None
        return bool(record and record.get("resource") == scope and
                    _approved(record, action="quality.assess", principal="quality", fingerprint=digest(actual)))

    host = kernel.Coordinator(store, plan, approved_digest=digest(plan), authorize=allow,
                              observe=observe, verify=verify)
    base = dict(version=kernel.VERSION, plan=host.key)
    host.recover()
    if recovery is not None:
        if not isinstance(recovery, dict) or recovery.get("op") != "reconcile":
            raise ValueError("reconciliation_command_required")
        return host.command(recovery)
    def start(claim):
        task = tasks[claim["task"]]
        for ref in task["references"]:
            host.handover(task["id"], task["instance"], ref, lambda r: completion(store.database, r))
        cmd = dict(base, id="run-" + digest([task["id"], claim["revision"]]), op="start",
                   task=task["id"], revision=claim["revision"])
        return host.command(cmd, payload=payloads[task["id"]],
                            permission_check=check(task["actor"], plan["project"]))

    outcomes = []
    with ThreadPoolExecutor(max_workers=plan["capacity"]) as pool:
        for _ in range(len(tasks)):
            wave = []
            for _ in range(plan["capacity"]):
                claim = host.command(dict(base, op="claim", id=uuid4().hex))
                if claim["state"] != "claimed":
                    break
                wave.append(claim)
            if not wave:
                break
            futures = [pool.submit(copy_context().run, start, c) for c in wave]
            results = [f.result() for f in futures]
            outcomes.extend(results)
            if not any(x["state"] == "completed" for x in results):
                break
    states = {tid: host.query(tid)["state"] for tid in tasks}
    return dict(plan=host.key, states=states, dispatched=sum(r["state"] in ("completed", "uncertain")
                for r in outcomes), status="completed" if set(states.values()) == {"completed"} else "review_required",
                release_authorised=False)


ANALYSIS_FLOW = "coordination.review"
ANALYSIS_TOOL = "knowledge.detect_supplied_patterns"


def review_scope(project):
    return dict(resource="coordination_history", workspace_id=project, limit="200", version=kernel.VERSION)


def analyse(project, *, store, grants, preview_only=False):
    """Khwarizmi reviews only a bounded projection. Never provide raw events or invoke AI."""
    from engine.commissioned_inputs import exact_scope
    from engine.workflow import execute_registered_skill
    if project not in {v["id"] for _,v in discover(ROOT)}:
        raise PermissionError("unknown_project")
    checking = _permission_check(grants,"knowledge",ANALYSIS_FLOW,project)
    tool = json.loads((ROOT/"tools/knowledge/manifests/detect_supplied_patterns.json").read_bytes())
    def read_permitted():
        decision = checking(dict(tool_registration=tool, permission="knowledge.read", scope=review_scope(project)))
        if not decision.allowed or decision.reason_code != "allowed":
            raise PermissionError("history_access_required")
    read_permitted()
    view = kernel.intelligence(store.database,project)
    if view["status"] != "current":
        raise ValueError("current_projection_required")
    # The registered detector's schema requires a per-record token count. Only
    # deterministic scheduler transitions qualify. Never infer any agent's usage.
    entries = [dict(id="event-"+v["record"], status=v["state"], category=v["reason"], tokens=0)
               for v in view["history"] if not v["ai_assisted"] and v["reason"] in kernel.ACTIONS]
    payload = dict(workspace_id=project,input=dict(records=entries,threshold=1))
    scopes = exact_scope(payload, ANALYSIS_TOOL, ["knowledge.read"])
    if not scopes:
        raise ValueError("invalid_analysis_scope")
    result = dict(workspace=project, observed=view["observed"], truncated=view["truncated"],
                  analysis_scope=scopes["knowledge.read"], source="event_outbox",
                  provider_invocations=0, ai_decision="deterministic_counts_sufficient",
                  actions_authorised=False)
    read_permitted()
    if preview_only:
        return dict(**result, status="review_only")
    if not entries:
        return dict(**result, status="no_deterministic_findings", signals=[])
    skill = "knowledge.detect_patterns"
    agent = kernel._agent(dict(actor="knowledge",skill=skill))
    review = execute_registered_skill(agent,skill,payload, workflow_id=ANALYSIS_FLOW,
                state_store=store, permission_check=checking,
                idempotency_key=digest([ANALYSIS_FLOW,kernel.VERSION,project,payload]),
                max_attempts=1,time_limit_seconds=90)
    read_permitted()
    if review["status"] != "success" or review["output"].get("status") != "ok":
        raise PermissionError("knowledge_review_denied")
    rows = review["output"]["result"]["repeated"]
    signals = [dict(reason=row["category"], count=row["count"], action=kernel.ACTIONS[row["category"]],
                    events=[e["id"] for e in entries if e["category"] == row["category"]]) for row in rows]
    signals.sort(key=lambda r:(-r["count"],kernel.RANK[r["reason"]],r["reason"]))
    return dict(**result, status="reviewed", signals=signals, execution=review["execution_id"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "run", "reconcile", "history-scope", "analysis-preview", "analyse"))
    args = parser.parse_args()
    from engine.structured_host import _unique_keys
    raw = sys.stdin.buffer.read(2_000_001)
    if len(raw) > 2_000_000:
        raise SystemExit("Input too large")
    data = json.loads(raw, object_pairs_hook=_unique_keys)
    if args.action in {"history-scope", "analysis-preview", "analyse"}:
        if set(data) != {"project"} or not kernel.PROJECT.fullmatch(data["project"]):
            raise SystemExit("Supply one registered project")
        result = (review_scope(data["project"]) if args.action=="history-scope" else
                  analyse(data["project"], store=ExecutionStateStore(shared_state_database(ROOT)),
                          grants=LazyGrantStore(ROOT), preview_only=args.action=="analysis-preview"))
        print(json.dumps(result, indent=2))
        return
    expected = {"plan", "inputs"} | ({"command"} if args.action == "reconcile" else set())
    if set(data) != expected:
        raise SystemExit("Unexpected document fields")
    plan, payloads = data["plan"], data["inputs"]
    if args.action == "preview":
        result = preview(plan, payloads)
    else:
        result = run(plan, payloads, store=ExecutionStateStore(shared_state_database(ROOT)),
                     grants=LazyGrantStore(ROOT), recovery=data.get("command"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
