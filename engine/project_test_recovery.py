"""Zero-coding recovery of the exact CSV invalid-amount oracle false negative.

Only the owner may authorise a new, controller-bound recovery goal. This does
not rewrite the original failure or grant permission to change test semantics
during an unattended project run.
"""
from datetime import timedelta, datetime
import argparse
import json
from pathlib import Path
import uuid

from engine import project_native as n, project_pilot as pilot
from engine.retained_continuation import completed, require
from engine.budgets import DurableBudgetStore, session_budget_context
from engine.state import ExecutionStateStore

LIMITS={**n.LIMITS,"max_provider_invocations":2,
        "max_input_tokens":2*n.REVIEW["max_input_tokens"],
        "max_output_tokens":2*n.REVIEW["max_output_tokens"]}
FAILED={"status":"blocked","reason_code":"project_behavioral_tests_failed:invalid_amount"}
STAGES=("candidate_test","candidate_review","commit","merge_gate","integrate",
        "integration_test","acceptance","release_candidate")


def proof(root,old,state):
    sid=old["session_id"];db=n.shared_state_database(root)
    claim=n.host.private_json(db.parent/"showcase-csv-native-claim.json")
    require(claim=={"session_id":sid,"approval_digest":old["approval_digest"]},"original_claim_changed")
    approval=n._approval_store(root).lookup(sid+"-owner")
    require(approval and all(approval.get(k)==v for k,v in n.record_for(old).items()),
            "original_owner_approval_missing")
    d,planned=completed(state,sid+":plan","skill-delivery-decompose")
    require(planned["data"]["native_pilot_proposal"]==old["proposal"],"original_planning_changed")
    prep,prep_output=completed(state,sid+":prepare","skill-development-prepare_csv")
    require(prep_output["status"]=="ok","original_preparation_failed")
    prepared=prep_output["data"]
    impl,out=completed(state,sid+":implement","skill-development-implement")
    require(out["ai_invocations"]==1 and out["status"]=="succeeded","original_implementation_not_successful")
    n.original_current(old,prepared)
    source=n.scope_source(old,Path(old["candidate"]),prepared["baseline"])
    require({x["path"]:x["sha256"] for x in out["changed_files"]}==
            {x["path"]:x["sha256"] for x in source["files"]},"retained_implementation_changed")
    bad=state.get_execution_by_key(sid+":candidate_test")
    require(bad and bad.status=="reconciliation_required"
            and bad.task.get("runtime_skill_owner")=="testing"
            and bad.task.get("runtime_parent_workflow_id")==n.FLOW
            and bad.task.get("input")=={"workspace_id":n.WORKSPACE,"input":{
                "session_id":sid,"phase":"candidate_test","data":source}},"failed_test_receipt_mismatch")
    last=bad.steps[-1]["checkpoint"]["last_outcome"]
    require(last["status"]=="denied" and last["error"]["business_status"]=="blocked"
            and last["evidence"]["binding"]=="tools.project.native:test"
            and last["evidence"]["output_sha256"]==n.sha(n.host._canonical_bytes(FAILED)),
            "not_exact_invalid_amount_oracle_failure")
    require(all(state.get_execution_by_key(sid+":"+phase) is None for phase in STAGES[1:]),
            "original_post_test_effect_exists")
    budget=DurableBudgetStore.inspect_session(db,sid)
    require(budget["accounting_state"]=="settled" and budget["invocations"]==1
            and budget["actual_metered_exposure_microusd"]==0,"original_budget_not_settled")
    n.verify_provider_receipt(db,sid+":implement",n.CODING,out["usage"])
    return {"prior_session":sid,"prior_plan_digest":old["approval_digest"],
            "planning_execution":d.execution_id,"preparation_execution":prep.execution_id,
            "implementation_execution":impl.execution_id,"failed_test_execution":bad.execution_id,
            "failure_receipt_sha256":n.digest(bad.to_dict()),"accounting_sha256":n.digest(budget),
            "source":source,"prepared":prepared}


def build(root,sid,owner):
    n.owner_required(owner)
    old=n.load(root,sid,legacy=True)
    require(owner==old["owner"],"recovery_owner_changed")
    head=n.git_text(root,"rev-parse","HEAD")
    require(n.verify_checkout(root,head) and n.git_text(root,"rev-parse","HEAD^")==old["controller"],
            "recovery_requires_direct_clean_controller_successor")
    state=ExecutionStateStore(n.shared_state_database(root))
    retained=proof(root,old,state)
    require(n.git_text(Path(old["candidate"]),"rev-parse","HEAD")==retained["source"]["baseline"]
            and n.git_text(Path(old["candidate"]),"branch","--show-current")==old["branch"]
            and not Path(old["integration"]).exists(),"retained_candidate_not_uncommitted")
    new="csv-"+uuid.uuid4().hex[:16]
    proposal=pilot.preview(old["package"],**{k+"_revision":v for k,v in old["proposal"]["revisions"].items()})
    plan={**old,"session_id":new,"controller":head,"host":n.host._host_identity(root),"proposal":proposal,
          "integration":str(root.parent/"worktrees"/(new+"-integration")),
          "integration_branch":"rig/showcase-csv/"+new+"-integration",
          "limits":LIMITS,"expires_at":(n.now()+timedelta(hours=48)).isoformat(),
          "routes":{"solomon":n._route(root,"solomon",new+"-solomon")},
          "coding_budget":{"max_invocations":0},
          "stages":list(STAGES),"recovery":retained,"additional_coding_invocations":0,
          "rationale":"Noah oracle correction: explicit expected decimal diagnostic satisfies approved row, column and reason; independent Solomon review required."}
    plan.pop("approval_digest")
    plan["approval_digest"]=n.digest(plan)
    n._save(n._folder(root,new)/"goal.json",plan)
    return plan


def load(root,sid):
    plan=n.host.private_json(n._folder(root,sid)/"goal.json")
    require(plan["session_id"]==sid and plan["approval_digest"]==n.digest({k:v for k,v in plan.items() if k!="approval_digest"})
            and plan["limits"]==LIMITS and plan["stages"]==list(STAGES)
            and plan["additional_coding_invocations"]==0 and plan["release_promotion"] is False
            and plan["review_budget"]==n.REVIEW and plan["coding_budget"]=={"max_invocations":0}
            and set(plan["routes"])=={"solomon"},"recovery_goal_changed")
    old=n.load(root,plan["recovery"]["prior_session"],legacy=True)
    require(n.git_text(root,"rev-parse",plan["controller"]+"^")==old["controller"],"recovery_controller_lineage_changed")
    for k in ("project","workspace","candidate","branch","initial","package","requirements","owner"):
        require(plan[k]==old[k],"recovery_scope_changed:"+k)
    require(plan["proposal"]==pilot.preview(old["package"],**{k+"_revision":v for k,v in old["proposal"]["revisions"].items()})
            and plan["integration"]==str(root.parent/"worktrees"/(sid+"-integration"))
            and plan["integration_branch"]=="rig/showcase-csv/"+sid+"-integration","recovery_plan_changed")
    return plan,old


def run(root,plan,old,confirmation=None):
    with n.lock(root):
        sid=plan["session_id"];db=n.shared_state_database(root);state=ExecutionStateStore(db)
        folder=n._folder(root,sid)
        require(proof(root,old,state)==plan["recovery"],"recovery_proof_changed")
        source=plan["recovery"]["source"];prepared=plan["recovery"]["prepared"]
        path=Path(plan["candidate"]);integrated=Path(plan["integration"])
        claim=db.parent/"showcase-csv-recovery-claim.json"
        identity={"session_id":sid,"approval_digest":plan["approval_digest"]}
        if confirmation is not None:
            require(confirmation==plan["approval_digest"] and n.now()<datetime.fromisoformat(plan["expires_at"])
                    and n.verify_checkout(root,plan["controller"]) and n.host._host_identity(root)==plan["host"]
                    and n.git_text(path,"rev-parse","HEAD")==source["baseline"] and not integrated.exists(),
                    "recovery_approval_invalid")
            require(not claim.exists() or n.host.private_json(claim)==identity,"other_recovery_claim")
            n.ensure_record(n._approval_store(root),n.record_for(plan))
            if n.now()<datetime.fromisoformat(old["expires_at"]):
                n.ensure_record(n._approval_store(root),n.record_for(old,ref=old["session_id"]+"-stop"))
            n._save(claim,identity)
        def authority():
            try:
                n.original_current(plan,prepared)
                return n.live(root,plan) and n.host.private_json(claim)==identity
            except (OSError,ValueError,RuntimeError):return False
        require(authority(),"recovery_authority_unavailable")
        require(n.git_text(path,"branch","--show-current")==plan["branch"],"recovery_branch_changed")
        prior=state.get_execution_by_key(sid+":commit")
        expected=source["baseline"]
        if prior is not None:
            _,out=completed(state,sid+":commit","skill-development-commit_csv")
            expected=out["data"]["commit"]
        require(n.git_text(path,"rev-parse","HEAD")==expected,"recovery_candidate_head_changed")
        budget=DurableBudgetStore(db,uuid.uuid4().hex)
        budget.begin_session(sid,LIMITS,datetime.fromisoformat(plan["expires_at"]).timestamp())
        budget.reserve_session_effect(sid,"package:"+n.TASK,stories=1)
        token=session_budget_context.set((budget,sid))
        try:
            pre=n.run_stage(root,plan,state,"candidate_test",source,authority)
            require(pre["output"]["data"]["source"]==source and pre["output"]["data"]["passed"] is True,"candidate_test_failed")
            q=n.review(root,plan,state,"candidate_review",path,source,pre,authority)
            require(budget.session_snapshot(sid)["accounting_state"]=="settled","recovery_budget_unsettled")
            committed=n.run_stage(root,plan,state,"commit",{"source":source,"review":q,"test":pre},authority)["output"]["data"]
            gate=n.run_stage(root,plan,state,"merge_gate",{"source":source,"commit":committed,"review":q,"test":pre},authority)
            merge=n.run_stage(root,plan,state,"integrate",{"source":source,"commit":committed,"gate":gate},authority)["output"]["data"]
            require(n.scope_source(plan,integrated,source["baseline"])==source,"integrated_source_changed")
            post=n.run_stage(root,plan,state,"integration_test",{"source":source,"merge":merge},authority)
            require(post["output"]["data"]["passed"] is True and post["output"]["data"]["source"]==source,"integration_test_failed")
            q2=n.review(root,plan,state,"acceptance",integrated,source,post,authority)
            b=budget.session_snapshot(sid)
            require(b["accounting_state"]=="settled" and b["invocations"]==2,"recovery_budget_unsettled")
            final=n.run_stage(root,plan,state,"release_candidate",{"source":source,"merge":merge,"test":post,"review":q2},authority)
            n.original_current(plan,prepared)
            result={"status":"release_candidate_ready","session_id":sid,"original_session":old["session_id"],
                    "integration_commit":merge["commit"],"integration_path":str(integrated),"release_receipt":final,
                    "additional_coding_invocations":0,"provider_invocations":2,"native_acceptance":"csv_pilot_passed",
                    "production_promoted":False,"backlog_lifecycle_changed":False}
            n._save(folder/"result.json",result)
            return result
        finally:session_budget_context.reset(token)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    a=sub.add_parser("prepare");a.add_argument("session");a.add_argument("--owner",required=True)
    for command in ("start","resume","status"):
        a=sub.add_parser(command);a.add_argument("session")
    args=p.parse_args();root=n.ROOT.resolve()
    try:
        if args.action=="prepare":
            with n.lock(root):result=build(root,args.session,args.owner)
        else:
            plan,old=load(root,args.session)
            file=n._folder(root,args.session)/"result.json"
            if file.exists():result=n.host.private_json(file)
            elif args.action=="status":
                state=ExecutionStateStore(n.shared_state_database(root))
                result={"status":"pending_or_blocked","session_id":args.session,"authorised":n.live(root,plan),
                        "stages":{k:{"status":r.status,"execution_id":r.execution_id} for k in STAGES
                                  if (r:=state.get_execution_by_key(args.session+":"+k)) is not None}}
            else:
                confirmation=None
                if args.action=="start":
                    print(json.dumps(plan,indent=2),flush=True)
                    confirmation=input("Confirm exact recovery goal digest: ").strip()
                result=run(root,plan,old,confirmation)
        print(json.dumps(result,indent=2));return 0
    except (OSError,ValueError,RuntimeError,TypeError,KeyError) as exc:
        print(json.dumps({"status":"blocked","reason_code":str(exc),"automatic_retry":False},indent=2));return 1

if __name__=="__main__":raise SystemExit(main())
