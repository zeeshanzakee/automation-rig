"""David's project planning: canonical backlog, exact revisions, no dispatch."""
from __future__ import annotations
from copy import deepcopy
import json
from pathlib import Path
from engine.backlog import (validate_backlog, flatten_items, dependency_is_satisfied,
                            dependency_hold_is_recheckable, _backlog_lock, _atomic_write)
from engine.permissions import PermissionDecision
from engine.platform_support import native_effects_supported
from tools.architecture import commission as a

ROOT=Path(__file__).resolve().parents[2]
PERMISSIONS={
    "match_work_patterns":["backlog.read","requirements.read","architecture.read","approval.read","filesystem.read"],
    "create_items":["backlog.read","backlog.write","requirements.read","architecture.read","approval.read","filesystem.read","filesystem.write","filesystem.create"],
    "calculate_schedule":["backlog.read","delivery.plan","filesystem.read"],
    "build_dependency_graph":["backlog.read","filesystem.read"],
    "calculate_progress":["backlog.read","filesystem.read"],
}
ADR_OPS={"match_work_patterns","create_items"}

def scope_for(payload,root,op):
    try:
        root=Path(root).resolve(strict=True);wid=payload["workspace_id"];w=a._workspace(root,wid)
        scope={"resource":"project_delivery_planning","operation":op,"workspace_id":wid,
               "backlog_path":str(w/"backlog.json"),"project_path":str(w/"project.json"),"request_sha256":a.digest(payload)}
        if op in ADR_OPS:
            paths=a._paths(root,wid,payload["decision_id"])
            scope.update({k+"_path":v for k,v in paths.items()});scope["pattern_path"]=str(root/"templates/architecture/patterns.json")
        if op=="create_items":scope["lock_path"]=str(w/".rig/backlog.lock")
        return {p:dict(scope) for p in PERMISSIONS[op]}
    except (ValueError,TypeError,KeyError,OSError):return None

def authorize(payload,context,op):
    scopes=scope_for(payload,ROOT,op);check=context.get("_trusted_permission_check")
    if not scopes or context.get("_trusted_permission_scopes")!=scopes or not callable(check):raise ValueError("scope_unavailable")
    for p,s in scopes.items():
        d=check(p,s)
        if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("permission_denied")

def backlog_snapshot(root,wid):
    w=a._read_workspace(root,wid);path=w/"backlog.json";raw=a.read_exact(path)
    doc=json.loads(raw)
    if len(flatten_items(doc))>1000 or validate_backlog(doc):raise ValueError("invalid_or_oversize_backlog")
    return doc,a.sha(raw)

def graph(doc):
    if validate_backlog(doc):raise ValueError("invalid_backlog_graph")
    rows={r["id"]:r for r in flatten_items(doc)}
    edges={k:sorted(v.get("dependencies",[])) for k,v in rows.items()}
    # Acyclic planning order, not runtime admission. No dates guessed.
    remaining=set(rows);layers=[];processed=set()
    while remaining:
        layer=sorted(k for k in remaining if set(edges[k])<=processed)
        if not layer:raise ValueError("dependency_cycle")
        layers.append(layer);processed.update(layer);remaining.difference_update(layer)
    blockers=[]
    for k,r in sorted(rows.items()):
        if r.get("subtasks"):continue
        pending=[d for d in edges[k] if not dependency_is_satisfied(rows[d])]
        if pending or r["status"]=="blocked":
            blockers.append({"id":k,"pending_dependencies":pending,"hold":"dependency_only" if dependency_hold_is_recheckable(r) else "unclassified_or_manual" if r["status"]=="blocked" else "not_verified"})
    return {"layers":layers,"edges":[{"id":k,"depends_on":v} for k,v in sorted(edges.items())],"blockers":blockers}

def progress(doc):
    if validate_backlog(doc):raise ValueError("invalid_backlog")
    counts={s:0 for s in ("proposed","ready","active","blocked","verified","done")}
    for row in flatten_items(doc):
        if not row.get("subtasks"):counts[row["status"]]+=1
    return {"counts":counts,"total":sum(counts.values()),"basis":"recorded_lifecycle_status_not_independent_acceptance"}

def decomposition(doc,decision,requirements):
    """One bounded package from an approved ADR; no generated acceptance or evidence."""
    proposal=decision["proposal"];refs=set(proposal["requirement_refs"])
    existing=flatten_items(doc)
    covered={ref for r in existing if not r.get("subtasks") for ref in r.get("requirement_refs",[])}
    # Existing mapped requirements need review rather than duplicating stories.
    if refs&covered:raise ValueError("existing_requirement_traceability_requires_review")
    selected=a.select_requirements(requirements,proposal["requirement_refs"])
    req={r["id"]:r for r in selected};components=proposal["design"]["components"]
    parent="WORK-"+a.digest({"decision":decision["id"],"proposal":proposal})[:16].upper()
    ids={c["id"]:parent+"."+str(i+1) for i,c in enumerate(sorted(components,key=lambda c:c["id"]))}
    children=[]
    for c in sorted(components,key=lambda x:x["id"]):
        rrefs=c["requirement_refs"]
        if not rrefs or any(r not in req for r in rrefs):raise ValueError("component_requirement_mapping_missing")
        if c["kind"]=="external" or any(dep not in ids for dep in c["depends_on"]):raise ValueError("external_or_existing_dependency_requires_review")
        criteria=list(dict.fromkeys(x for ref in rrefs for x in req[ref]["acceptance_criteria"]))
        children.append({"id":ids[c["id"]],"parent_id":parent,"title":"Implement "+c["name"],"status":"proposed",
             "type":"implementation","classification":"feature","dispatchable":False,"owner":"Idris",
             "requirement_refs":rrefs,"architecture_refs":[decision["id"],c["id"]],
             "acceptance_criteria":criteria,"dependencies":[ids[dep] for dep in c["depends_on"]],
             "refinement_required":["exact implementation scope","test specification and evidence mapping","delivery readiness and authority"]})
    if not children:raise ValueError("no_component_work")
    package={"id":parent,"title":proposal["design"]["title"],"status":"proposed","dispatchable":False,
             "classification":"feature","architecture_refs":[decision["id"]],"subtasks":children}
    candidate=deepcopy(doc);candidate["items"].append(package)
    if validate_backlog(candidate):raise ValueError("candidate_backlog_invalid")
    return package

def read_current(payload,op):
    doc,rev=backlog_snapshot(ROOT,payload["workspace_id"])
    if rev!=payload["expected_revision"]:raise ValueError("backlog_revision_changed")
    if op not in ADR_OPS:return doc,rev,None
    d,_=a.read_approved(ROOT,payload["workspace_id"],payload["decision_id"],payload["decision_revision"])
    req,reqrev=a.read_requirements(ROOT,payload["workspace_id"])
    if reqrev!=d["proposal"]["requirements_revision"]:raise ValueError("requirements_revision_changed")
    return doc,rev,decomposition(doc,d,req)

def approval_choice(payload,package):
    return {k:payload[k] for k in ("workspace_id","expected_revision","decision_id","decision_revision")}|{"package_sha256":a.digest(package)}

def approval_valid(payload,package):
    from engine.regression import trusted_approval_store,_approved
    choice=approval_choice(payload,package);fp=a.digest(choice)
    store=trusted_approval_store(ROOT);record=store.lookup(payload["approval_ref"]) if store else None
    return bool(_approved(record,action="delivery.create_items",principal="delivery",fingerprint=fp)
       and record.get("resource")=={"resource":"project_backlog_addition",**choice}
       and record.get("source_fingerprint")==payload["expected_revision"] and record.get("target_fingerprint")==fp)

def run(payload,context,op):
    effect_attempted=False
    try:
        if not native_effects_supported():raise ValueError("platform_native_effects_unavailable")
        authorize(payload,context,op)
        doc,rev,package=read_current(payload,op)
        if op=="create_items":
            if payload["package_sha256"]!=a.digest(package) or not approval_valid(payload,package):raise ValueError("independent_approval_required")
            w=a._workspace(ROOT,payload["workspace_id"]);state=w/".rig"
            if state.resolve(strict=True)!=state or not state.is_dir():raise ValueError("backlog_lock_unavailable")
            lock=state/"backlog.lock"
            if lock.is_symlink() or (lock.exists() and (not lock.is_file() or lock.stat().st_nlink!=1)):raise ValueError("invalid_lock")
            with _backlog_lock(lock):
                authorize(payload,context,op);current,rev,p=read_current(payload,op)
                if p!=package or not approval_valid(payload,p):raise ValueError("approval_or_preimage_changed")
                current["items"].append({**p,"delivery_proposal_approval":{"approval_ref":payload["approval_ref"],"proposal_sha256":a.digest(p),"source_revision":rev,"decision_revision":payload["decision_revision"]}})
                if validate_backlog(current):raise ValueError("invalid_candidate")
                raw=a.canonical(current)+b"\n"
                if len(raw)>1048576:raise ValueError("backlog_limit")
                effect_attempted=True
                _atomic_write(w/"backlog.json",raw)
                return {"status":"ok","reason_code":"proposals_recorded","revision":a.sha(raw),"data":{"package":p,"package_sha256":a.digest(p),"dispatch_authorised":False}}
        if op=="match_work_patterns":data={"package":package,"package_sha256":a.digest(package),"dispatch_authorised":False}
        elif op=="calculate_schedule":data={**graph(doc),"dispatch_authorised":False,"basis":"dependency_order_only_not_dates_or_capacity"}
        elif op=="build_dependency_graph":data=graph(doc)
        else:data=progress(doc)
        authorize(payload,context,op)
        _,observed,p=read_current(payload,op)
        if observed!=rev or p!=package:raise ValueError("planning_preimage_changed")
        if len(a.canonical(data))>1048576:raise ValueError("output_limit")
        return {"status":"ok","reason_code":"review_required","revision":rev,"data":data}
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,RecursionError):
        return {"status":"blocked","reason_code":"backlog_effect_reconciliation_required" if effect_attempted else "planning_denied_stale_or_requires_review"}

def match_work_patterns(p,c):return run(p,c,"match_work_patterns")
def create_items(p,c):return run(p,c,"create_items")
def calculate_schedule(p,c):return run(p,c,"calculate_schedule")
def build_dependency_graph(p,c):return run(p,c,"build_dependency_graph")
def calculate_progress(p,c):return run(p,c,"calculate_progress")
