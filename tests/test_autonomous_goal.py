"""Portable controller tests; provider is a synthetic registered-skill adapter."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from contextlib import nullcontext

from engine import autonomous_goal as auto
from engine import structured_host as host
from engine.approvals import ApprovalStore
from engine.ai_gateway import AIGateway
from engine.budgets import DurableBudgetStore
from engine.foundation import ROOT
from engine.model_routing import Factors, Request, Budget, Model, select_model
from engine.permissions import PermissionDecision
from engine.state import ExecutionStateStore
from engine.usage import UsageLedger
from engine.workflow import execute_registered_skill
from tools.ai.structured import prepared_structured_call

CATS = ("architecture","contracts","coverage","permission","security","traceability")
PATH = "tests/test_foundation.py"
SID = "fixture"
TID = "RIG-fixture"
REV = "a"*64
HOST = "b"*64


def model_output():
    return {"categories":{c:{"status":"supported","rationale":"Specific fixture behavior is supported by reviewed diff.",
               "evidence":[PATH]} for c in CATS},"summary":"Fixture review only."}


def payload():
    key=auto._review_key(SID,TID,REV)
    return {"operation":"interpret","agent_id":"solomon","execution_id":key,
            "provider":"openai","model":"subscription-default","transport":"cli","fallback_reason":None,
            "workflow_id":"solomon.review","workspace_id":"rig-build","task_id":key.removesuffix(":interpret"),
            "reason":"Independently review fixture.","approval_id":SID+"-solomon-provider","cancellation_token":"fixture",
            "edit_scope":[],"context_refs":[],"input":{"task_id":TID,"source_fingerprint":REV,
                "report":{"changed_files":[{"path":PATH}],"test_evidence_sha256":"c"*64},"diff":"+ fixture"},
            "budget":dict(host.BUDGET)}


def successful(call):
    return {"status":"succeeded","invocation_count":1,"execution_id":call["execution_id"],
            "usage":{"input_tokens":12000,"output_tokens":1000},"output":model_output()}


def insert_policy(db):
    store=ApprovalStore(db.parent/"approvals.db")
    expiry=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    p={"policy":auto.VERSION,"session_id":SID,"task_id":TID,"owner":"Owner","goal_digest":"d"*64,
       "controller_commit":"e"*40,"baseline_commit":"f"*40,"source_root":"/fixture","edit_scope":[PATH],
       "expires_at":expiry,"implementation_limits":{},"review_budget":dict(host.BUDGET),"review_host":HOST,
       "review_provider":"openai","review_model":"subscription-default","stages":list(auto.STAGES),
       "release_approved":False,"automatic_rework":False}
    parent={"approval_ref":SID+"-owner","approval_kind":"permission_grant","principal":"operator_runtime",
            "action":"filesystem.write","approved_by":"Owner","resource":{"resource":"runtime_grants"},
            "fingerprint":p["goal_digest"],"source_fingerprint":REV,"target_fingerprint":REV,
            "expires_at":expiry,"created_at":auto.now().isoformat(),"rationale":"Fixture owner authority."}
    assert store.record(parent).status=="stored"
    policy=auto._record_policy({**p,"approval_digest":auto.digest(p)},parent)
    assert store.record({**policy,"created_at":auto.now().isoformat()}).status=="stored"
    return store,p


class AutonomousTests(TestCase):
    def test_scope_routine_and_control_plane_denied(self):
        self.assertTrue(auto.routine_scope([PATH]))
        for paths in ([],["engine/structured_host.py"],["contracts/approval.v1.schema.json"],
                      ["tests/test_permissions.py"],["tests/../test_foundation.py"],[PATH,PATH],["docs/*"]):
            self.assertFalse(auto.routine_scope(paths),paths)

    def test_review_findings_missing_usage_and_changed_identity_stop(self):
        call=payload(); out=successful(call)
        self.assertEqual(set(auto.judgments(out,call)),set(CATS))
        for field,value in (("invocation_count",2),("execution_id","other"),("usage",{}),
                            ("usage",{"input_tokens":17000,"output_tokens":10})):
            with self.assertRaises(ValueError): auto.judgments({**out,field:value},call)
        for status in ("finding","insufficient_evidence"):
            changed=successful(call);changed["output"]["categories"]["security"]["status"]=status
            with self.assertRaisesRegex(ValueError,"finding_or_insufficient"):auto.judgments(changed,call)
        changed=successful(call);changed["output"]["categories"]["security"]["evidence"]=["Unsupported"]
        with self.assertRaisesRegex(ValueError,"evidence_not_bound"):auto.judgments(changed,call)

    def test_actual_registered_review_receipt_and_delegated_record(self):
        with TemporaryDirectory() as td:
            db=Path(td).resolve(strict=True)/"rig.db"; store,p=insert_policy(db)
            call=payload()
            class Reviewer:
                calls=0
                def invoke(self,payload,**kw):
                    self.calls+=1
                    return {"output":model_output(),"usage":{"input_tokens":12000,"output_tokens":1000}}
            adapter=Reviewer()
            model=Model("luna","openai","subscription-default","cli","subscription",("interpret",),16384,8192,300,True,True)
            gateway=AIGateway(capabilities=host._capabilities(ROOT,model,"quality"),adapters={"openai":adapter},
                permission_check=lambda *_:True,approval_check=lambda *_:True,
                usage_recorder=UsageLedger(db),durable_budget_store=DurableBudgetStore(db,"fixture"))
            route=select_model(Request(call["task_id"],"solomon","interpret",Factors(1,1,0,2,3,1,2,0),
                ("interpret",),16384,2048,120),json.loads((ROOT/"config/model-routing.json").read_text()),
                (model,),Budget(1,16384,2048,120))
            with prepared_structured_call(gateway,call,route):
                result=execute_registered_skill(json.loads((ROOT/"agents/quality.json").read_text()),
                    "quality.interpret_review",call,workflow_id="solomon.review",
                    permission_check=lambda _:PermissionDecision(True,"allowed"),state_store=ExecutionStateStore(db),
                    idempotency_key=call["execution_id"],max_attempts=1,time_limit_seconds=135,repo_root=ROOT)
            self.assertEqual(result["status"],"success",result)
            self.assertEqual(adapter.calls,1)
            self.assertEqual(auto._review_receipt(db,p,result["execution_id"])[0],call)
            rec={"approval_ref":SID+"-quality","approval_kind":"delegated_quality","principal":"quality",
                 "action":"quality.assess","approved_by":"Solomon","resource":{"resource":"quality_assessment","task_id":TID},
                 "fingerprint":"assessment","source_fingerprint":REV,"target_fingerprint":REV,"expires_at":p["expires_at"],
                 "created_at":auto.now().isoformat(),"rationale":"Delegated fixture decision.",
                 "delegation_ref":auto.policy_ref(SID),"review_execution_id":result["execution_id"]}
            self.assertEqual(store.record(rec).status,"rejected")
            for changes in ({"review_execution_id":"missing"},{"source_fingerprint":"other"},{"action":"release.prepare"},
                            {"resource":{"resource":"quality_assessment","task_id":"other"}}):
                self.assertEqual(store.record_delegated({**rec,**changes}).status,"rejected")
            self.assertEqual(store.record_delegated(rec).status,"stored")
            self.assertEqual(store.lookup(rec["approval_ref"]),rec)
            with patch.object(auto,"_store",return_value=store):
                self.assertEqual(auto.revoke(ROOT,SID,"Owner")["status"],"delegation_revoked")
            self.assertIsNone(store.lookup(rec["approval_ref"]))
            with self.assertRaisesRegex(ValueError,"expired_or_revoked"):
                auto._policy(store,SID)

    def test_driver_routes_existing_native_gates_and_stops_at_unexpected_failure(self):
        p={"task_id":TID,"source_root":"/fixture"}
        blocked=lambda code:{"status":"blocked","reason_code":code+":"+TID,
                             "operator_parent_cleanup":{"status":"released"}}
        outcomes=[blocked(k) for k in auto.BLOCKS]+[{"status":"completed","completed":[TID]}]
        with patch.object(auto,"_driver_lock",return_value=nullcontext()),patch.object(auto,"_session",return_value=(p,{})), \
             patch.object(auto,"session_status",return_value={"status":"interrupted"}), \
             patch.object(auto,"run_session",side_effect=outcomes) as run,patch.object(auto,"_endorse") as endorse:
            self.assertEqual(auto.run(ROOT,SID)["completed"],[TID])
            self.assertEqual([x.args[-1] for x in endorse.call_args_list],list(auto.STAGES))
            self.assertEqual(run.call_count,4)
        with patch.object(auto,"_driver_lock",return_value=nullcontext()),patch.object(auto,"_session",return_value=(p,{})), \
             patch.object(auto,"session_status",return_value={"status":"interrupted"}), \
             patch.object(auto,"run_session",return_value=blocked("session_known_budget_overrun")),patch.object(auto,"_endorse") as endorse:
            self.assertEqual(auto.run(ROOT,SID)["reason_code"],"session_known_budget_overrun:"+TID)
            endorse.assert_not_called()

    def test_exact_grant_evaluator_denial_and_other_scope(self):
        call=payload()
        row={"principal":"quality","workflow":"solomon.review","workspace":"rig-build","permission":"ai.invoke",
             "scope":{"resource":"provider_invocation","execution_id":call["execution_id"]}}
        plan={"session_id":SID,"required_grants":[row]}
        from engine.permissions import evaluate_permission
        reg={"id":"ai.interpret","status":"active","permissions":["ai.invoke"]}
        expiry=(auto.now()+timedelta(hours=1)).isoformat()
        deny={**row,"effect":"deny","validity":{"expires_at":expiry}}
        with patch.object(auto,"review_authorised",return_value=True),patch.object(auto,"_store"), \
             patch.object(auto,"_policy",return_value={"expires_at":expiry}),patch.object(auto.LazyGrantStore,"grant_sets_for",
             return_value={k:[deny] for k in ("agent","workflow","workspace")}):
            grants=auto.review_grant_store(ROOT,plan)
            sets=grants.grant_sets_for(**row)
            self.assertEqual(evaluate_permission(**row,grant_sets=sets,tool_registration=reg).reason_code,"explicit_deny")
            self.assertTrue(all(not layer for layer in grants.grant_sets_for(**{**row,"scope":{"resource":"other"}}).values()))
