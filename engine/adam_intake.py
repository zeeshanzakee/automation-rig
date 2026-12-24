"""Adam's front-door coordination, using the existing registered skill runner.

No extra dispatcher, workspace catalogue, provider or grant store. The historical
Rig Build submit path remains the David handoff; new project creation uses the
same registered provisioner as the new_project workflow. Other routes are
explicitly unavailable until their owning agents commission the workflows.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from collections.abc import Mapping

from engine.foundation import ROOT
from engine.intake import classify_request
from engine.state import ExecutionStateStore
from engine.runtime_paths import shared_state_database
from engine.grants import LazyGrantStore
from engine.model_routing import Budget, Factors, Request, select_model
from engine.ai_gateway import AIGateway
from tools.ai.structured import prepared_structured_call
from tools.workspace.discover import valid_workspace_id
from engine.permissions import PermissionDecision
from engine.platform_support import native_effects_supported
from engine.workflow import execute_registered_skill

# Registered non-rig route ownership. No invented workflow IDs or auto-dispatch.
_ROUTE_OWNERS = {"new_project": "requirements", "enhance_project": "requirements",
                 "fix_defect": "delivery", "weekly_review": "knowledge", "improve_rig": "delivery"}
_ALLOWED_TEXT = {"request_id", "workspace_id", "text", "backlog_id", "constraints"}
_INTAKE_FLOW = "adam.intake"

def _identity(request_id):
    return "adam-request-" + hashlib.sha256(request_id.encode("utf-8")).hexdigest()

def _key_valid(value):
    return isinstance(value,str) and 0<len(value)<=128 and value.strip()==value and "*" not in value and all(ord(c)>=32 for c in value)

def _result(status, request=None, *, reason=None, route=None, workspace=None, handoff=None, trace=None, issues=None):
    return {"status":status,"request_id":request.get("request_id") if isinstance(request,Mapping) else None,
            "route_id":route,"workspace":workspace,"handoff":handoff,
            "reason_code":reason,"issues":issues or [],"trace":trace or {"skills":[],"ai_invocations":0,"repository_mutations":0}}

def _structured_input(value):
    """Recognize the existing exact workspace provisioning envelope or request."""
    if not isinstance(value,Mapping):
        return None,None
    if set(value)=={"request","name","initial_requirements","initial_backlog"}:
        return value.get("request"),dict(value)
    return value,None

def _semantic_call(root, raw, gateway, models, approval_id, cancel_token):
    """Prepare one explicit Luna subscription operation using the shared router.
    Caller is a trusted local host; not user JSON. No automatic paid fallback,
    escalation, model-created identity, context expansion or implicit grant.
    """
    if not native_effects_supported() or not isinstance(gateway,AIGateway) or not _key_valid(approval_id) or not _key_valid(cancel_token):
        return None
    try:
        available=tuple(m for m in models if m.profile=="luna" and m.transport=="cli" and m.billing=="subscription")
        policy=json.loads((root/"config/model-routing.json").read_text())
        task_id=_identity(raw["request_id"])
        route=select_model(Request(task_id,"adam","interpret",Factors(0,1,0,0,0,1,1,0),
                        ("interpret",),512,64,30),policy,available,Budget(1,512,64,30))
        if route["decision"]!="execute" or route["approval_required"] or route["selected"]["profile"]!="luna":
            return None
        selected=route["selected"]
        input_schema=json.loads((root/"contracts/adam-semantic-input.v1.schema.json").read_text())
        output_schema=json.loads((root/"contracts/adam-semantic-output.v1.schema.json").read_text())
        if not gateway.structured_contract_matches(selected["provider"],selected["model"],"interpret","cli",input_schema,output_schema,require_durable=True):
            return None
        payload={"operation":"interpret","agent_id":"adam","execution_id":task_id+":interpret",
                 "provider":selected["provider"],"model":selected["model"],"transport":"cli",
                 "fallback_reason":None,"workflow_id":_INTAKE_FLOW,"workspace_id":raw["workspace_id"],
                 "task_id":task_id,"reason":"Deterministic rule unmatched; classify intent only; null when ambiguous.",
                 "approval_id":approval_id,"cancellation_token":cancel_token,"edit_scope":[],"context_refs":[],
                 "input":{"text":raw["text"]},"budget":{"max_invocations":1,"max_retries":0,
                     "max_input_tokens":512,"max_output_tokens":64,"timeout_seconds":30,"max_local_context_bytes":8192}}
        return payload,route
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        return None

def _skill_permissions(root, skill, payload):
    """Use the exact existing trusted scope resolvers for preview and replay.
    This does not authorize or dispatch a capability.
    """
    from engine.dispatch import _TRUSTED_BINDINGS, _permission_scope
    from tools.workspace.discover import permission_scopes as target_scopes
    from tools.workspace.provision import permission_scopes as provision_scopes
    from tools.ai.structured import permission_scopes as ai_scopes
    manifest=json.loads((root/"skills/intake"/(skill.split(".")[1]+".json")).read_text())
    rows=[]
    for binding in manifest["bindings"]:
        tool=binding["tool_id"]
        trusted=_TRUSTED_BINDINGS[tool]
        registration=json.loads((root/"tools"/tool.split(".")[0]/"manifests"/(tool.split(".")[1]+".json")).read_text())
        if registration["status"]!="active" or registration["permissions"]!=trusted["permissions"]:
            raise ValueError("trusted_registration_changed")
        if tool=="workspace.discover":
            scopes=target_scopes({"workspace_root_id":payload["workspace_id"]},root)
        elif tool=="workspace.resolve":
            scopes=target_scopes({"target_id":payload["workspace_id"]},root,resolve=True)
        elif tool=="workspace.provision":
            scopes=provision_scopes(payload,root)
        elif tool=="ai.interpret":
            scopes=ai_scopes(payload,trusted["permissions"])
        else:
            scopes={p:_permission_scope(trusted,p,root) for p in trusted["permissions"]}
        if scopes is None or any(v is None for v in scopes.values()):
            raise ValueError("permission_scope_unavailable")
        for permission,scope in scopes.items():
            rows.append({"tool_registration":{k:registration[k] for k in ("id","status","permissions")},
                         "permission":permission,"scope":scope})
    return rows

def preview_adam_request(value, *, repo_root=ROOT):
    """Read-only exact proposed grant inventory, never a grant or approval."""
    from tools.request.match_rules import run as match_rules
    from tools.request.check_completeness import run as complete
    root=Path(repo_root).resolve()
    request,provision_payload=_structured_input(value)
    if not isinstance(request,Mapping) or not _key_valid(request.get("request_id")) or not valid_workspace_id(request.get("workspace_id")):
        return {"status":"needs_clarification","reason_code":"explicit_request_and_workspace_required"}
    if "text" in request:
        from engine.project_integration import requested as integration_requested
        if integration_requested(request):return {"status":"rejected","reason_code":"structured_integration_review_required"}
        from engine.aharon_architecture import requested as architecture_requested
        from engine.david_planning import requested as delivery_requested
        if architecture_requested(request) or delivery_requested(request):return {"status":"rejected","reason_code":"architecture_requires_structured_enhancement"}
        if provision_payload is not None or not set(request)<=_ALLOWED_TEXT:
            return {"status":"rejected","reason_code":"invalid_text_request"}
        match=match_rules({"text":request["text"]},{})
        if match["status"]!="matched":
            return {"status":"needs_clarification","reason_code":"explicit_intent_or_prepared_semantic_authority_required"}
        request={**{k:v for k,v in request.items() if k!="text"},"intent":match["intent"]}
    from engine.aharon_architecture import requested as architecture_requested
    from engine.david_planning import requested as delivery_requested, preview as delivery_preview
    from engine.project_integration import requested as integration_requested, input_for as integration_input
    if integration_requested(request):
        if "text" in request:return {"status":"rejected","reason_code":"structured_integration_review_required"}
        try:integration_input(root,request)
        except (ValueError,TypeError,KeyError,OSError):
            return {"status":"rejected","reason_code":"invalid_integration_review"}
    if delivery_requested(request) and (request["intent"]!="enhancement" or architecture_requested(request)):
        return {"status":"rejected","reason_code":"separate_delivery_enhancement_required"}
    if architecture_requested(request) and request["intent"]!="enhancement":
        return {"status":"rejected","reason_code":"architecture_requires_enhancement"}
    if complete({"request":request},{})["status"]!="complete":
        return {"status":"needs_clarification","reason_code":"request_invalid_or_incomplete"}
    if (request["intent"] in {"rig_build","rig_defect"} and request["workspace_id"]!="rig-build"
            or request["intent"] in {"new_project","enhancement","defect"} and request["workspace_id"]=="rig-build"
            or provision_payload is not None and request["intent"]!="new_project"):
        return {"status":"rejected","reason_code":"intent_workspace_mismatch"}
    if request["intent"]=="new_project" and not native_effects_supported():
        return {"status":"blocked","reason_code":"platform_native_effects_unavailable"}
    skills=[("intake.parse",{"request":request}),("intake.validate",{"request":request}),("intake.classify",{"request":request})]
    if request["intent"]=="new_project":
        skills.append(("intake.provision",provision_payload or {"request":dict(request),"name":request["workspace_id"],
                        "initial_requirements":{"items":[]},"initial_backlog":{"items":[]}}))
    else:skills.append(("intake.resolve_target",request))
    try:
        rows=[]
        for skill,payload in skills:
            for row in _skill_permissions(root,skill,payload):
                # Exact key for independent review; no secrets, expiry or fabricated authority.
                wanted={"principal":"intake","workflow":_INTAKE_FLOW,"workspace":request["workspace_id"],
                        "permission":row["permission"],"scope":row["scope"]}
                if wanted not in rows:rows.append(wanted)
        from engine.mary_requirements import requested, preview as mary_preview
        from engine.aharon_architecture import preview as architecture_preview
        if integration_requested(request):
            from engine.project_integration import preview as integration_preview
            rows.extend(integration_preview(root,request))
        elif request["intent"]=="enhancement" and delivery_requested(request):rows.extend(delivery_preview(root,request))
        elif request["intent"]=="enhancement" and architecture_requested(request):rows.extend(architecture_preview(root,request))
        elif request["intent"]=="enhancement" and requested(request):rows.extend(mary_preview(root,request))
        return {"status":"preview","request_id":request["request_id"],"workspace_id":request["workspace_id"],
                "required_grants":rows,"downstream_grants_separate":True,"provider_invocations":0,
                **({"integration_review":"exact downstream scopes presented at each contract checkpoint; no automatic grants"} if integration_requested(request) else {})}
    except (OSError,TypeError,ValueError,KeyError):
        return {"status":"blocked","reason_code":"permission_scope_unavailable"}

def submit_adam_request(value, *, repo_root=ROOT, state_store=None,
                        semantic_gateway=None, semantic_models=(), semantic_approval_id=None,
                        semantic_cancel_token=None, mary_gateway=None, mary_models=(),
                        mary_approval_id=None, mary_cancel_token=None, mary_factors=None, mary_approved_profile=None,
                        aharon_gateway=None, aharon_models=(), aharon_approval_id=None, aharon_cancel_token=None,
                        aharon_approved_profile=None):
    """One deterministic-first intake entrypoint for structured or explicit-target text.
    Semantic host arguments are trusted Python-only configuration, never CLI payloads.
    Runtime grants/approval remain independent; no installed grant means denial.
    """
    from engine.cli import _permission_check, submit_adam_build_plan, _tool_trace
    root=Path(repo_root).resolve()
    request,provision_payload=_structured_input(value)
    if not isinstance(request,Mapping) or not _key_valid(request.get("request_id")):
        return _result("needs_clarification",reason="explicit_request_id_required")
    if not valid_workspace_id(request.get("workspace_id")):
        return _result("needs_clarification",request,reason="explicit_stable_workspace_id_required")
    from engine.aharon_architecture import requested as architecture_requested, handoff as architecture_handoff
    from engine.david_planning import requested as delivery_requested, handoff as delivery_handoff
    from engine.project_integration import requested as integration_requested, input_for as integration_input, handoff as integration_handoff
    if integration_requested(request):
        if "text" in request:return _result("rejected",request,reason="structured_integration_review_required")
        try:integration_input(root,request)
        except (ValueError,TypeError,KeyError,OSError):
            return _result("rejected",request,reason="invalid_integration_review")
    if delivery_requested(request) and (request.get("intent")!="enhancement" or architecture_requested(request)):
        return _result("rejected",request,reason="separate_delivery_enhancement_required")
    if architecture_requested(request) and request.get("intent")!="enhancement":
        return _result("rejected",request,reason="architecture_requires_structured_enhancement")
    raw_text="text" in request
    if raw_text and (provision_payload is not None or not set(request)<=_ALLOWED_TEXT
                     or not isinstance(request["text"],str) or not 0<len(request["text"])<=2000):
        return _result("rejected",request,reason="invalid_text_request")
    if not raw_text and request.get("intent")=="new_project" and not native_effects_supported():
        return _result("blocked",request,reason="platform_native_effects_unavailable")
    if not raw_text and request.get("intent")=="rig_build" and provision_payload is None and request["workspace_id"]=="rig-build":
        # Preserve existing Adam -> David path and result schema. Stable key for replay.
        return submit_adam_build_plan(request,repo_root=root,state_store=state_store,idempotency_key=_identity(request["request_id"]))
    trace={"skills":[],"ai_invocations":0,"repository_mutations":0}
    key=_identity(request["request_id"])
    try:
        store=state_store if isinstance(state_store,ExecutionStateStore) else ExecutionStateStore(shared_state_database(root))
        agent=json.loads((root/"agents/intake.json").read_text())
        check=_permission_check(LazyGrantStore(root),"intake",_INTAKE_FLOW,request["workspace_id"],repo_root=root)
    except (OSError,ValueError,TypeError):
        return _result("blocked",request,reason="trusted_intake_unavailable",trace=trace)

    def run(skill,payload):
        previous=None
        try:
            previous=store.get_execution_by_key(key+":"+skill)
            if previous is not None and previous.status=="completed":
                for row in _skill_permissions(root,skill,payload):
                    decision=check(row)
                    if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!="allowed":
                        return {"status":"blocked","error":{"code":"replay_permission_denied"}}
            result=execute_registered_skill(agent,skill,payload,workflow_id=_INTAKE_FLOW,permission_check=check,
                    state_store=store,idempotency_key=key+":"+skill,max_attempts=1,time_limit_seconds=60,repo_root=root)
        except (ValueError,OSError,KeyError,TypeError):
            # Unknown/changed execution identity must not lead to a second operation.
            result={"status":"blocked","error":{"code":"intake_reconciliation_required"}}
        row=_tool_trace(store,result)
        count=(result.get("trace") or {}).get("ai_invocations",0 if skill!="intake.interpret" else None)
        row["replayed"]=previous is not None and previous.status=="completed"
        if row["replayed"]:
            row["historical_ai_invocations"]=count
            count=0
        row["ai_invocations"]=count
        trace["skills"].append(row)
        if trace["ai_invocations"] is not None:
            trace["ai_invocations"]=trace["ai_invocations"]+count if type(count) is int else None
        return result

    def stop(r,reason):
        out=r.get("output") if isinstance(r.get("output"),Mapping) else {}
        status=r.get("status")
        detail=out
        if "reason_code" not in detail and len(out)==1 and isinstance(next(iter(out.values())),Mapping):
            detail=next(iter(out.values()))
        detail_code=detail.get("reason_code") or (r.get("error") or {}).get("business_status") or (r.get("error") or {}).get("code")
        result=_result(status if status in {"needs_clarification","rejected","failed"} else "blocked",request,
                       reason=reason,issues=detail.get("issues",[]),trace=trace)
        if isinstance(detail_code,str):
            result["detail_code"]=detail_code
        return result

    if raw_text:
        rules=run("intake.match_rules",{"text":request["text"]})
        if rules.get("status")!="success": return stop(rules,"rule_matching_not_successful")
        match=rules["output"];intent=match["intent"]
        trace["rule_id"]=match["rule_id"]
        if match["status"]=="unmatched":
            prepared=_semantic_call(root,request,semantic_gateway,semantic_models,semantic_approval_id,semantic_cancel_token)
            if prepared is None:
                return _result("needs_clarification",request,reason="intent_unmatched_or_semantic_authority_unavailable",trace=trace)
            payload,route=prepared
            with prepared_structured_call(semantic_gateway,payload,route):
                interpreted=run("intake.interpret",payload)
            if interpreted.get("status")!="success": return stop(interpreted,"semantic_interpretation_not_successful")
            # Provider output is only an intent. Never use model-supplied identity or authority.
            output=interpreted["output"].get("output")
            from jsonschema import Draft202012Validator
            if not Draft202012Validator(json.loads((root/"contracts/adam-semantic-output.v1.schema.json").read_text())).is_valid(output):
                return _result("needs_clarification",request,reason="semantic_contract_invalid",trace=trace)
            intent=output.get("intent")
            if intent is None:
                return _result("needs_clarification",request,reason="ambiguous_intent",trace=trace)
            # Interpretation is not authorization for an effect. Confirm structured intent via
            # a fresh explicit request; never let model inference trigger provisioning or build.
            return {**_result("needs_confirmation",request,reason="confirm_interpreted_intent",trace=trace),
                    "suggested_request":{**{k:v for k,v in request.items() if k!="text"},"intent":intent}}
        request={**{k:v for k,v in request.items() if k!="text"},"intent":intent}
        if intent=="rig_build" and request["workspace_id"]=="rig-build":
            planned=submit_adam_build_plan(request,repo_root=root,state_store=store,idempotency_key=key)
            planned["trace"]["skills"]=trace["skills"]+planned["trace"]["skills"]
            planned["trace"]["rule_id"]=trace["rule_id"]
            return planned

    if request.get("intent")=="new_project" and not native_effects_supported():
        return _result("blocked",request,reason="platform_native_effects_unavailable",trace=trace)
    # Use the existing registered skills, not a second request validator.
    if provision_payload is not None and request.get("intent")!="new_project":
        return _result("rejected",request,reason="provision_envelope_requires_new_project",trace=trace)
    if (request.get("intent") in {"rig_build","rig_defect"} and request["workspace_id"]!="rig-build"
            or request.get("intent") in {"new_project","enhancement","defect"} and request["workspace_id"]=="rig-build"):
        return _result("rejected",request,reason="intent_workspace_mismatch",trace=trace)
    parsed=run("intake.parse",{"request":dict(request)})
    if parsed.get("status")!="success": return stop(parsed,"parse_not_successful")
    validated=run("intake.validate",{"request":dict(request)})
    if validated.get("status")!="success" or validated.get("output",{}).get("valid") is not True:
        return stop(validated,"validation_not_successful")
    workspace=None
    if request.get("intent")!="new_project":
        resolved=run("intake.resolve_target",dict(request))
        if resolved.get("status")!="success": return stop(resolved,"target_resolution_not_successful")
        workspace=resolved["output"]["workspace"]
        if not isinstance(workspace,Mapping) or workspace.get("id")!=request["workspace_id"]:
            return _result("blocked",request,reason="workspace_identity_mismatch",trace=trace)
    classified=run("intake.classify",{"request":dict(request)})
    if classified.get("status")!="success":
        # Known structured intents not yet backed by an approved registered workflow.
        if classify_request(request)["status"]=="accepted" and request["intent"] in {
            "requirements_update","backlog_update","assessment","rig_defect"} and classified.get("status")=="rejected":
            return _result("route_unavailable",request,workspace=workspace,reason="workflow_not_commissioned",trace=trace)
        return stop(classified,"classification_not_successful")
    route=classified["output"]["route_id"]
    try:
        workflow=json.loads((root/"workflows"/(route+".json")).read_text())
        if workflow["id"]!=route: raise ValueError("workflow_identity_mismatch")
    except (ValueError,OSError,KeyError):
        return _result("blocked",request,route=route,reason="registered_workflow_unavailable",trace=trace)
    if route=="new_project":
        if workflow.get("status")!="active":
            return _result("route_unavailable",request,route=route,reason="workflow_not_commissioned",trace=trace)
        payload=provision_payload or {"request":dict(request),"name":request["workspace_id"],
                                     "initial_requirements":{"items":[]},"initial_backlog":{"items":[]}}
        outcome=run("intake.provision",payload)
        if outcome.get("status")!="success": return stop(outcome,"provision_not_successful")
        result=outcome["output"]
        # This is a returned persisted result; replay does not create a second project.
        trace["repository_mutations"]=0 if trace["skills"][-1].get("replayed") else 1
        return _result("provisioned",request,route=route,workspace=result["workspace"],
                       handoff=result["handoff"],reason=result["reason_code"],trace=trace)
    if route=="enhance_project" and integration_requested(request):
        review=integration_handoff(request,repo_root=root,state_store=store)
        trace["skills"].extend(review["trace"]["skills"])
        return {**_result(review["status"],request,route=route,workspace=workspace,
                         handoff={"owner":"delivery","status":review["status"],"dispatch_authorised":False},
                         reason=review["reason_code"],trace=trace),"integration_review":review}
    if route=="enhance_project" and delivery_requested(request):
        d=delivery_handoff(request,repo_root=root,state_store=store)
        trace["repository_mutations"]=d["trace"]["repository_mutations"]
        trace["skills"].extend(d["trace"]["skills"])
        return {**_result(d["status"],request,route=route,workspace=workspace,handoff={"owner":"delivery","status":d["status"],"dispatch_authorised":False},reason=d["reason_code"],trace=trace),"delivery":d}
    if route=="enhance_project" and architecture_requested(request):
        a=architecture_handoff(request,repo_root=root,state_store=store,semantic_gateway=aharon_gateway,
             semantic_models=aharon_models,semantic_approval_id=aharon_approval_id,semantic_cancel_token=aharon_cancel_token,
             approved_profile=aharon_approved_profile)
        count=a["trace"]["ai_invocations"]
        trace["ai_invocations"]=trace["ai_invocations"]+count if type(trace["ai_invocations"]) is int and type(count) is int else None
        mutations=a["trace"]["repository_mutations"]
        trace["repository_mutations"]=trace["repository_mutations"]+mutations if type(trace["repository_mutations"]) is int and type(mutations) is int else None
        return {**_result(a["status"],request,route=route,workspace=workspace,
                          handoff=a.get("handoff",{"owner":"architecture","status":a["status"]}),reason=a["reason_code"],trace=trace),
                "architecture":a}
    from engine.mary_requirements import requested, handoff as mary_handoff
    if route=="enhance_project" and requested(request):
        m=mary_handoff(request,repo_root=root,state_store=store,semantic_gateway=mary_gateway,semantic_models=mary_models,
                       semantic_approval_id=mary_approval_id,semantic_cancel_token=mary_cancel_token,semantic_factors=mary_factors,
                       approved_profile=mary_approved_profile)
        mary_count=m["trace"]["ai_invocations"]
        trace["ai_invocations"]=trace["ai_invocations"]+mary_count if type(trace["ai_invocations"]) is int and type(mary_count) is int else None
        trace["repository_mutations"]+=m["trace"]["repository_mutations"]
        return {**_result(m["status"],request,route=route,workspace=workspace,
                          handoff={"owner":"requirements","status":m["status"],"next_owner":"delivery"},reason=m["reason_code"],trace=trace),
                "mary":m}
    # Only the historical Rig Build planning path and new project creation are
    # commissioned here. A manifest saying active is not proof of owner readiness.
    return _result("route_unavailable",request,route=route,workspace=workspace,
                   handoff={"owner":_ROUTE_OWNERS.get(route),"status":"pending"},
                   reason="workflow_not_commissioned",trace=trace)
