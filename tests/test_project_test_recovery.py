"""Portable recovery proof tests; no provider or production writes."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from engine import project_test_recovery as r
from engine import project_native as n

class RecoveryProofTests(TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.old={"session_id":"csv-"+"a"*16,"approval_digest":"a"*64,"proposal":{"legacy":True},
                  "candidate":"/candidate"}
        sid=self.old["session_id"]
        self.source={"baseline":"b"*40,"fingerprint":"c"*64,"files":[{"path":"src/csv_core.py","sha256":"d"*64}]}
        self.prepared={"baseline":"b"*40}
        self.impl={"status":"succeeded","ai_invocations":1,"changed_files":self.source["files"],"usage":{}}
        self.bad=Mock(status="reconciliation_required",execution_id="failed-test",
            task={"runtime_skill_owner":"testing","runtime_parent_workflow_id":n.FLOW,
                  "input":{"workspace_id":n.WORKSPACE,"input":{"session_id":sid,"phase":"candidate_test","data":self.source}}},
            steps=[{"checkpoint":{"last_outcome":{"status":"denied","error":{"business_status":"blocked"},
                "evidence":{"binding":"tools.project.native:test","output_sha256":n.sha(n.host._canonical_bytes(r.FAILED))}}}}])
        self.bad.to_dict.return_value={"receipt":"failed"}
        self.state=Mock()
        self.state.get_execution_by_key.side_effect=lambda key:self.bad if key==sid+":candidate_test" else None
        self.mock(r.n,"shared_state_database",Path("/state/rig.db"))
        self.mock(r.n.host,"private_json",{"session_id":sid,"approval_digest":"a"*64})
        self.mock(r.n,"record_for",{"approval_ref":sid+"-owner"})
        self.mock(r.n,"_approval_store",SimpleNamespace(lookup=lambda ref:{"approval_ref":ref}))
        self.mock(r.n,"original_current",None)
        self.mock(r.n,"scope_source",self.source)
        self.mock(r.n,"verify_provider_receipt",None)
        self.mock(r.DurableBudgetStore,"inspect_session",{"accounting_state":"settled","invocations":1,"actual_metered_exposure_microusd":0})
        outputs={"skill-delivery-decompose":{"data":{"native_pilot_proposal":self.old["proposal"]}},
            "skill-development-prepare_csv":{"status":"ok","data":self.prepared},
            "skill-development-implement":self.impl}
        self.stack.enter_context(patch.object(r,"completed",side_effect=lambda state,key,workflow:
            (SimpleNamespace(execution_id=key),outputs[workflow])))

    def mock(self,obj,attr,value):
        return self.stack.enter_context(patch.object(obj,attr,return_value=value))

    def test_exact_failed_receipt_and_preparation_unwrapped(self):
        proof=r.proof(Path("/controller"),self.old,self.state)
        self.assertEqual(proof["prepared"],self.prepared)
        self.assertEqual(proof["source"],self.source)
        self.assertEqual(proof["failed_test_execution"],"failed-test")
        r.n.verify_provider_receipt.assert_called_once()

    def test_other_failure_not_recoverable(self):
        self.bad.steps[0]["checkpoint"]["last_outcome"]["evidence"]["output_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"not_exact_invalid_amount_oracle_failure"):
            r.proof(Path("/controller"),self.old,self.state)

    def test_changed_retained_source_denied(self):
        self.impl["changed_files"]=[{"path":"src/csv_core.py","sha256":"f"*64}]
        with self.assertRaisesRegex(ValueError,"retained_implementation_changed"):
            r.proof(Path("/controller"),self.old,self.state)

    def test_unknown_accounting_denied(self):
        r.DurableBudgetStore.inspect_session.return_value={"accounting_state":"unknown"}
        with self.assertRaisesRegex(ValueError,"original_budget_not_settled"):
            r.proof(Path("/controller"),self.old,self.state)

    def test_recovery_dispatches_remaining_stages_only(self):
        from contextlib import nullcontext
        from datetime import timedelta
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as td:
            root=Path(td).resolve()
            sid="csv-"+"e"*16
            plan={"session_id":sid,"approval_digest":"e"*64,"candidate":str(root/"candidate"),
                  "integration":str(root/"integrated"),"branch":"implementation",
                  "expires_at":(n.now()+timedelta(hours=48)).isoformat(),"controller":"c"*40,
                  "recovery":{"source":self.source,"prepared":self.prepared}}
            state=Mock();state.get_execution_by_key.return_value=None
            budget=Mock();budget.session_snapshot.return_value={"accounting_state":"settled","invocations":2}
            stages=[]
            def stage(root,plan,state,phase,data,authority):
                stages.append(phase)
                return {"output":{"data":{"source":self.source,"passed":True,"commit":"a"*40}}}
            def review(root,plan,state,phase,path,source,evidence,authority):
                stages.append(phase);return {"review":"independent"}
            with ExitStack() as st:
                for obj,attr,val in (
                    (r,"proof",plan["recovery"]),(r.n,"lock",nullcontext()),
                    (r,"ExecutionStateStore",state),(r.n,"_folder",root),
                    (r.n,"live",True),(r.n.host,"private_json",{"session_id":sid,"approval_digest":plan["approval_digest"]}),
                    (r.n,"_save",None),(r,"DurableBudgetStore",budget),
                    (r.n,"scope_source",self.source)):
                    st.enter_context(patch.object(obj,attr,return_value=val))
                st.enter_context(patch.object(r.n,"git_text",side_effect=lambda path,*args:
                    plan["branch"] if args[0]=="branch" else self.source["baseline"]))
                st.enter_context(patch.object(r.n,"run_stage",side_effect=stage))
                st.enter_context(patch.object(r.n,"review",side_effect=review))
                code=st.enter_context(patch.object(r.n,"code",side_effect=AssertionError("coding replay")))
                result=r.run(root,plan,self.old)
                self.assertEqual(stages,list(r.STAGES))
                self.assertEqual(result["additional_coding_invocations"],0)
                self.assertFalse(result["production_promoted"])
                code.assert_not_called()
