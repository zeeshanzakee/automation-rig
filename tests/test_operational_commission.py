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



def _rejected_prepare_cli(tmp_path, capsys, requested, *, source=None, milestone="M-TEST"):
    from engine import operational_commission as commission

    argv = ["prepare", "--source", str(source if source is not None else tmp_path),
            "--workspace", str(tmp_path / "workspace"),
            "--trees", str(tmp_path / "trees"), "--interpreter", str(tmp_path / "python"),
            "--milestone", milestone, "--author-name", "Private Author",
            "--author-email", "private@example.invalid", "--input-tokens", "100",
            "--output-tokens", "50", "--seconds", "10", "--duration", "60",
            "--max-context-bytes", "4096", "--remote", "private-remote"]
    for story in requested:
        argv.extend(["--task", story])
    with patch.object(commission, "validate_registry", return_value=[]), \
         patch.object(commission, "native_check", return_value=({"status": "preflight_ready"}, (MODEL,))), \
         patch.object(commission, "route_stories") as route, \
         patch.object(commission, "select_model") as select, \
         patch("engine.session_prepare.preview") as preview, \
         patch("engine.session_prepare.write_preview") as write:
        assert commission.main(argv) == 2
        route.assert_not_called()
        select.assert_not_called()
        preview.assert_not_called()
        write.assert_not_called()
    captured = capsys.readouterr()
    assert captured.err == ""
    assert not list(tmp_path.iterdir())
    result = json.loads(captured.out)
    assert set(result) == {"status", "reason_code", "blocked_stories", "eligible",
                           "deferred_dependencies", "provider_invocations", "approvals_issued"}
    assert result["status"] == "blocked"
    assert result["reason_code"] == "selected_stories_not_admissible"
    assert result["provider_invocations"] == 0
    assert result["approvals_issued"] is False
    return result


def test_prepare_cli_reports_active_story_blocker_without_effects(tmp_path, capsys):
    from engine import operational_commission as commission

    story = "RIG-0000.1"
    rejection = {story: {"reason_code": "task_not_ready", "status": "active",
                         "request": {"credential": "private-token"},
                         "message": str(tmp_path / "private-error")}}
    with patch.object(commission, "eligible_tasks", return_value=([], {}, rejection)) as evaluate:
        result = _rejected_prepare_cli(tmp_path, capsys, [story])
        evaluate.assert_called_once_with(tmp_path, "M-TEST", [story])
    assert result["blocked_stories"] == {story: {"reason_code": "task_not_ready"}}
    assert result["eligible"] == []
    assert result["deferred_dependencies"] == {}
    assert rejection[story]["status"] == "active"


def test_prepare_cli_reports_mixed_admission_without_replacement(tmp_path, capsys):
    from engine import operational_commission as commission

    ready, waiting, active = "RIG-0000.1", "RIG-0000.2", "RIG-0000.3"
    requested = [ready, waiting, active]
    tasks = [{"id": ready, "payload": "private-token"}, {"id": waiting}]
    deferred = {waiting: [ready, "RIG-9999.1", str(tmp_path)], "RIG-9999.1": [ready]}
    blocked = {active: {"reason_code": "task_not_ready", "details": "private-token"},
               "RIG-9999.1": {"reason_code": "private-error"}}
    with patch.object(commission, "eligible_tasks", return_value=(tasks, deferred, blocked)) as evaluate:
        result = _rejected_prepare_cli(tmp_path, capsys, requested)
        evaluate.assert_called_once_with(tmp_path, "M-TEST", requested)
    assert result["eligible"] == [ready, waiting]
    assert result["deferred_dependencies"] == {waiting: [ready]}
    assert result["blocked_stories"] == {active: {"reason_code": "task_not_ready"}}


def test_prepare_cli_preserves_external_delivery_reconciliation_blocker(tmp_path, capsys):
    from types import SimpleNamespace
    from engine import operational_commission as commission

    story = "RIG-0000.1"
    task = {"id": story, "status": "proposed", "external_delivery": {
        "status": "published", "merge_sha": "a" * 40, "remote": "private-remote"}}
    baseline = SimpleNamespace(backlog={"items": [task]})
    with patch.object(commission, "load_planning_baseline", return_value=baseline), \
         patch.object(commission, "validate_planning_baseline", return_value=[]), \
         patch.object(commission, "flatten_items", return_value=[task]), \
         patch.object(commission, "evaluate_definition_of_ready") as readiness, \
         patch.object(commission, "goal_candidates", return_value=([], {})) as candidates:
        result = _rejected_prepare_cli(tmp_path, capsys, [story])
        readiness.assert_not_called()
        candidates.assert_called_once_with(baseline.backlog, [], {}, "M-TEST")
    assert result["blocked_stories"] == {story: {
        "reason_code": "external_delivery_requires_native_reconciliation",
        "native_acceptance": "pending"}}
    assert result["eligible"] == []
    assert result["deferred_dependencies"] == {}
    assert task["status"] == "proposed"


def test_prepare_cli_reports_rig_0007_8_dependency_not_verified(tmp_path, capsys):
    from engine import operational_commission as commission

    story = "RIG-0007.8"
    baseline = commission.load_planning_baseline(ROOT)
    task = next(item for item in commission.flatten_items(baseline.backlog)
                if item["id"] == story)
    milestone = task["milestone_ref"]
    with patch.object(commission, "eligible_tasks", wraps=commission.eligible_tasks) as evaluate:
        result = _rejected_prepare_cli(tmp_path, capsys, [story], source=ROOT, milestone=milestone)
        evaluate.assert_called_once_with(ROOT, milestone, [story])
    assert result["blocked_stories"] == {story: {"reason_code": "dependency_not_verified"}}
    assert result["eligible"] == []
    assert result["deferred_dependencies"] == {}
