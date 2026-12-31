"""The engineering snapshot can neither waive criteria nor replace the native lifecycle."""
import json
import pytest
from fastapi.testclient import TestClient
from engine import commissioning_review as review, delivery_intelligence as di, dispatch, monitor

pytestmark=pytest.mark.unit
ROOT=review.ROOT


def document():
    return json.loads((ROOT/"rig-build/backlog.json").read_bytes())


def test_live_catalogue_and_exact_vocabulary(monkeypatch):
    monkeypatch.setattr(dispatch,"dispatch_tool",lambda *a,**kw:pytest.fail("unexpected dispatch"))
    result=review.catalogue_review()
    assert result["status"]=="checked",result["violations"]
    assert not result["operational_acceptance"] and not result["automatic_activation"]
    assert result["original_count"]==67 and result["live_count"]==79
    for family in result["families"]:
        assert all(all(t["checks"].values()) and t["runtime_authority"]=="unevaluated" for t in family["tools"])
    assert any(t["enabled_roles"] for f in result["families"] for t in f["tools"])
    original=review.trust._audit
    def drift(root):
        evidence=original(root)
        evidence["families"][0]["tools"][0]["sha256"]="0"*64
        return evidence
    monkeypatch.setattr(review.trust,"_audit",drift)
    assert review.catalogue_review()["status"]=="blocked"


def test_exact_scope_criteria_and_drift():
    doc=document()
    snapshot=review.matrix(doc)
    assert (snapshot["stories"],snapshot["criteria"])==(98,430)
    assert not snapshot["independent_verdict"] and snapshot["coverage"]["external"]==15
    assert len({(r["story"],r["ordinal"]) for r in snapshot["records"]})==430
    for row in snapshot["records"]:
        for ref in row["tests"]:
            assert (ROOT/ref.split("::")[0]).is_file(),ref
    first=next(item for item in review.flatten_items(doc) if "commissioning_reconciliation" in item)
    first["acceptance_criteria"][0]+=" changed"
    with pytest.raises(ValueError,match="criterion_drift"):
        review.matrix(doc)
    del first["commissioning_reconciliation"]
    with pytest.raises(ValueError,match="scope_changed"):
        review.matrix(doc)


def test_central_projection_has_no_private_review_details(tmp_path,monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(tmp_path.resolve()/"state"))
    central=di.project(ROOT,None)
    rows=central["criterion_review"]["rows"]
    assert len(rows)==430 and "remaining" not in str(rows) and "candidate_refs" not in str(central)
    assert any(t["required_permissions"] for t in central["tools"])
    for data in (di.project(ROOT,"rig-build"),di.project(ROOT,None,"rig-build")):
        assert "criterion_review" not in data
        assert all("token" not in str(p["measures"]) and p["measures"] for p in data["projects"])


def test_loopback_owner_only_plan_usage_and_status(tmp_path,monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(tmp_path.resolve()/"state"))
    host="http://127.0.0.1:9000"
    client=TestClient(monitor.create_app(ROOT,control_token="sample"),base_url=host,client=("127.0.0.1",1234))
    brief=json.loads((ROOT/"docs/project-brief-example.json").read_bytes())
    for name,body in (("brief-plan",dict(brief=brief)),("story-usage",dict(story="RIG-0020.5")),
                      ("native-progress",dict(session_id="owner_3"))):
        path="/api/control/"+name
        assert client.post(path,json=body).status_code==403
        res=client.post(path,json=body,headers={"authorization":"Bearer sample","origin":host})
        assert res.status_code==200 and res.headers["cache-control"]=="no-store",res.text
        if name=="brief-plan":
            assert len(res.json()["stories"])==3 and len(res.json()["waves"])==2
    scoped=TestClient(monitor.create_app(ROOT,scope="rig-build"))
    assert scoped.post("/api/control/brief-plan",json=dict(brief=brief)).status_code==404


def test_review_console_does_not_grant_control(tmp_path,monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(tmp_path.resolve()/"state"))
    host="http://127.0.0.1:9134"
    app=monitor.create_app(ROOT,port=9134,control_token="test",review_only=True,enforce_loopback=True)
    client=TestClient(app,base_url=host,client=("127.0.0.1",3030))
    config=client.get("/api/control/config").json()
    assert config["review_only"] and set(config["operations"])=={"native-progress","brief-plan","story-usage","vector-health"}
    headers={"authorization":"Bearer test","origin":host}
    for name in ("local-apply","chat-stream","approve-goal","submit-request","cancel","run-goal"):
        assert client.post("/api/control/"+name,headers=headers,json={}).status_code==403
    post="/api/control/brief-plan"
    brief=(ROOT/"docs/project-brief-example.json").read_text()
    assert client.post(post,headers=headers,json={"brief_text":brief}).json()["dispatch_authorised"] is False
    assert client.post(post,headers=headers,json={"brief_text":'{"version":1,'+brief[1:]}).status_code==409


def test_trace_does_not_convert_unmapped_cases_to_pass(tmp_path):
    collection=tmp_path/"nodes.json"
    report=tmp_path/"junit.xml"
    node="tests/test_knowledge.py::test_unchanged_corrupt_document_fails_without_embedding"
    collection.write_text(json.dumps([node]))
    result=review.trace(ROOT,collection)
    assert result["case_counts"]["no_node"]>0 and result["unresolved_stories"]>0 and result["junit"] is None
    report.write_text('<testsuite tests="1"><testcase classname="tests.test_knowledge" name="test_other"/></testsuite>')
    with pytest.raises(ValueError):
        review.trace(ROOT,collection,report)
    report.write_text(report.read_text().replace("test_other",node.split("::")[1]))
    checked=review.trace(ROOT,collection,report)
    assert checked["authority"]=="none" and checked["junit"]["count"]==1
    assert checked["case_counts"]["not_collected"]>0


def test_permission_uncertainty_blocks_every_family_without_authority(monkeypatch):
    import copy
    baseline = review.trust._audit(ROOT)
    original = review.probe
    for incorrect in (["unrecognised.for.review"], ["filesystem.read", "filesystem.read"]):
        changed = copy.deepcopy(baseline)
        bad = set()
        for family in changed["families"]:
            row = family["tools"][0]
            bad.add(row["id"])
            row["permissions" if row["status"] == "active" else "historical_permissions"] = incorrect
        def check(manifest, action):
            assert manifest["id"] not in bad
            return original(manifest, action)
        monkeypatch.setattr(review, "probe", check)
        monkeypatch.setattr(review.trust, "_audit", lambda root: changed)
        result = review.catalogue_review()
        assert len(bad) == 11 and result["status"] == "blocked"
        assert not result["automatic_activation"] and not result["operational_acceptance"]
        for family in result["families"]:
            row = family["tools"][0]
            assert row["disposition"] == "unresolved_permission"
            assert not row["checks"]["mapping_known"] and not row["checks"]["policy_probes"]
            assert row["runtime_authority"] == "unevaluated"


def test_repaired_links_are_reciprocal_and_open_cases_remain_distinct(tmp_path):
    collection = tmp_path / "nodes.json"
    node = "tests/test_commissioning_review.py::test_live_catalogue_and_exact_vocabulary"
    collection.write_text(json.dumps([node]))
    rows = {row["story"]:row for row in review.trace(ROOT, collection)["records"]}
    for i in range(7, 12):
        assert not rows["RIG-0024."+str(i)]["issues"]
    assert rows["RIG-0001.22"]["cases"][0]["state"] == "collected_only"
    assert rows["RIG-0001.22"]["cases"][2]["state"] == "collected_only"
    assert "ambiguous_or_missing_specification" in rows["RIG-0008.10"]["issues"]
    assert "no_specification_reference" in rows["RIG-0005.36"]["issues"]
    for sid in ("RIG-0007.7","RIG-0007.8"):
        assert not rows[sid]["issues"]
        assert all(c["id"] == f"TST-{sid}-{c['ordinal']:02}" and c["state"] == "not_collected"
                   for c in rows[sid]["cases"])
        assert len(rows[sid]["cases"]) == 2


def test_ten_agent_owner_revision_and_history():
    from engine.conversation import ROLES
    from engine.observability import _AGENTS
    roles = {name: value[0] for name, value in ROLES.items()}
    assert len(roles) == len(set(roles.values())) == 10
    assert {name.lower() for name in roles} == _AGENTS
    agents = {a["id"]:a for p in (ROOT/"agents").glob("*.json") for a in [json.loads(p.read_bytes())]}
    assert set(roles.values()) == {k for k,a in agents.items() if a["status"]=="active"}
    for role in roles.values():
        a = agents[role]
        active = set(a["active_skills"])
        assert {"common.read_artefact","common.compare_artefacts","common.validate_contract",
                "common.retrieve_context","common.retrieve_knowledge"} <= active <= set(a["skills"])
        assert "common.persist_artefact" not in active
        if role != "intake":
            assert "common.consult" in active
    db={v["id"]:v for v in review.flatten_items(document())}
    for sid,n in (("RIG-0005.24",6),("RIG-0005.25",5)):
        task=db[sid]
        changes=task["commissioning_reconciliation"]["criterion_history"]
        old=task["acceptance_criteria"][:]
        assert changes[0]["disposition"]=="superseded" and changes[0]["ordinal"]==n
        old[n-1]=changes[0]["previous"]
        assert review.fingerprint(old)==changes[0]["previous_digest"]
        for filename,field in (("acceptance_criteria","criteria"), ("test_specifications","cases")):
            rows=json.loads((ROOT/"rig-build/requirements"/(filename+".json")).read_bytes())["items"]
            value,=[v[field][n-1] for v in rows if v["backlog_ref"]==sid]
            assert task["acceptance_criteria"][n-1]==(value if field=="criteria" else value["expected"])


def test_supporting_evidence_cannot_promote_a_case(tmp_path):
    collection = tmp_path / "collection.json"
    collection.write_text(json.dumps(["tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access"]))
    report = review.trace(ROOT, collection)
    matcher = next(r for r in report["records"] if r["story"] == "RIG-0001.44")
    assert matcher["cases"][0]["state"] == "collected_only"
    related = matcher["cases"][1]
    assert related["state"] == "no_node" and set(related["supporting"].values()) == {"collected_only"}
    assert report["authority"] == "none"
