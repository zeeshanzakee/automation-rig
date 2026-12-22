"""Explicit Adam -> Mary -> Aharon -> David architecture handoff.

Every operation is a registered skill executed by its own role and scoped
permission callback. Approval, scheduling and implementation remain separate.
"""
from __future__ import annotations
import json
from pathlib import Path
from collections.abc import Mapping
from jsonschema import Draft202012Validator
from engine.foundation import ROOT
from engine.grants import LazyGrantStore
from engine.permissions import PermissionDecision
from engine.state import ExecutionStateStore
from engine.workflow import execute_registered_skill
from engine.ai_gateway import AIGateway
from engine.model_routing import Budget, Factors, Request, PROFILES, assess_complexity, select_model
from engine.platform_support import native_effects_supported
from tools.ai.structured import prepared_structured_call, permission_scopes as ai_scopes
from tools.architecture import commission as a
from tools.delivery.architecture_handoff import scope_for as delivery_scope
from engine.mary_requirements import FLOW as MARY_FLOW, _permission_rows as mary_rows

FLOW="aharon.architecture"
DAVID_FLOW="david.architecture_traceability"
OPS={"architecture.assess":"inventory","architecture.retrieve_patterns":"match_template","architecture.design":"render",
     "architecture.define_interfaces":"generate_interface","architecture.validate":"check_constraints",
     "architecture.assess_dependencies":"check_dependencies","architecture.manage_decisions":"update_decision"}

def requested(request):
    c=request.get("constraints")
    return isinstance(c,Mapping) and "architecture_request" in c

def _input(root,request):
    c=request["constraints"];wid=request["workspace_id"]
    if not isinstance(c,Mapping) or any(k in c for k in ("requirements_input","requirements_change")):
        raise ValueError("separate_requirement_and_architecture_requests_required")
    raw=c["architecture_request"]
    if not a.valid_doc(root,"architecture-request",raw):raise ValueError("invalid_architecture_request")
    a._workspace(root,wid)
    if raw["mode"]=="review":
        if sum(raw[k] is not None for k in ("design","pattern_id","question"))>1:raise ValueError("separate_design_inputs_required")
    elif raw["mode"]=="propose" and (raw["expected_revision"] is not None or raw["approval_ref"] is not None):
        raise ValueError("new_proposal_must_not_include_approval")
    elif raw["mode"]=="approve" and (raw["expected_revision"] is None or raw["approval_ref"] is None):
        raise ValueError("independent_approval_required")
    return raw

def _rows(root,skill,payload):
    if skill=="requirements.inspect":return mary_rows(root,skill,payload)
    from engine.dispatch import _TRUSTED_BINDINGS
    if skill=="delivery.validate_traceability":tool="delivery.load_backlog";scopes=delivery_scope(payload,root)
    elif skill=="architecture.propose_semantic":
        tool="ai.generate_structured";scopes=ai_scopes(payload,_TRUSTED_BINDINGS[tool]["permissions"])
    else:
        op=OPS[skill];tool="architecture."+op;scopes=a.scope_for(payload,root,op)
    b=_TRUSTED_BINDINGS[tool];namespace,name=tool.split(".")
    reg=json.loads((Path(root)/"tools"/namespace/"manifests"/(name+".json")).read_text())
    if reg["status"]!="active" or reg["permissions"]!=b["permissions"] or not scopes:raise ValueError("registered_scope_unavailable")
    return [{"permission":p,"scope":s,"tool_registration":{k:reg[k] for k in ("id","status","permissions")}} for p,s in scopes.items()]

def _owner(skill):
    if skill.startswith("requirements."):return "requirements",MARY_FLOW
    if skill.startswith("delivery."):return "delivery",DAVID_FLOW
    return "architecture",FLOW

def preview(root,request):
    raw=_input(root,request);wid=request["workspace_id"];base={"workspace_id":wid}
    steps=[("requirements.inspect",base)]
    if raw["mode"]=="review":
        steps += [("architecture.assess",{**base,"decision_id":None}),
                  ("architecture.retrieve_patterns",{**base,"pattern_id":raw["pattern_id"],"requirement_refs":raw["requirement_refs"]})]
        steps += [(s,base) for s in ("architecture.design","architecture.define_interfaces","architecture.validate","architecture.assess_dependencies")]
    elif raw["mode"] in {"propose","approve"}:steps.append(("architecture.manage_decisions",{**base,**raw}))
    else:
        steps.append(("architecture.assess",{**base,"decision_id":raw["decision_id"]}))
        # The exact decision revision is supplied by the caller after approval,
        # not derived from a business assertion or unreviewed read during preview.
        steps.append(("delivery.validate_traceability",{**base,"decision_id":raw["decision_id"],"expected_revision":raw["expected_revision"]}))
    result=[]
    for skill,payload in steps:
        principal,flow=_owner(skill)
        for row in _rows(root,skill,payload):
            grant={"principal":principal,"workflow":flow,"workspace":wid,"permission":row["permission"],"scope":row["scope"]}
            if grant not in result:result.append(grant)
    return result

def semantic_call(root,request,selected,snapshot,gateway,models,approval_id,cancel_token,*,approved_profile=None):
    """Host-prepared bounded subscription proposal, not permission or approval."""
    if not isinstance(gateway,AIGateway) or not native_effects_supported():return None
    if not all(isinstance(x,str) and 0<len(x)<=128 and "*" not in x for x in (approval_id,cancel_token)):return None
    try:
        raw=_input(root,request)
        if raw["mode"]!="review" or raw["question"] is None or not 0<len(selected)<=20:return None
        # Only exact selected requirement content and structural architecture IDs.
        requirements=[{"id":r["id"],"title":r["title"],"description":r.get("description") or r["title"],
                       "criteria":r["acceptance_criteria"]} for r in selected]
        projection={
            "components":{"items":[{k:r[k] for k in ("id","name","kind","depends_on") if k in r} for r in snapshot["components"]["items"]]},
            "interfaces":{"items":[{k:r[k] for k in ("id","provider","consumer","protocol") if k in r} for r in snapshot["interfaces"]["items"]]}
        }
        value={"requirements":requirements,"inventory":projection,"constraints":raw["constraints"],"question":raw["question"]}
        inp=json.loads((Path(root)/"contracts/aharon-semantic-input.v1.schema.json").read_text())
        out=json.loads((Path(root)/"contracts/aharon-semantic-output.v1.schema.json").read_text())
        if len(a.canonical(value))>11000 or not a.valid_doc(root,"aharon-semantic-input",value) or not Draft202012Validator(inp).is_valid(value):return None
        policy=json.loads((Path(root)/"config/model-routing.json").read_text())
        n=len(projection["components"]["items"]);edges=len(projection["interfaces"]["items"])
        factors=Factors(0,max(1,n),len(selected)+edges,2 if edges else 1,0,2,1,0)
        _,tier=assess_complexity(factors,policy);minimum=policy["agents"]["aharon"][tier]
        profile=approved_profile or "sol"
        if profile not in PROFILES or PROFILES.index(profile)<PROFILES.index(minimum):return None
        inventory=tuple(m for m in models if m.profile==profile and m.transport=="cli" and m.billing=="subscription")
        task="aharon-"+a.digest({"workspace_id":request["workspace_id"],"request_id":request["request_id"]})
        route=select_model(Request(task,"aharon","generate_structured",factors,("generate_structured",),4096,2048,90,override_profile=profile),
                          policy,inventory,Budget(1,4096,2048,90))
        if route["decision"]!="execute" or route["approval_required"]:return None
        m=route["selected"]
        if not gateway.structured_contract_matches(m["provider"],m["model"],"generate_structured","cli",inp,out,require_durable=True):return None
        payload={"operation":"generate_structured","agent_id":"aharon","execution_id":task+":proposal","provider":m["provider"],"model":m["model"],
                 "transport":"cli","fallback_reason":None,"workflow_id":FLOW,"workspace_id":request["workspace_id"],"task_id":task,
                 "reason":"Explicit review of selected requirements; propose architecture alternatives and questions only.",
                 "approval_id":approval_id,"cancellation_token":cancel_token,"edit_scope":[],"context_refs":[],
                 "input":value,"budget":{"max_invocations":1,"max_retries":0,"max_input_tokens":4096,"max_output_tokens":2048,
                 "timeout_seconds":90,"max_local_context_bytes":16384}}
        return payload,route
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return None

def handoff(request,*,repo_root=ROOT,state_store=None,semantic_gateway=None,semantic_models=(),semantic_approval_id=None,
            semantic_cancel_token=None,approved_profile=None):
    from engine.cli import _permission_check,_tool_trace
    root=Path(repo_root).resolve();trace={"skills":[],"ai_invocations":0,"repository_mutations":0}
    def out(status,reason,**kw):
        return {"status":status,"reason_code":reason,"trace":trace,**kw}
    try:
        raw=_input(root,request);wid=request["workspace_id"];base={"workspace_id":wid}
        if not native_effects_supported():return out("blocked","platform_native_effects_unavailable")
        if not isinstance(state_store,ExecutionStateStore):raise ValueError("state_required")
        key="aharon-"+a.digest({"workspace_id":wid,"request_id":request["request_id"]})
        def run(skill,payload):
            principal,flow=_owner(skill);agent=json.loads((root/"agents"/(principal+".json")).read_text())
            check=_permission_check(LazyGrantStore(root),principal,flow,wid,repo_root=root)
            # Reauthorise both fresh and cached operations. Execution key is
            # bound by the existing workflow ledger to the exact input.
            def authorised():
                for row in _rows(root,skill,payload):
                    d=check(row)
                    if not isinstance(d,PermissionDecision) or not d.allowed or d.reason_code!="allowed":raise ValueError("architecture_permission_denied")
            authorised()
            previous=state_store.get_execution_by_key(key+":"+skill)
            replay=previous is not None and previous.status=="completed"
            r=execute_registered_skill(agent,skill,payload,workflow_id=flow,permission_check=check,state_store=state_store,
                      idempotency_key=key+":"+skill,max_attempts=1,time_limit_seconds=120,repo_root=root)
            row=_tool_trace(state_store,r);row["replayed"]=replay
            row["ai_invocations"]=0 if replay else r.get("trace",{}).get("ai_invocations",0)
            trace["skills"].append(row)
            if trace["ai_invocations"] is not None:trace["ai_invocations"]=trace["ai_invocations"]+row["ai_invocations"] if type(row["ai_invocations"]) is int else None
            if r["status"]!="success":
                if skill=="architecture.manage_decisions":trace["repository_mutations"]=None
                raise ValueError("architecture_skill_not_successful:"+skill)
            data=r["output"]
            if skill=="architecture.manage_decisions" and not replay:trace["repository_mutations"]+=1
            authorised()
            # A replay may return historical data only when the read preimage
            # is still current; never present stale requirements/ADR/backlog as ready.
            if skill=="requirements.inspect":
                _,revision=a.read_requirements(root,wid)
                if data["revision"]!=revision:raise ValueError("requirements_revision_changed")
            elif skill=="architecture.assess":
                _,revision,_,dr=a.read_inventory(root,wid,payload["decision_id"])
                if data["revision"]!=revision or data["decision_revision"]!=dr:raise ValueError("architecture_inventory_changed")
            elif skill=="architecture.manage_decisions":
                _,_,_,dr=a.read_inventory(root,wid,payload["decision_id"])
                if data["revision"]!=dr:raise ValueError("architecture_decision_changed")
                a.validate_proposal_against_current(root,wid,data["decision"]["proposal"])
                if data["decision"]["status"]=="approved":a.read_approved(root,wid,payload["decision_id"],data["revision"])
            elif skill=="delivery.validate_traceability":
                a.read_approved(root,wid,payload["decision_id"],payload["expected_revision"])
                if a.sha(a.read_exact(a._workspace(root,wid)/"backlog.json"))!=data["backlog_revision"]:raise ValueError("delivery_backlog_changed")
            return data

        current=run("requirements.inspect",base)
        proposal=raw.get("proposal")
        refs=proposal["requirement_refs"] if proposal else raw["requirement_refs"]
        revision=proposal["requirements_revision"] if proposal else raw["requirements_revision"]
        if current["revision"]!=revision:return out("blocked","requirements_revision_changed")
        selected=a.select_requirements(current["document"],refs)
        if raw["mode"] in {"propose","approve"}:
            result=run("architecture.manage_decisions",{**base,**raw})
            status=result["decision"]["status"]
            return out("architecture_updated","decision_"+status,decision=result["decision"],revision=result["revision"],
                       handoff={"owner":"delivery","status":"explicit_handoff_required" if status=="approved" else "independent_approval_required"})
        if raw["mode"]=="handoff":
            inv=run("architecture.assess",{**base,"decision_id":raw["decision_id"]})
            d=inv["decision"]
            if not d or d["status"]!="approved" or inv["decision_revision"]!=raw["expected_revision"] or d["proposal"]["requirements_revision"]!=revision or d["proposal"]["requirement_refs"]!=refs:
                return out("blocked","approved_current_decision_required")
            result=run("delivery.validate_traceability",{**base,"decision_id":raw["decision_id"],"expected_revision":raw["expected_revision"]})
            return out("architecture_handed_off","delivery_traceability_review_required",decision_ref=raw["decision_id"],delivery=result,
                       handoff={"owner":"delivery","status":"traceability_review_required","dispatch_authorised":False})
        inv=run("architecture.assess",{**base,"decision_id":None})
        pattern=run("architecture.retrieve_patterns",{**base,"pattern_id":raw["pattern_id"],"requirement_refs":refs})
        design=raw["design"] or pattern["design"]
        if raw["question"] is not None:
            prepared=semantic_call(root,request,selected,inv["snapshot"],semantic_gateway,semantic_models,semantic_approval_id,
                                   semantic_cancel_token,approved_profile=approved_profile)
            if prepared is None:return out("needs_clarification","semantic_authority_unavailable",patterns=pattern["patterns"],questions=["Which architecture constraints, interfaces and trade-offs should be evaluated?"])
            payload,route=prepared
            with prepared_structured_call(semantic_gateway,payload,route):answer=run("architecture.propose_semantic",payload)
            value=answer.get("output")
            if not a.valid_doc(root,"aharon-semantic-output",value):return out("needs_clarification","semantic_contract_invalid")
            if value["questions"] or value["design"] is None:return out("needs_clarification","review_semantic_questions",questions=value["questions"],candidate=value["design"])
            design=value["design"]
        if design is None:return out("needs_clarification","explicit_design_or_pattern_required",patterns=pattern["patterns"])
        built=run("architecture.design",{**base,"design":design,"requirement_refs":refs,"requirements_revision":revision,
            "inventory_revision":inv["revision"],"constraints":raw["constraints"],"pattern_id":pattern["matched"]})
        p=built["proposal"]
        iface=run("architecture.define_interfaces",{**base,"design":design})
        constraints=run("architecture.validate",{**base,"proposal":p,"snapshot":inv["snapshot"]})
        deps=run("architecture.assess_dependencies",{**base,"proposal":p,"snapshot":inv["snapshot"]})
        # User-facing report contains no acceptance or fabricated tests.
        issues=iface["issues"]+constraints["issues"]+deps["issues"]
        return out("needs_clarification" if issues else "needs_confirmation","architecture_proposal_review",
                   proposal=p,proposal_sha256=built["proposal_sha256"],issues=issues,contracts=iface["contracts"],
                   handoff={"owner":"architecture","status":"explicit_proposal_record_required" if not issues else "refinement_required"})
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError) as exc:
        reason=str(exc)
        if not reason.startswith(("architecture_","requirements_revision","approved_requirements","acceptance_criteria","delivery_backlog","separate_","invalid_architecture","independent_approval")):reason="architecture_handoff_blocked"
        return out("blocked",reason)
