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

    def test_registered_reconciliation_exact_approval_and_replay(self):
        scaffold={"id":"PRJ-001","title":"Define acceptance criteria","status":"proposed","requirement_refs":["REQ-001"]}
        self.backlog.write_text(json.dumps({"items":[scaffold]}))
        decision={**DEC,"proposal":{**DEC["proposal"],"requirements_revision":a.sha((self.project_path/"requirements/functional.json").read_bytes())}}
        with patch("tools.architecture.commission.read_approved",return_value=(decision,"b"*64)):
            rev=a.sha(self.backlog.read_bytes());args={"decision_id":"ADR-001","decision_revision":"b"*64}
            result=self.execute(req("decompose",rev,**args))
            self.assertEqual(result["status"],"delivery_planned",result)
            package=result["delivery"]["data"]["package"]
            self.assertEqual(package["id"],scaffold["id"])
            self.assertEqual(a.sha(self.backlog.read_bytes()),rev)
            payload={"workspace_id":"demo","expected_revision":rev,**args}
            choice=p.approval_choice(payload,package);fp=a.digest(choice)
            from engine.approvals import ApprovalStore
            from engine.runtime_paths import shared_state_root
            path=shared_state_root(self.root)/"state/approvals.db";path.parent.mkdir(parents=True,exist_ok=True)
            now=datetime.now(timezone.utc)
            approval={"approval_ref":"fixture-reconcile","principal":"delivery","action":"delivery.create_items",
                "approval_kind":"workflow_continuation","resource":p.approval_resource(payload,package),
                "fingerprint":fp,"source_fingerprint":rev,"target_fingerprint":fp,"approved_by":"human-fixture",
                "rationale":"disposable test","created_at":(now-timedelta(seconds=5)).isoformat(),
                "expires_at":(now+timedelta(minutes=10)).isoformat()}
            self.assertEqual(ApprovalStore(path).record(approval).status,"stored")
            q=req("record",rev,**args,package_sha256=a.digest(package),approval_ref=approval["approval_ref"])
            result=self.execute(q)
            self.assertEqual(result["status"],"delivery_updated",result)
            updated=json.loads(self.backlog.read_text())["items"]
            self.assertEqual(len(updated),1)
            self.assertEqual(updated[0]["planning_preimage"]["item"],scaffold)
            self.assertEqual(updated[0]["delivery_proposal_approval"]["proposal_sha256"],a.digest(package))
            self.assertEqual(self.submit(q)["trace"]["repository_mutations"],0)
            self.assertEqual(len(json.loads(self.backlog.read_text())["items"]),1)

class TestScaffoldReconciliation(unittest.TestCase):
    def setUp(self):
        self.doc={"items":[{"id":"PRJ-001","title":"Define CSV report and acceptance criteria",
                           "status":"proposed","requirement_refs":["REQ-001"]}]}
        self.req={"items":[REQ]}
    def test_exact_proposed_scaffold_reconciled_in_place(self):
        before=deepcopy(self.doc)
        package=p.decomposition(self.doc,DEC,self.req)
        self.assertEqual(self.doc,before)
        self.assertEqual(package["id"],"PRJ-001")
        self.assertEqual(package["planning_preimage"]["item"],before["items"][0])
        updated=p.apply_package(self.doc,package)
        self.assertEqual(updated["items"],[package])
        self.assertEqual(p.progress(updated)["total"],len(package["subtasks"]))
        self.assertTrue(all(x["status"]=="proposed" and not x["dispatchable"] for x in package["subtasks"]))
        self.assertEqual(p.approval_resource({"workspace_id":"demo","expected_revision":"a"*64,
            "decision_id":"ADR-001","decision_revision":"b"*64},package)["resource"],"project_backlog_reconciliation")
    def _reject_replacement(self, additions):
        doc=deepcopy(self.doc)
        doc["items"][0].update(additions)
        with self.assertRaises(ValueError):
            p.decomposition(doc,DEC,self.req)

    def test_never_replace_owned_or_advanced_work(self):
        self._reject_replacement({'status': 'ready'})

    def test_reject_replacement_active(self):
        self._reject_replacement({'status': 'active'})

    def test_reject_replacement_blocked(self):
        self._reject_replacement({'status': 'blocked'})

    def test_reject_replacement_verified(self):
        self._reject_replacement({'status': 'verified'})

    def test_reject_replacement_owner(self):
        self._reject_replacement({'owner': 'Idris'})

    def test_reject_replacement_dispatchable(self):
        self._reject_replacement({'dispatchable': False})

    def test_reject_replacement_acceptance_criteria(self):
        self._reject_replacement({'acceptance_criteria': ['existing']})

    def test_reject_replacement_evidence_ref(self):
        self._reject_replacement({'evidence_ref': 'evidence'})

    def test_reject_replacement_dependencies(self):
        self._reject_replacement({'dependencies': []})

    def test_reject_replacement_requirement_refs(self):
        self._reject_replacement({'requirement_refs': ['REQ-001', 'REQ-999']})

    def test_incoming_dependency_and_multiple_overlaps_denied(self):
        for other in ({"id":"OTHER","title":"Another story","status":"proposed","dependencies":["PRJ-001"]},
                      {"id":"OTHER","title":"Another story","status":"proposed","requirement_refs":["REQ-001"]}):
            doc=deepcopy(self.doc);doc["items"].append(other)
            with self.assertRaises(ValueError):p.decomposition(doc,DEC,self.req)
    def test_stale_preimage_denied(self):
        package=p.decomposition(self.doc,DEC,self.req)
        doc=deepcopy(self.doc);doc["items"][0]["title"]="Owner changed title"
        with self.assertRaises(ValueError):p.apply_package(doc,package)
    def test_append_approval_does_not_authorise_reconciliation(self):
        package=p.decomposition(self.doc,DEC,self.req)
        payload={"workspace_id":"demo","expected_revision":"a"*64,"decision_id":"ADR-001",
                 "decision_revision":"b"*64,"approval_ref":"fixture"}
        record={"resource":{"resource":"project_backlog_addition",**p.approval_choice(payload,package)},
                "source_fingerprint":payload["expected_revision"],"target_fingerprint":a.digest(p.approval_choice(payload,package))}
        with patch("engine.regression.trusted_approval_store") as store,patch("engine.regression._approved",return_value=True):
            store.return_value.lookup.return_value=record
            self.assertFalse(p.approval_valid(payload,package))
            record["resource"]=p.approval_resource(payload,package)
            self.assertTrue(p.approval_valid(payload,package))

    def test_component_coverage_cannot_silently_disappear(self):
        decision=deepcopy(DEC)
        decision["proposal"]["requirement_refs"].append("REQ-002")
        req=deepcopy(REQ);req["id"]="REQ-002"
        with self.assertRaises(ValueError):
            p.decomposition(self.doc,decision,{"items":[REQ,req]})
