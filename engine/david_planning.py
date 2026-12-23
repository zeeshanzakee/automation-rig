"""Registered project delivery route through Adam, not a new orchestrator."""
from pathlib import Path
from collections.abc import Mapping
import json
from jsonschema import Draft202012Validator
from engine.foundation import ROOT
from engine.permissions import PermissionDecision
from engine.grants import LazyGrantStore
from engine.state import ExecutionStateStore
from engine.workflow import execute_registered_skill
from tools.delivery import project_planning as p
from tools.architecture import commission as a
FLOW="david.project_planning"
MODES={"decompose":("decompose","match_work_patterns"),"record":("record_proposals","create_items"),
       "plan":("manage_plan","calculate_schedule"),"dependencies":("resolve_dependencies","build_dependency_graph"),
       "progress":("assess_progress","calculate_progress")}

def requested(request):
    c=request.get("constraints")
    return isinstance(c,Mapping) and "delivery_request" in c

def input_for(root,request):
    c=request["constraints"]
    if request.get("intent")!="enhancement" or any(k in c for k in ("architecture_request","requirements_input","requirements_change","design_request")):
        raise ValueError("separate_delivery_request_required")
    raw=c["delivery_request"]
    if not isinstance(raw,dict) or "workspace_id" in raw:raise ValueError("invalid_delivery_request")
    mode=raw.get("mode")
    skill,op=MODES[mode]
    payload={"workspace_id":request["workspace_id"],**{k:v for k,v in raw.items() if k!="mode"}}
    schema=json.loads((Path(root)/"contracts"/("delivery-"+op.replace("_","-")+"-input.v1.schema.json")).read_text())
    if not Draft202012Validator(schema).is_valid(payload):raise ValueError("invalid_delivery_request")
    return skill,op,payload

def rows(root,request):
    skill,op,payload=input_for(root,request)
    scopes=p.scope_for(payload,root,op)
    if not scopes:raise ValueError("scope_unavailable")
    manifest=json.loads((Path(root)/"tools/delivery/manifests"/(op+".json")).read_text())
    if manifest["status"]!="active" or set(manifest["permissions"])!=set(scopes):raise ValueError("registration_unavailable")
    return [{"permission":perm,"scope":scope,"tool_registration":{k:manifest[k] for k in ("id","status","permissions")}}
            for perm,scope in scopes.items()]

def preview(root,request):
    return [{"principal":"delivery","workflow":FLOW,"workspace":request["workspace_id"],"permission":r["permission"],"scope":r["scope"]} for r in rows(root,request)]

def handoff(request,*,repo_root=ROOT,state_store=None):
    from engine.cli import _permission_check,_tool_trace
    root=Path(repo_root).resolve();trace={"skills":[],"ai_invocations":0,"repository_mutations":0}
    def out(status,reason,**kw):return {"status":status,"reason_code":reason,"trace":trace,**kw}
    try:
        if not isinstance(state_store,ExecutionStateStore):raise ValueError("state_required")
        skill,op,payload=input_for(root,request);wid=payload["workspace_id"]
        agent=json.loads((root/"agents/delivery.json").read_text())
        check=_permission_check(LazyGrantStore(root),"delivery",FLOW,wid,repo_root=root)
        def authorised():
            for row in rows(root,request):
                d=check(row)
                if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("permission_denied")
        authorised()
        key="david-"+a.digest({"workspace_id":wid,"request_id":request["request_id"]})+":"+skill
        prior=state_store.get_execution_by_key(key);replay=prior is not None and prior.status=="completed"
        result=execute_registered_skill(agent,"delivery."+skill,payload,workflow_id=FLOW,permission_check=check,state_store=state_store,
                   idempotency_key=key,max_attempts=1,time_limit_seconds=120,repo_root=root)
        trace["skills"].append({**_tool_trace(state_store,result),"replayed":replay})
        if result["status"]!="success":
            if op=="create_items":trace["repository_mutations"]=None
            return out("blocked","delivery_skill_not_successful",result=result.get("error"))
        value=result["output"]
        if op=="create_items" and not replay:trace["repository_mutations"]=1
        authorised()
        doc,observed=p.backlog_snapshot(root,wid)
        if observed!=value["revision"]:return out("blocked","backlog_revision_changed")
        if op in p.ADR_OPS:
            a.read_approved(root,wid,payload["decision_id"],payload["decision_revision"])
            if op=="create_items":
                package=value["data"]["package"]
                if not p.approval_valid(payload,package):return out("blocked","approval_unavailable")
                if not any(r["id"]==package["id"] and r.get("delivery_proposal_approval",{}).get("proposal_sha256")==a.digest(package) for r in doc["items"]):return out("blocked","proposal_record_changed")
        return out("delivery_updated" if op=="create_items" else "delivery_planned",value["reason_code"],revision=observed,data=value["data"],dispatch_authorised=False)
    except (OSError,ValueError,TypeError,KeyError,RuntimeError):
        return out("blocked","delivery_request_denied_or_stale")
