"""Opt-in, loopback-only owner adapter to the existing native contracts.

Never an agent, grant source, quality approver, command runner or job store.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import re

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from engine.delivery_intelligence import safe_json, select
from engine.runtime_paths import shared_state_root

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z")
_HEX = re.compile(r"[a-f0-9]{64}\Z")

def canonical_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()).hexdigest()

def plan(root, sid):
    if not isinstance(sid,str) or not _ID.fullmatch(sid):
        raise ValueError("invalid_session_id")
    state=shared_state_root(root)
    path=state/"plans"/sid/"preview.json"
    value=safe_json(path,state)
    if value is None or value.get("parent",{}).get("session_id")!=sid:
        raise ValueError("native_plan_unavailable")
    return path,value

def run_action(root, action, body):
    if action=="brief-plan" and set(body)=={"brief_text"}:
        from engine.project_brief import _no_duplicate_pairs
        body={"brief":json.loads(body["brief_text"],object_pairs_hook=_no_duplicate_pairs)}
    if action=="brief-plan" and set(body)=={"brief"}:
        from engine.project_brief import plan_brief
        return plan_brief(body["brief"])
    if action=="native-progress" and set(body)=={"session_id"}:
        from engine.native_delivery import status
        return status(root,body["session_id"])
    if action=="story-usage" and set(body)=={"story"}:
        from engine.observability import story_usage
        return story_usage(root,body["story"])
    if action=="vector-health" and not body:
        from engine import vector
        config=vector._read_config()
        if config.get("mode")!="http" or config.get("host") not in {"localhost","127.0.0.1","::1"}:
            return {"status":"not_checked","reason":"requires_local_http"}
        state=vector.health().get("status")
        return {"status":state if state in {"reachable","degraded"} else "unavailable"}
    if action.startswith("chat-"):
        from engine.adam_chat import control
        return control(root,action[5:],body)
    if action=="local-diagnose":
        from engine.local_mac import journal
        from engine.intervention import diagnostic
        if set(body)!={"workspace","session"}:
            raise ValueError("invalid_incident")
        for run in journal(root,body["workspace"])["runs"]:
            if run["session"]==body["session"]:
                return {"draft":diagnostic(run),"provider_invocations":0}
        raise ValueError("incident_unavailable")
    if action in ("local-review","local-promote","local-revoke"):
        from engine import local_handoff, local_mac as m
        from engine.retained_continuation import require
        required={"workspace","session"}
        if action!="local-review":
            required.add("promotion")
        require(set(body)==required,"unexpected_fields")
        with m.n.lock(root):
            goal,review=local_handoff.checkpoint(root,body["workspace"],body["session"],getpass.getuser())
            fp=m.digest(review)
            if action=="local-review":
                return dict(review=review,promotion=fp,provider_invocations=0)
            require(body["promotion"]==fp,"review_evidence_mismatch")
            if action=="local-revoke":
                m.n._save(shared_state_root(root)/"plans"/goal["session_id"]/"revoked.json",
                          dict(goal=m.digest(goal),promotion=fp,owner=goal["owner"],at=m.n.now().isoformat()))
                return dict(status="revoked",session_id=goal["session_id"],provider_invocations=0)
            result=m.execute(root,goal,m.digest(goal),promotion=fp)
            return select(result,("status","session_id","integration","release","main_changed","provider_invocations"))
    if action=="local-journal":
        from engine.local_mac import journal
        return journal(root,body["workspace"])
    if action in ("local-preview","local-apply","local-status"):
        return local_control(root,action,body)
    from engine import adam_intake, operator_session, goal_authority
    if action in ("preview-request","submit-request"):
        if set(body) != ({"request"} if action=="preview-request" else {"request","digest"}) or not isinstance(body["request"],dict):
            raise ValueError("invalid_request_body")
        request=body["request"]
        preview=adam_intake.preview_adam_request(request,repo_root=root)
        if action=="preview-request":
            return {"preview":preview,"digest":canonical_digest({"request":request,"preview":preview})}
        if preview.get("status")!="preview" or not hmac.compare_digest(str(body["digest"]),canonical_digest({"request":request,"preview":preview})):
            raise ValueError("request_preview_changed_or_unreviewed")
        result=adam_intake.submit_adam_request(request,repo_root=root)
        return select(result,("status","reason_code","request_id","workspace_id","execution_id","handoff","route"))
    sid=body.get("session_id")
    if not isinstance(sid,str) or not _ID.fullmatch(sid): raise ValueError("invalid_session_id")
    if action=="native-diagnose":
        if set(body)!={"session_id"}:
            raise ValueError("unexpected_fields")
        from engine.intervention import native_diagnostic
        return native_diagnostic(operator_session.session_status(sid,root))
    if action in ("batch-status","batch-resume","batch-revoke"):
        if set(body)!={"session_id"}: raise ValueError("unexpected_fields")
        from engine.commission_projects import operate
        return operate(root,sid,action.removeprefix("batch-"))
    if action=="package-lesson":
        if set(body)!={"session_id"}: raise ValueError("unexpected_fields")
        from engine.project_package import lesson,load
        from engine.vector import VectorAccessContext
        wid=load(root,sid)["project_id"]
        return lesson(root,wid,sid,access_context=VectorAccessContext(wid))
    if action in ("package-status","package-resume","package-revoke"):
        if set(body)!={"session_id"}: raise ValueError("unexpected_fields")
        from engine.project_package import control
        result=control(root,sid,action.removeprefix("package-"))
        return {k:result[k] for k in ("session_id","status","expires_at","authorised","stages",
                "integration_commit","round","production_promoted","findings_by_stage") if k in result}
    if action in ("status","pause","cancel"):
        if set(body)!={"session_id"}: raise ValueError("unexpected_fields")
        if action=="status": return operator_session.session_status(sid,root)
        return operator_session.control_session(sid,action,root)
    if action in ("review-goal","approve-goal","run-goal"):
        if set(body)!=({"session_id"} if action=="review-goal" else {"session_id","digest"}):
            raise ValueError("unexpected_fields")
        path,bundle=plan(root,sid)
        if action=="review-goal":
            digest,records=goal_authority.approval_records(path,getpass.getuser(),root)
            # Exact private review stays on local disk; no plan context or provider secrets on HTTP.
            return {"status":"review_required","preview_path":str(path),"digest":digest,
                    "approval_records":len(records),"tasks":bundle["parent"]["task_allowlist"],
                    "provider_invocations_limit":bundle["parent"]["limits"]["max_provider_invocations"]}
        digest=body["digest"]
        if not isinstance(digest,str) or not _HEX.fullmatch(digest): raise ValueError("invalid_digest")
        if action=="approve-goal":
            result=goal_authority.approve_goal(path,getpass.getuser(),digest,root)
            return select(result,("status","quality_merge_acceptance_release_approved","runtime_grants_installed","provider_invocations"))
        # Native resume has its own exact approval and source verification. Avoid
        # re-approving or requiring the original checkout to remain unchanged on resume.
        envelope=operator_session.validate_envelope(bundle["parent"],root)
        if not hmac.compare_digest(operator_session.envelope_fingerprint(envelope),digest):
            raise ValueError("reviewed_envelope_identity_mismatch")
        if envelope.get("session_id")!=sid: raise ValueError("session_mismatch")
        roots={c["scope"].get("source_root") for c in envelope["capabilities"] if c["scope"].get("resource")=="continuation_session"}
        if len(roots)!=1 or None in roots: raise ValueError("goal_source_scope_mismatch")
        # Owner approves separately; native provision checks existing exact authority.
        result=operator_session.run_session(envelope,roots.pop(),approval_ref=sid+"-owner",root=root)
        return select(result,("status","reason_code","execution_id","checkpoint","failure","operator_warning"))
    raise ValueError("unknown_operation")

REVIEW_ACTIONS = ("brief-plan","native-progress","story-usage","vector-health")


def install(app,root,token,port,*,review_only=False):
    @app.get("/api/control/config")
    def config():
        secret=token() if callable(token) else token
        if review_only:
            return {"enabled":bool(secret),"review_only":True,"operations":list(REVIEW_ACTIONS) if secret else []}
        return {**({"controller":token.controller} if callable(token) else {}),"enabled":bool(secret),"operations":["brief-plan","native-progress","story-usage","vector-health","chat-stream","local-stream","local-journal","local-diagnose","native-diagnose","chat-list","chat-preview","chat-open","chat-send","chat-stop","chat-history","local-preview","local-apply","local-status","local-review","local-promote","local-revoke","preview-request","submit-request","status","pause","cancel","review-goal","approve-goal","run-goal","package-status","package-resume","package-revoke","batch-status","batch-resume","batch-revoke","package-lesson"] if secret else []}

    @app.post("/api/control/{action}")
    async def control(action: str, request: Request):
        secret=token() if callable(token) else token
        if review_only and action not in REVIEW_ACTIONS:
            raise HTTPException(403,"review_only")
        if not secret: raise HTTPException(403,"owner_controls_disabled")
        host=request.headers.get("host","")
        if (request.client is None or request.client.host not in {"127.0.0.1","::1"}
                or host not in {f"127.0.0.1:{port}",f"localhost:{port}"}
                or request.headers.get("origin")!=f"http://{host}"
                or not hmac.compare_digest(request.headers.get("authorization",""),"Bearer "+secret)):
            raise HTTPException(403,"local_owner_authority_required")
        if request.headers.get("content-type","").split(";")[0].lower()!="application/json":
            raise HTTPException(415,"json_required")
        data=bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data)>64*1024: raise HTTPException(413,"request_too_large")
        try:
            from engine.project_brief import _no_duplicate_pairs
            body=json.loads(data,object_pairs_hook=_no_duplicate_pairs) if action=="brief-plan" else json.loads(data)
            if not isinstance(body,dict): raise ValueError()
            if action in ("chat-stream","local-stream"):
                from engine.conversation_stream import stream
                return stream(root,"chat-send" if action=="chat-stream" else "local-apply",body,run_action)
            result=await run_in_threadpool(run_action,root,action,body)
            if action in {"brief-plan","native-progress","story-usage","vector-health"} or action.startswith(("chat-","local-")):
                from fastapi.responses import JSONResponse
                return JSONResponse(result,headers={"Cache-Control":"no-store"})
            return result
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError) as exc:
            if action=="brief-plan":
                code=str(exc) if type(exc) is ValueError else ""
                if code not in {"invalid_brief_size_or_sensitive_input","duplicate_keys","duplicate_identity",
                        "invalid_project_brief","unexpected_or_missing_fields","invalid_outcome","invalid_dependency",
                        "invalid_design_text","invalid_design_or_constraints","invalid_acceptance_case","duplicate_criterion",
                        "acceptance_criteria_required","test_outside_declared_scope","duplicate_dependency"}:
                    code="invalid_brief_or_graph"
                raise HTTPException(409,code) from None
            if action.startswith("chat-"):
                code=str(exc)
                if code in {"conversation_busy","linked_workspace","source_limit_or_duplicate","invalid_workspace","workspace_mismatch",
                            "clean_controller_required","explicit_luna_interpret_inventory_required","expired_chat",
                            "dedicated_private_auth_home_required","codex_executable_unavailable","preview_changed",
                            "chat_not_authorised","expired_or_revoked","unsafe_or_empty_message","invalid_note",
                            "sources_changed_review_again","chat_source_changed","turn_budget_exhausted","invalid_session",
                            "previous_turn_incomplete","turn_already_reserved","unknown_citation","invalid_answer",
                            "provider_or_budget_blocked","message_too_large","private_state_required","chat_route_unavailable"}:
                    raise HTTPException(409,code) from None
            if action.startswith("local-") and isinstance(exc,ValueError) and re.fullmatch(
                r"clarify_[a-z_0-9]{1,90}|preview_changed|expired_local_ticket|invalid_local_options|"
                r"clean_project_main_required|no_previous_release|invalid_thread|integrate_previous_release_first|"
                r"already_active|no_definition_changes|invalid_[a-z_]{1,40}|destructive_schema_change|"
                r"field_removal_requires_migration|promote_local:migration_rejected_record_[0-9]+",str(exc)):
                raise HTTPException(409,str(exc)) from None
            if action.startswith(("chat-","local-")):
                from engine.conversation_stream import safe_reason
                raise HTTPException(409,safe_reason(exc)) from None
            # Avoid forwarding exception text (may contain secret paths/provider details).
            raise HTTPException(409,"native_control_rejected:"+type(exc).__name__) from None


def local_control(root,action,body):
    """Reconstruct each goal from source. Never execute a browser-supplied package."""
    from engine import local_mac as m
    from engine.retained_continuation import require
    wid=body["workspace"]
    path=m.location(root,wid)
    if action=="local-status":
        require(set(body)=={"workspace"},"unexpected_fields")
        return m.status(path,wid) if path.exists() else {"status":"inactive"}
    apply=action=="local-apply"
    expected={"workspace","operation","idea","branches","port"}
    if "advance" in body:
        require(type(body["advance"]) is bool and body["operation"] in ("build","ship","create"),"invalid_local_options")
        expected.add("advance")
    require(set(body)==(expected|{"ticket"} if apply else expected),"unexpected_fields")
    op,idea,branches,port=(body[k] for k in ("operation","idea","branches","port"))
    require(op in ("create","build","ship","rollback","combine","login") and
            type(branches) is list and all(type(b) is str for b in branches) and
            (not branches or op in ("ship","combine")) and (idea is None or op in ("create","build")) and
            ((port is None and op!="login") or (type(port) is int and 1024<=port<=65535
             and op in ("create","build","ship","login"))),"invalid_local_options")
    owner=getpass.getuser()
    def rebuild():
        from engine.local_start import new_preview
        plan=(new_preview(root,wid,owner,idea) if op=="create" else m.login_preview(root,wid,owner) if op=="login" else
              m.preview(root,wid,branches,owner,op=="rollback",op=="combine",op=="build",idea))
        if body.get("advance"):
            require(op=="create" or m.n.git_text(m.project_path(root,wid),"symbolic-ref","--short","HEAD")=="main",
                    "application_main_required")
            plan["advance"]=True
        if port is not None:
            from engine.local_login import prepare
            plan["login"]=prepare(root,plan["controller"],path,wid,port)
        from engine.local_handoff import bind
        bind(root,plan)
        return plan
    if not apply:
        plan=rebuild()
        bundle=plan["package"]
        return dict(**({"scaffold":plan["initialise"]["payload"]} if op=="create" else {}),
                    **({"handoff":plan["handoff"]} if "handoff" in plan else {}),
                    status="review_required",advance=bool(plan.get("advance")),workspace=wid,operation=op,owner=owner,login_port=port,
                    controller=plan["controller"],previous=plan["previous"],provider_invocations=0,
                    ticket=dict(session_id=plan["session_id"],expires_at=plan["expires_at"],digest=m.digest(plan)),
                    proposal=select(bundle,("app","base","tips","combined","regenerated","files","changed")))
    ticket=body["ticket"]
    require(type(ticket) is dict and set(ticket)=={"session_id","expires_at","digest"} and
            re.fullmatch("local-[a-f0-9]{16}",ticket["session_id"]) and _HEX.fullmatch(ticket["digest"]),
            "invalid_local_ticket")
    with m.n.lock(root):
        plan=rebuild()
        until=m.n.datetime.fromisoformat(ticket["expires_at"])
        require(m.n.now()<until<=m.n.datetime.fromisoformat(plan["expires_at"]),"expired_local_ticket")
        plan.update(session_id=ticket["session_id"],expires_at=ticket["expires_at"])
        require(hmac.compare_digest(m.digest(plan),ticket["digest"]),"preview_changed")
        result=m.execute(root,plan,ticket["digest"])
        return select(result,("status","session_id","integration","release","provider_invocations","main_changed","release_approved","review","promotion"))
