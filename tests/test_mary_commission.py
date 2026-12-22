"""Portable contract and native Adam–Mary handoff regression."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from engine.backlog import dependency_hold_is_recheckable
from engine.workflow import resolve_agent_skill_subset
from engine.permissions import PermissionDecision
from tools.requirements import commission as c
from tests import test_adam_commission as adam

ROOT=Path(__file__).resolve().parents[1]
ITEM={"id":"REQ-001","title":"Export report","description":"Users can export their report","acceptance_criteria":["CSV includes all selected rows"]}

class TestMaryPortable(unittest.TestCase):
    def call(self,op,payload):
        payload={"workspace_id":"demo",**payload}
        return getattr(c,op)(payload,{"_trusted_permission_scopes":c.scope_for(payload,ROOT,op),"_trusted_permission_check":lambda *_:PermissionDecision(True,"allowed")})

    def test_registered_role_and_no_cross_role_authority(self):
        a=json.loads((ROOT/"agents/requirements.json").read_text())
        r=resolve_agent_skill_subset(a,ROOT)
        self.assertEqual(r.status,"resolved",r.error)
        self.assertEqual({s["id"] for s in r.skills},set(a["active_skills"]))
        self.assertNotIn("common.persist_artefact",a["active_skills"])
        self.assertFalse(any(s.startswith(("delivery.","intake.","development.")) for s in a["active_skills"]))

    def test_structured_parse_and_free_text(self):
        r=self.call("parse",{"value":{"items":[ITEM]}})
        self.assertEqual(r["requirements"]["items"][0]["status"],"proposed")
        self.assertFalse(r["semantic_required"])
        self.assertTrue(self.call("parse",{"value":"make it fast"})["semantic_required"])
        self.assertEqual(self.call("parse",{"value":{"items":[{**ITEM,"status":"approved"}]}})["status"],"rejected")
        self.assertEqual(c.parse({"workspace_id":"demo","value":"private"}, {})["status"],"rejected")

    def test_gaps_acceptance_and_exact_impact(self):
        vague={"id":"REQ-002","title":"fast","constraint_key":"region","constraint_value":"AU"}
        other={**ITEM,"constraint_key":"region","constraint_value":"US"}
        r=self.call("check_gaps",{"document":{"items":[vague,other]},"required_nfr":["privacy"]})
        self.assertFalse(r["complete"])
        self.assertTrue({"missing_acceptance","unmeasured_quality","conflicting_constraint","missing_nfr:privacy"}<={g["code"] for g in r["gaps"]})
        r=self.call("match_criteria",{"document":{"items":[ITEM]}})
        self.assertEqual(r["criteria"][0]["criteria"],ITEM["acceptance_criteria"])
        r=self.call("diff",{"before":{"items":[]},"after":{"items":[ITEM]},"stories":[{"id":"S1","requirement_refs":["REQ-001"]},{"id":"S2","requirement_refs":["REQ-0010"]}]})
        self.assertEqual(r["affected_stories"],[{"story_id":"S1","requirement_ids":["REQ-001"]}])

    def test_exact_dependency_hold_only(self):
        row={"type":"implementation","status":"blocked","dependencies":["D1"]}
        self.assertFalse(dependency_hold_is_recheckable(row))
        row["readiness_hold"]={"owner":"delivery","reason":"dependency_not_verified","dependency_ids":["D1"]}
        self.assertTrue(dependency_hold_is_recheckable(row))
        self.assertFalse(dependency_hold_is_recheckable({**row,"dependencies":["D2"]}))
        self.assertFalse(dependency_hold_is_recheckable({**row,"subtasks":[{}]}))

class TestMaryNative(unittest.TestCase):
    def setUp(self):
        adam.TestAdamNative.setUp(self)
        patch("tools.requirements.commission.ROOT",self.root).start()
        p=self.project();(p/"requirements").mkdir()
        self.path=p/"requirements/functional.json";self.path.write_text('{"items":[]}\n')
    install=adam.TestAdamNative.install
    project=adam.TestAdamNative.project
    plan=adam.TestAdamNative.plan
    submit=adam.TestAdamNative.submit
    def q(self,request_id,**constraints):
        return {"request_id":request_id,"workspace_id":"demo","intent":"enhancement","constraints":constraints}
    def run_request(self,q):
        self.install(self.plan(q));return self.submit(q)

    def test_analysis_no_write_and_explicit_revision_bound_change(self):
        before=self.path.read_bytes()
        review=self.run_request(self.q("review",requirements_input={"items":[ITEM]}))
        self.assertEqual(review["status"],"needs_confirmation",review)
        self.assertEqual(review["mary"]["trace"]["ai_invocations"],0)
        self.assertEqual(self.path.read_bytes(),before)
        change={"expected_revision":review["mary"]["revision"],"change":{"operation":"add","requirement_id":ITEM["id"],"requirement":ITEM},"approval_ref":None}
        q=self.q("confirmed",requirements_change=change)
        applied=self.run_request(q)
        self.assertEqual(applied["status"],"requirements_updated",applied)
        self.assertEqual(json.loads(self.path.read_text())["items"][0]["status"],"proposed")
        replay=self.submit(q)
        self.assertEqual(replay["status"],"requirements_updated",replay)
        self.assertEqual(replay["mary"]["trace"]["repository_mutations"],0)
        self.assertEqual(self.run_request(self.q("stale",requirements_change=change))["status"],"blocked")
        self.assertEqual(len(json.loads(self.path.read_text())["items"]),1)

    def test_missing_authority_ambiguity_and_approval(self):
        q=self.q("ambiguous",requirements_input="make it fast")
        self.install([r for r in self.plan(q) if r["principal"]=="intake"])
        self.assertEqual(self.submit(q)["status"],"blocked")
        q=self.q("ambiguous2",requirements_input="make it fast")
        result=self.run_request(q)
        self.assertEqual(result["status"],"needs_clarification",result)
        self.assertEqual(result["mary"]["trace"]["ai_invocations"],0)
        self.assertEqual(json.loads(self.path.read_text()),{"items":[]})
        self.path.write_text(json.dumps({"items":[{**ITEM,"status":"proposed"}]}))
        q=self.q("bad-approval",requirements_change={"expected_revision":c.content_revision(self.path.read_bytes()),"change":{"operation":"transition","requirement_id":ITEM["id"],"target_status":"approved"},"approval_ref":"invented"})
        self.assertEqual(self.run_request(q)["status"],"blocked")
        self.assertEqual(json.loads(self.path.read_text())["items"][0]["status"],"proposed")

    def test_symlink_requirement_denied(self):
        original=self.path.read_bytes();outside=self.parent/"outside.json";outside.write_bytes(original)
        self.path.unlink();self.path.symlink_to(outside)
        self.assertEqual(self.run_request(self.q("symlink",requirements_input={"items":[ITEM]}))["status"],"blocked")
        self.assertEqual(outside.read_bytes(),original)

    def test_independent_approval_exact_revision(self):
        from engine.approvals import ApprovalStore
        from engine.runtime_paths import shared_state_root
        from datetime import datetime,timezone,timedelta
        row={**ITEM,"status":"proposed"}
        self.path.write_text(json.dumps({"items":[row]}))
        rev=c.content_revision(self.path.read_bytes())
        choice={"workspace_id":"demo","requirement_id":ITEM["id"],"target_status":"approved","expected_revision":rev,"requirement_sha256":c.digest(row)}
        fp=c.digest(choice)
        p=shared_state_root(self.root)/"state/approvals.db";p.parent.mkdir(parents=True,exist_ok=True)
        now=datetime.now(timezone.utc)
        r=ApprovalStore(p).record({"approval_ref":"review-fixture","principal":"requirements","action":"requirements.transition","approval_kind":"workflow_continuation",
            "resource":{"resource":"requirement_transition",**choice},"fingerprint":fp,"source_fingerprint":rev,"target_fingerprint":fp,
            "approved_by":"human-fixture","rationale":"test only","created_at":(now-timedelta(minutes=1)).isoformat(),"expires_at":(now+timedelta(minutes=10)).isoformat()})
        self.assertEqual(r.status,"stored")
        result=self.run_request(self.q("approved",requirements_change={"expected_revision":rev,"change":{"operation":"transition","requirement_id":ITEM["id"],"target_status":"approved"},"approval_ref":"review-fixture"}))
        self.assertEqual(result["status"],"requirements_updated",result)
        self.assertEqual(json.loads(self.path.read_text())["items"][0]["approval_ref"],"review-fixture")

    def test_semantic_gateway_proposal_no_mutation(self):
        from engine.mary_requirements import semantic_call
        from engine.ai_gateway import AIGateway
        from engine.budgets import DurableBudgetStore
        from engine.model_routing import Model
        from engine.runtime_paths import shared_state_database
        from engine.usage import UsageLedger
        from tools.ai.structured import permission_scopes
        q=self.q("semantic",requirements_input="Make reporting faster")
        proposal={"proposals":[],"questions":["What latency target?"]}
        adapter=adam._Adapter(proposal)
        inp=json.loads((self.root/"contracts/mary-semantic-input.v1.schema.json").read_text())
        out=json.loads((self.root/"contracts/mary-semantic-output.v1.schema.json").read_text())
        model=Model("luna","mock","model","cli","subscription",("interpret",),3072,768,60,True,True)
        db=shared_state_database(self.root)
        gw=AIGateway(capabilities={"mock":{"enabled":True,"models":{"model":{"max_timeout_seconds":60,"max_input_tokens":3072,"max_output_tokens":768,
           "max_context_bytes":16384,"billing_type":"subscription","structured_operations":{"interpret":{"transport":"cli","input_schema":inp,"output_schema":out}}}}}},
           adapters={"mock":adapter},permission_check=lambda *a:True,approval_check=lambda a,s:a=="test-approval",
           usage_recorder=UsageLedger(db),durable_budget_store=DurableBudgetStore(db,"mary-fixture"))
        prepared=semantic_call(self.root,q,{"items":[]},gw,(model,),"test-approval","cancel-1")
        self.assertIsNotNone(prepared)
        payload,route=prepared
        rows=self.plan(q)+[{"principal":"requirements","workflow":"mary.requirements","workspace":"demo","permission":p,"scope":s}
            for p,s in permission_scopes(payload,["ai.invoke","network.external","process.execute","telemetry.publish","approval.read"]).items()]
        self.install(rows)
        result=self.submit(q,mary_gateway=gw,mary_models=(model,),mary_approval_id="test-approval",mary_cancel_token="cancel-1")
        self.assertEqual(result["status"],"needs_confirmation",result)
        self.assertEqual(result["mary"]["proposal"],proposal)
        self.assertEqual(result["mary"]["trace"]["ai_invocations"],1)
        self.assertEqual(len(adapter.calls),1)
        self.assertEqual(json.loads(self.path.read_text()),{"items":[]})

class TestDavidReadiness(unittest.TestCase):
    def test_canonical_dependency_hold_vs_manual_hold(self):
        import shutil
        import tempfile
        from engine.backlog import flatten_items
        from engine.refinement import transition_task_readiness
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for folder in ("rig-build","governance","contracts","config"):
                shutil.copytree(ROOT/folder,root/folder)
            p=root/"rig-build/backlog.json";data=json.loads(p.read_text())
            task=next(t for t in flatten_items(data) if t["id"]=="RIG-0005.13")
            task["status"]="blocked"; task.pop("readiness_hold",None)
            p.write_text(json.dumps(data,indent=2)+"\n");before=p.read_bytes()
            allow=lambda *_:PermissionDecision(True,"allowed")
            result=transition_task_readiness(root,task["id"],c.content_revision(before),permission_check=allow)
            self.assertEqual(result["status"],"blocked",result);self.assertEqual(p.read_bytes(),before)
            task["readiness_hold"]={"owner":"delivery","reason":"dependency_not_verified","dependency_ids":sorted(task["dependencies"])}
            p.write_text(json.dumps(data,indent=2)+"\n")
            result=transition_task_readiness(root,task["id"],c.content_revision(p.read_bytes()),permission_check=allow)
            self.assertEqual(result["status"],"ready",result)
            updated=next(t for t in flatten_items(json.loads(p.read_text())) if t["id"]==task["id"])
            self.assertNotIn("readiness_hold",updated);self.assertEqual(updated["acceptance_criteria"],task["acceptance_criteria"])
