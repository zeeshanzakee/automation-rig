"""Portable planning and exact approved project backlog addition tests."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
from engine.adam_intake import preview_adam_request
from engine.workflow import resolve_agent_skill_subset
from engine.permissions import PermissionDecision
from tools.delivery import project_planning as p
from tools.architecture import commission as a
from tests import test_adam_commission as adam
from tests.test_aharon_commission import REQ, DESIGN
ROOT=Path(__file__).resolve().parents[1]
DOC={"items":[{"id":"PKG","title":"Package","status":"proposed","dispatchable":False,"subtasks":[
     {"id":"PKG.1","parent_id":"PKG","title":"First","status":"verified"},
     {"id":"PKG.2","parent_id":"PKG","title":"Second","status":"blocked","dependencies":["PKG.1"]},
     {"id":"PKG.3","parent_id":"PKG","title":"Third","status":"proposed","dependencies":["PKG.2"]}]}]}
DEC={"id":"ADR-001","proposal":{"design":DESIGN,"requirement_refs":["REQ-001"]}}
def req(mode,rev="a"*64,**kw):
    return {"request_id":"planning-"+mode,"intent":"enhancement","workspace_id":"demo","constraints":{"delivery_request":{"mode":mode,"expected_revision":rev,**kw}}}

class TestDavidPortable(unittest.TestCase):
    def test_registered_inventory_and_permissions(self):
        agent=json.loads((ROOT/"agents/delivery.json").read_text())
        self.assertEqual(resolve_agent_skill_subset(agent,ROOT).status,"resolved")
        self.assertEqual(set(agent["skills"])-set(agent["active_skills"]),{"common.persist_artefact"})
        self.assertEqual(set(p.PERMISSIONS["calculate_schedule"]),{"backlog.read","delivery.plan","filesystem.read"})
        self.assertNotIn("git.push",p.PERMISSIONS["create_items"])
    def test_graph_and_manual_holds(self):
        g=p.graph(DOC)
        self.assertEqual(g["layers"],[["PKG","PKG.1"],["PKG.2"],["PKG.3"]])
        self.assertEqual(g["blockers"],[{"id":"PKG.2","pending_dependencies":[],"hold":"unclassified_or_manual"},{"id":"PKG.3","pending_dependencies":["PKG.2"],"hold":"not_verified"}])
        self.assertEqual(p.progress(DOC)["total"],3)
    def test_invalid_graphs_and_duplicate_ids(self):
        for deps in (["unknown"],["PKG.3"]):
            bad=deepcopy(DOC);bad["items"][0]["subtasks"][1]["dependencies"]=deps
            with self.assertRaises(ValueError):p.graph(bad)
        bad=deepcopy(DOC);bad["items"].append(deepcopy(bad["items"][0]))
        with self.assertRaises(ValueError):p.graph(bad)
    def test_decompose_preserves_source_and_no_dispatch(self):
        doc={"items":[]};package=p.decomposition(doc,DEC,{"items":[REQ]})
        self.assertEqual(doc,{"items":[]})
        self.assertEqual(package["subtasks"][0]["acceptance_criteria"],REQ["acceptance_criteria"])
        self.assertEqual(package["subtasks"][0]["status"],"proposed")
        self.assertFalse(package["subtasks"][0]["dispatchable"])
        self.assertEqual(package,p.decomposition(doc,DEC,{"items":[REQ]}))
        doc["items"].append(package)
        with self.assertRaises(ValueError):p.decomposition(doc,DEC,{"items":[REQ]})
    def test_scope_and_separate_request(self):
        q=req("plan");v=preview_adam_request(q,repo_root=ROOT)
        self.assertEqual(v["status"],"preview",v)
        rows=[r for r in v["required_grants"] if r["principal"]=="delivery"]
        self.assertEqual(len(rows),3)
        self.assertTrue(all(Path(r["scope"]["backlog_path"]).parts[-3:]==("projects","demo","backlog.json") for r in rows))
        q["constraints"]["architecture_request"]={}
        self.assertNotEqual(preview_adam_request(q,repo_root=ROOT)["status"],"preview")

class TestDavidNative(unittest.TestCase):
    def setUp(self):
        adam.TestAdamNative.setUp(self)
        patch("tools.delivery.project_planning.ROOT",self.root).start()
        patch("tools.architecture.commission.ROOT",self.root).start()
        self.project_path=self.project()
        (self.project_path/".rig").mkdir()
        (self.project_path/"requirements").mkdir()
        (self.project_path/"requirements/functional.json").write_text(json.dumps({"items":[REQ]}))
        self.backlog=self.project_path/"backlog.json";self.backlog.write_text('{"items":[]}\n')
    install=adam.TestAdamNative.install
    project=adam.TestAdamNative.project
    plan=adam.TestAdamNative.plan
    submit=adam.TestAdamNative.submit
    def execute(self,q):
        self.install(self.plan(q));return self.submit(q)
    def test_registered_read_and_stale_replay(self):
        rev=a.sha(self.backlog.read_bytes());q=req("plan",rev)
        with patch("engine.ai_gateway.AIGateway.invoke_structured",side_effect=AssertionError("no AI")):
            r=self.execute(q);self.assertEqual(r["status"],"delivery_planned",r)
            self.assertFalse(r["handoff"]["dispatch_authorised"])
            self.assertEqual(r["trace"]["ai_invocations"],0)
            self.assertEqual(self.submit(q)["status"],"delivery_planned")
            self.backlog.write_text(json.dumps(DOC))
            self.assertEqual(self.submit(q)["status"],"blocked")
            self.install([]);self.assertEqual(self.submit(q)["status"],"blocked")
    def test_approved_append_and_exact_replay(self):
        # The approved ADR read is a separately tested Aharon boundary. Mock
        # that boundary here; the real approval store and backlog CAS execute.
        decision={**DEC,"proposal":{**DEC["proposal"],"requirements_revision":a.sha((self.project_path/"requirements/functional.json").read_bytes())}}
        with patch("tools.architecture.commission.read_approved",return_value=(decision,"b"*64)):
            rev=a.sha(self.backlog.read_bytes());args={"decision_id":"ADR-001","decision_revision":"b"*64}
            r=self.execute(req("decompose",rev,**args));self.assertEqual(r["status"],"delivery_planned",r)
            package=r["delivery"]["data"]["package"];sha=r["delivery"]["data"]["package_sha256"]
            q=req("record",rev,**args,package_sha256=sha,approval_ref="fixture-review")
            self.assertEqual(self.execute(q)["status"],"blocked")
            self.assertEqual(a.sha(self.backlog.read_bytes()),rev)
            from engine.approvals import ApprovalStore
            from engine.runtime_paths import shared_state_root
            payload={"workspace_id":"demo","expected_revision":rev,**args}
            choice=p.approval_choice(payload,package);fp=a.digest(choice)
            path=shared_state_root(self.root)/"state/approvals.db";path.parent.mkdir(parents=True,exist_ok=True)
            now=datetime.now(timezone.utc)
            approval={"approval_ref":"fixture-review","principal":"delivery","action":"delivery.create_items","approval_kind":"workflow_continuation","resource":{"resource":"project_backlog_addition",**choice},"fingerprint":fp,"source_fingerprint":rev,"target_fingerprint":fp,"approved_by":"human-fixture","rationale":"disposable test","created_at":(now-timedelta(seconds=5)).isoformat(),"expires_at":(now+timedelta(minutes=10)).isoformat()}
            self.assertEqual(ApprovalStore(path).record(approval).status,"stored")
            q["request_id"]="record-after-approval"
            r=self.execute(q);self.assertEqual(r["status"],"delivery_updated",r)
            rows=json.loads(self.backlog.read_text())["items"];self.assertEqual(len(rows),1)
            self.assertFalse(rows[0]["subtasks"][0]["dispatchable"])
            self.assertEqual(rows[0]["delivery_proposal_approval"]["approval_ref"],"fixture-review")
            self.assertEqual(self.submit(q)["trace"]["repository_mutations"],0)
            self.assertEqual(len(json.loads(self.backlog.read_text())["items"]),1)
