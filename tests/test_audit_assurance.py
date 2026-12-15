"""Audit acceptance tests: intentionally red on the audited baseline; do not xfail or skip."""
import hashlib
import json
import pytest
from engine.backlog import evidence_is_current
from tools.git.merge import _gate_record
from tools.quality import evaluate_rules as quality_tool
from test_quality import _tool_request, FINGERPRINT
from test_workflow import _improve_rig_input, _mock_granted_dispatch
from engine import workflow as workflow_module
from engine.workflow import execute_workflow
from engine.state import ExecutionStateStore
from engine.registry import ROOT

def test_aud001_failed_evidence_is_not_current(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text("x = 1\n")
    ref = "rig-build/builds/RIG-1000/evidence/failed.json"
    path = tmp_path / ref
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task_id":"RIG-1000.1", "verification_status":"failed", "source_fingerprint":{"files":{"sample.py":hashlib.sha256(source.read_bytes()).hexdigest()}}}))
    task = {"id":"RIG-1000.1", "status":"verified", "evidence_status":"verified_current_source", "evidence_ref":ref}
    assert evidence_is_current(task, tmp_path) is False

def test_aud002_failed_artifact_cannot_be_quality_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_tool, "ROOT", tmp_path)
    ref = "rig-build/builds/RIG-1000/evidence/failed.json"
    path = tmp_path / ref
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task_id":"RIG-1000.1", "verification_status":"failed", "status":"failed", "source_fingerprint":{"digest":FINGERPRINT}}))
    result = quality_tool.run({"request":_tool_request(evidence_ref=ref)}, {})
    assert result["status"] != "passed"

def test_aud003_bare_pass_claim_cannot_authorize_merge(tmp_path):
    ref = "rig-build/builds/RIG-1000/evidence/gate.json"
    path = tmp_path / ref
    path.parent.mkdir(parents=True)
    source, target = "a"*40, "b"*40
    path.write_text(json.dumps({"task_id":"RIG-1000.1", "status":"passed", "source_sha":source, "target_sha":target, "agent_id":"quality", "skill_id":"quality.evaluate_gate"}))
    assert _gate_record(tmp_path, {"task_id":"RIG-1000.1", "evidence_ref":ref}, source, target) is False

def test_aud004_blocked_coding_cannot_complete_workflow(tmp_path, monkeypatch):
    flow = json.loads((ROOT / "workflows/improve_rig.json").read_text())
    flow["status"] = "active"
    grants = {"backlog.read","delivery.plan","ai.execute_coding","ai.invoke","filesystem.read","filesystem.write","filesystem.create","network.external","telemetry.publish","approval.read"}
    calls = []
    monkeypatch.setattr(workflow_module, "_tool_manifest", lambda _root, tool_id: {"id":tool_id,"version":"1.0.0","status":"active","side_effects":[],"recovery":"none","input_schema_id":"https://automation-rig.local/contracts/ai-execute_coding_task-input.v1.schema.json","output_schema_id":"https://automation-rig.local/contracts/ai-execute_coding_task-output.v1.schema.json"})
    def dispatch(invocation, *, permission_check):
        response = _mock_granted_dispatch(invocation, permission_check, grants, calls)
        if invocation["tool_id"] == "ai.execute_coding_task":
            response["result"]["status"] = "blocked"
            response["result"]["error_code"] = "provider_unavailable_or_inactive"
        return response
    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatch)
    result = execute_workflow(flow, permission_check=lambda permission, _scope:permission in grants, state_store=ExecutionStateStore(tmp_path / "state.db"), idempotency_key="aud004", max_attempts=1, time_limit_seconds=10, input_payload=_improve_rig_input())
    assert result["status"] != "success"
    assert "execute_scoped_coding_task" not in result["completed_steps"]
