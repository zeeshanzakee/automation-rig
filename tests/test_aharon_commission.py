"""Portable architecture checks and native registered role handoff."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from engine.permissions import PermissionDecision
from engine.workflow import resolve_agent_skill_subset
from engine.adam_intake import preview_adam_request
from tools.architecture import commission as a
from tests import test_adam_commission as adam

ROOT=Path(__file__).resolve().parents[1]
EMPTY={"components":{"items":[]},"interfaces":{"items":[]}}
CONSTRAINTS={"forbidden_component_kinds":[],"required_protocols":[],"max_components":5}
REQ={"id":"REQ-001","title":"Export CSV","description":"Users export selected rows","acceptance_criteria":["CSV contains exactly selected rows"],"status":"approved","approval_ref":"fixture-requirement-review"}
DESIGN={"title":"Local export","rationale":"Local process meets the explicit owner request","alternatives":["Service deployment"],"tradeoffs":["No remote availability"],"risks":["Review file access"],
        "components":[{"id":"CMP-CORE","name":"Export library","kind":"library","requirement_refs":["REQ-001"],"depends_on":[]}],"interfaces":[]}
def review(rev,**kw):
    return {"mode":"review","requirements_revision":rev,"requirement_refs":["REQ-001"],"constraints":deepcopy(CONSTRAINTS),
            "pattern_id":None,"design":None,"question":None,**kw}

def proposal(design=DESIGN):
    return {"requirements_revision":"a"*64,"inventory_revision":"b"*64,"requirement_refs":["REQ-001"],
            "design":deepcopy(design),"constraints":deepcopy(CONSTRAINTS),"pattern_id":None}

class TestAharonPortable(unittest.TestCase):
    def call(self,op,**payload):
        p={"workspace_id":"demo",**payload}
        return getattr(a,op)(p,{"_trusted_permission_scopes":a.scope_for(p,ROOT,op),"_trusted_permission_check":lambda *_:PermissionDecision(True,"allowed")})

    def test_registered_role_and_ownership(self):
        agent=json.loads((ROOT/"agents/architecture.json").read_text())
        result=resolve_agent_skill_subset(agent,ROOT)
        self.assertEqual(result.status,"resolved",result.error)
        self.assertEqual({s["id"] for s in result.skills},set(agent["active_skills"]))
        self.assertEqual(len([x for x in agent["active_skills"] if x.startswith("architecture.")]),8)
        self.assertNotIn("common.persist_artefact",agent["active_skills"])
        self.assertFalse(any(s.startswith(("development.","delivery.","requirements.")) for s in agent["active_skills"]))
        david=json.loads((ROOT/"agents/delivery.json").read_text())
        self.assertIn("delivery.validate_traceability",david["active_skills"])
        self.assertNotIn("architecture.manage_decisions",david["active_skills"])

    def test_exact_preview_scopes_and_separate_requests(self):
        req={"intent":"enhancement","workspace_id":"demo","request_id":"review","constraints":{"architecture_request":review("a"*64,design=DESIGN)}}
        p=preview_adam_request(req,repo_root=ROOT)
        self.assertEqual(p["status"],"preview",p)
        self.assertEqual({r["principal"] for r in p["required_grants"]},{"intake","requirements","architecture"})
        self.assertNotIn("architecture.write",{r["permission"] for r in p["required_grants"]})
        self.assertEqual(preview_adam_request({**req,"intent":"new_project"},repo_root=ROOT)["status"],"rejected")
        c={**req["constraints"],"requirements_input":{"items":[]}}
        self.assertNotEqual(preview_adam_request({**req,"constraints":c},repo_root=ROOT)["status"],"preview")
        self.assertIsNone(a.scope_for({"workspace_id":"../other","decision_id":None},ROOT,"inventory"))
        self.assertIsNone(a.scope_for({"workspace_id":"demo","decision_id":"../../secret"},ROOT,"inventory"))

    def test_render_contract_and_deterministic_checks(self):
        p=proposal()
        self.assertTrue(a.valid_doc(ROOT,"architecture-proposal",p))
        r=self.call("render",**p);self.assertEqual(r["proposal"],p);self.assertEqual(r["proposal_sha256"],a.digest(p))
        self.assertTrue(self.call("check_constraints",proposal=p,snapshot=EMPTY)["valid"])
        self.assertTrue(self.call("check_dependencies",proposal=p,snapshot=EMPTY)["valid"])
        self.assertTrue(self.call("generate_interface",design=DESIGN)["valid"])
        self.assertEqual(a.render({"workspace_id":"demo",**p},{})["status"],"rejected")

    def test_reject_cycles_unknown_refs_constraints_and_external_schema(self):
        p=proposal()
        p["constraints"]["forbidden_component_kinds"]=["library"]
        p["constraints"]["required_protocols"]=["http-json"]
        p["design"]["components"][0]["requirement_refs"]=["REQ-OTHER"]
        p["design"]["components"][0]["depends_on"]=["CMP-OTHER"]
        p["design"]["components"].append({"id":"CMP-OTHER","name":"Other","kind":"worker","requirement_refs":["REQ-OTHER"],"depends_on":["CMP-CORE","MISSING"]})
        p["design"]["interfaces"]=[{"id":"IF-A","consumer":"CMP-OTHER","provider":"CMP-CORE","protocol":"file-json","description":"Bad reference","contract":{"type":"object","$ref":"https://example.invalid/remote"}}]
        c=self.call("check_constraints",proposal=p,snapshot=EMPTY)
        self.assertTrue({"unapproved_requirement_reference","unallocated_requirement","forbidden_component_kind","missing_required_protocol"}<={i["code"] for i in c["issues"]})
        d=self.call("check_dependencies",proposal=p,snapshot=EMPTY)
        self.assertTrue({"dependency_cycle","unknown_dependency","missing_dependency_interface"}<={i["code"] for i in d["issues"]})
        self.assertFalse(self.call("generate_interface",design=p["design"])["valid"])

    def test_requirements_must_be_approved_complete_and_exact(self):
        self.assertEqual(a.select_requirements({"items":[REQ]},["REQ-001"]),[REQ])
        for item in ({**REQ,"status":"proposed"},{**REQ,"approval_ref":""},{**REQ,"acceptance_criteria":[]}):
            with self.assertRaises(ValueError):a.select_requirements({"items":[item]},["REQ-001"])
        with self.assertRaises(ValueError):a.select_requirements({"items":[REQ]},["REQ-0010"])

    def test_decision_and_delivery_grants_are_exact(self):
        from tools.delivery.architecture_handoff import scope_for
        p={"workspace_id":"demo","mode":"propose","decision_id":"ADR-001","proposal":proposal(),"expected_revision":None,"approval_ref":None}
        s=a.scope_for(p,ROOT,"update_decision")
        self.assertEqual(set(s),set(a.PERMISSIONS["update_decision"]))
        self.assertTrue(all(v["request_sha256"]==a.digest(p) and Path(v["decision_path"]).parts[-3:]==("architecture","decisions","ADR-001.json") for v in s.values()))
        q={**p,"decision_id":"ADR-002"}
        self.assertNotEqual(a.scope_for(q,ROOT,"update_decision"),s)
        d=scope_for({"workspace_id":"demo","decision_id":"ADR-001","expected_revision":"a"*64},ROOT)
        self.assertNotIn("backlog.write",d)
        self.assertTrue(all(Path(x["backlog_path"]).parts[-3:]==("projects","demo","backlog.json") for x in d.values()))

class TestAharonNative(unittest.TestCase):
    def setUp(self):
        adam.TestAdamNative.setUp(self)
        patch("tools.architecture.commission.ROOT",self.root).start()
        patch("tools.requirements.commission.ROOT",self.root).start()
        patch("tools.delivery.architecture_handoff.ROOT",self.root).start()
        self.p=self.project()
        for directory in ("requirements","architecture/decisions"):
            (self.p/directory).mkdir(parents=True)
        self.reqpath=self.p/"requirements/functional.json"
        self.reqpath.write_text(json.dumps({"items":[REQ]})+"\n")
        for name in ("components","interfaces"):(self.p/"architecture"/(name+".json")).write_text('{"items":[]}\n')
        self.backlog=self.p/"backlog.json";self.backlog.write_text(json.dumps({"items":[{"id":"STORY-1","title":"Export","status":"proposed","requirement_refs":["REQ-001"]},{"id":"STORY-2","title":"Other","status":"blocked","requirement_refs":["REQ-0010"]}]}))
        self.rev=a.sha(self.reqpath.read_bytes());self.adr=self.p/"architecture/decisions/ADR-001.json"
    install=adam.TestAdamNative.install
    project=adam.TestAdamNative.project
    plan=adam.TestAdamNative.plan
    submit=adam.TestAdamNative.submit
    def q(self,id,raw):
        return {"request_id":id,"intent":"enhancement","workspace_id":"demo","constraints":{"architecture_request":raw}}
    def execute(self,q,**kw):
        self.install(self.plan(q));return self.submit(q,**kw)

    def test_registered_review_approve_and_david_handoff(self):
        before=self.backlog.read_bytes()
        with patch("engine.ai_gateway.AIGateway.invoke_structured",side_effect=AssertionError("deterministic route must not use AI")):
            result=self.execute(self.q("review",review(self.rev,pattern_id="python-cli")))
            self.assertEqual(result["status"],"needs_confirmation",result)
            self.assertEqual(result["trace"]["ai_invocations"],0)
            self.assertFalse(self.adr.exists())
            p=result["architecture"]["proposal"]
            self.assertEqual(p["pattern_id"],"python-cli")
            self.assertEqual(len(result["architecture"]["contracts"]),1)
            raw={"mode":"propose","decision_id":"ADR-001","proposal":p,"expected_revision":None,"approval_ref":None}
            q=self.q("record",raw)
            result=self.execute(q);self.assertEqual(result["status"],"architecture_updated",result)
            self.assertEqual(result["architecture"]["decision"]["status"],"proposed")
            self.assertEqual(result["trace"]["repository_mutations"],1)
            revision=result["architecture"]["revision"]
            self.assertEqual(self.submit(q)["trace"]["repository_mutations"],0)
            raw={**raw,"mode":"approve","expected_revision":revision,"approval_ref":"review-fixture"}
            # Approval is a separate independent fixture record with exact source/target identity.
            from engine.approvals import ApprovalStore
            from engine.runtime_paths import shared_state_root
            from datetime import datetime,timezone,timedelta
            choice=a.approval_choice("demo","ADR-001",p,revision);fp=a.digest(choice)
            path=shared_state_root(self.root)/"state/approvals.db";path.parent.mkdir(parents=True,exist_ok=True)
            now=datetime.now(timezone.utc)
            record={"approval_ref":"review-fixture","principal":"architecture","action":"architecture.approve_decision","approval_kind":"workflow_continuation",
                    "resource":{"resource":"architecture_decision",**choice},"fingerprint":fp,"source_fingerprint":revision,"target_fingerprint":fp,
                    "approved_by":"human-fixture","rationale":"reviewed disposable test","created_at":(now-timedelta(minutes=1)).isoformat(),"expires_at":(now+timedelta(minutes=15)).isoformat()}
            self.assertEqual(ApprovalStore(path).record(record).status,"stored")
            result=self.execute(self.q("approved",raw));self.assertEqual(result["status"],"architecture_updated",result)
            self.assertEqual(result["architecture"]["decision"]["status"],"approved")
            hand={"mode":"handoff","decision_id":"ADR-001","expected_revision":result["architecture"]["revision"],
                  "requirements_revision":self.rev,"requirement_refs":["REQ-001"]}
            q=self.q("handoff",hand);result=self.execute(q)
            self.assertEqual(result["status"],"architecture_handed_off",result)
            report=result["architecture"]["delivery"]
            self.assertEqual(report["affected_stories"],[{"id":"STORY-1","status":"proposed","requirement_refs":["REQ-001"]}])
            self.assertFalse(result["handoff"]["dispatch_authorised"])
            self.assertEqual(before,self.backlog.read_bytes())
            self.assertEqual(self.reqpath.read_bytes(),(json.dumps({"items":[REQ]})+"\n").encode())
            self.assertEqual(json.loads((self.p/"architecture/components.json").read_text()),{"items":[]})
            self.install([]);self.assertEqual(self.submit(q)["status"],"blocked")

    def test_no_approval_stale_and_symlink_denied(self):
        # Direct registered tools still enforce grants and all preimages,
        # independent of the happy-path host.
        from engine.dispatch import dispatch_tool
        from engine.cli import _permission_check
        from engine.grants import LazyGrantStore
        _,ir,_,_=a.read_inventory(self.root,"demo")
        p={**proposal(),"requirements_revision":self.rev,"inventory_revision":ir}
        payload={"workspace_id":"demo","mode":"propose","decision_id":"ADR-001","proposal":p,"expected_revision":None,"approval_ref":None}
        def run(payload):
            scopes=a.scope_for(payload,self.root,"update_decision")
            rows=[{"principal":"architecture","workflow":"aharon.architecture","workspace":"demo","permission":k,"scope":v} for k,v in scopes.items()]
            self.install(rows)
            return dispatch_tool({"tool_id":"architecture.update_decision","version":"1.0.0","payload":payload,"context":{}},
            permission_check=_permission_check(LazyGrantStore(self.root),"architecture","aharon.architecture","demo",repo_root=self.root))
        r=run(payload);self.assertEqual(r["result"]["status"],"ok",r)
        revision=r["result"]["revision"];before=self.adr.read_bytes()
        r=run({**payload,"mode":"approve","expected_revision":revision,"approval_ref":"invented"})
        self.assertNotEqual(r["result"]["status"],"ok",r);self.assertEqual(self.adr.read_bytes(),before)
        q={**payload,"decision_id":"ADR-002","proposal":{**p,"requirements_revision":"0"*64}}
        self.assertNotEqual(run(q)["result"]["status"],"ok")
        self.assertFalse((self.adr.parent/"ADR-002.json").exists())
        outside=self.parent/"outside.json";outside.write_bytes(before)
        link=self.adr.parent/"ADR-003.json";link.symlink_to(outside)
        self.assertNotEqual(run({**payload,"decision_id":"ADR-003"})["result"]["status"],"ok")
        self.assertEqual(outside.read_bytes(),before)

    def test_authorised_semantic_proposal_and_no_mutation(self):
        from engine.aharon_architecture import semantic_call
        from engine.ai_gateway import AIGateway
        from engine.budgets import DurableBudgetStore
        from engine.model_routing import Model
        from engine.runtime_paths import shared_state_database
        from engine.usage import UsageLedger
        from tools.ai.structured import permission_scopes
        q=self.q("semantic",review(self.rev,question="Is a service necessary?"))
        answer={"design":None,"questions":["How many remote users need access?"]}
        adapter=adam._Adapter(answer)
        inp=json.loads((self.root/"contracts/aharon-semantic-input.v1.schema.json").read_text())
        out=json.loads((self.root/"contracts/aharon-semantic-output.v1.schema.json").read_text())
        model=Model("sol","mock","model","cli","subscription",("generate_structured",),4096,2048,90,True,True)
        db=shared_state_database(self.root)
        gw=AIGateway(capabilities={"mock":{"enabled":True,"models":{"model":{"max_timeout_seconds":90,"max_input_tokens":4096,"max_output_tokens":2048,
           "max_context_bytes":16384,"billing_type":"subscription","structured_operations":{"generate_structured":{"transport":"cli","input_schema":inp,"output_schema":out}}}}}},
           adapters={"mock":adapter},permission_check=lambda *args:True,approval_check=lambda auth,scope:auth=="fixture-approval",
           usage_recorder=UsageLedger(db),durable_budget_store=DurableBudgetStore(db,"aharon-fixture"))
        self.assertIsNone(semantic_call(self.root,q,[REQ],EMPTY,gw,(model,),"fixture-approval","cancel",approved_profile="luna"))
        prepared=semantic_call(self.root,q,[REQ],EMPTY,gw,(model,),"fixture-approval","cancel")
        self.assertIsNotNone(prepared)
        payload,route=prepared
        rows=self.plan(q)+[{"principal":"architecture","workflow":"aharon.architecture","workspace":"demo","permission":perm,"scope":scope}
            for perm,scope in permission_scopes(payload,["ai.invoke","network.external","process.execute","telemetry.publish","approval.read"]).items()]
        self.install(rows)
        result=self.submit(q,aharon_gateway=gw,aharon_models=(model,),aharon_approval_id="fixture-approval",aharon_cancel_token="cancel")
        self.assertEqual(result["status"],"needs_clarification",result)
        self.assertEqual(result["architecture"]["questions"],answer["questions"])
        self.assertEqual(result["trace"]["ai_invocations"],1)
        self.assertEqual(len(adapter.calls),1)
        self.assertFalse(self.adr.exists())
        self.assertEqual(result["trace"]["repository_mutations"],0)
