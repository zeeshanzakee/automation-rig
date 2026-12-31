"""Visual submissions are advisory only. No live roles, grants, providers or native project changes."""
from base64 import b64encode
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import zlib

import pytest

from engine import visual_brief as visual
from engine.approvals import ApprovalStore
from engine.runtime_paths import shared_state_root


def request():
    return json.loads((visual.ROOT / "docs/visual-brief-example.json").read_bytes())


def pixels(first=b"\x12\x34\x56"):
    return b64encode(zlib.compress(first + b"\x00" * (280 * 64 * 3 - 3))).decode()


def capture():
    data = request()
    c = visual.contract(**data)
    elements = [{**r, "visible": True, "focus_visible": True, "rect": [i*65, 5, 60, 32],
                 "styles": {"color": "#efebdd", "background": "#101918", "font_family": "Inter",
                            "font_size": "16px", "font_weight": "400"}}
                for i, r in enumerate(c["visual"]["elements"])]
    data["source_sha256"] = "a" * 64
    data["observed"] = dict(source_sha256=data["source_sha256"], contract_sha256=visual.digest(c),
                            page_width=280, rgb_zlib=pixels(), elements=elements,
                            environment=dict(width=280, height=64, platform="fixture", browser="test-browser",
                                             version="1", locale="en-AU", motion="reduced", scale=1,
                                             fonts_sha256="b" * 64))
    return data


@pytest.fixture
def reviewed(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve() / "isolated"))
    data = capture()
    choice = visual.evaluate(data)["candidate_review_request"]
    path = shared_state_root(visual.ROOT) / "state/approvals.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    ref = "fixture-golden"
    fixture = {**choice, "approval_kind": "workflow_continuation", "approval_ref": ref,
               "rationale": "disposable exact image", "approved_by": "fixture-owner",
               "created_at": (now - timedelta(seconds=5)).isoformat(),
               "expires_at": (now + timedelta(minutes=5)).isoformat()}
    assert ApprovalStore(path).record(fixture).status == "stored"
    data.update(golden=deepcopy(data["observed"]), approval_ref=ref)
    return data


def test_optional_project_contract_pins_scope_and_profile():
    data = request()
    assert visual.evaluate({"document": data["document"]})["status"] == "not_requested"
    result = visual.evaluate(data)
    assert result == visual.evaluate(data) and result["status"] == "proposed"
    c = result["contract"]
    assert c["brief_sha256"] == visual.digest(data["document"])
    assert c["profile_version"] and c["tokens_version"] and len(c["criterion_ids"]) == 2
    assert result["provider_invocations"] == 0 and not result["dispatch_authorised"]
    data["visual"]["requirement_id"] = "UNRELATED"
    with pytest.raises(ValueError, match="requirement_outside_brief"):
        visual.evaluate(data)


def test_no_approval_or_automatic_rebaseline(monkeypatch):
    data = capture()
    monkeypatch.setattr(visual, "trusted_approval_store", lambda _: None)
    result = visual.evaluate(data)
    assert result["golden_status"] == "missing" and result["status"] == "review_required"
    assert not result["automatic_rebaseline"] and not result["independent_acceptance"]
    data.update(golden=deepcopy(data["observed"]), approval_ref="untrusted")
    assert visual.evaluate(data)["golden_status"] == "unapproved"
    data["golden"]["approved"] = True
    with pytest.raises(ValueError):
        visual.evaluate(data)


def test_reviewed_image_compares_every_pixel_and_preserves_approval(reviewed):
    # A new source is allowed. The exact reviewed baseline and environment remain fixed.
    reviewed["source_sha256"] = reviewed["observed"]["source_sha256"] = "c" * 64
    before = deepcopy(reviewed)
    report = visual.evaluate(reviewed)
    assert report["status"] == "comparison_matched" and report["changed_pixels"] == 0
    assert not report["independent_acceptance"] and reviewed == before
    reviewed["observed"]["rgb_zlib"] = pixels(b"\x11\x34\x56")
    report = visual.evaluate(reviewed)
    assert report["issues"] == ["pixel_difference"] and report["changed_pixels"] == 1
    assert reviewed["golden"] == before["golden"]
    reviewed["golden"]["rgb_zlib"] = reviewed["observed"]["rgb_zlib"]
    report = visual.evaluate(reviewed)
    assert report["golden_status"] == "unapproved" and report["changed_pixels"] is None


def test_environment_drift_and_scope_changed(reviewed):
    reviewed["observed"]["environment"]["version"] = "2"
    report = visual.evaluate(reviewed)
    assert report["golden_status"] == "environment_mismatch" and report["changed_pixels"] is None
    reviewed["document"]["title"] = "Changed"
    with pytest.raises(ValueError, match="capture_contract_mismatch"):
        visual.evaluate(reviewed)
    reviewed["source_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="source_mismatch"):
        visual.evaluate(reviewed)


def test_geometry_colour_semantics_and_keyboard(reviewed):
    observed = reviewed["observed"]
    observed["page_width"] += 20
    first = observed["elements"][0]
    first.update(rect=[55, 7, 22, 20], focus_order=2, name="Changed", focus_visible=False)
    first["styles"]["color"] = first["styles"]["background"]
    observed["elements"][-1]["rect"][0] = 275
    report = visual.evaluate(reviewed)
    assert report["status"] == "differences"
    assert {"accessibility:view", "focus_order:view", "style:view", "geometry:view", "text_contrast:view",
            "focus_missing:view", "target_size:view", "page_overflow", "overflow:reserve"} <= set(report["issues"])
    assert any(i.startswith("overlap:") for i in report["issues"])


def test_palette_pin_and_invalid_pixel_length():
    data = capture()
    data["visual"]["theme"] = "nocturnal"
    data["observed"]["contract_sha256"] = visual.digest(visual.contract(data["document"], data["visual"]))
    assert visual.evaluate(data)["issues"] == []
    data["observed"]["elements"][0]["styles"]["color"] = "#ffffff"
    assert "token_mismatch:view" in visual.evaluate(data)["issues"]
    data["observed"]["rgb_zlib"] = pixels(b"\x00" * 100)
    with pytest.raises(ValueError, match="invalid_pixel_dimensions"):
        visual.evaluate(data)


def test_existing_design_registration_is_optional_and_scoped():
    from engine.workflow import resolve_agent_skill_subset
    agent = json.loads((visual.ROOT / "agents/design.json").read_bytes())
    assert agent["name"] == "Sarratum" and agent["scope"] == "assigned_workspace"
    selected = resolve_agent_skill_subset(agent, visual.ROOT)
    assert selected.status == "resolved"
    skills = {row["id"] for row in selected.skills if row["id"].startswith("design.")}
    assert skills == {"design." + name for name in (
        "assess", "retrieve_patterns", "define_experience", "define_language",
        "compose", "prototype", "manage_assets", "validate")}
    data = request()
    assert visual.evaluate(data)["direction"]["id"] == "existing"
    data["visual"]["theme"] = "luminous"
    result = visual.evaluate(data)
    assert result["direction"]["id"] == "sarratum"
    assert result["handoff"]["status"] == "pending" and not result["independent_acceptance"]
