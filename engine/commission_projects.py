"""Local owner queue over independent, pre-reviewed package goals."""
import argparse
from datetime import datetime, timedelta
import json
import re
import uuid

from engine import project_package as p
from engine.project_package import n, digest, require

LIMIT = 4
FAILURES = (ValueError, KeyError, TypeError, RuntimeError, OSError, n.subprocess.SubprocessError)


def address(root, batch):
    require(re.fullmatch("batch-[0-9a-f]{16}",batch),"batch_id_invalid")
    file=n.shared_state_root(root)/"plans"/batch/"queue.json"
    require(file.resolve()==file,"batch_path_invalid")
    return file


def check(root,projects):
    """Inspect the local controller and project preconditions without creating goals."""
    require(len(projects)<=20 and len(set(projects))==len(projects)
            and all(p.valid_project(w) for w in projects),"project_selection_invalid")
    blockers=[]
    db=n.shared_state_database(root)
    try:
        head=n.git_text(root,"rev-parse","HEAD")
        if not n.verify_checkout(root,head):
            blockers.append("clean_committed_controller_required")
    except FAILURES:
        blockers.append("controller_unavailable")
    if not all(n.private_state_database(x) for x in (db,db.parent/"approvals.db")):
        blockers.append("private_state_required")
    for label,test in (("isolation_or_auth",lambda:n.host._environment(root)),
                       ("coding_route",lambda:n._route(root,"idris","probe")),
                       ("review_route",lambda:n._route(root,"solomon","probe"))):
        try:
            test()
        except FAILURES as exc:
            blockers.append(label+":"+(str(exc) if re.fullmatch("[a-z_]{3,90}",str(exc)) else "unavailable"))
    rows=[]
    for wid in projects:
        project=root/"projects"/wid
        issues=[]
        if project.resolve()!=project or not project.is_dir():
            issues.append("project_missing_or_linked")
        else:
            for name in sorted(n.DOCS-{"architecture/decisions/ADR-CSV-001.json"}|{p.CONTRACT}):
                if not (project/name).is_file():
                    issues.append("missing:"+name)
            try:
                decision=p.resolve_decision(root,wid)
            except FAILURES:
                issues.append("one_approved_decision_required")
            try:
                initial=n.baseline(project,plan=dict(profile="json-cli-v1",project_id=wid))
                if not initial["head"]:
                    issues.append("committed_project_required")
                else:
                    claim=db.parent/("package-"+wid+"-"+initial["head"]+".json")
                    if claim.is_symlink() or claim.exists():
                        issues.append("baseline_already_claimed")
            except FAILURES as exc:
                code=str(exc).split(":")[0]
                issues.append(code if re.fullmatch("[a-z_]{3,90}",code) else "project_baseline_unavailable")
            if not issues and not blockers:
                try:
                    p.build(root,wid,decision,"Readiness inspection","json-"+uuid.uuid4().hex[:16],
                            (n.now()+timedelta(hours=48)).isoformat())
                except FAILURES as exc:
                    code=str(exc).split(":")[0]
                    issues.append(code if re.fullmatch("[a-z_]{3,90}",code) else "inspect_project_inputs")
        rows.append(dict(workspace=wid,blockers=issues,ready_for_preview=not issues and not blockers))
    return dict(status="blocked" if blockers or any(r["blockers"] for r in rows)
                else "preview_ready" if rows else "controller_preflight_passed",
                controller_blockers=blockers,projects=rows,provider_invocations=0,
                live_authentication="unverified",approvals_issued=False)


def prepare(root, projects, owner):
    n.owner_required(owner)
    require(1<=len(projects)<=LIMIT and len(set(projects))==len(projects)
            and all(p.valid_project(w) for w in projects),"project_selection_invalid")
    n._approval_store(root)
    n.host._environment(root)
    expires=(n.now()+timedelta(hours=48)).isoformat()
    goals=[]
    for wid in projects:
        sid="json-"+uuid.uuid4().hex[:16]
        decision=p.resolve_decision(root,wid)
        goal=p.build(root,wid,decision,owner,sid,expires)
        claim=n.shared_state_database(root).parent/("package-"+wid+"-"+goal["initial"]["head"]+".json")
        require(not claim.exists() and not claim.is_symlink(),"baseline_already_claimed:"+wid)
        goals.append(goal)
    batch="batch-"+uuid.uuid4().hex[:16]
    selection=dict(batch=batch,owner=owner,expires_at=expires,controller=goals[0]["controller"],
                   sessions=[dict(workspace=g["project_id"],session_id=g["session_id"],
                                  digest=g["approval_digest"]) for g in goals],
                   max_subscription_invocations=sum(g["limits"]["max_provider_invocations"] for g in goals),
                   paid_fallback=False,production_promotion=False)
    require(all(g["controller"]==selection["controller"] for g in goals),"controller_changed")
    for g in goals:
        n._save(p.directory(root,g["session_id"])/"goal.json",g)
    manifest=dict(selection,queue_digest=digest(selection))
    n._save(address(root,batch),manifest)
    return manifest


def read(root,batch):
    data=n.host.private_json(address(root,batch))
    require(data["batch"]==batch and data["queue_digest"]==digest({k:v for k,v in data.items()
            if k!="queue_digest"}) and 1<=len(data["sessions"])<=LIMIT,"queue_identity_changed")
    goals=[]
    for entry in data["sessions"]:
        g=p.load(root,entry["session_id"])
        require(g["approval_digest"]==entry["digest"] and g["project_id"]==entry["workspace"]
                and all(g[k]==data[k] for k in ("controller","expires_at","owner")),"queue_member_changed")
        goals.append(g)
    require(len(set(g["project_id"] for g in goals))==len(goals) and
            sum(g["limits"]["max_provider_invocations"] for g in goals)==data["max_subscription_invocations"]
            and data["paid_fallback"] is False and data["production_promotion"] is False,"queue_scope_changed")
    return data,goals


def authorise(root,batch,expected):
    with n.lock(root):
        data,goals=read(root,batch)
        require(expected==data["queue_digest"],"queue_review_changed")
        store=n._approval_store(root)
        require(n.now()<datetime.fromisoformat(data["expires_at"])<=n.now()+timedelta(hours=48),
                "queue_expired")
        for g in goals:
            sid=g["session_id"]
            require(not store.lookup(sid+"-stop") and not store.lookup(sid+"-owner"),
                    "already_decided_use_resume")
            require(g==p.build(root,g["project_id"],g["decision"],g["owner"],sid,g["expires_at"]),
                    "review_preimage_changed")
        for g in goals:
            n.ensure_record(store,n.record_for(g))


def operate(root,batch,action):
    require(action in ("resume","status","revoke"),"unsupported_queue_action")
    data,goals=read(root,batch)
    rows=[]
    for g in goals:
        sid=g["session_id"]
        row=dict(workspace=g["project_id"],session_id=sid)
        try:
            outcome=p.control(root,sid,action)
            row.update({k:outcome[k] for k in ("status","integration_commit","round","stages",
                       "authorised","provider_invocations","findings_by_stage") if k in outcome})
        except p.Finding as exc:
            row.update(status="blocked",reason="independent_review",categories=sorted(exc.items))
        except FAILURES as exc:
            code=str(exc).split(":")[0]
            row.update(status="blocked",reason=code if re.fullmatch("[a-z_]{3,90}",code) else "inspect_session")
        rows.append(row)
    target="revoked" if action=="revoke" else "release_candidate_ready"
    return dict(batch=batch,expires_at=data["expires_at"],sessions=rows,production_promoted=False,
                status=target if all(r["status"]==target for r in rows) else "attention_required")


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="action",required=True)
    sub.add_parser("check").add_argument("projects",nargs="*")
    for action in ("prepare","deliver"):
        prep=sub.add_parser(action)
        prep.add_argument("--owner",required=True)
        prep.add_argument("projects",nargs="+")
    for option in ("start","resume","status","revoke"):
        sub.add_parser(option).add_argument("batch")
    args=ap.parse_args()
    root=n.ROOT.resolve()
    try:
        if args.action=="deliver":
            args.batch=prepare(root,args.projects,args.owner)["batch"]
            print("Prepared "+args.batch,flush=True)
            args.action="start"
        if args.action=="check":
            outcome=check(root,args.projects)
        elif args.action=="prepare":
            outcome=prepare(root,args.projects,args.owner)
        else:
            if args.action=="start":
                data,goals=read(root,args.batch)
                print(json.dumps(dict(queue=data,goals=goals),indent=2),flush=True)
                require(input("Type APPROVE to authorise these exact independent project limits once: ")=="APPROVE",
                        "approval_not_given")
                authorise(root,args.batch,data["queue_digest"])
            outcome=operate(root,args.batch,"resume" if args.action=="start" else args.action)
        print(json.dumps(outcome,indent=2))
        return int(outcome.get("status") in ("attention_required","blocked"))
    except FAILURES+(EOFError,) as exc:
        print(json.dumps(dict(status="blocked",reason=str(exc),automatic_retry=False)))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
