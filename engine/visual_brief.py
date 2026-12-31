"""Optional visual evidence for explicit project briefs. No model or approval writer."""
from __future__ import annotations

import argparse
from base64 import b64decode
from hashlib import sha256
import json
import re
import sys
import zlib

from jsonschema import Draft202012Validator
from engine.commissioned_inputs import canonical, digest, unique
from engine.project_brief import ROOT, IDENTIFIER, _exact, _text, _no_duplicate_pairs, _revision, plan_brief
from engine.regression import _approved, trusted_approval_store
from engine.publish_preflight import SECRET
from tools.design import commission as design

VERSION = "project-visual-v1"
MAX_BYTES = 36 * 1024 * 1024
ENV = {"platform", "browser", "version", "locale", "fonts_sha256", "width", "height", "scale", "motion"}
ROLES = {"button", "link", "textbox", "heading", "status", "label"}
INTERACTIVE = {"button", "link", "textbox"}
COLOR = re.compile(r"#[0-9a-f]{6}", re.I)


def require(ok, code):
    if not ok:
        raise ValueError(code)


def _positive(value, maximum):
    return type(value) is int and 1 <= value <= maximum


def _identifier(value):
    return _text(value, 80) and IDENTIFIER.fullmatch(value)


def contract(document, visual):
    plan = plan_brief(document)
    require(not plan["issues"], "project_clarification_required")
    _exact(visual, {"version", "audience", "goal", "theme", "screen", "state", "requirement_id", "elements"})
    require(visual["version"] == VERSION and visual["theme"] in ("existing", "nocturnal", "luminous")
            and all(_identifier(visual[k]) for k in ("screen", "state"))
            and all(_text(visual[k], 512) for k in ("audience", "goal"))
            and not SECRET.search(canonical(visual)), "invalid_visual_scope")
    stories = [r for r in plan["stories"] if visual["requirement_id"] in r["requirement_refs"]]
    require(len(stories) == 1, "requirement_outside_brief")
    story = stories[0]
    items = visual["elements"]
    require(isinstance(items, list) and 1 <= len(items) <= 64, "invalid_element_count")
    order = []
    for row in items:
        _exact(row, {"id", "role", "name", "focus_order"})
        require(_identifier(row["id"]) and row["role"] in ROLES and _text(row["name"], 200)
                and type(row["focus_order"]) is int, "invalid_element")
        if row["role"] in INTERACTIVE:
            order.append(row["focus_order"])
        else:
            require(row["focus_order"] == 0, "invalid_static_focus")
    unique(items)
    require(sorted(order) == list(range(1, len(order) + 1)), "invalid_focus_sequence")
    reference = design.retrieve_patterns({"mode": "sarratum"})
    raw = (ROOT / "docs/canvas/design-tokens.json").read_bytes()
    tokens = json.loads(raw, object_pairs_hook=_no_duplicate_pairs)
    theme = visual["theme"]
    if theme == "existing":
        palette = None
    else:
        require(tokens["status"] == "owner_accepted_design_direction", "unreviewed_direction")
        palette = tokens["themes"][theme]
    return {"version": VERSION, "workspace_id": plan["workspace_id"], "brief_sha256": plan["brief_sha256"],
            "story_id": story["id"], "criterion_ids": [c["id"] for c in story["acceptance_trace"]],
            "profile_version": reference["version"], "profile_sha256": digest(reference),
            "tokens_version": tokens["version"], "tokens_sha256": sha256(raw).hexdigest(),
            "palette": palette, "visual": visual, "contrast_minimum": 4.5,
            "target_minimum": 24, "geometry_tolerance": 0, "pixel_tolerance": 0}


def _rgb(value, width, height):
    """Bound output before inflation. Pixel identity uses the actual RGB bytes."""
    require(isinstance(value, str) and 0 < len(value) <= 16_800_000, "pixel_limit")
    size = width * height * 3
    stream = zlib.decompressobj()
    raw = stream.decompress(b64decode(value, validate=True), size + 1)
    require(stream.eof and not stream.unused_data and not stream.unconsumed_tail
            and len(raw) == size, "invalid_pixel_dimensions")
    return raw


def _observation(c, capture):
    _exact(capture, {"contract_sha256", "source_sha256", "environment", "elements", "page_width", "rgb_zlib"})
    require(capture["contract_sha256"] == digest(c), "capture_contract_mismatch")
    _revision(capture["source_sha256"])
    env = capture["environment"]
    _exact(env, ENV)
    width, height = env["width"], env["height"]
    require(_positive(width, 4096) and _positive(height, 4096) and width * height <= 4_000_000
            and type(env["scale"]) is int and env["scale"] == 1 and env["motion"] == "reduced"
            and all(_text(env[k], 128) for k in ("platform", "browser", "version", "locale"))
            and _positive(capture["page_width"], 100000), "unsupported_environment")
    _revision(env["fonts_sha256"])
    rows = capture["elements"]
    require(isinstance(rows, list) and 1 <= len(rows) <= 64, "invalid_observations")
    expected = unique(c["visual"]["elements"])
    actual = unique(rows)
    issues = ["page_overflow"] if capture["page_width"] > width else []
    rects = []
    for row in rows:
        _exact(row, {"id", "rect", "styles", "focus_order", "visible", "role", "name", "focus_visible"})
        k = row["id"]
        require(_identifier(k) and type(row["focus_visible"]) is bool and _text(row["name"], 200)
                and row["role"] in ROLES, "invalid_observation")
        style = row["styles"]
        _exact(style, {"color", "background", "font_family", "font_size", "font_weight"})
        require(all(_text(v, 256) for v in style.values())
                and all(COLOR.fullmatch(style[t]) for t in ("color", "background")), "invalid_style")
        rect = row["rect"]
        require(isinstance(rect, list) and len(rect) == 4 and all(type(v) is int for v in rect), "invalid_rect")
        if not row["visible"]:
            issues.append("hidden:" + k)
        if k in expected and any(row[p] != expected[k][p] for p in ("role", "name", "focus_order")):
            issues.append("accessibility:" + k)
        if row["role"] in INTERACTIVE:
            if not row["focus_visible"]:
                issues.append("focus_missing:" + k)
            if min(rect[2:]) < c["target_minimum"]:
                issues.append("target_size:" + k)
        if design.contrast(style["color"], style["background"]) < c["contrast_minimum"]:
            issues.append("text_contrast:" + k)
        if c["palette"]:
            allowed = {hex_value.lower() for hex_value in c["palette"].values()}
            if any(style[p].lower() not in allowed for p in ("color", "background")):
                issues.append("token_mismatch:" + k)
        rects.append({p: row[p] for p in ("id", "rect", "styles", "focus_order", "visible")})
    issues.extend("missing:" + k for k in sorted(expected.keys()-actual.keys()))
    issues.extend("unexpected:" + k for k in sorted(actual.keys()-expected.keys()))
    checks = {"expected": rects, "observed": rects, "expected_environment": digest(env),
              "observed_environment": digest(env), "width": width, "height": height,
              "tolerance": c["geometry_tolerance"], "allowed_overlaps": [], "pixels": None}
    schema = json.loads((ROOT/"contracts/commission-design-validate-input.v1.schema.json").read_bytes())
    require(Draft202012Validator(schema).is_valid({"workspace_id": c["workspace_id"], "input": checks}),
            "invalid_measurement_contract")
    issues.extend(design.compare_visual(checks)["issues"])
    return checks, _rgb(capture["rgb_zlib"], width, height), issues


def review_request(c, capture):
    resource = {"resource": "visual_golden", "workspace_id": c["workspace_id"], "contract_sha256": digest(c),
                "source_sha256": capture["source_sha256"], "environment_sha256": digest(capture["environment"]),
                "capture_sha256": digest(capture)}
    return {"action": "design.approve_golden", "principal": "design", "resource": resource,
            "fingerprint": digest(resource), "source_fingerprint": resource["source_sha256"],
            "target_fingerprint": resource["capture_sha256"]}


def _endorsed(ref, request):
    if not _text(ref, 200):
        return False
    store = trusted_approval_store(ROOT)
    record = store.lookup(ref) if store else None
    excluded = {"sarratum", "design", "noah", "testing", "development", "idris", "operator_runtime",
                "delivery", "david", "quality", "solomon"}
    return bool(record and _text(record.get("approved_by"), 256)
                and record["approved_by"].casefold() not in excluded
                and _approved(record, action=request["action"], principal=request["principal"],
                                     fingerprint=request["fingerprint"])
                and all(record.get(k) == v for k, v in request.items()))


def evaluate(payload):
    _exact(payload, {"document"}, {"visual", "observed", "source_sha256", "golden", "approval_ref"})
    report = {"status": "not_requested", "provider_invocations": 0, "automatic_rebaseline": False,
              "independent_acceptance": False, "dispatch_authorised": False, "capture_authenticated": False}
    if "visual" not in payload:
        require(len(payload) == 1, "missing_contract")
        plan_brief(payload["document"])
        return report
    c = contract(payload["document"], payload["visual"])
    # Keep the project's existing visual language unless a Sarratum theme was explicitly requested.
    mode = "existing" if c["visual"]["theme"] == "existing" else "sarratum"
    profile = design.retrieve_patterns({"mode": mode})["profile"]
    report.update(status="proposed", contract=c, contract_sha256=digest(c),
                  direction=profile, handoff={"capture": "Noah", "assurance": "Solomon",
                                              "artistic_review": "owner", "status": "pending"})
    if "observed" not in payload:
        require(len(payload) == 2, "missing_observation")
        return report
    obs = payload["observed"]
    require(obs["source_sha256"] == _revision(payload["source_sha256"]), "source_mismatch")
    checks, raw, issues = _observation(c, obs)
    report.update(source_sha256=obs["source_sha256"], observation_sha256=digest(obs),
                  rgb_sha256=sha256(raw).hexdigest(), issues=issues, changed_pixels=None,
                  status="review_required", golden_status="missing")
    if not issues:
        report["candidate_review_request"] = review_request(c, obs)
    golden = payload.get("golden")
    if golden is not None:
        reference, rgb, faults = _observation(c, golden)
        if faults:
            report["golden_status"] = "invalid"
        elif obs["environment"] != golden["environment"]:
            report["golden_status"] = "environment_mismatch"
        elif not _endorsed(payload.get("approval_ref"), review_request(c, golden)):
            report["golden_status"] = "unapproved"
        else:
            checks["expected"] = reference["expected"]
            issues.extend(design.compare_visual(checks)["issues"])
            changed = 0 if rgb == raw else sum(raw[i:i+3] != rgb[i:i+3] for i in range(0, len(raw), 3))
            report.update(golden_status="reviewed", golden_sha256=digest(golden), changed_pixels=changed,
                          status="comparison_matched")
            if changed:
                issues.append("pixel_difference")
    if issues:
        report.update(issues=sorted(set(issues)), status="differences")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        require(len(data) <= MAX_BYTES, "request_too_large")
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_pairs)
        result = evaluate(payload)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OSError, RuntimeError, zlib.error) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch("[a-z_]+", str(exc)) else "invalid_visual_request"
        result = {"status": "blocked", "reason_code": code}
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["status"] in {"not_requested", "proposed", "comparison_matched"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
