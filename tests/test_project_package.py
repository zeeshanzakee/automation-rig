"""Real registered stage and Git operations. AI and macOS isolation are substituted."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from engine import project_package as p, project_native as n
from engine.foundation import populate
from engine.project_pilot_authority import coding_authorised, coding
from engine.web_controller import run_action
from tools.project import native

CASES=[dict(id="sum",criteria=["REQ-001:1"],input="[1,2]",json=3),
       dict(id="invalid",criteria=["REQ-001:2"],input="{}",error_contains=["array"])]
REQ=[dict(id="REQ-001",acceptance_criteria=["Sum","Reject non-arrays"])]
SCRIPT="""import json,sys
with open(sys.argv[1]) as f:
    data=json.load(f)
if not isinstance(data,list):
    sys.exit("expected array")
print(json.dumps(sum(data)))
"""


def test_oracles():
    assert p.examples(CASES,REQ)==CASES
    for bad in ([CASES[0]]*2,[CASES[0],dict(CASES[1],criteria=["unknown"])],
                [CASES[0],dict(CASES[1],error_contains=[])],CASES[:1]):
        with pytest.raises(ValueError):
            p.examples(bad,REQ)
    raw=n.sha(b"[1,2]")
    r=dict(id="sum",before=raw,after=raw,exit=0,stdout="3",stderr="")
    assert p.check(CASES[0],r)
    assert not p.check(dict(CASES[0],json=True),dict(r,stdout="1"))
    assert not p.check(CASES[0],dict(r,stdout="NaN"))
    with pytest.raises(ValueError):
        p.check(CASES[0],dict(r,after="changed"))


def test_dependencies():
    d=dict(id="PRJ-001",subtasks=[dict(id="b",dependencies=["a"]),dict(id="a",dependencies=[])])
    assert p.order(d)==["a","b"]
    for invalid in ("outside","b"):
        d["subtasks"][1]["dependencies"]=[invalid]
        with pytest.raises(ValueError):
            p.order(d)


def test_web_control(monkeypatch):
    with pytest.raises(ValueError):
        run_action(n.ROOT,"package-resume",dict(session_id="other",approve=True))
    with pytest.raises(ValueError):
        run_action(n.ROOT,"package-resume",dict(session_id="csv-123"))
    monkeypatch.setattr(p,"control",lambda *a:dict(status="pending",integration_path="private",lesson={}))
    assert run_action(n.ROOT,"package-status",dict(session_id="json-"+"1"*16))=={"status":"pending"}


def test_coding_contract(monkeypatch):
    plan=dict(profile="json-cli-v1",project_id="demo",workspace="/tmp",session_id="json-"+"1"*16,
              project="/tmp/projects/demo",requirements={"items":REQ},proposal={"interface":p.INTERFACE},
              instructions=p.INSTRUCTIONS,cases=CASES,design={},order=["a"],coding_budget=n.CODING)
    a=p.attempt(plan,1,{})
    monkeypatch.setattr(n,"call",lambda *args:args[6])
    payload=n.code(n.ROOT,a,SimpleNamespace(get_execution_by_key=lambda k:True),"a"*40,lambda:True)
    for name in ("development-implement","ai-execute_coding_task"):
        validator=Draft202012Validator(p.json.loads((n.ROOT/"contracts"/(name+"-input.v1.schema.json")).read_text()))
        validator.validate(payload)
        assert not validator.is_valid(dict(payload,edit_scope=["README.md"]))
    assert not coding_authorised(payload)
    token=coding.set((payload,lambda:True,"demo"))
    try:
        assert coding_authorised(payload)
        assert not coding_authorised(dict(payload,workspace_id="other"))
    finally:
        coding.reset(token)


@pytest.mark.integration
@pytest.mark.parametrize("repair",[True,False,"post"])
def test_registered_package(tmp_path,monkeypatch,repair):
    work=tmp_path.resolve()
    project=work/"projects"/"demo"
    project.mkdir(parents=True)
    subprocess.run(["git","init","-q","-b","main",str(project)],check=True)
    populate(project,dict(id="demo",name="Demo",type="project",port=9021))
    native.git_write({"workspace":str(work)},project,lambda:True,"add",".")
    native.commit({"workspace":str(work)},project,lambda:True,"Initial")
    sid="json-"+"a"*16
    plan=dict(session_id=sid,profile="json-cli-v1",project_id="demo",project=str(project),workspace=str(work),
              decision="ADR-DEMO",package={"id":"PRJ-001"},proposal={"revisions":{"architecture":"a"*64,"backlog":"b"*64}},
              cases=CASES,order=["a"],expires_at=(n.now()+p.timedelta(hours=1)).isoformat())
    if repair=="post":
        (project/"src").mkdir(exist_ok=True)
        (project/"src/report.py").write_text("# Original program")
        native.git_write(plan,project,lambda:True,"add","src/report.py")
        native.commit(plan,project,lambda:True,"Original program")
    plan["initial"]=n.baseline(project,plan=plan)
    state=n.ExecutionStateStore(work/"rig.db")
    original=n.call
    monkeypatch.setattr(n.LazyGrantStore,"grant_sets_for",lambda *a,**kw:{k:[] for k in ("agent","workflow","workspace")})
    monkeypatch.setattr(n,"live",lambda *args:True)
    monkeypatch.setattr(n.planning,"scope_for",lambda *args:{})
    monkeypatch.setattr(n,"call",lambda *args,**kw:{"output":{"data":{"package":plan["package"]}}}
                        if args[3]=="plan" else original(*args,**kw))
    monkeypatch.setattr(n,"verify_provider_receipt",lambda *a:None)
    calls={}
    lookup=state.get_execution_by_key
    def lookup_with_code(key):
        if key.endswith("-implement") and key.split(":")[-1][:-9] in calls:
            return object()
        return lookup(key)
    monkeypatch.setattr(state,"get_execution_by_key",lookup_with_code)
    def code(root,a,state,base,active):
        key=a["round_prefix"]
        if key not in calls:
            path=Path(a["candidate"])
            (path/"src").mkdir(exist_ok=True)
            script=SCRIPT if repair and key=="r2-" else SCRIPT.replace("sum(data)","0")+"# "+key
            if key=="r2-":
                assert "previous_attempt" in a["feedback"] and a["feedback"]["issues"]
            if repair=="post" and key=="r1-":
                script=SCRIPT+"# first"
            (path/"src/report.py").write_text(script)
            calls[key]={"output":dict(status="succeeded",ai_invocations=1,usage={},
                        changed_files=n.scope_source(a,path,base)["files"])}
        return calls[key]
    monkeypatch.setattr(n,"code",code)
    monkeypatch.setattr(n,"review",lambda root,a,state,phase,path,source,test,active:
        dict(execution_id=phase,source=source["fingerprint"],test_sha256=p.digest(test),
             judgments={k:{"status":"passed"} for k in ("architecture","contracts","coverage","permission","security","traceability")}))
    def test_impl(a,phase,data,active):
        path=Path(a["candidate" if phase=="candidate_test" else "integration"])
        def run(argv):
            result=subprocess.run(argv,cwd=path,text=True,capture_output=True,timeout=10)
            if repair=="post" and phase=="integration_test" and a["round_prefix"]=="r1-":
                result.stdout="null"
            return SimpleNamespace(exit_code=result.returncode,output=result.stdout,stderr=result.stderr)
        return p.observe(a,data.get("source",data),path,active,sys.executable,run)
    from engine import dispatch
    load=dispatch._import_trusted_binding
    def binding(spec,root):
        fn=load(spec,root)
        if spec.get("source_file")=="tools/project/native.py":
            fn.__globals__["test_impl"]=test_impl
        return fn
    monkeypatch.setattr(dispatch,"_import_trusted_binding",binding)
    budget=SimpleNamespace(session_snapshot=lambda sid:{"accounting_state":"settled","invocations":len(calls)})
    def execute():
        return p.execute(n.ROOT,plan,state,lambda:True,budget)
    if repair:
        original_stage=n.run_stage
        def interrupted(root,a,state,phase,data,active):
            if phase=="integrate":
                raise ValueError("simulated_pause")
            return original_stage(root,a,state,phase,data,active)
        monkeypatch.setattr(n,"run_stage",interrupted)
        with pytest.raises(ValueError,match="simulated_pause"):
            execute()
        monkeypatch.setattr(n,"run_stage",original_stage)
        result=execute()
        assert result["round"]==2 and result["status"]=="release_candidate_ready"
        assert result["production_promoted"] is False
        if repair=="post":
            fallback=p.fallback(p.attempt(plan,1,{}))
            assert (Path(fallback["candidate"])/"src/report.py").read_text()=="# Original program"
            assert n.git_text(Path(fallback["candidate"]),"rev-parse","HEAD")==plan["initial"]["head"]
        monkeypatch.setattr(n,"shared_state_root",lambda root:work)
        n._save(p.directory(work,sid)/"result.json",result)
        assert p.verified_result(work,plan,state)==result
        from engine.vector import VectorAccessContext
        monkeypatch.setattr(n,"shared_state_database",lambda root:work/"rig.db")
        n._save(p.directory(work,sid)/"goal.json",dict(plan,approval_digest=p.digest(plan)))
        with pytest.raises(ValueError,match="lesson_scope_denied"):
            p.lesson(work,"demo",sid,access_context=VectorAccessContext("other"))
        row=p.lesson(work,"demo",sid,access_context=VectorAccessContext("demo"))
        assert row["mode"]=="exact" and len(row["matches"])==1
        facts=p.json.loads(row["matches"][0]["text"])
        assert facts["commit"]==result["integration_commit"] and facts["prior_failed_examples"]
    else:
        with pytest.raises(ValueError,match="examples_unresolved"):
            execute()
        assert not list((work/"worktrees").glob("*integration"))
    assert len(calls)==2
    assert n.git_text(project,"rev-parse","HEAD")==plan["initial"]["head"]


def test_proposed_architecture(monkeypatch):
    from tests.test_aharon_commission import EMPTY
    a=n.architecture
    req=dict(REQ[0],status="approved",approval_ref="review")
    monkeypatch.setattr(a,"read_requirements",lambda *args:({"items":[req]},"a"*64))
    monkeypatch.setattr(a,"read_inventory",lambda *args:(EMPTY,"b"*64,None,None))
    monkeypatch.setattr(n,"safe_file",lambda *args:p.canonical(CASES))
    proposal=p.design_preview(n.ROOT,"demo",["REQ-001"])
    assert proposal["approved"] is False
    assert proposal["proposal"]["design"]["components"][0]["kind"]=="cli"
    req["status"]="proposed"
    with pytest.raises(ValueError):
        p.design_preview(n.ROOT,"demo",["REQ-001"])


def test_ci_batch_rejects_links_and_incomplete(tmp_path,monkeypatch):
    from engine import ci_insights as ci
    inbox=tmp_path.resolve()/"inbox"
    inbox.mkdir()
    (inbox/"a").mkdir()
    (inbox/"b").symlink_to(inbox/"a",target_is_directory=True)
    (inbox/"c").mkdir()
    actual=ci.record
    monkeypatch.setattr(ci,"record",lambda r,f:{"id":"one"} if f.name=="a" else actual(r,f))
    result=ci.ingest(n.ROOT,inbox)
    assert result["accepted"]==["one"]
    assert [x["index"] for x in result["rejected"]]==[1,2]


def test_exact_contract_document():
    assert p.read_examples(p.canonical(CASES),REQ)==CASES
    with pytest.raises(ValueError,match="precision_lost"):
        p.read_examples(p.canonical(CASES).replace(b'"json":3',b'"json":3.00000000000000001'),REQ)


def test_goal_integrity_and_conflict(tmp_path,monkeypatch):
    root=tmp_path.resolve()
    monkeypatch.setattr(n,"shared_state_root",lambda _:root)
    sid="json-"+"2"*16
    data=dict(session_id=sid,profile="json-cli-v1",project_id="demo")
    goal=dict(data,approval_digest=p.digest(data))
    file=p.directory(root,sid)/"goal.json"
    n._save(file,goal)
    assert p.load(root,sid)==goal
    n._save(file,goal)
    with pytest.raises(ValueError):
        n._save(file,dict(goal,project_id="alternative"))
    file.write_bytes(p.canonical(dict(goal,project_id="alternative")))
    with pytest.raises(ValueError,match="identity_changed"):
        p.load(root,sid)


def test_endorsement_is_exact_and_revocable(tmp_path,monkeypatch):
    root=tmp_path.resolve()
    store=n.ApprovalStore(root/"approvals.db")
    monkeypatch.setattr(n,"_approval_store",lambda _:store)
    monkeypatch.setattr(n,"verify_checkout",lambda *_:True)
    monkeypatch.setattr(n.host,"_host_identity",lambda _:"host")
    sid="json-"+"4"*16
    goal=dict(session_id=sid,profile="json-cli-v1",project_id="demo",approval_digest="b"*64,
              expires_at=(n.now()+p.timedelta(hours=48)).isoformat(),owner="Test Owner",routes={},
              controller="a"*40,host="host",proposal={"revisions":{"backlog":"f"*64}})
    assert not n.live(root,goal)
    n.ensure_record(store,n.record_for(goal))
    assert n.live(root,goal)
    assert not n.live(root,dict(goal,project_id="other"))
    n.ensure_record(store,n.record_for(goal,ref=sid+"-stop"))
    assert not n.live(root,goal)
