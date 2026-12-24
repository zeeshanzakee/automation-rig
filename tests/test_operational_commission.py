import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from engine.registry import ROOT
from engine.model_routing import Model
from engine.operational_commission import native_check,route_stories,prepare,eligible_tasks

TASK={"id":"RIG-0000.1","files_to_modify":["engine/example.py","tests/test_example.py"],"dependencies":[]}
POLICY=json.loads((ROOT/"config/model-routing.json").read_text())
MODEL=Model("luna","openai","subscription-default","cli","subscription",("coding",),1000,500,60,True,True)

class TestOperationalPortable(unittest.TestCase):
    def test_route_from_scoped_task_zero_paid_fallback(self):
        route=route_stories([TASK],POLICY,(MODEL,),input_tokens=100,output_tokens=50,seconds=10)[TASK["id"]]
        self.assertEqual(route["decision"],"execute")
        self.assertEqual(route["selected"]["model"],"subscription-default")
        self.assertEqual(route["invocation_budget"],{"max_input_tokens":100,"max_output_tokens":50,"timeout_seconds":10})
    def test_unavailable_and_overbudget_route_rejected(self):
        for models,tokens in [((),100),((MODEL,),2000)]:
            with self.assertRaises(ValueError):route_stories([TASK],POLICY,models,input_tokens=tokens,output_tokens=50,seconds=10)
    def test_native_preflight_reports_no_provider_proof(self):
        with tempfile.TemporaryDirectory() as d,patch.dict("os.environ",{"AUTOMATION_RIG_STATE_DIR":str(Path(d).resolve()),"RIG_CODEX_AUTH_HOME":""}):
            with patch("engine.operational_commission.platform.system",return_value="Linux"):
                result,models=native_check(ROOT)
        self.assertEqual(result["status"],"blocked")
        self.assertIn("macos_candidate_backend_required",result["blockers"])
        self.assertIn("dedicated_private_auth_home_required",result["blockers"])
        self.assertEqual(result["provider_invocations"],0)
        self.assertEqual(result["live_provider_authentication"],"unverified")
        self.assertFalse(models)
    def test_prepare_reuses_existing_authority_boundary(self):
        from types import SimpleNamespace
        published={"id":TASK["id"],"type":"implementation","dispatchable":True,
                   "status":"proposed","milestone_ref":"MS","external_delivery":{"status":"published_and_ci_validated","merge_sha":"a"*40}}
        baseline=SimpleNamespace(backlog={"items":[published]})
        with patch("engine.operational_commission.load_planning_baseline",return_value=baseline), \
             patch("engine.operational_commission.validate_planning_baseline",return_value=[]), \
             patch("engine.operational_commission.evaluate_definition_of_ready",side_effect=AssertionError("no repeat development")):
            tasks,deferred,blocked=eligible_tasks(ROOT,"MS",[TASK["id"]])
            self.assertEqual(tasks,[])
            self.assertEqual(deferred,{})
            self.assertEqual(blocked[TASK["id"]]["reason_code"],"external_delivery_requires_native_reconciliation")
        with patch("engine.operational_commission.validate_registry",return_value=[]), \
             patch("engine.operational_commission.native_check",return_value=({"status":"blocked","blockers":["fixture"]},())), \
             patch("engine.session_prepare.preview",side_effect=AssertionError("no native plan")):
            with self.assertRaisesRegex(ValueError,"commissioning_blocked"):
                prepare(ROOT,ROOT,ROOT,ROOT,Path("unused"),milestone="MS",task_ids=[TASK["id"]],
                        author_name="fixture",author_email="fixture@example.invalid",input_tokens=100,
                        output_tokens=50,seconds=10,duration=60,max_context_bytes=100)
