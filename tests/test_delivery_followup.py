import copy

import pytest

from engine.commissioned_inputs import exact_scope
from engine.delivery_triage import portfolio
from engine.permissions import PermissionDecision
from engine import project_correction as c, project_native as n, project_pilot as p
from tools.testing.commission import registered_preview_case_matrix
from tests.test_project_pilot import observation


def batch():
    good = dict(id="ok", given="abc", when="A", then='{"json":{"count":3}}')
    bad = dict(id="bad", given="", when="B", then='{"error_contains":["empty"]}')
    rows = [dict(id=x["id"], before=x["given"], after=x["given"],
                 exit_code=i, stdout="" if i else '{"count":3}', stderr="empty" if i else "")
            for i,x in enumerate((good,bad))]
    stage = dict(observations=rows,source_sha256="a"*64,execution_id="first")
    return dict(cases=[good,bad],comparison=dict(
        criteria=[dict(id=k,requirement_id="REQ-001",revision_sha256="b"*64) for k in "AB"],
        source_sha256="a"*64,candidate=stage,integration=dict(copy.deepcopy(stage),execution_id="second")))


def run(value, grant=True):
    payload=dict(workspace_id="word-count",input=value)
    scopes=exact_scope(payload,"testing.preview_case_matrix",["evidence.read"])
    return registered_preview_case_matrix(payload,{"_trusted_permission_scopes":scopes,
        "_trusted_permission_check":lambda k,v:PermissionDecision(grant,"allowed" if grant else "denied")})


def test_registered_comparison():
    v=batch()
    assert run(v,False)["status"]=="blocked"
    result=run(v)["result"]
    assert not result["executed"]
    matrix=result["case_matrix"]
    assert matrix["matched"] and len(matrix["checks"])==4 and not matrix["promotion_authorised"]
    assert run({"cases":v["cases"]})["result"]["case_matrix"]==v["cases"][::-1]


@pytest.mark.parametrize("field,value", [("after","modified"),("stdout",'{"count":true}'),
    ("stdout",'{"count":3,"count":3}'),("stdout",'{"count":3.00000000000000001}'),("stderr","unexpected")])
def test_detects_drift(field,value):
    v=batch()
    v["comparison"]["integration"]["observations"][0][field]=value
    assert not run(v)["result"]["case_matrix"]["matched"]


def test_negative_example_and_identity():
    v=batch()
    stage=v["comparison"]["integration"]
    stage["observations"][1]["stdout"]="partial"
    assert not run(v)["result"]["case_matrix"]["matched"]
    for k,val in [("source_sha256","c"*64),("execution_id","first"),("observations",stage["observations"][:1])]:
        bad=copy.deepcopy(v)
        bad["comparison"]["integration"][k]=val
        assert run(bad)["status"]=="blocked"
    v["comparison"]["criteria"].pop()
    assert run(v)["status"]=="blocked"


def test_fair_scoped_order():
    def project(w):
        return dict(manifest={"id":w},backlog=[dict(id=i,status="proposed",
            unverified_dependencies=["x"] if i=="d" else [],priority="P0" if i=="c" else "P1") for i in "abcd"],
            handoffs=[dict(id=i,reviewers=["Mary"],reasons=["criteria_mapping_missing"]) for i in "abcd"])
    rows=portfolio([project("beta"),project("alpha")])
    assert [(r["workspace"],r["id"]) for r in rows[:4]]==[("alpha","c"),("beta","c"),("alpha","a"),("beta","a")]
    assert all(r["position"] is None for r in rows[-2:])
    assert not any(r["dispatch_authorised"] for r in rows)


def test_audit_requires_retained_proof(tmp_path,monkeypatch):
    db=tmp_path/"db"
    db.touch()
    monkeypatch.setattr(n,"shared_state_database",lambda root:db)
    monkeypatch.setattr(n,"private_state_database",lambda path:True)
    monkeypatch.setattr(n,"_folder",lambda root,sid:tmp_path)
    def changed(root,sid,state):
        raise ValueError("previous_origin_changed")
    monkeypatch.setattr(c,"successor",changed)
    with pytest.raises(ValueError,match="previous_origin_changed"):
        c.audit(tmp_path,"x")


def test_bound_resolution():
    suite=n.digest(p.test_plan(extended="boundary"))
    src=dict(fingerprint="a"*64,files=[])
    plan=dict(suite_version="boundary",suite=suite,origin=dict(issues={"contracts":{}},source=dict(fingerprint="b"*64)),
        proposal={"revisions":{}},requirements={"items":[]})
    rows=[]
    for case in p.BOUNDARY:
        row=observation(case)
        for k in ("stdout","stderr"):
            row[k+"_sha256"]=n.sha(row[k].encode())
        row["input_sha256"]=row["input_after_sha256"]=n.sha(case.csv.encode())
        rows.append(row)
    def pair(phase):
        test=dict(execution_id=phase,output=dict(data=dict(source=src,passed=True,total=len(rows),
            sandbox="macos_candidate_isolation",no_egress_probe="passed",test_plan_sha256=suite,
            checks={case.id:"passed" for case in p.BOUNDARY},observations=rows)))
        for row in rows:
            row.pop("input_before",None)
            row.pop("input_after",None)
        return test,dict(execution_id=phase+"-review",source=src["fingerprint"],test_sha256=n.digest(test))
    gate=dict(execution_id="release",output=dict(data=dict(source=src["fingerprint"],commit="sha",
         decision="release_candidate_ready",production_promotion=False)))
    args=(plan,src,*pair("pre"),*pair("post"),gate,2,"sha")
    assert c.resolution(*args)["integration"]=="sha"
    args[5]["test_sha256"]="stale"
    with pytest.raises(ValueError,match="resolution_evidence_changed"):
        c.resolution(*args)


def test_replay_capacity_retains_only_completed_prefix():
    from types import SimpleNamespace
    plan=dict(session_id="sid",limits={"max_provider_invocations":7})
    records={}
    state=SimpleNamespace(get_execution_by_key=records.get)
    assert c.review_capacity(plan,state,1,6)==1
    def done(owner):
        return SimpleNamespace(status="completed",current_step=None,
            task=dict(runtime_skill_owner=owner,runtime_parent_workflow_id=n.FLOW))
    records["sid:r2-candidate_review"]=done("quality")
    assert c.review_capacity(plan,state,1,6)==1
    records["sid:r2-implement"]=done("development")
    assert c.review_capacity(plan,state,1,6)==3
    records["sid:r2-implement"].status="interrupted"
    with pytest.raises(ValueError,match="reconciliation"):
        c.review_capacity(plan,state,1,6)


def test_contract_cache_does_not_share_mutations_or_mask_drift(tmp_path):
    from engine.workflow import _contract_schemas, _check_contract_text
    folder=tmp_path/"contracts"
    folder.mkdir()
    path=folder/"example.json"
    text='{"$id":"urn:example","type":"string"}'
    path.write_text(text)
    _check_contract_text.cache_clear()
    _contract_schemas(tmp_path)["urn:example"]["type"]="boolean"
    assert _contract_schemas(tmp_path)["urn:example"]["type"]=="string"
    assert _check_contract_text.cache_info().hits==1
    path.write_text(text.replace("string","broken"))
    assert _contract_schemas(tmp_path)=={}
    path.write_text(text.replace("string","number"))
    assert _contract_schemas(tmp_path)["urn:example"]["type"]=="number"
    path.unlink()
    assert _contract_schemas(tmp_path)=={}
