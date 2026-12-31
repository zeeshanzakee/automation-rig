"""Offline checks for the private owner projection, including real local workflow state."""
from contextlib import closing
import json
import sqlite3
import pytest

from engine import operation_metrics as metrics
from engine.model_decisions import ModelDecisionStore
from engine.permissions import PermissionDecision
from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore
from engine.usage import UsageLedger
from engine.workflow import execute_workflow


@pytest.fixture
def database(tmp_path,monkeypatch):
    state=tmp_path.resolve()/"private"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(state))
    return shared_state_database(metrics.ROOT)


def test_empty_metrics_do_not_create_state(database,capsys):
    assert metrics.main()==0
    result=json.loads(capsys.readouterr().out)
    assert result["status"]=="database_unavailable"
    assert result["operations"]["deterministic_ratio"]["value"] is None
    assert result["claim_collision"]["value"] is None
    assert result["model"]["retry_success"]["value"] is None
    assert result["queue_wait"]["mean_ms"] is None
    assert not database.exists() and not database.parent.exists()


def test_mixed_embedding_is_non_generative_and_separate_from_deterministic():
    # Pure classification fixture. No vector manifest activation or Chroma client.
    records={("one","read"):"deterministic",("one","search"):"embedding",
             ("two","call"):"generative",("three","external"):"external",
             ("four","unknown"):None}
    result=metrics.operation_mix(records)
    assert result["eligible"]==4 and result["unclassified"]==1
    assert result["non_generative"]==3
    assert result["embedding_without_generation_workflows"]==1
    assert result["classes"]["embedding"]==1
    assert result["deterministic_ratio"]==dict(numerator=1,denominator=4,value=0.25)


def test_registered_replay_counts_once_and_wait_uses_start(database):
    flow={"id":"validate_fixture","version":"1.0.0","steps":[
        {"id":"check","depends_on":[],"tool":{"id":"schema.validate","version":"1.0.0"},
         "input_mapping":{"schema_id":{"literal":"https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"},
                          "data":{"literal":{"resource_kind":"filesystem","reversibility":"reversible"}}},
         "output_mapping":{}}]}
    store=ExecutionStateStore(database)
    def fixture_read(request):
        assert request["permission"]=="filesystem.read"
        return PermissionDecision(True,"allowed")
    for _ in range(2):
        result=execute_workflow(flow,permission_check=fixture_read,state_store=store,idempotency_key="fixture",
                                max_attempts=1,time_limit_seconds=10)
        assert result["status"]=="success"
    before=database.read_bytes()
    report=metrics.report()
    assert report["operations"]["deterministic_ratio"]==dict(numerator=1,denominator=1,value=1)
    assert report["queue_wait"]["samples"]==1 and report["queue_wait"]["mean_ms"]>=0
    assert metrics.report()==report and database.read_bytes()==before
    assert "fixture" not in json.dumps(report)
    with closing(sqlite3.connect(database)) as db,db:
        db.execute("UPDATE executions SET registry_versions_json='{}'")
    lost=metrics.report()["operations"]
    assert lost["unclassified"]==1 and lost["deterministic_ratio"]["value"] is None


def test_verified_usage_retry_and_request_are_not_changed_model_execution(database):
    ledger=UsageLedger(database)
    record={"provider":"mock","model":"private-model","workspace_id":"rig-build","task_id":"RIG-0002.5",
            "agent_id":"idris","workflow_id":"workflow","execution_id":"exec","transport":"cli"}
    for index,status in [(1,"failed"),(2,"succeeded"),(3,None)]:
        item={**record,"attempt_id":"exec:"+str(index)}
        ledger.record(dict(item,status="started"))
        if status:
            ledger.record(dict(item,status=status))
            ledger.record(dict(item,status=status))
    queue=ModelDecisionStore(database)
    choice=dict(task_id=record["task_id"],agent_id="idris",operation="implement",policy_version="1.0",
                complexity_score=40,complexity_tier="C2",attempt=2,approval_required=True,
                decision="request_model_upgrade",reason_codes=["VALIDATION_FAILURE"])
    identity=queue.request(choice,attempt_id="exec:1",machine_id="private-machine",evidence_ref="private-evidence")
    queue.resolve(identity,action="approve",operator="private-owner")
    result=metrics.report()["model"]
    assert result["paired_attempts"]==2 and result["unpaired_or_conflicting"]==1
    assert result["retry_success"]==dict(numerator=1,denominator=1,value=1)
    assert result["matched_escalation_requests"]==1 and result["escalation_request_fraction"]["value"]==0.5
    assert result["actual_escalation_rate"] is None and "private-" not in json.dumps(result)


def test_claim_snapshot_counts_competing_outcomes_and_excludes_outages(database):
    store=ExecutionStateStore(database)
    ids=["RIG-0002.5","RIG-0002.6","RIG-0002.7","RIG-0002.8"]
    scope={"machine_id":"fixture-machine"}
    env={"session_id":"session","task_allowlist":ids,"coordination":scope}
    row=store.begin_execution("continuation:session",{"workflow":{"id":"continue_backlog"},"envelope":env},
                              {"continuation":"1.0.0"})
    claim=dict(status="acquired",task_id=ids[0],machine_id=scope["machine_id"],commit="a"*40,session_id="session")
    checkpoint={"retained_remote_claims":{ids[0]:claim},
                "excluded":{ids[1]:"remote_task_already_claimed",ids[2]:"remote_task_already_integrated"},
                "reason_code":"remote_task_claim_unavailable:"+ids[3]}
    store.start_step(row.execution_id,"session",idempotent=True,checkpoint=checkpoint)
    assert metrics.report()["claim_collision"]==dict(numerator=1,denominator=2,value=0.5,
                                                        ambiguous=0,unavailable=1)


def test_mismatched_mirror_blocks_without_leaking_payload(database,capsys):
    store=ExecutionStateStore(database)
    store.record_event("execution.created",{"execution_id":"synthetic","private":"hidden"})
    with closing(sqlite3.connect(database)) as db,db:
        db.execute("UPDATE events SET body='{}'")
    assert metrics.main()==2
    text=capsys.readouterr().out
    assert "hidden" not in text and json.loads(text)["status"]=="unavailable"


def test_linked_database_never_used(database,capsys):
    import os
    ExecutionStateStore(database)
    os.link(database,database.parent/"other.db")
    assert metrics.main()==2
    result=json.loads(capsys.readouterr().out)
    assert result=={"status":"unavailable","reason":"private_or_correlated_records_required"}
