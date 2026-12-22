"""Adam commissioning: real registered dispatch and isolated fixture grants.

The portable class runs on all three GitHub runners. The native class uses
real POSIX workflow ownership, SQLite, Git and socket probing. Semantic calls
use the existing gateway and mock transport, never real provider credentials.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from engine.adam_intake import preview_adam_request, submit_adam_request, _semantic_call
from engine.ai_gateway import AIGateway
from engine.budgets import DurableBudgetStore
from engine.model_routing import Model
from engine.runtime_paths import runtime_grant_path, shared_state_database
from engine.state import ExecutionStateStore
from engine.usage import UsageLedger
from engine.workflow import resolve_agent_skill_subset
from engine.permissions import PermissionDecision
from tools.request.match_rules import run as rules
from tools.workspace import discover, provision
from tools.ai.structured import permission_scopes as ai_scopes

ROOT=Path(__file__).resolve().parents[1]

class TestAdamPortable(unittest.TestCase):
    def test_exact_rules_all_intents_and_no_access(self):
        expected={"create a new project":"new_project","enhance project":"enhancement","fix defect":"defect",
          "improve rig":"rig_build","fix rig defect":"rig_defect","update requirements":"requirements_update",
          "update backlog":"backlog_update","assessment":"assessment","weekly review":"maintenance"}
        with patch("builtins.open",side_effect=AssertionError("rule must not open files")), \
             patch("socket.socket",side_effect=AssertionError("rule must not use network")), \
             patch("subprocess.run",side_effect=AssertionError("rule must not run processes")):
            for text,intent in expected.items():
                result=rules({"text":text.upper()},{});self.assertEqual(result["status"],"matched")
                self.assertEqual(result["intent"],intent);self.assertTrue(result["rule_id"].startswith("adam-v1:"))
            for text in ("create project and fix defect","do not build rig","make something cool"):
                self.assertEqual(rules({"text":text}, {})["status"],"unmatched")
            self.assertEqual(rules({"text":"x"*2001}, {})["status"],"rejected")
            self.assertEqual(rules({"text":"new project","rules":{}}, {})["status"],"rejected")

    def test_role_scope_and_active_catalogue(self):
        agent=json.loads((ROOT/"agents/intake.json").read_text())
        r=resolve_agent_skill_subset(agent,ROOT)
        self.assertEqual(r.status,"resolved",r.error)
        self.assertEqual({x["id"] for x in r.skills},set(agent["active_skills"]))
        self.assertIn("intake.interpret",agent["active_skills"])
        self.assertIn("intake.provision",agent["active_skills"])
        self.assertNotIn("common.persist_artefact",agent["active_skills"])
        self.assertFalse(any(s.startswith(("requirements.","delivery.")) for s in agent["active_skills"]))
        unrelated=json.loads((ROOT/"agents/requirements.json").read_text())
        unrelated["status"]="active";unrelated["skills"].append("intake.interpret");unrelated["active_skills"]=["intake.interpret"]
        self.assertNotEqual(resolve_agent_skill_subset(unrelated,ROOT).status,"resolved")

    def test_portable_exact_scope_preview_does_not_grant(self):
        value={"request_id":"preview-only","intent":"enhancement","workspace_id":"demo"}
        result=preview_adam_request(value,repo_root=ROOT)
        self.assertEqual(result["status"],"preview",result)
        self.assertTrue(result["downstream_grants_separate"])
        self.assertTrue(all(r["principal"]=="intake" and r["workspace"]=="demo" for r in result["required_grants"]))
        self.assertIn({"resource":"filesystem","path":str(ROOT/"projects/demo/project.json")},
                      [r["scope"] for r in result["required_grants"]])
        self.assertNotIn("workspace.provision",{r["permission"] for r in result["required_grants"]})
        for bad in ("../demo","CON","a/b","nul","demo."):
            self.assertEqual(preview_adam_request({**value,"workspace_id":bad},repo_root=ROOT)["status"],"needs_clarification")

    def test_unsupported_native_effects_are_explicitly_blocked(self):
        payload={"request":{"request_id":"portable-block","intent":"new_project","workspace_id":"demo"},
                 "name":"Demo","initial_requirements":{"items":[]},"initial_backlog":{"items":[]}}
        from engine.platform_support import NativePlatformUnavailable
        with patch("tools.workspace.provision.require_native_effects",side_effect=NativePlatformUnavailable("platform_native_effects_unavailable")), \
             patch("engine.adam_intake.native_effects_supported",return_value=False):
            self.assertEqual(provision.run(payload,{})["reason_code"],"platform_native_effects_unavailable")
            self.assertEqual(preview_adam_request(payload,repo_root=ROOT)["reason_code"],"platform_native_effects_unavailable")
            self.assertEqual(submit_adam_request(payload,repo_root=ROOT)["reason_code"],"platform_native_effects_unavailable")
        self.assertIsNone(discover.permission_scopes({"workspace_root_id":"../secret"},ROOT))

class _Adapter:
    def __init__(self,output):self.output=output;self.calls=[]
    def invoke(self,payload,**kwargs):
        self.calls.append(deepcopy(payload))
        return {"output":deepcopy(self.output),"usage":{"input_tokens":30,"output_tokens":4}}

class TestAdamNative(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.parent=Path(tmp.name).resolve();self.root=self.parent/"repo";self.root.mkdir()
        for name in ("contracts","agents","skills","tools","engine","config","workflows","templates"):
            shutil.copytree(ROOT/name,self.root/name,ignore=shutil.ignore_patterns("__pycache__"))
        (self.root/"rig-build/architecture").mkdir(parents=True)
        shutil.copyfile(ROOT/"rig-build/architecture/permission-vocabulary.json",self.root/"rig-build/architecture/permission-vocabulary.json")
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,{"AUTOMATION_RIG_STATE_DIR":str(self.parent/"state")}).start()
        patch("engine.dispatch.ROOT",self.root).start()
        patch("engine.workflow.ROOT",self.root).start()
        self.store=ExecutionStateStore(shared_state_database(self.root))

    def install(self,rows):
        path=runtime_grant_path(self.root)
        path.parent.mkdir(parents=True,exist_ok=True)
        data={"version":"1.0.0","authorization":{"authorizing_party":"human_operator","authorized_on":"2026-12-22",
             "authorization_record":"disposable fixture only","purpose":"Adam integration tests","exclusions":["not live authority"]},
              "grants":[{**r,"grant_id":f"fixture-{i}","effect":"allow","provenance":"test fixture",
                   "validity":{"expires_at":"2099-01-01T00:00:00Z"}} for i,r in enumerate(rows)]}
        path.write_text(json.dumps(data));path.chmod(0o600)

    def request(self,**kw):
        return {"request_id":"adam-test-1","intent":"new_project","workspace_id":"demo",**kw}

    def plan(self,r):
        result=preview_adam_request(r,repo_root=self.root)
        self.assertEqual(result["status"],"preview",result)
        return result["required_grants"]

    def submit(self,q,**kw):
        return submit_adam_request(q,repo_root=self.root,state_store=self.store,**kw)

    def project(self,slug="demo"):
        target=self.root/"projects"/slug;target.mkdir(parents=True,exist_ok=True)
        (target/"project.json").write_text(json.dumps({"id":slug,"name":"Demo","type":"project","port":9002}))
        return target

    def test_registered_provision_and_replay_preserve_role_ownership(self):
        r={"request":self.request(),"name":"Demo","initial_requirements":{"items":[{"id":"REQ-001","title":"User supplied","status":"proposed"}]},
           "initial_backlog":{"items":[{"id":"PRJ-001","title":"User supplied","status":"proposed","requirement_refs":["REQ-001"]}]}}
        rows=self.plan(r);self.install(rows)
        with patch("engine.ai_gateway.AIGateway.invoke_structured",side_effect=AssertionError("no AI")):
            a=self.submit(r)
            self.assertEqual(a["status"],"provisioned",a)
            self.assertEqual(a["trace"]["repository_mutations"],1)
            self.assertEqual(a["trace"]["ai_invocations"],0)
            p=self.root/"projects/demo";self.assertTrue((p/".git").is_dir())
            self.assertEqual(json.loads((p/"requirements/functional.json").read_text()),r["initial_requirements"])
            self.assertEqual(json.loads((p/"backlog.json").read_text()),r["initial_backlog"])
            self.assertEqual(a["handoff"]["requirements_owner"],"requirements")
            self.assertEqual(a["handoff"]["backlog_owner"],"delivery")
            b=self.submit(r);self.assertEqual(b["status"],"provisioned",b)
            self.assertEqual(b["trace"]["repository_mutations"],0)
            self.assertEqual(a["trace"]["skills"][-1]["execution_id"],b["trace"]["skills"][-1]["execution_id"])
        # New request id, same existing target: normal duplicate rejection through provisioner.
        c={**r,"request":{**r["request"],"request_id":"adam-duplicate"}}
        self.install(self.plan(c));self.assertNotEqual(self.submit(c)["status"],"provisioned")
        self.assertEqual(json.loads((p/"backlog.json").read_text()),r["initial_backlog"])
        self.assertFalse(list((p.parent).glob(".stage-*")))
        # Revocation blocks returning a prior private receipt; does not delete anything.
        self.install([]);self.assertEqual(self.submit(r)["status"],"blocked")

    def test_no_project_when_loopback_grant_missing(self):
        r=self.request();rows=self.plan(r);self.install([x for x in rows if x["permission"]!="network.local"])
        result=self.submit(r);self.assertNotEqual(result["status"],"provisioned",result)
        self.assertFalse((self.root/"projects/demo").exists())

    def test_project_discovery_exact_scope_and_pending_handoff(self):
        self.project();self.project("other")
        r=self.request(intent="enhancement");self.install(self.plan(r))
        result=self.submit(r)
        self.assertEqual(result["status"],"route_unavailable",result)
        self.assertEqual(result["workspace"]["id"],"demo")
        self.assertEqual(result["handoff"],{"owner":"requirements","status":"pending"})
        denied=self.submit(self.request(intent="enhancement",workspace_id="other",request_id="other-1"))
        self.assertEqual(denied["status"],"blocked",denied)
        self.assertIsNone(denied["workspace"])

    def test_project_discovery_denies_symlink_and_identity_mismatch(self):
        p=self.project();(p/"project.json").unlink()
        unrelated=self.parent/"outside.json";unrelated.write_text(json.dumps({"id":"demo","name":"secret","type":"project","port":9002}))
        (p/"project.json").symlink_to(unrelated)
        r=self.request(intent="enhancement");self.install(self.plan(r))
        out=self.submit(r);self.assertEqual(out["status"],"blocked",out);self.assertIsNone(out["workspace"])
        (p/"project.json").unlink();(p/"project.json").write_text(json.dumps({"id":"other","name":"other","type":"project","port":9002}))
        q={**r,"request_id":"identity-mismatch"};self.install(self.plan(q));out=self.submit(q)
        self.assertEqual(out["status"],"blocked",out);self.assertIsNone(out["workspace"])

    def test_exact_text_new_project_uses_no_ai_and_empty_proposed_records(self):
        r={"request_id":"raw-project","workspace_id":"demo","text":"create a new project"}
        self.install(self.plan(r))
        with patch("engine.ai_gateway.AIGateway.invoke_structured",side_effect=AssertionError("deterministic only")):
            result=self.submit(r)
        self.assertEqual(result["status"],"provisioned",result)
        self.assertEqual(result["trace"]["ai_invocations"],0)
        self.assertTrue(result["trace"]["rule_id"])
        p=self.root/"projects/demo";self.assertEqual(json.loads((p/"backlog.json").read_text()),{"items":[]})
        self.assertEqual(json.loads((p/"requirements/functional.json").read_text()),{"items":[]})

    def test_unmatched_and_semantic_confirm_no_effect_and_usage_recorded(self):
        raw={"request_id":"semantic-1","workspace_id":"demo","text":"Please put together a brand new app"}
        out=self.submit(raw);self.assertEqual(out["status"],"needs_clarification",out)
        self.assertEqual(out["trace"]["ai_invocations"],0)
        self.assertFalse((self.root/"projects").exists())
        adapter=_Adapter({"intent":"new_project"})
        inp=json.loads((self.root/"contracts/adam-semantic-input.v1.schema.json").read_text())
        outp=json.loads((self.root/"contracts/adam-semantic-output.v1.schema.json").read_text())
        model=Model("luna","mock","model","cli","subscription",("interpret",),512,64,30,True,True)
        ledger=UsageLedger(shared_state_database(self.root))
        gw=AIGateway(capabilities={"mock":{"enabled":True,"models":{"model":{"max_timeout_seconds":30,
           "max_input_tokens":512,"max_output_tokens":64,"max_context_bytes":8192,"billing_type":"subscription",
           "structured_operations":{"interpret":{"transport":"cli","input_schema":inp,"output_schema":outp}}}}}},
           adapters={"mock":adapter},permission_check=lambda *a:True,approval_check=lambda a,s:a=="test-approval",
           usage_recorder=ledger,durable_budget_store=DurableBudgetStore(shared_state_database(self.root),"adam-fixture"))
        payload,route=_semantic_call(self.root,raw,gw,(model,),"test-approval","cancel-1")
        grant_rows=[{"principal":"intake","workflow":"adam.intake","workspace":"demo","permission":p,"scope":scope}
                    for p,scope in ai_scopes(payload,["ai.invoke","network.external","process.execute","telemetry.publish","approval.read"]).items()]
        self.install(grant_rows)
        result=self.submit(raw,semantic_gateway=gw,semantic_models=(model,),semantic_approval_id="test-approval",semantic_cancel_token="cancel-1")
        self.assertEqual(result["status"],"needs_confirmation",result)
        self.assertEqual(result["suggested_request"],{"request_id":"semantic-1","workspace_id":"demo","intent":"new_project"})
        self.assertEqual(result["trace"]["ai_invocations"],1)
        self.assertEqual(len(adapter.calls),1)
        self.assertEqual(adapter.calls[0]["input"],{"text":raw["text"]})
        self.assertFalse((self.root/"projects").exists())
        replay=self.submit(raw,semantic_gateway=gw,semantic_models=(model,),semantic_approval_id="test-approval",semantic_cancel_token="cancel-1")
        self.assertEqual(replay["status"],"needs_confirmation")
        self.assertEqual(replay["trace"]["ai_invocations"],0)
        self.assertEqual(len(adapter.calls),1)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(ledger.database)) as db:
            usage=[json.loads(row[0]) for row in db.execute("SELECT payload_json FROM usage_event_keys")]
        completed=[x for x in usage if x["status"]=="succeeded"]
        self.assertEqual(len(completed),1,usage)
        self.assertEqual(completed[0]["agent_id"],"adam")
        self.assertEqual(completed[0]["input_tokens"],30)
        self.assertEqual(completed[0]["output_tokens"],4)
        self.assertNotIn(raw["text"],json.dumps(usage))

    def test_unregistered_intent_and_defect_completeness_no_dispatch(self):
        self.project()
        r=self.request(intent="requirements_update");self.install(self.plan(r))
        out=self.submit(r);self.assertEqual(out["status"],"route_unavailable",out)
        missing=self.request(intent="defect",request_id="defect-missing")
        self.install(self.plan({**missing,"backlog_id":"BUG-001"}))
        result=self.submit(missing)
        self.assertEqual(result["status"],"needs_clarification",result)
        self.assertEqual(result["trace"]["ai_invocations"],0)
