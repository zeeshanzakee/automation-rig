import json
from pathlib import Path
import shutil

import pytest
from jsonschema import Draft202012Validator

from engine.intake import classify_request, resolve_request_target
from tools.request.parse import run as parse_request
from tools.request.classify import run as classify_tool_request
from tools.request.check_completeness import run as check_completeness
from tools.workspace.resolve import run as resolve_workspace
from engine.permissions import PermissionDecision
from engine.permissions import evaluate_permission
from engine.grants import load_grant_store
from engine.registry import ROOT
from engine.state import ExecutionStateStore
import engine.dispatch as dispatch_module
import engine.workflow as workflow_module
from engine.workflow import execute_registered_skill


def _request(**overrides):
    value = {"request_id": "request-1", "intent": "rig_build", "workspace_id": "rig-build"}
    value.update(overrides)
    return value


def test_rig_build_for_rig_build_workspace_is_accepted():
    result = classify_request(_request())

    assert result == {
        "request_id": "request-1", "status": "accepted", "intent": "rig_build",
        "workspace_id": "rig-build", "issues": [],
    }


def test_missing_workspace_is_rejected():
    request = _request()
    del request["workspace_id"]

    result = classify_request(request)

    assert result["status"] == "rejected"
    assert result["issues"][0]["code"] == "missing_workspace"


def test_unknown_intent_is_rejected():
    result = classify_request(_request(intent="invented"))

    assert result["status"] == "rejected"
    assert result["issues"][0]["code"] == "unknown_intent"


def test_ambiguous_natural_language_needs_clarification_without_invented_intent():
    result = classify_request("Please build the thing we discussed")

    assert result["status"] == "needs_clarification"
    assert result["intent"] is None
    assert result["issues"][0]["code"] == "structured_request_required"


def test_unknown_fields_and_supported_intents_are_schema_controlled():
    assert classify_request(_request(extra="value"))["issues"][0]["code"] == "unknown_property"
    for intent in ("new_project", "enhancement", "defect", "rig_build", "rig_defect", "requirements_update", "backlog_update", "assessment", "maintenance"):
        assert classify_request(_request(intent=intent))["status"] == "accepted"


def test_request_and_response_schemas_are_valid():
    schema_path = Path(__file__).resolve().parents[1] / "contracts/request.v1.schema.json"
    schema = json.loads(schema_path.read_text())
    Draft202012Validator.check_schema(schema)
    assert classify_request(_request(backlog_id="RIG-0001.3"))["backlog_id"] == "RIG-0001.3"


def test_rig_build_resolves_exact_workspace_id():
    result = resolve_request_target(_request(), [{"id": "rig-build", "name": "Rig Build", "type": "rig"}])

    assert result["status"] == "resolved"
    assert result["workspace_id"] == "rig-build"
    assert result["route"] == "rig_build"


def test_duplicate_workspace_name_is_ambiguous():
    records = [
        {"id": "project-a", "name": "Atlas", "type": "project"},
        {"id": "project-b", "name": "Atlas", "type": "project"},
    ]
    result = resolve_request_target(_request(workspace_id="Atlas"), records)

    assert result["status"] == "ambiguous"
    assert result["route"] is None


def test_unknown_workspace_is_not_found():
    result = resolve_request_target(_request(workspace_id="missing"), [{"id": "rig-build", "name": "Rig Build", "type": "rig"}])

    assert result["status"] == "not_found"
    assert result["issues"][0]["code"] == "workspace_not_found"


def test_existing_defect_resolves_to_defect_workflow_only():
    result = resolve_request_target(
        _request(intent="defect", workspace_id="workspace-a", backlog_id="BUG-123"),
        [{"id": "workspace-a", "name": "Project A", "type": "project"}],
    )

    assert result["status"] == "resolved"
    assert result["route"] == "defect_workflow"
    assert result["backlog_id"] == "BUG-123"


def test_request_parse_accepts_object_and_json_string():
    request = _request(backlog_id="RIG-0001.3", constraints={"priority": "P0"})
    object_result = parse_request({"request": request}, {})
    string_result = parse_request({"request": json.dumps(request)}, {})

    assert object_result == {"status": "parsed", "request": request, "issues": [], "error": None}
    assert string_result == object_result


def test_request_parse_rejects_invalid_json_and_unknown_field():
    invalid_json = parse_request({"request": "{bad json"}, {})
    unknown_field = parse_request({"request": _request(unexpected="x")}, {})
    valid_json_scalar = parse_request({"request": "\"just text\""}, {})

    assert invalid_json["status"] == "rejected"
    assert invalid_json["issues"] == [{"code": "invalid_json", "path": "request"}]
    assert unknown_field["status"] == "rejected"
    assert unknown_field["issues"][0]["code"] == "unknown_property"
    assert valid_json_scalar["status"] == "rejected"
    assert valid_json_scalar["issues"][0]["code"] == "invalid_request_type"


@pytest.mark.parametrize(
    ("intent", "route_id"),
    [("rig_build", "improve_rig"), ("defect", "fix_defect")],
)
def test_request_classifier_maps_only_to_registered_workflow_ids(intent, route_id):
    result = classify_tool_request({"request": _request(intent=intent)}, {})

    assert result == {"status": "routed", "route_id": route_id, "issues": [], "error": None}


@pytest.mark.parametrize("intent", ["invented", "requirements_update", "backlog_update", "assessment", "rig_defect"])
def test_request_classifier_rejects_unknown_or_unregistered_intents(intent):
    result = classify_tool_request({"request": _request(intent=intent)}, {})

    assert result["status"] == "rejected"
    assert result["route_id"] is None
    assert result["issues"][0]["code"] in {"unknown_intent", "unsupported_intent"}


def test_request_classifier_does_not_execute_workflows():
    result = classify_tool_request({"request": _request()}, {})

    assert result["status"] == "routed"
    assert result["route_id"] == "improve_rig"


def test_request_completeness_accepts_rig_build_and_workspace():
    result = check_completeness({"request": _request()}, {})

    assert result == {"status": "complete", "valid": True, "issues": [], "error": None}


def test_request_completeness_reports_missing_fields_in_contract_order():
    result = check_completeness({"request": {"intent": "rig_build"}}, {})

    assert result["status"] == "incomplete"
    assert result["valid"] is False
    assert result["issues"] == [
        {"code": "missing_required_field", "path": "request_id"},
        {"code": "missing_workspace", "path": "workspace_id"},
    ]


def test_request_completeness_rejects_invalid_constraints_and_unknown_intent():
    bad_constraints = check_completeness({"request": _request(constraints=["not", "an", "object"])}, {})
    unknown_intent = check_completeness({"request": _request(intent="unknown")}, {})

    assert bad_constraints["status"] == "rejected"
    assert bad_constraints["issues"] == [{"code": "invalid_constraints", "path": "constraints"}]
    assert unknown_intent["status"] == "rejected"
    assert unknown_intent["issues"][0]["code"] == "unknown_intent"


def test_request_completeness_checks_intent_specific_backlog_id():
    result = check_completeness({"request": _request(intent="defect")}, {})

    assert result["status"] == "incomplete"
    assert result["issues"] == [{"code": "missing_intent_field", "path": "backlog_id"}]


def test_workspace_resolver_prefers_exact_stable_id():
    records = [
        {"id": "rig-build", "name": "Shared", "type": "rig_development"},
        {"id": "project-a", "name": "Shared", "type": "project"},
    ]

    result = resolve_workspace({"target_id": "rig-build", "workspace_records": records}, {})

    assert result["status"] == "resolved"
    assert result["workspace"]["id"] == "rig-build"


def test_workspace_resolver_reports_duplicate_name_and_unknown_target():
    records = [
        {"id": "project-a", "name": "Shared", "type": "project"},
        {"id": "project-b", "name": "Shared", "type": "project"},
    ]
    ambiguous = resolve_workspace({"target_id": "Shared", "workspace_records": records}, {})
    unknown = resolve_workspace({"target_id": "absent", "workspace_records": records}, {})

    assert ambiguous["status"] == "ambiguous"
    assert ambiguous["issues"][0]["code"] == "ambiguous_workspace"
    assert unknown["status"] == "not_found"
    assert unknown["issues"][0]["code"] == "workspace_not_found"


def test_workspace_resolver_denies_traversal_and_rejects_paths_in_records():
    traversal = resolve_workspace({"target_id": "../outside", "workspace_records": []}, {})
    path_record = resolve_workspace({
        "target_id": "rig-build",
        "workspace_records": [{"id": "rig-build", "name": "Rig Build", "type": "rig", "path": "../outside"}],
    }, {})

    assert traversal["status"] == "denied"
    assert traversal["error"]["code"] == "invalid_target_path"
    assert path_record["status"] == "rejected"


def _activate_candidate_adam(root, monkeypatch):
    import json

    root.mkdir(parents=True, exist_ok=True)
    for name in ("contracts", "agents", "skills", "tools", "engine"):
        shutil.copytree(ROOT / name, root / name)
    (root / "rig-build/architecture").mkdir(parents=True)
    shutil.copy(ROOT / "rig-build/architecture/permission-vocabulary.json", root / "rig-build/architecture/permission-vocabulary.json")
    agent_path = root / "agents/intake.json"
    agent = json.loads(agent_path.read_text())
    agent["status"] = "active"
    agent["active_skills"] = ["intake.parse", "intake.classify", "intake.resolve_target", "intake.validate"]
    agent_path.write_text(json.dumps(agent))
    for skill_id in agent["active_skills"]:
        path = root / "skills/intake" / f"{skill_id.split('.')[1]}.json"
        skill = json.loads(path.read_text())
        skill["status"] = "active"
        path.write_text(json.dumps(skill))
    monkeypatch.setattr(workflow_module, "ROOT", root)
    monkeypatch.setattr(dispatch_module, "ROOT", root)
    return root, agent


def test_adam_candidate_intake_executes_all_verified_structured_skills(tmp_path, monkeypatch):
    root, agent = _activate_candidate_adam(tmp_path / "candidate", monkeypatch)
    request = _request(request_id="adam-structured-1", intent="rig_build")
    store = ExecutionStateStore(root / ".rig/state.sqlite")
    outcomes = []
    for skill_id, payload, workflow_id in (
        ("intake.parse", {"request": request}, "adam.intake"),
        ("intake.classify", {"request": request}, "adam.intake"),
        ("intake.resolve_target", request, "adam.intake"),
        ("intake.validate", {"request": request}, "adam.intake"),
    ):
        outcomes.append(execute_registered_skill(
            agent, skill_id, payload,
            workflow_id=workflow_id,
            permission_check=lambda _request: PermissionDecision(True, "allowed"),
            state_store=store, idempotency_key=f"adam-{skill_id}",
            max_attempts=1, time_limit_seconds=15, repo_root=root,
        ))
    assert [item["status"] for item in outcomes] == ["success", "success", "success", "success"], outcomes
    assert outcomes[1]["output"]["route_id"] == "improve_rig"
    assert outcomes[2]["output"]["workspace"]["id"] == "rig-build"
    assert outcomes[3]["output"]["valid"] is True
    assert all(item["trace"]["ai_invocations"] == 0 for item in outcomes)
    assert all(item["trace"]["evidence_persisted"] for item in outcomes)
    incomplete = execute_registered_skill(
        agent, "intake.validate", {"request": {"request_id": "adam-incomplete", "intent": "defect"}},
        workflow_id="adam.intake", permission_check=lambda _request: PermissionDecision(True, "allowed"),
        state_store=store, idempotency_key="adam-incomplete", max_attempts=1,
        time_limit_seconds=15, repo_root=root,
    )
    assert incomplete["status"] == "needs_clarification"
    assert incomplete["output"]["status"] == "incomplete"
    interpret = json.loads((root / "skills/intake/interpret.json").read_text())
    match_rules = json.loads((root / "tools/request/manifests/match_rules.json").read_text())
    assert "intake.interpret" not in agent["active_skills"]
    assert interpret["status"] == "active"  # source registration, not fixture subset authority
    assert match_rules["status"] == "active"


def test_active_adam_uses_authorized_grants_for_registered_intake(tmp_path, fixture_store):
    from datetime import datetime, timezone

    agent = json.loads((ROOT / "agents/intake.json").read_text())
    assert agent["status"] == "active"
    grant_store = fixture_store
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)

    def permission_check(request):
        permission = request["permission"]
        scope = request["scope"]
        return evaluate_permission(
            principal="intake", workflow="adam.intake", workspace="rig-build",
            permission=permission, scope=scope,
            grant_sets=grant_store.grant_sets_for(
                principal="intake", workflow="adam.intake", workspace="rig-build",
                permission=permission, scope=scope,
            ),
            tool_registration=request["tool_registration"], now=now,
        )

    store = ExecutionStateStore(tmp_path / "adam-intake-test.sqlite")
    request = _request(request_id="adam-authorized-1", intent="rig_build")
    outcomes = []
    for skill_id, payload in (
        ("intake.parse", {"request": request}),
        ("intake.classify", {"request": request}),
        ("intake.resolve_target", request),
        ("intake.validate", {"request": request}),
    ):
        outcomes.append(execute_registered_skill(
            agent, skill_id, payload, workflow_id="adam.intake",
            permission_check=permission_check, state_store=store,
            idempotency_key=f"authorized-{skill_id}", max_attempts=1,
            time_limit_seconds=15, repo_root=ROOT,
        ))
    assert [item["status"] for item in outcomes] == ["success"] * 4, outcomes
    assert outcomes[1]["output"]["route_id"] == "improve_rig"
    assert outcomes[2]["output"]["workspace"]["id"] == "rig-build"
    assert outcomes[3]["output"]["valid"] is True
    assert all(item["trace"]["ai_invocations"] == 0 for item in outcomes)
