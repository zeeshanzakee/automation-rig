"""Registered Mary handoff from Adam. No alternate dispatcher or approval store."""
from __future__ import annotations
import hashlib
import json
import re
from pathlib import Path
from collections.abc import Mapping
from jsonschema import Draft202012Validator
from engine.foundation import ROOT
from engine.grants import LazyGrantStore
from engine.permissions import PermissionDecision
from engine.state import ExecutionStateStore
from engine.workflow import execute_registered_skill
from engine.ai_gateway import AIGateway
from engine.model_routing import Budget, Factors, Request, select_model, assess_complexity, PROFILES
from tools.ai.structured import prepared_structured_call, permission_scopes as ai_scopes
from tools.requirements.commission import scope_for, digest
from engine.platform_support import native_effects_supported

FLOW="mary.requirements"
_OPS={"requirements.inspect":"load","requirements.extract":"parse","requirements.validate":"check_gaps",
      "requirements.identify_gaps":"check_gaps","requirements.define_acceptance":"match_criteria",
      "requirements.assess_impact":"diff","requirements.manage":"apply_change"}

def requested(request):
    """Explicit user-supplied handoff data only; never inferred authority."""
    c=request.get("constraints",{})
    if not isinstance(c,Mapping):return False
    return "requirements_input" in c or "requirements_change" in c

def _steps(request):
    c=request["constraints"];wid=request["workspace_id"]
    if "requirements_input" in c and "requirements_change" in c:raise ValueError("separate_review_and_change_required")
    if "requirements_change" in c:
        change=c["requirements_change"]
        if not isinstance(change,Mapping) or set(change)!={"expected_revision","change","approval_ref"}:raise ValueError("invalid_explicit_change")
        return [("requirements.manage",{"workspace_id":wid,**change})]
    if "requirements_input" not in c:raise ValueError("requirements_input_required")
    nfr=c.get("required_nfr",[])
    if not isinstance(nfr,list) or len(nfr)>20 or any(not isinstance(x,str) or not 0<len(x)<=64 for x in nfr):raise ValueError("invalid_nfr_scope")
    # Preview for pure operations uses identity only, without inventing content or loading data.
    return [("requirements.inspect",{"workspace_id":wid}),("requirements.extract",{"workspace_id":wid,"value":c["requirements_input"]}),
            ("requirements.validate",{"workspace_id":wid}),("requirements.define_acceptance",{"workspace_id":wid}),
            ("requirements.assess_impact",{"workspace_id":wid})]

def _permission_rows(root, skill,payload):
    from engine.dispatch import _TRUSTED_BINDINGS
    tool="ai.interpret" if skill=="requirements.interpret" else "requirements."+_OPS[skill]
    b=_TRUSTED_BINDINGS[tool]
    namespace,name=tool.split(".")
    reg=json.loads((root/"tools"/namespace/"manifests"/(name+".json")).read_text())
    if reg["status"]!="active" or reg["permissions"]!=b["permissions"]:raise ValueError("registration_changed")
    scopes=ai_scopes(payload,b["permissions"]) if skill=="requirements.interpret" else scope_for(payload,root,_OPS[skill])
    if scopes is None:raise ValueError("scope_unavailable")
    return [{"permission":p,"scope":s,"tool_registration":{k:reg[k] for k in ("id","status","permissions")}} for p,s in scopes.items()]

def preview(root,request):
    rows=[]
    for skill,payload in _steps(request):
        for row in _permission_rows(root,skill,payload):
            wanted={"principal":"requirements","workflow":FLOW,"workspace":request["workspace_id"],"permission":row["permission"],"scope":row["scope"]}
            if wanted not in rows:rows.append(wanted)
    return rows

def semantic_call(root,request,document,gateway,models,approval_id,cancel_token,*,factors=None,approved_profile=None,semantic_budget=None):
    """Exact host-only prepared proposal; no paid fallback or upgrade without review.

    Relevance uses exact token matches against the authorised requirements document.
    Higher profile must be an explicitly authorised choice from the trusted host.
    The gateway still independently checks exact request approval and budgets.
    """
    if not isinstance(gateway,AIGateway) or not native_effects_supported():return None
    if not all(isinstance(x,str) and 0<len(x)<=128 and "*" not in x for x in (approval_id,cancel_token)):return None
    text=request["constraints"]["requirements_input"]
    if not isinstance(text,str) or not 0<len(text)<=8000:return None
    try:
        terms=set(re.findall(r"[a-z0-9]{3,}",text.casefold()))
        candidates=[]
        for row in document["items"]:
            if row.get("status") not in {"approved","planned","implemented","verified"}:continue
            title=row["title"];description=row.get("description","")
            if not isinstance(description,str) or len(title)>300 or len(row["id"])>128:continue
            score=len(terms.intersection(re.findall(r"[a-z0-9]{3,}",(title+" "+description).casefold())))
            if score:candidates.append((score,row["id"],{"id":row["id"],"title":title,"description":description[:1000]}))
        selected_context=[]; size=len(text.encode())
        for _,_,row in sorted(candidates,key=lambda x:(-x[0],x[1])):
            if len(selected_context)>=20:break
            extra=len(json.dumps(row,ensure_ascii=True).encode())
            if size+extra>10000:break
            selected_context.append(row);size+=extra
        input_data={"text":text,"context":selected_context}
        policy=json.loads((root/"config/model-routing.json").read_text())
        factors=factors if isinstance(factors,Factors) else Factors(0,1,len(selected_context),0,0,2,1,0)
        _,tier=assess_complexity(factors,policy)
        minimum=policy["agents"]["mary"][tier]
        profile=approved_profile or "luna"
        if profile not in PROFILES or PROFILES.index(profile)<PROFILES.index(minimum):return None
        # Actual deployed host inventory chooses the already separately approved profile only.
        inventory=tuple(m for m in models if m.profile==profile and m.transport=="cli" and m.billing=="subscription")
        task="mary-"+digest({"workspace_id":request["workspace_id"],"request_id":request["request_id"]})
        budget={"max_invocations":1,"max_retries":0,"max_input_tokens":3072,"max_output_tokens":768,
                "timeout_seconds":60,"max_local_context_bytes":16384}
        if semantic_budget is not None:
            if (not isinstance(semantic_budget,Mapping) or set(semantic_budget)!=set(budget)
                    or any(type(v) is not int or v<0 for v in semantic_budget.values())
                    or semantic_budget["max_invocations"]!=1 or semantic_budget["max_retries"]!=0
                    or not all(semantic_budget[k]>0 for k in ("max_input_tokens","max_output_tokens","timeout_seconds","max_local_context_bytes"))
                    or semantic_budget["max_local_context_bytes"]>16384):
                return None
            budget=dict(semantic_budget)
        i,o,t=(budget[k] for k in ("max_input_tokens","max_output_tokens","timeout_seconds"))
        route=select_model(Request(task,"mary","interpret",factors,("interpret",),i,o,t,override_profile=profile),
                          policy,inventory,Budget(1,i,o,t))
        if route["decision"]!="execute" or route["approval_required"]:return None
        model=route["selected"]
        inp=json.loads((root/"contracts/mary-semantic-input.v1.schema.json").read_text())
        out=json.loads((root/"contracts/mary-semantic-output.v1.schema.json").read_text())
        if not Draft202012Validator(inp).is_valid(input_data) or not gateway.structured_contract_matches(model["provider"],model["model"],"interpret","cli",inp,out,require_durable=True):return None
        payload={"operation":"interpret","agent_id":"mary","execution_id":task+":interpret","provider":model["provider"],"model":model["model"],
                 "transport":"cli","fallback_reason":None,"workflow_id":FLOW,"workspace_id":request["workspace_id"],"task_id":task,
                 "reason":"Free-text requirement; propose clarification questions and candidate requirements only.",
                 "approval_id":approval_id,"cancellation_token":cancel_token,"edit_scope":[],"context_refs":[],
                 "input":input_data,"budget":budget}
        return payload,route
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return None

def handoff(request,*,repo_root=ROOT,state_store=None,semantic_gateway=None,semantic_models=(),semantic_approval_id=None,
            semantic_cancel_token=None,semantic_factors=None,approved_profile=None):
    """Run Mary's registered skills after Adam authorises and resolves the target.

    Trusted host parameters are not accepted from request JSON. No model result
    can become an approved requirement or trigger an automatic write.
    """
    from engine.cli import _permission_check,_tool_trace
    root=Path(repo_root).resolve()
    trace={"skills":[],"ai_invocations":0,"repository_mutations":0}
    def out(status,reason,**kw):return {"status":status,"reason_code":reason,"trace":trace,"handoff":{"owner":"delivery","status":"pending"},**kw}
    try:
        steps=_steps(request);wid=request["workspace_id"]
        if not native_effects_supported():return out("blocked","platform_native_effects_unavailable")
        if not isinstance(state_store,ExecutionStateStore):raise ValueError("state_required")
        agent=json.loads((root/"agents/requirements.json").read_text())
        check=_permission_check(LazyGrantStore(root),"requirements",FLOW,wid,repo_root=root)
        key="mary-"+digest({"workspace_id":wid,"request_id":request["request_id"]})
        def run(skill,payload):
            # Recheck current point-of-use authority even when cached; no prior result after revocation.
            for row in _permission_rows(root,skill,payload):
                d=check(row)
                if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("mary_permission_denied")
            previous=state_store.get_execution_by_key(key+":"+skill)
            # Do not serve an old requirements snapshot after an independent edit.
            if skill=="requirements.inspect" and previous is not None and previous.status=="completed":
                from tools.requirements.commission import _read_current
                _,_,revision=_read_current(wid)
                # Compare fresh revision via returned projection below instead of trusting cache structure.
            else:revision=None
            r=execute_registered_skill(agent,skill,payload,workflow_id=FLOW,permission_check=check,state_store=state_store,
                 idempotency_key=key+":"+skill,max_attempts=1,time_limit_seconds=80,repo_root=root)
            row=_tool_trace(state_store,r);row["replayed"]=previous is not None and previous.status=="completed"
            count=r.get("trace",{}).get("ai_invocations",0)
            row["ai_invocations"]=0 if row["replayed"] else count
            trace["skills"].append(row)
            if trace["ai_invocations"] is not None:trace["ai_invocations"]=(trace["ai_invocations"]+row["ai_invocations"] if type(row["ai_invocations"]) is int else None)
            if r["status"]!="success":raise ValueError("mary_skill_not_successful:"+skill)
            data=r["output"]
            if revision is not None and data.get("revision")!=revision:raise ValueError("mary_snapshot_changed_use_new_request")
            return data
        if steps[0][0]=="requirements.manage":
            result=run(*steps[0])
            trace["repository_mutations"]=0 if trace["skills"][-1]["replayed"] else 1
            return out("requirements_updated","explicit_requirement_change_applied",revision=result["revision"],history={"before_ref":result["before_ref"],"after_ref":result["after_ref"]})
        current=run(*steps[0]);parsed=run(*steps[1])
        value=parsed["requirements"]
        if parsed["semantic_required"]:
            prepared=semantic_call(root,request,current["document"],semantic_gateway,semantic_models,semantic_approval_id,
                                    semantic_cancel_token,factors=semantic_factors,approved_profile=approved_profile)
            if prepared is None:
                return out("needs_clarification","semantic_authority_unavailable",questions=parsed["questions"],revision=current["revision"])
            payload,route=prepared
            with prepared_structured_call(semantic_gateway,payload,route):
                response=run("requirements.interpret",payload)
            proposal=response.get("output")
            schema=json.loads((root/"contracts/mary-semantic-output.v1.schema.json").read_text())
            if not Draft202012Validator(schema).is_valid(proposal):return out("needs_clarification","semantic_contract_invalid")
            return out("needs_confirmation","review_semantic_proposals",proposal=proposal,revision=current["revision"])
        nfr=request["constraints"].get("required_nfr",[])
        merged={r["id"]:r for r in current["document"]["items"]}
        for row in value["items"]:
            if row["id"] in merged and merged[row["id"]].get("status","proposed")!="proposed":return out("needs_clarification","existing_approved_requirement_requires_governed_change")
            merged[row["id"]]=row
        document={"items":list(merged.values())}
        gaps=run("requirements.validate",{"workspace_id":wid,"document":document,"required_nfr":nfr})
        criteria=run("requirements.define_acceptance",{"workspace_id":wid,"document":value})
        # Only trusted caller-provided exact story references are hints; no read of backlog without David's authority.
        impact=run("requirements.assess_impact",{"workspace_id":wid,"before":current["document"],"after":document,"stories":[]})
        return out("needs_confirmation" if gaps["complete"] else "needs_clarification","review_requirements_proposal",
                   proposal=value,revision=current["revision"],questions=gaps["questions"],criteria=criteria["criteria"],
                   changes=impact["changes"])
    except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
        reason=str(exc)
        if not reason.startswith(("mary_","separate_review","invalid_explicit_change","requirements_input_required","invalid_nfr")):reason="mary_handoff_blocked"
        return out("blocked",reason)
