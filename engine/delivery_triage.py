"""Pure routing decisions. No runtime grants or side effects."""
def route(items, *, remaining, previous=False):
    if not items or set(items)-{"architecture","contracts","coverage","traceability"}:
        return {"stop":"independent_triage_required"}
    work=[]
    for category in sorted(items):
        status=items[category]["status"]
        if status not in ("finding","insufficient_evidence"):
            return {"stop":"unknown_finding"}
        if category=="traceability":
            work.append("david")
        elif category=="coverage" or status=="insufficient_evidence":
            work.append("noah")
        elif category=="architecture":
            work.extend(["aharon","idris"])
        else:
            work.append("idris")
    if previous:
        return {"stop":"repeated_candidate"}
    owners=[x for x in ("david","aharon","idris","noah","solomon") if x in work or x in ("noah","solomon")]
    if remaining < 2+int("idris" in owners):
        return {"stop":"reserve_independent_review_and_acceptance"}
    return {"owners":owners}


def resolve_failure(record, payload, cases, *, receipt=None):
    """Validate a persisted denial against an ordered suite. Never retry an unknown effect."""
    from engine.commissioned_inputs import digest
    if record is None or record.status != "reconciliation_required" or not record.steps:
        return ()
    last = record.steps[-1].get("checkpoint", {}).get("last_outcome") or {}
    evidence = last.get("evidence", {})
    if (record.task.get("input") != payload or record.task.get("runtime_skill_owner") != "testing"
            or last.get("status") != "denied" or last.get("error", {}).get("business_status") != "blocked"
            or evidence.get("binding") != "tools.project.native:test"):
        return ()
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        return ()
    if not receipt or receipt.get("input_sha256") != digest(payload):
        return ()
    failed = receipt.get("failed")
    if (not isinstance(failed,list) or not failed or failed != [k for k in ids if k in failed]
            or receipt.get("suite_ids") != ids):
        return ()
    business = {"status":"blocked","reason_code":"project_behavioral_tests_failed:"+",".join(failed)}
    return tuple(failed) if digest(business)==evidence.get("output_sha256") else ()


def readiness(items, requirements, *, workspace, complete):
    """Project-scoped declarations only. Never infer a grant, eligibility or verification."""
    from collections import Counter
    from graphlib import TopologicalSorter, CycleError

    def refs(values):
        return [x for x in values if isinstance(x,str)] if isinstance(values,list) else []

    index={i["id"]:i for i in items}
    counts=Counter(r["id"] for r in requirements if r.get("id"))
    req={r["id"]:r for r in requirements if r.get("id") and counts[r["id"]]==1}
    graph={k:set(refs(v.get("dependencies"))) for k,v in index.items() if v.get("status") not in {"verified","cancelled"}}
    sorter=TopologicalSorter({k:v.intersection(graph) for k,v in graph.items()})
    try:
        sorter.prepare()
    except CycleError:
        pass
    pending=set(graph)
    while sorter.is_active():
        ready=sorter.get_ready()
        if not ready:break
        pending.difference_update(ready)
        sorter.done(*ready)
    result=[]
    for k,item in index.items():
        if item.get("subtasks") or item.get("status") in {"verified","cancelled"}:
            continue
        issues=[]
        def add(agent,code):
            issues.append({"owner":agent,"reason":code})
        if item.get("status")=="active":
            add("David","check_active_ownership")
        elif item.get("status")=="blocked":
            add("David","explicit_hold")
        if k in pending:add("David","dependency_cycle_or_downstream")
        if graph[k]-index.keys():add("David","missing_dependency")
        if any(index[d].get("status")!="verified" for d in graph[k] if d in index):
            add("David","dependency_not_verified")
        targets=refs(item.get("requirement_refs"))
        if not complete:add("Mary","requirements_unavailable")
        elif not targets or any(t not in req for t in targets):add("Mary","requirements_mapping_incomplete")
        elif any(req[t].get("status") not in ("approved","verified") for t in targets):
            add("Mary","requirement_approval_unconfirmed")
        if not item.get("architecture_refs"):add("Aharon","architecture_link_missing")
        if not item.get("acceptance_criteria") and not item.get("acceptance_criteria_refs"):
            add("Mary","criteria_mapping_missing")
        if not item.get("test_refs") and not item.get("required_tests"):add("Noah","test_mapping_missing")
        if isinstance(item.get("external_delivery"),dict) and item["external_delivery"].get("status"):
            add("Solomon","reconcile_prior_delivery")
        if workspace!="rig-build" and (workspace,k)!=("showcase-csv","PRJ-001"):
            add("David","native_project_adapter_unconfirmed")
        if not issues:add("David","run_registered_admission")
        result.append({"id":k,"reviewers":list(dict.fromkeys(i["owner"] for i in issues)),
                       "reasons":[i["reason"] for i in issues],"status":item.get("status")})
    return result


def portfolio(projects):
    """Interleave workspaces within priority bands. Never confer authority."""
    from collections import defaultdict, deque
    bands = defaultdict(lambda: defaultdict(deque))
    rows = []
    for project in projects:
        workspace = project["manifest"]["id"]
        handoffs = {item["id"]: item for item in project["handoffs"]}
        for item in project["backlog"]:
            if item["status"] in {"verified","cancelled"}:
                continue
            handoff = handoffs[item["id"]]
            reasons = handoff["reasons"]
            pending = item["unverified_dependencies"]
            priority = str(item.get("priority", "")).upper()
            priority = priority if priority in ("P0", "P1", "P2", "P3") else "unranked"
            row = dict(workspace=workspace, id=item["id"], priority=priority,
                       owner=handoff["reviewers"][0], reason=reasons[0],
                       pending=pending, position=None, dispatch_authorised=False)
            if item["status"] in ("active", "blocked") or "reconcile_prior_delivery" in reasons:
                row["queue"] = "reconcile"
            elif pending or "dependency_cycle_or_downstream" in reasons:
                row["queue"] = "waiting"
            else:
                row["queue"] = "admission" if reasons == ["run_registered_admission"] else "refine"
                bands[priority][workspace].append(row)
            rows.append(row)
    position = 0
    for priority in sorted(bands):
        queues = bands[priority]
        active = deque(sorted(queues))
        while active:
            workspace = active.popleft()
            queue = queues[workspace]
            position += 1
            queue.popleft()["position"] = position
            if queue:
                active.append(workspace)
    return sorted(rows, key=lambda r: (r["position"] or position+1, r["workspace"], r["id"]))
