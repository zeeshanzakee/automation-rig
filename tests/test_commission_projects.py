from contextlib import nullcontext
import json
import pytest
from engine import commission_projects as c, project_package as p, project_native as n
from engine.web_controller import run_action
from tests.test_project_package import CASES,REQ


def test_strengthening_and_mutant_detection(monkeypatch):
    cases=p.strengthen(CASES,REQ)
    assert len(CASES)==2 and len(cases)==3
    assert cases[-1]["json"]==3 and cases[-1]["input"]==" [1,2]\n"
    monkeypatch.setattr(p,"check",lambda *args:True)
    with pytest.raises(ValueError,match="mutant_survived"):
        p.strengthen(CASES,REQ)


def test_design_selection_ambiguous(tmp_path):
    root=tmp_path.resolve()
    path=root/"projects/demo/architecture/decisions"
    path.mkdir(parents=True)
    for name in ("A","B"):
        (path/f"ADR-{name}.json").write_text('{"status":"approved"}')
        if name=="A":
            assert p.resolve_decision(root,"demo")=="ADR-A"
    with pytest.raises(ValueError,match="explicit_approved"):
        p.resolve_decision(root,"demo")


@pytest.fixture
def batch(tmp_path,monkeypatch):
    root=tmp_path.resolve()
    records=n.ApprovalStore(root/"approvals.db")
    monkeypatch.setattr(n,"shared_state_database",lambda _:root/"rig.db")
    monkeypatch.setattr(n,"shared_state_root",lambda _:root)
    monkeypatch.setattr(n,"lock",lambda _:nullcontext())
    monkeypatch.setattr(n,"_approval_store",lambda _:records)
    monkeypatch.setattr(n.host,"_environment",lambda _:None)
    monkeypatch.setattr(p,"resolve_decision",lambda *_:"ADR-001")
    def fake_build(root,wid,decision,owner,sid,expires):
        g=dict(owner=owner,project_id=wid,profile="json-cli-v1",decision=decision,
               session_id=sid,expires_at=expires,initial={"head":"c"*40},controller="a"*40,
               limits={"max_provider_invocations":6},proposal={"revisions":{"backlog":"b"*64}})
        return dict(g,approval_digest=p.digest(g))
    monkeypatch.setattr(p,"build",fake_build)
    data=c.prepare(root,["one","two"],"Test Owner")
    return root,records,data


def test_approval_is_bound_once(batch):
    root,store,data=batch
    sid=data["sessions"][0]["session_id"]
    assert data["max_subscription_invocations"]==12
    with pytest.raises(ValueError,match="queue_review_changed"):
        c.authorise(root,data["batch"],"a"*64)
    assert store.lookup(sid+"-owner") is None
    c.authorise(root,data["batch"],data["queue_digest"])
    for g in data["sessions"]:
        assert store.lookup(g["session_id"]+"-owner")["fingerprint"]==g["digest"]
    with pytest.raises(ValueError,match="already_decided"):
        c.authorise(root,data["batch"],data["queue_digest"])
    assert c.operate(root,data["batch"],"revoke")["status"]=="revoked"
    assert all(store.lookup(g["session_id"]+"-stop") for g in data["sessions"])


def test_stale_peer_no_approval(batch,monkeypatch):
    root,store,data=batch
    build=p.build
    def drift(*args):
        g=build(*args)
        return dict(g,controller="changed") if g["project_id"]=="two" else g
    monkeypatch.setattr(p,"build",drift)
    with pytest.raises(ValueError,match="preimage_changed"):
        c.authorise(root,data["batch"],data["queue_digest"])
    assert all(not store.lookup(g["session_id"]+"-owner") for g in data["sessions"])


def test_peer_failure_isolation_and_dashboard(batch,monkeypatch):
    root,_,data=batch
    def action(root,sid,op):
        if sid==data["sessions"][0]["session_id"]:
            raise ValueError("stale_inputs:/private/path")
        return dict(status="release_candidate_ready",integration_path="/private/location")
    monkeypatch.setattr(p,"control",action)
    result=run_action(root,"batch-resume",dict(session_id=data["batch"]))
    assert result["status"]=="attention_required"
    assert result["sessions"][1]["status"]=="release_candidate_ready"
    assert "private" not in json.dumps(result)
    with pytest.raises(ValueError):
        run_action(root,"batch-resume",dict(session_id=data["batch"],authorise=True))
    with pytest.raises(ValueError):
        c.prepare(root,["one","one"],"Test Owner")


def test_check_is_read_only(tmp_path,monkeypatch):
    root=tmp_path.resolve()
    monkeypatch.setattr(n,"shared_state_database",lambda _:root/"private"/"rig.db")
    monkeypatch.setattr(n,"_route",lambda *_:None)
    monkeypatch.setattr(n.host,"_environment",lambda *_:None)
    result=c.check(root,["one"])
    assert result["provider_invocations"]==0 and result["status"]=="blocked"
    assert result["projects"][0]["blockers"]==["project_missing_or_linked"]
    assert not list(root.iterdir())


def test_delivery_one_review(batch,monkeypatch):
    import sys
    root,store,data=batch
    answers=[]
    monkeypatch.setattr(n,"ROOT",root)
    monkeypatch.setattr(c,"prepare",lambda *args:data)
    monkeypatch.setattr(sys,"argv",["commission","deliver","one","two","--owner","Test Owner"])
    monkeypatch.setattr("builtins.input",lambda prompt:answers.append(prompt) or "APPROVE")
    def control(root,sid,op):
        assert store.lookup(sid+"-owner") and op=="resume"
        return {"status":"release_candidate_ready"}
    monkeypatch.setattr(p,"control",control)
    assert c.main()==0 and len(answers)==1


@pytest.mark.integration
def test_existing_program_admission(tmp_path,monkeypatch):
    import shutil,subprocess
    from engine.foundation import populate
    from tools.project.native import git_write,commit
    root=tmp_path.resolve()/"rig"
    project=root/"projects/demo"
    project.mkdir(parents=True)
    shutil.copytree(n.ROOT/"contracts",root/"contracts")
    subprocess.run(["git","init","-q","-b","main",str(project)],check=True)
    populate(project,dict(id="demo",name="Demo",type="project",port=9009))
    proposal=dict(workspace=str(root.parent))
    git_write(proposal,project,lambda:True,"add",".")
    commit(proposal,project,lambda:True,"Initial")
    req=dict(REQ[0],title="Sum arrays",status="approved",approval_ref="test-owner")
    (project/"requirements/functional.json").write_text(json.dumps(dict(items=[req])))
    (project/"backlog.json").write_text(json.dumps(dict(items=[dict(id="PRJ-001",
        title="Sum arrays",status="proposed",requirement_refs=["REQ-001"])])))
    (project/p.CONTRACT).write_text(json.dumps(CASES))
    (project/"src/report.py").write_text("print(0)\\n")
    design=p.design_preview(root,"demo",["REQ-001"])["proposal"]
    decision=dict(id="ADR-001",status="approved",proposal=design)
    (project/"architecture/decisions/ADR-001.json").write_text(json.dumps(decision))
    git_write(proposal,project,lambda:True,"add",".")
    commit(proposal,project,lambda:True,"Requirements")
    monkeypatch.setattr(n,"shared_state_root",lambda _:root.parent/"state")
    monkeypatch.setattr(n,"verify_checkout",lambda *_:True)
    monkeypatch.setattr(n,"_route",lambda *args:dict(provider="fixture"))
    monkeypatch.setattr(n.host,"_host_identity",lambda _:"host")
    monkeypatch.setattr(n.architecture,"read_approved",lambda *args:(decision,args[-1]))
    git=n.git_text
    monkeypatch.setattr(n,"git_text",lambda r,*a,**kw:"a"*40 if r==root else git(r,*a,**kw))
    plan=p.build(root,"demo","ADR-001","Test Owner","json-"+"1"*16,(n.now()+p.timedelta(hours=48)).isoformat())
    assert plan["existing_program"]=="print(0)\\n" and len(plan["cases"])==3
    assert plan["order"]==["PRJ-001.1"]


def test_status_rebuilds_failure_ownership(monkeypatch):
    from types import SimpleNamespace
    sid="json-"+"3"*16
    plan=dict(session_id=sid,cases=CASES,expires_at="expired")
    h=n.sha
    observations=[dict(id=x["id"],exit=0,before=h(x["input"].encode()),after=h(x["input"].encode()),
                       stdout="0",stderr="") for x in CASES]
    output=dict(data=dict(p.assess(plan,{},observations),sandbox="macos_candidate_isolation",
                          no_egress_probe="passed"))
    state=SimpleNamespace(get_execution_by_key=lambda k:SimpleNamespace(status="completed")
                          if k==sid+":r1-candidate_test" else None)
    monkeypatch.setattr(p,"load",lambda *_:plan)
    monkeypatch.setattr(n,"shared_state_database",lambda _:None)
    monkeypatch.setattr(n,"ExecutionStateStore",lambda _:state)
    monkeypatch.setattr(n,"completed",lambda *_:(None,output))
    monkeypatch.setattr(n,"live",lambda *_:False)
    monkeypatch.setattr(p,"verified_result",lambda *_:None)
    status=p.control(n.ROOT,sid,"status")
    assert status["findings_by_stage"]=={"r1-candidate_test":{"owner":"idris","failed_examples":["sum","invalid"]}}
    assert not status["authorised"]
