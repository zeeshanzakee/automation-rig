"""Contract integration of the existing runtime, no provider or effect bypass."""
import json
from pathlib import Path
import unittest
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from engine.registry import ROOT
from engine.workflow import validate_workflow,_input_payload
from engine.project_integration import input_for
from engine.adam_intake import preview_adam_request
from engine.commissioned_inputs import exact_scope
from engine.permissions import PermissionDecision
from engine.dispatch import dispatch_tool,_TRUSTED_BINDINGS
from tests import test_aharon_commission as ah
from tools.architecture import commission as a
from tools.requirements import commission as m
from tools.delivery import project_planning as d,architecture_handoff
from tools.code import commission as code
from tools.release import commission as release

FIX=json.loads((ROOT/"tests/fixtures/remaining_commission.json").read_text())
def request(rev="a"*64,adr="b"*64,backlog="c"*64,visual=True):
    return {"request_id":"integrated-review","workspace_id":"demo","intent":"enhancement",
            "constraints":{"integration_review":{"requirements_revision":rev,"decision_revision":adr,
             "backlog_revision":backlog,"decision_id":"ADR-001","visual_required":visual,
             "visual":deepcopy(FIX["design.validate"]["input"]) if visual else None,
             "edit":deepcopy(FIX["development.fix"]["input"])}}}
class TestIntegrationPortable(unittest.TestCase):
    def test_contract_and_registered_dag(self):
        wf=json.loads((ROOT/"workflows/enhance_project.json").read_text())
        plan=validate_workflow(wf,ROOT)
        self.assertEqual(plan.status,"ready",plan.error)
        self.assertEqual({s["skill"]["id"].split(".")[0] for s in wf["steps"]},
                         {"requirements","architecture","delivery","design","development","testing","quality","release","knowledge"})
        q=request()
        self.assertEqual(input_for(ROOT,q)["workspace_id"],"demo")
        self.assertEqual(preview_adam_request(q,repo_root=ROOT)["status"],"preview")
        for bad in ({**q,"workspace_id":"rig-build"},{**q,"intent":"new_project"},
                    {**q,"constraints":{**q["constraints"],"requirements_input":{}}},
                    {**q,"constraints":{"integration_review":{**q["constraints"]["integration_review"],"visual":None}}}):
            self.assertEqual(preview_adam_request(bad,repo_root=ROOT)["status"],"rejected")
        self.assertIsNone(input_for(ROOT,request(visual=False))["visual"])
        damaged=deepcopy(wf);next(s for s in damaged["steps"] if s["id"]=="code_review")["depends_on"]=["test_design"]
        self.assertEqual(validate_workflow(damaged,ROOT).status,"rejected")
    def test_mapped_candidate_and_archive_bytes(self):
        wf=json.loads((ROOT/"workflows/enhance_project.json").read_text())
        steps={s["id"]:s for s in wf["steps"]}
        edit=code.edit(FIX["development.fix"]["input"])
        review=_input_payload(steps["code_review"],{"candidate":{"result":edit}},{"workspace_id":"demo"})
        self.assertEqual(review["input"]["files"],[{"path":edit["path"],"source":edit["candidate_text"]}])
        pkg=_input_payload(steps["package_preview"],{"candidate":{"result":edit}},{"workspace_id":"demo"})
        result=release.package(pkg["input"])
        self.assertFalse(result["published"])
        self.assertEqual(result["entries"][0]["sha256"],edit["candidate_sha256"])
        verified=_input_payload(steps["package_check"],{"package_preview":{"result":result}},{"workspace_id":"demo"})
        self.assertTrue(release.verify(verified["input"])["match"])
    def test_criteria_only_selected_requirements(self):
        from tools.testing.commission import design
        v={"requirement_criteria":[{"requirement_id":"A","criteria":["one","two"],"missing":False},
                                    {"requirement_id":"B","criteria":[],"missing":True}],"requirement_refs":["A"]}
        rows=design(v)
        self.assertFalse(rows["executed"])
        self.assertEqual({r["criterion_id"] for r in rows["cases"]},{"A:1","A:2"})
        with self.assertRaises(ValueError):design({**v,"requirement_refs":["B"]})
        with self.assertRaises(ValueError):design({**v,"requirement_refs":["missing"]})
    def test_permission_preview_never_executes(self):
        payload={"workspace_id":"demo","input":FIX["development.fix"]["input"]}
        with patch("engine.dispatch._import_trusted_binding",side_effect=AssertionError("must not execute")):
            result=dispatch_tool({"tool_id":"code.preview_fix","version":"1.0.0","payload":payload,"context":{}},
               permission_check=lambda r:PermissionDecision(True,"allowed"),authorization_only=True)
            self.assertEqual(result["status"],"authorized")
            result=dispatch_tool({"tool_id":"code.preview_fix","version":"1.0.0","payload":payload,"context":{}},
               permission_check=lambda r:PermissionDecision(False,"explicit_deny"),authorization_only=True)
            self.assertEqual(result["status"],"denied")

class TestIntegrationNative(unittest.TestCase):
    def setUp(self):
        ah.TestAharonNative.setUp(self)
        patch("tools.delivery.project_planning.ROOT",self.root).start()
        # Test-only cache of immutable catalogue files; grants/approvals and
        # source revisions are deliberately never cached.
        from functools import lru_cache
        import engine.workflow as wf
        import engine.dispatch as dispatch
        patch("engine.workflow.validate_registry",lru_cache(maxsize=None)(wf.validate_registry)).start()
        patch("engine.dispatch.validate_registry",lru_cache(maxsize=None)(dispatch.validate_registry)).start()
        patch("engine.workflow._contract_schemas",lru_cache(maxsize=None)(wf._contract_schemas)).start()
        patch("engine.dispatch._load_schemas",lru_cache(maxsize=None)(dispatch._load_schemas)).start()
        from engine.approvals import ApprovalStore
        from engine.runtime_paths import shared_state_root
        _,ir,_,_=a.read_inventory(self.root,"demo")
        proposal={**ah.proposal(),"requirements_revision":self.rev,"inventory_revision":ir}
        row={"id":"ADR-001","workspace_id":"demo","status":"proposed","proposal":proposal,
             "proposal_sha256":a.digest(proposal),"approval_ref":None,"approved_preimage":None}
        pre=a.sha(a.canonical(row)+b"\n")
        choice=a.approval_choice("demo","ADR-001",proposal,pre);fp=a.digest(choice)
        path=shared_state_root(self.root)/"state/approvals.db";path.parent.mkdir(parents=True,exist_ok=True)
        now=datetime.now(timezone.utc)
        record={"approval_ref":"integration-fixture","principal":"architecture","action":"architecture.approve_decision",
             "approval_kind":"workflow_continuation","resource":{"resource":"architecture_decision",**choice},
             "fingerprint":fp,"source_fingerprint":pre,"target_fingerprint":fp,"approved_by":"human-fixture",
             "rationale":"disposable integration fixture","created_at":(now-timedelta(minutes=1)).isoformat(),
             "expires_at":(now+timedelta(minutes=45)).isoformat()}
        self.assertEqual(ApprovalStore(path).record(record).status,"stored")
        self.adr.write_bytes(a.canonical({**row,"status":"approved","approval_ref":"integration-fixture","approved_preimage":pre})+b"\n")
        self.dr=a.sha(self.adr.read_bytes());self.br=a.sha(self.backlog.read_bytes())
        a.read_approved(self.root,"demo","ADR-001",self.dr)
    install=ah.TestAharonNative.install
    project=ah.TestAharonNative.project
    plan=ah.TestAharonNative.plan
    submit=ah.TestAharonNative.submit
    def grants(self,q):
        rows=self.plan(q)
        def append(role,scope):
            for k,v in scope.items():
                r={"principal":role,"workflow":"enhance_project","workspace":"demo","permission":k,"scope":v}
                if r not in rows:rows.append(r)
        base={"workspace_id":"demo"}
        append("requirements",m.scope_for(base,self.root,"load"))
        append("requirements",m.scope_for(base,self.root,"match_criteria"))
        append("architecture",a.scope_for({**base,"decision_id":"ADR-001"},self.root,"inventory"))
        append("delivery",architecture_handoff.scope_for({**base,"decision_id":"ADR-001","expected_revision":self.dr},self.root))
        append("delivery",d.scope_for({**base,"expected_revision":self.br},self.root,"calculate_schedule"))
        v=input_for(self.root,q)
        def commissioned(role,skill,input):
            tool=FIX[skill]["tool"]
            append(role,exact_scope({**base,"input":input},tool,_TRUSTED_BINDINGS[tool]["permissions"]))
        candidate=code.edit(v["edit"])
        commissioned("development","development.fix",v["edit"])
        commissioned("testing","testing.design",{"requirement_criteria":[{"requirement_id":"REQ-001","criteria":ah.REQ["acceptance_criteria"],"missing":False}],"requirement_refs":["REQ-001"]})
        commissioned("quality","quality.assess_code",{"files":[{"path":candidate["path"],"source":candidate["candidate_text"]}]})
        package_input={"files":[{"path":candidate["path"],"text":candidate["candidate_text"]}]}
        commissioned("release","release.package",package_input)
        package=release.package(package_input)
        commissioned("release","release.verify",{"archive_base64":package["archive_base64"],"entries":package["entries"],"expected_sha256":package["archive_sha256"]})
        commissioned("knowledge","knowledge.capture",{"lessons":[{"id":package["archive_sha256"],"summary":"Supplied candidate archive verified; native execution, independent gate and deployment not established.","category":"candidate_review"}]})
        if v["visual_required"]:
            commissioned("design","design.validate",v["visual"])
            commissioned("testing","testing.validate_visual",v["visual"])
        return rows
    def test_all_roles_exact_scope_resume_and_revocation(self):
        q=request(self.rev,self.dr,self.br)
        rows=self.grants(q)
        before={p:p.read_bytes() for p in (self.adr,self.reqpath,self.backlog)}
        no_quality=[r for r in rows if r["principal"]!="quality"]
        self.install(no_quality)
        with patch("engine.ai_gateway.AIGateway.invoke_structured",side_effect=AssertionError("no AI")):
            blocked=self.submit(q)
            self.assertEqual(blocked["status"],"blocked",blocked)
            review=blocked["integration_review"]
            self.assertEqual({r["principal"] for r in review["required_grants"]},{"quality"},review)
            self.install(rows)
            result=self.submit(q)
            self.assertEqual(result["status"],"review_ready",result)
            review=result["integration_review"]
            self.assertEqual(review["execution_id"],blocked["integration_review"]["execution_id"])
            self.assertEqual({s["agent_id"] for s in result["trace"]["skills"]},
                             {"intake","requirements","architecture","delivery","design","development","testing","quality","release","knowledge"})
            self.assertEqual(result["trace"]["ai_invocations"],0)
            self.assertFalse(review["dispatch_authorised"])
            self.assertEqual(review["native_acceptance"],"pending")
            self.assertEqual({p:p.read_bytes() for p in before},before)
            self.assertEqual(self.submit(q)["integration_review"]["artefact_refs"],review["artefact_refs"])
            self.install(no_quality)
            denied=self.submit(q);self.assertEqual(denied["status"],"blocked",denied)
            self.assertNotIn("artefact_refs",denied["integration_review"])
            self.install(rows)
            self.backlog.write_bytes(self.backlog.read_bytes()+b"\n")
            self.assertEqual(self.submit(q)["status"],"blocked")
