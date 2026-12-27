"""Offline structured host checks; no live provider or machine authority."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from unittest import TestCase

def raises(exc, match=None):
    return TestCase().assertRaisesRegex(exc, match) if match else TestCase().assertRaises(exc)

from engine import structured_host as host
from engine.ai_gateway import AIGateway
from engine.budgets import DurableBudgetStore
from engine.model_routing import Model
from engine.mary_requirements import semantic_call
from engine.usage import UsageLedger
from engine.foundation import ROOT

MODEL = Model("luna", "openai", "subscription-default", "cli", "subscription",
              ("interpret",), 16384, 8192, 300, True, True)
REQUEST = {"request_id": "fixture-semantic", "workspace_id": "demo",
           "constraints": {"requirements_input": "Summarise a synthetic CSV by category."}}


class Adapter:
    calls = 0
    def invoke(self, payload, **kwargs):
        self.calls += 1
        return {"output": {"proposals": [], "questions": ["Which categories?"]},
                "usage": {"input_tokens": 12000, "output_tokens": 200, "billing_type": "subscription"}}


def gateway(db, adapter, check):
    return AIGateway(capabilities=host._capabilities(ROOT, MODEL), adapters={"openai": adapter},
                     permission_check=lambda *_: True, approval_check=check,
                     usage_recorder=UsageLedger(db), durable_budget_store=DurableBudgetStore(db, "fixture"))


def test_host_preview_has_no_provider_or_grant_effect(monkeypatch):
    monkeypatch.setattr(host, "_environment", lambda _: (Path("/tmp/auth"), "/tmp/codex"))
    monkeypatch.setattr(host, "_inventory", lambda _: MODEL)
    monkeypatch.setattr(host, "_read", lambda *_: ({"items": []}, "revision"))
    plan = host.preview(REQUEST, "owner-fixture", "cancel-fixture")
    assert plan["provider_invocations"] == 0
    assert len(plan["required_grants"]) == 5
    assert plan["payload"]["budget"] == host.BUDGET
    assert json.loads(json.dumps(plan)) == plan


def test_host_enforces_exact_process_network_and_budget(tmp_path):
    adapter = Adapter()
    db = tmp_path / "rig.db"
    expected = {}
    check = lambda a, s: a == "owner-fixture" and host.digest(s) == expected["digest"]
    gw = gateway(db, adapter, check)
    payload, route = semantic_call(ROOT, REQUEST, {"items": []}, gw, [MODEL],
                                   "owner-fixture", "cancel-fixture", semantic_budget=host.BUDGET)
    expected["digest"] = host._identity(payload, *host._contracts(ROOT))
    changed = {**payload, "reason": "Changed without approval"}
    assert gw.invoke_structured(changed, routing_decision=route).status == "denied"
    result = gw.invoke_structured(payload, routing_decision=route)
    assert result.status == "succeeded", result
    assert adapter.calls == 1
    second = gateway(db, adapter, check)
    assert second.invoke_structured(payload, routing_decision=route).status != "succeeded"
    assert adapter.calls == 1


def test_host_rejects_changed_or_missing_authority(monkeypatch):
    monkeypatch.setattr(host, "preview", lambda *_a, **_kw: {"different": True})
    with raises(ValueError, match="semantic_preview_changed"):
        host.execute({"role":"requirements","request": REQUEST, "approval_id": "fixture", "cancel_token": "fixture"})


def test_structured_host_approval_exact_current(tmp_path):
    now = datetime.now(timezone.utc)
    identity = {"approval_ref": "fixture", "principal": "requirements", "fingerprint": "exact"}
    record = {**identity, "created_at": (now-timedelta(minutes=1)).isoformat(),
              "expires_at": (now+timedelta(minutes=1)).isoformat(), "approved_by": "owner"}
    class Store:
        def lookup(self, _): return record
    plan = {"approval_identity": identity}
    assert host._approval(Store(), plan)
    record["fingerprint"] = "changed"
    assert not host._approval(Store(), plan)
    record["fingerprint"] = "exact"
    record["approved_by"] = "Solomon"
    assert not host._approval(Store(), plan)


def test_structured_host_private_inventory(tmp_path):
    path = tmp_path / "models.json"
    path.write_text("[]")
    path.chmod(0o644)
    with raises(ValueError, match="private_file_required"):
        host.private_json(path)
    path.chmod(0o600)
    assert host.private_json(path) == []
    link = tmp_path / "link"
    link.symlink_to(path)
    with raises(OSError):
        host.private_json(link)


def test_structured_host_refuses_retry_budget(tmp_path):
    gw = gateway(tmp_path / "rig.db", Adapter(), lambda *_: True)
    assert semantic_call(ROOT, REQUEST, {"items": []}, gw, [MODEL], "fixture", "cancel",
                         semantic_budget={**host.BUDGET, "max_retries": 1}) is None


def test_host_rejects_invalid_output(tmp_path):
    class Invalid(Adapter):
        def invoke(self, payload, **kwargs):
            self.calls += 1
            return {"output": {"unknown": True}, "usage": {"input_tokens": 2, "output_tokens": 1}}
    a = Invalid()
    gw = gateway(tmp_path / "rig.db", a, lambda *_: True)
    payload, route = semantic_call(ROOT, REQUEST, {"items": []}, gw, [MODEL],
                                   "fixture", "cancel", semantic_budget=host.BUDGET)
    assert gw.invoke_structured(payload, routing_decision=route).reason_code == "output_contract_failed"
    assert gw.invoke_structured(payload, routing_decision=route).status != "succeeded"
    assert a.calls == 1


def test_host_denies_missing_reason(tmp_path):
    a = Adapter()
    gw = gateway(tmp_path / "rig.db", a, lambda *_: True)
    payload, route = semantic_call(ROOT, REQUEST, {"items": []}, gw, [MODEL],
                                   "fixture", "cancel", semantic_budget=host.BUDGET)
    payload["reason"] = ""
    assert gw.invoke_structured(payload, routing_decision=route).status != "succeeded"
    assert a.calls == 0


def test_host_validated_mary_proposal_no_mutation(tmp_path):
    from engine.workflow import execute_registered_skill
    from engine.state import ExecutionStateStore
    from engine.permissions import PermissionDecision
    from tools.ai.structured import prepared_structured_call
    a = Adapter()
    db = tmp_path / "rig.db"
    gw = gateway(db, a, lambda *_: True)
    payload, route = semantic_call(ROOT, REQUEST, {"items": []}, gw, [MODEL],
                                   "fixture", "cancel", semantic_budget=host.BUDGET)
    agent = json.loads((ROOT / "agents/requirements.json").read_text())
    with prepared_structured_call(gw, payload, route):
        result = execute_registered_skill(agent, "requirements.interpret", payload, workflow_id="mary.requirements",
                      permission_check=lambda _: PermissionDecision(True,"allowed"), state_store=ExecutionStateStore(db),
                      idempotency_key="fixture-mary", max_attempts=1, time_limit_seconds=130, repo_root=ROOT)
    assert result["status"] == "success", result
    assert result["output"]["output"] == {"proposals": [], "questions": ["Which categories?"]}
    assert a.calls == 1


def test_solomon_skill_registered_and_distinct_contract():
    from engine.workflow import resolve_agent_skill_subset
    from jsonschema import Draft202012Validator
    agent = json.loads((ROOT / "agents/quality.json").read_text())
    result = resolve_agent_skill_subset(agent, ROOT)
    assert result.status == "resolved", result
    assert "quality.interpret_review" in {entry["id"] for entry in result.skills}
    inp, out = host._contracts(ROOT, "quality")
    Draft202012Validator.check_schema(inp)
    Draft202012Validator.check_schema(out)
    assert not Draft202012Validator(out).is_valid({"proposals": [], "questions": []})


def test_solomon_independent_registered_review(tmp_path):
    from engine.model_routing import Factors, Request, Budget, select_model
    from engine.workflow import execute_registered_skill
    from engine.state import ExecutionStateStore
    from engine.permissions import PermissionDecision
    from tools.ai.structured import prepared_structured_call
    class Reviewer(Adapter):
        def invoke(self, payload, **kw):
            self.calls += 1
            cats = ("architecture", "contracts", "coverage", "permission", "security", "traceability")
            return {"output": {"categories": {c: {"status": "insufficient_evidence",
                    "rationale": "Fixture has no evidence for endorsement.", "evidence": ["synthetic diff"]} for c in cats},
                    "summary": "No endorsement."}, "usage": {"input_tokens": 12000, "output_tokens": 200}}
    a = Reviewer()
    db = tmp_path / "rig.db"
    data = {"task_id":"RIG-fixture","source_fingerprint":"a"*64,"report":{},"diff":"+example"}
    gw = AIGateway(capabilities=host._capabilities(ROOT, MODEL, "quality"), adapters={"openai":a},
        permission_check=lambda *_: True, approval_check=lambda *_: True,
        usage_recorder=UsageLedger(db), durable_budget_store=DurableBudgetStore(db,"reviewer"))
    payload = {"operation":"interpret","agent_id":"solomon","execution_id":"review-fixture",
        "provider":"openai","model":"subscription-default","transport":"cli","fallback_reason":None,
        "workflow_id":"solomon.review","workspace_id":"rig-build","task_id":"review-fixture",
        "reason":"Independent review only","approval_id":"fixture","cancellation_token":"fixture",
        "edit_scope":[],"context_refs":[],"input":data,"budget":dict(host.BUDGET)}
    policy = json.loads((ROOT/"config/model-routing.json").read_text())
    route = select_model(Request("review-fixture","solomon","interpret",Factors(1,1,0,2,3,1,2,0),("interpret",),
            16384,2048,120),policy,(MODEL,),Budget(1,16384,2048,120))
    with prepared_structured_call(gw,payload,route):
        result=execute_registered_skill(json.loads((ROOT/"agents/quality.json").read_text()),
            "quality.interpret_review",payload,workflow_id="solomon.review",
            permission_check=lambda _: PermissionDecision(True,"allowed"),state_store=ExecutionStateStore(db),
            idempotency_key="fixture-solomon",max_attempts=1,time_limit_seconds=135,repo_root=ROOT)
    assert result["status"]=="success",result
    assert result["trace"]["ai_invocations"]==1
    assert result["output"]["output"]["categories"]["security"]["status"]=="insufficient_evidence"
    assert a.calls==1


def test_settled_empty_proposal_early_retirement(tmp_path, monkeypatch):
    import sqlite3
    import time
    import subprocess
    from engine.state import ExecutionStateStore
    from engine.session_retirement import preview_retirement, retire
    from engine.retained_continuation import digest
    from engine import stage_denial_recovery
    from engine.proposal_retention import retain_proposal
    from tools.ai.execute_coding_task import PROPOSAL_SCHEMA
    candidate=tmp_path/"candidate"
    candidate.mkdir()
    subprocess.run(["git","init","-q",str(candidate)],check=True)
    subprocess.run(["git","-C",str(candidate),"-c","user.name=Fixture","-c","user.email=f@invalid",
                    "commit","--allow-empty","-qm","fixture"],check=True)
    baseline=subprocess.check_output(["git","-C",str(candidate),"rev-parse","HEAD"],text=True).strip()
    db=tmp_path/"rig.db"
    ExecutionStateStore(db)
    db.chmod(0o600)
    budget=DurableBudgetStore(db,"fixture")
    sid="empty-fixture";key="continuation:"+sid;eid=sid+"-0";tid="RIG-fixture"
    expiry=datetime.fromtimestamp(time.time()+3600,timezone.utc).timestamp()
    limits={"max_stories":1,"max_duration_seconds":7200,"max_provider_invocations":1,
            "max_input_tokens":16384,"max_output_tokens":8192,"max_cost_microusd":0}
    budget.begin_session(key,limits,expiry)
    budget.reserve_session_effect(key,"provider:"+eid,invocations=1,input_tokens=16384,output_tokens=8192)
    b={**host.BUDGET,"max_output_tokens":8192}
    budget.begin(eid,b)
    assert budget.reserve_generation(eid,16384,b,8192)
    assert budget.settle_subscription(eid,input_tokens=12000,output_tokens=100)
    budget.settle_session_effect(key,"provider:"+eid,input_tokens=12000,output_tokens=100,
                                 cost_microusd=None,subscription_no_metered_charge=True)
    log=UsageLedger(db)
    event={"attempt_id":eid+":1","execution_id":eid,"provider":"openai","model":"subscription-default","transport":"cli",
           "billing_type":"subscription","task_id":tid,"workflow_id":"improve_rig","workspace_id":"rig-build"}
    log.record({**event,"status":"started"})
    log.record({**event,"status":"succeeded","input_tokens":12000,"output_tokens":100})
    retain_proposal(db,session_id=key,execution_id=eid,attempt_id=eid+":1",candidate=candidate,task_id=tid,approval_id="fixture",
        budget=b,prompt={"proposal_contract_version":2,"proposal_contract":{"files":[]},"source_context":{"commit":baseline}},
        output={"changes":[],"summary":"No changes"},usage={"input_tokens":12000,"output_tokens":100},schema=PROPOSAL_SCHEMA)
    env={"expires_at":datetime.fromtimestamp(expiry,timezone.utc).isoformat(),"worktree_root":str(tmp_path)}
    cp={"reason_code":"implementation_no_changes:"+tid,"active":{"task_id":tid,"plan":{"task_envelope":{}}}}
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO executions VALUES (?,?,?,?,?,?,?,?,?)",(key,key,json.dumps({"workflow":{"id":"continue_backlog"},"envelope":env}),
            "{}", "interrupted",None,json.dumps([{"checkpoint":cp}]),"fixture","fixture"))
    monkeypatch.setattr(stage_denial_recovery,"released_envelopes",lambda *_:[])
    view=preview_retirement(db,sid,no_changes=True)
    assert view["kind"]=="settled_empty_proposal"
    with raises(ValueError,"reviewed_retirement_digest_mismatch"):
        retire(db,sid,key,"Fixture",no_changes=True,reviewed_digest="wrong")
    receipt=retire(db,sid,key,"Fixture",no_changes=True,reviewed_digest=digest(view))
    assert receipt["status"]=="retired" and receipt["claim_mutation"] is False
    assert receipt["provider_replay"] is False


def test_process_policy_exact_argv_and_isolated_outputs(tmp_path):
    from providers.codex_cli import build_exec_argv
    from engine.candidate_isolation import CODEX_PROVIDER_DESTINATIONS
    scratch=tmp_path/"scratch";scratch.mkdir()
    auth=tmp_path/"auth";auth.mkdir()
    executable="/usr/bin/codex"
    expected=build_exec_argv(executable,scratch,MODEL.model,"fixture:1")
    outputs=(Path(expected[-2]),)
    allowed=[True]
    args=(ROOT,scratch,auth,executable,MODEL.model,"fixture")
    policy=host._process_policy(*args,expected,scratch,outputs,lambda:allowed[0])
    assert policy.candidate_isolation.provider_egress is True
    assert policy.candidate_isolation.writable_outputs==outputs
    assert CODEX_PROVIDER_DESTINATIONS
    operation={"executable":executable,"argv":expected[1:],"cwd":str(scratch)}
    assert policy.permission_check(operation).allowed
    assert not policy.permission_check({**operation,"argv":["--version"]}).allowed
    allowed[0]=False
    assert not policy.permission_check(operation).allowed
    with raises(ValueError,"semantic_process_scope_changed"):
        host._process_policy(*args,expected,scratch,(tmp_path/"unauthorised.json",),lambda:True)


def test_structured_host_overrun_is_not_replayed(tmp_path):
    class Overrun(Adapter):
        def invoke(self, payload, **kwargs):
            value=super().invoke(payload,**kwargs)
            value["usage"]["input_tokens"]=16385
            return value
    a=Overrun()
    db=tmp_path/"rig.db"
    gw=gateway(db,a,lambda *_:True)
    payload,route=semantic_call(ROOT,REQUEST,{"items":[]},gw,[MODEL],"fixture","cancel",semantic_budget=host.BUDGET)
    assert gw.invoke_structured(payload,routing_decision=route).reason_code=="input_budget_exceeded"
    assert gateway(db,a,lambda *_:True).invoke_structured(payload,routing_decision=route).status!="succeeded"
    assert a.calls==1


def test_coding_prompt_allows_scoped_test_proposals():
    from tools.ai.execute_coding_task import proposal_prompt
    task={"proposal_contract_version":2,"source_context":{"files":[{"path":"tests/test_example.py","sha256":"a","kind":"python_append_only"}]}}
    value=json.loads(proposal_prompt(json.dumps(task),[{"path":"tests/test_example.py","previous_sha256":"a","exists":True}]))
    assert "Include required test source as proposed changes" in value["proposal_contract"]["instruction"]
    assert "Do not execute commands" in value["proposal_contract"]["instruction"]
