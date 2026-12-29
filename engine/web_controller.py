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

def install(app,root,token,port):
    @app.get("/api/control/config")
    def config():
        return {"enabled":bool(token),"operations":["preview-request","submit-request","status","pause","cancel","review-goal","approve-goal","run-goal","package-status","package-resume","package-revoke","batch-status","batch-resume","batch-revoke","package-lesson"] if token else []}

    @app.post("/api/control/{action}")
    async def control(action: str, request: Request):
        if not token: raise HTTPException(403,"owner_controls_disabled")
        host=request.headers.get("host","")
        if (request.client is None or request.client.host not in {"127.0.0.1","::1"}
                or host not in {f"127.0.0.1:{port}",f"localhost:{port}"}
                or request.headers.get("origin")!=f"http://{host}"
                or not hmac.compare_digest(request.headers.get("authorization",""),"Bearer "+token)):
            raise HTTPException(403,"local_owner_authority_required")
        if request.headers.get("content-type","").split(";")[0].lower()!="application/json":
            raise HTTPException(415,"json_required")
        data=bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data)>64*1024: raise HTTPException(413,"request_too_large")
        try:
            body=json.loads(data)
            if not isinstance(body,dict): raise ValueError()
            return await run_in_threadpool(run_action,root,action,body)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError) as exc:
            # Avoid forwarding exception text (may contain secret paths/provider details).
            raise HTTPException(409,"native_control_rejected:"+type(exc).__name__) from None
