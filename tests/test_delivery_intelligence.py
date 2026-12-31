from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from engine.delivery_intelligence import project, safe_json
from engine.monitor import create_app
from engine.web_controller import canonical_digest, run_action

ROOT=Path(__file__).resolve().parents[1]

class TestDeliveryIntelligencePortable:
    @pytest.fixture(autouse=True)
    def setup(self,tmp_path,monkeypatch):
        self.root=tmp_path/"repo"
        monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR",str(tmp_path/"state"))
        for name,folder in [("rig-build","rig-build"),("alpha","projects/alpha")]:
            path=self.root/folder
            (path/"requirements").mkdir(parents=True)
            (path/"delivery").mkdir()
            (path/"monitoring/frontend").mkdir(parents=True)
            (path/"monitoring/frontend/index.html").write_text("custom "+name)
            (path/"project.json").write_text(json.dumps({"id":name,"name":name,"type":"rig_development" if name=="rig-build" else "project","port":9001 if name=="rig-build" else 9002}))
            (path/"backlog.json").write_text(json.dumps({"items":[{"id":"P","title":"Parent","status":"active","subtasks":[{"id":"P.1","title":"Verified","status":"verified","parent_id":"P","evidence_ref":"private-path"},{"id":"P.2","title":"Pending","status":"proposed","parent_id":"P","dependencies":["missing"],"requirement_refs":["REQ-1"]}]}]}))
            (path/"delivery/milestones.json").write_text(json.dumps({"items":[{"id":"MS-1","title":"Milestone","status":"planned","backlog_refs":["P.1","P.2","missing"]}]}))
            (path/"requirements/functional.json").write_text(json.dumps({"items":[{"id":"REQ-1","title":"Requirement","status":"approved","approval_ref":"fixture-approval","backlog_refs":["P.2"]}]}))
        self.client=TestClient(create_app(self.root))

    def test_leaf_denominator_and_dependency_status(self):
        p=self.client.get("/api/intelligence?workspace=alpha").json()["projects"][0]
        assert p["kpi"]["leaf_tasks"]==2 and p["kpi"]["declared_verified"]==1
        assert p["kpi"]["blocked_dependencies"]==1
        assert p["backlog"][0]["evidence_ref"] is True
        assert "private-path" not in json.dumps(p)

    def test_milestone_unresolved_is_not_counted_as_verified(self):
        m=self.client.get("/api/intelligence?workspace=alpha").json()["projects"][0]["milestones"][0]
        assert m["verified_leaves"]==1 and m["linked_leaves"]==2 and m["unresolved_refs"]==["missing"]

    def test_scope_cannot_select_other_workspace_or_read_central(self):
        c=TestClient(create_app(self.root,scope="alpha"))
        result=c.get("/api/intelligence").json()
        assert [p["manifest"]["id"] for p in result["projects"]]==["alpha"]
        assert "sessions" not in result and "knowledge" not in result and "agents" not in result
        assert c.get("/api/intelligence?workspace=rig-build").status_code==404
        assert c.get("/api/observability").status_code==404
        assert c.get("/api/control/config").status_code==404

    def test_central_filter_excludes_owner_and_telemetry(self):
        result=self.client.get("/api/intelligence?workspace=alpha").json()
        assert not {"sessions","agents","package_history","approvals","events","priority_audit","knowledge","platform"}.intersection(result)
        assert [p["manifest"]["id"] for p in result["projects"]]==["alpha"]

    def test_canvas_assets_and_rollback(self):
        assert 'id="living"' in self.client.get("/intelligence").text
        assert 'id="living"' not in self.client.get("/intelligence?classic=1").text
        for module in ("dashboard","adapter","core","charts","render-charts","art"):
            response=self.client.get("/assets/canvas/"+module+".mjs")
            assert response.status_code==200
            assert response.headers["content-type"].startswith("text/javascript")
        assert self.client.get("/assets/canvas/examples/approved-review.html").status_code==404
        assert self.client.post("/api/control/native-diagnose",json={"session_id":"example"}).status_code==403

    def test_invalid_backlog_not_zero_certification(self):
        (self.root/"projects/alpha/backlog.json").write_text("{}")
        r=project(self.root,"alpha")["projects"][0]
        assert not r["kpi"]["available"] and r["warnings"]

    def test_custom_home_preserved_and_upgrade_opt_in(self):
        c=TestClient(create_app(self.root,scope="alpha"))
        assert c.get("/").text=="custom alpha"
        assert "Delivery Intelligence" in c.get("/intelligence").text
        assert "frame-ancestors 'none'" in c.get("/intelligence").headers["content-security-policy"]

    def test_assets_exact_allowlist_and_all_font_hashes(self):
        base=ROOT/"monitoring/frontend/sarratum"
        for line in (base/"MANIFEST.sha256").read_text().splitlines():
            digest,name=line.split(maxsplit=1)
            assert hashlib.sha256((base/name).read_bytes()).hexdigest()==digest
        assert self.client.get("/assets/observatory.js").status_code==200
        assert self.client.get("/assets/sarratum/fonts/Ratio.woff2").content[:4]==b"wOF2"
        assert self.client.get("/assets/sarratum/examples/approved-review.html").status_code==404
        assert self.client.get("/assets/../engine/monitor.py").status_code==404

    def test_default_controls_disabled_and_scoped_never_enabled(self):
        assert self.client.get("/api/control/config").json()["enabled"] is False
        assert self.client.post("/api/control/cancel",json={"session_id":"s"}).status_code==403
        with pytest.raises(ValueError):create_app(self.root,scope="alpha",control_token="secret")

    def test_auth_origin_and_host_are_required(self):
        c=TestClient(create_app(self.root,control_token="secret"),base_url="http://127.0.0.1:9000",client=("127.0.0.1",1234))
        url="/api/control/status"
        headers={"Origin":"http://127.0.0.1:9000","Authorization":"Bearer secret"}
        for wrong in [{"Origin":"http://evil.test"},{"Authorization":"Bearer wrong"},{"Host":"evil.test"}]:
            assert c.post(url,json={"session_id":"s"},headers={**headers,**wrong}).status_code==403
        with patch("engine.operator_session.session_status",return_value={"status":"not_found"}) as native:
            assert c.post(url,json={"session_id":"s"},headers=headers).json()=={"status":"not_found"}
            native.assert_called_once_with("s",self.root)

    def test_no_arbitrary_operation_or_path(self):
        with pytest.raises(ValueError):run_action(self.root,"run-goal",{"session_id":"../private","digest":"a"*64})
        with pytest.raises(ValueError):run_action(self.root,"shell",{"session_id":"s"})
        with pytest.raises(ValueError):run_action(self.root,"cancel",{"session_id":"s","command":"git push"})

    def test_submit_revalidates_exact_preview_no_provider_configuration(self):
        req={"request_id":"r","workspace_id":"alpha"}
        with patch("engine.adam_intake.preview_adam_request",return_value={"status":"preview"}) as preview, patch("engine.adam_intake.submit_adam_request",return_value={"status":"blocked","reason_code":"no_grant"}) as submit:
            result=run_action(self.root,"preview-request",{"request":req})
            with pytest.raises(ValueError):run_action(self.root,"submit-request",{"request":req,"digest":"bad"})
            submit.assert_not_called()
            assert run_action(self.root,"submit-request",{"request":req,"digest":result["digest"]})["status"]=="blocked"
            submit.assert_called_once_with(req,repo_root=self.root)
            assert preview.call_count==3

    def test_pause_cancel_use_native_permission_path(self):
        with patch("engine.operator_session.control_session",return_value={"status":"blocked","reason_code":"permission_denied"}) as native:
            assert run_action(self.root,"pause",{"session_id":"s"})["status"]=="blocked"
            native.assert_called_once_with("s","pause",self.root)

    def test_body_limit_and_content_type(self):
        c=TestClient(create_app(self.root,control_token="secret"),base_url="http://127.0.0.1:9000",client=("127.0.0.1",1234))
        h={"Origin":"http://127.0.0.1:9000","Authorization":"Bearer secret"}
        assert c.post("/api/control/status",content="x",headers=h).status_code==415
        assert c.post("/api/control/status",json={"session_id":"x"*70000},headers=h).status_code==413

    def test_normative_standard_and_token_identity(self):
        from tools.design.commission import retrieve_patterns
        result=retrieve_patterns({"mode":"sarratum"})
        ref=result["profile"]["reference"]
        assert ref["version"]=="1.0"
        assert hashlib.sha256((ROOT/ref["standard"]).read_bytes()).hexdigest()=="6d1b7928c283d2a2fb1c2d55967ece8c7e617a52e81165b8b8e9fe494504ce4c"==ref["standard_sha256"]
        assert hashlib.sha256((ROOT/ref["starter_tokens"]).read_bytes()).hexdigest()=="5e979203d52671876829b1c3894a4e2efc1d488b29a24536221273734d81e3b5"==ref["starter_tokens_sha256"]
        assert (ROOT/ref["standard"]).stat().st_size>35000

    def test_all_nine_normative_dna_pairs_and_seven_layers(self):
        from tools.design.commission import retrieve_patterns
        profile=retrieve_patterns({"mode":"sarratum"})["profile"]
        expected={"classical_futuristic":[25,75],"minimal_intricate":[42,58],"analytical_emotional":[52,48],"geometric_organic":[40,60],"restrained_dramatic":[35,65],"flat_sculptural":[15,85],"static_interactive":[15,85],"monochromatic_colourful":[65,35],"conventional_experimental":[15,85]}
        assert profile["creative_dna"]==expected
        tokens=json.loads((ROOT/profile["reference"]["starter_tokens"]).read_text())
        assert list(map(list,(x.values() for x in tokens["dna"].values())))==list(expected.values())
        assert tokens["compositionLayers"]==["foundation","atmosphere","environment","protagonist","narrative","interface","finishing"]

    def test_role_registration_is_not_runtime_authority(self):
        from engine.delivery_intelligence import catalogue
        row=next(a for a in catalogue(ROOT)["agents"] if a["id"]=="design")
        assert row["manifest_status"]=="active"
        assert "status" not in row and row["runtime_authorisation"]=="not evaluated by dashboard"
        assert "pending RIG-0005.39" in row["operational_acceptance"]
        assert "no quality or architecture authority" in row["role"]

    def test_invalid_and_empty_backlog_are_distinct(self):
        path=self.root/"projects/alpha/backlog.json"
        path.write_text("{}")
        p=project(self.root,"alpha")["projects"][0]
        assert p["kpi"]["leaf_tasks"] is None and p["kpi"]["declared_verified"] is None
        assert p["kpi"]["blocked_dependencies"] is None and p["backlog_source"]["canonical_json_sha256"] is None
        assert p["milestones"][0]["linked_leaves"] is None
        path.write_text('{"items":[]}')
        p=project(self.root,"alpha")["projects"][0]
        assert p["kpi"]["available"] and p["kpi"]["leaf_tasks"]==0
        assert p["backlog_source"]["canonical_json_sha256"] is not None

    def test_duplicate_delivery_references_do_not_double_count(self):
        p=self.root/"projects/alpha/delivery/milestones.json"
        d=json.loads(p.read_text());d["items"][0]["backlog_refs"]=["P.1","P.1","P.2","missing","missing"];p.write_text(json.dumps(d))
        m=project(self.root,"alpha")["projects"][0]["milestones"][0]
        assert m["linked_leaves"]==2 and m["verified_leaves"]==1 and m["unresolved_refs"]==["missing"]

    def test_requirements_source_and_backlog_digest_not_fresh_acceptance(self):
        p=project(self.root,"alpha")["projects"][0]
        assert p["requirements_available"] and p["backlog_source"]["path"]=="backlog.json"
        assert "not revalidated" in p["backlog_source"]["freshness"]
        (self.root/"projects/alpha/requirements/functional.json").unlink()
        assert not project(self.root,"alpha")["projects"][0]["requirements_available"]

    def test_same_shell_two_modes_and_themes(self):
        html=self.client.get("/intelligence").text
        for name in ["Contemplative","Engineering Inspector","Nocturnal","Luminous","source-summary","connection"]:
            assert name in html
        for path in ("rig-build/monitoring/frontend/index.html","templates/monitoring/base/frontend/index.html"):
            assert (ROOT/path).read_text()==(ROOT/"monitoring/frontend/index.html").read_text()
        assert self.client.get("/assets/sarratum/sarratum-fonts.css").status_code==200
        assert self.client.get("/assets/sarratum/fonts/Regalia-Calligraphique.woff2").content[:4]==b"wOF2"

    def test_visual_contract_candidate_only_and_palette_normal_text(self):
        from tools.design.commission import contrast
        base=ROOT/"templates/design/sarratum"
        c=json.loads((base/"observatory.visual-contract.json").read_text())
        tokens=json.loads((base/"sarratum.tokens.json").read_text())
        assert len(c["required_fonts"])==9 and c["pixel_baseline"]=={"status":"pending_independent_approval","auto_update":False}
        assert len(c["required_viewports"])==4 and c["reduced_motion"]=="reduce"
        assert c["modes"]==["contemplative","inspector"]
        for theme in c["themes"]:
            roles=tokens["colour"][theme]
            for surface in ("canvas","surface","raised"):
                for fg in ("text","textSecondary","accentText","successText","warningText","errorText","infoText"):
                    assert contrast(roles[fg],roles[surface])>=4.5,(theme,fg,surface)
                assert contrast(roles["borderFunctional"],roles[surface])>=3,(theme,surface)


def test_unresolved_conflicts_and_clean_merge_are_separate_from_verification(tmp_path):
    import subprocess
    from engine.delivery_intelligence import git_status

    def git(*args, ok=True):
        return subprocess.run(["git", "-c", "user.email=local@example.invalid", "-c", "user.name=test",
                               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=tmp_path, check=ok, capture_output=True)
    git("init", "-b", "main")
    path = tmp_path / "tracked.txt"
    for text in ("base", "other", "main"):
        if text != "base":
            git("checkout", "-b", "other") if text == "other" else git("checkout", "main")
        path.write_text(text + "\n")
        git("add", "tracked.txt")
        git("commit", "-m", text)
    assert git("merge", "other", ok=False).returncode
    report = git_status(tmp_path, tmp_path)
    assert report["conflicts"] == 1 and report["verification"] == "unresolved_conflict"
    path.write_text("resolved\n")
    git("add", "tracked.txt")
    assert git_status(tmp_path, tmp_path)["verification"] == "working_tree_changed"
    git("commit", "-m", "resolved")
    report = git_status(tmp_path, tmp_path)
    assert report["conflicts"] == 0 and report["verification"] == "independent_evidence_required"
