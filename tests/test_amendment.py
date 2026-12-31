"""RIG-0004.44 and RIG-0005.35. Check proposed changes without writing canonical state."""
from copy import deepcopy
from io import BytesIO, TextIOWrapper
import json
import sys

import pytest
from engine import project_brief as brief

pytestmark = pytest.mark.unit


@pytest.fixture
def original():
    return json.loads((brief.ROOT / "docs/project-brief-example.json").read_text())


def test_change_maps_obligations_and_downstream_dependants(original):
    candidate = deepcopy(original)
    case = candidate["outcomes"][0]["checks"][0]
    case.update(test="Read the unique rows manually", mode="manual")
    report = brief.amendment(original, candidate, brief.digest(original))
    assert report["direct"] == ["REQ-001"] and report["downstream"] == ["REQ-003"]
    assert report["reassess"] == ["PRJ-001.2", "PRJ-001.3"]
    assert report["changed_fields"] == {"REQ-001": ["checks"]}
    change, = report["acceptance_changes"]["REQ-001"]
    assert change["before"]["mode"] == "automated"
    assert change["after"]["mode"] == "manual" and change["after"]["evidence"] == "pending"
    assert not report["dispatch_authorised"] and not report["approvals_carried_forward"]
    assert not report["provider_invocations"]


def test_removal_and_rekey_keep_old_obligations_visible(original):
    candidate = deepcopy(original)
    del candidate["outcomes"][1]
    del candidate["interfaces"][1]
    candidate["outcomes"][1]["depends_on"].remove("evidence")
    report = brief.amendment(original, candidate, brief.digest(original))
    assert report["interfaces"]["removed"] == ["check-receipt"]
    assert report["outcomes"]["removed"] == ["REQ-002"]
    assert report["story_mapping"]["REQ-001"] == {"before": "PRJ-001.2", "after": "PRJ-001.1"}
    assert report["story_mapping"]["REQ-002"]["after"] is None
    assert all(row["after"] is None for row in report["acceptance_changes"]["REQ-002"])
    reverse = brief.amendment(candidate, original, report["proposed_sha256"])
    assert reverse["outcomes"]["added"] == ["REQ-002"]
    assert reverse["direct"] == ["REQ-002", "REQ-003"]


def test_changed_contract_and_global_constraints(original):
    candidate = deepcopy(original)
    candidate["interfaces"][1]["contract"]["required"].remove("receipt")
    report = brief.amendment(original, candidate, brief.digest(original))
    assert report["interfaces"]["modified"] == ["check-receipt"]
    assert report["direct"] == ["REQ-002", "REQ-003"]
    candidate["capacity"] = 1
    report = brief.amendment(original, candidate, brief.digest(original))
    assert report["changed_settings"] == ["capacity"] and len(report["direct"]) == 3
    assert len(report["previous_waves"]) == 2 and len(report["waves"]) == 3


def test_dependency_closure_is_transitive(original):
    # Change the dependency graph to inventory -> evidence -> report.
    original["outcomes"][2]["depends_on"] = ["evidence"]
    original["outcomes"][1]["depends_on"] = ["inventory"]
    original["interfaces"][0]["consumer"] = "evidence"
    candidate = deepcopy(original)
    candidate["outcomes"][0]["description"] += " Log counts."
    report = brief.amendment(original, candidate, brief.digest(original))
    assert report["downstream"] == ["REQ-002", "REQ-003"]
    assert report["changed"] and report["acceptance_changes"] == {}


def test_amendment_requires_exact_prior_scope_and_clarifies_before_replanning(original):
    candidate = deepcopy(original)
    with pytest.raises(ValueError, match="stale_original_brief"):
        brief.amendment(original, candidate, "0" * 64)
    candidate["workspace_id"] = "different"
    with pytest.raises(ValueError, match="amendment_workspace_changed"):
        brief.amendment(original, candidate, brief.digest(original))
    candidate["workspace_id"] = original["workspace_id"]
    candidate["outcomes"][1]["checks"].pop()
    result = brief.amendment(original, candidate, brief.digest(original))
    assert result["status"] == "needs_clarification" and result["issues"] and "waves" not in result
    with pytest.raises(ValueError, match="unresolved_original_brief"):
        brief.amendment(candidate, original, brief.digest(candidate))


def test_amend_cli_is_projection_only(original, monkeypatch, capsys):
    doc = dict(original=original, proposed=original, expected_digest=brief.digest(original))
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(json.dumps(doc).encode())))
    assert brief.main(["amend"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] is False
    assert brief.main(["amend", "--submit", brief.digest(original)]) == 2
    assert json.loads(capsys.readouterr().out)["reason_code"] == "projection_only"
