from copy import deepcopy
import json
from pathlib import Path
import shutil
import pytest

import engine.workflow as workflow_module
from engine.workflow import execute_registered_skill, execute_workflow, resolve_agent_skill_subset, validate_workflow
from engine.registry import ROOT
from engine.state import ExecutionStateStore


TOOL = {"id": "schema.validate", "version": "1.0.0"}


def _step(step_id, *, depends_on=None, binding=None, **extra):
    return {
        "id": step_id,
        "depends_on": depends_on or [],
        "tool": deepcopy(binding or TOOL),
        "input_mapping": {"schema_id": {"literal": "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"}, "data": {"literal": {"resource_kind": "filesystem", "reversibility": "reversible"}}},
        "output_mapping": {},
        **extra,
    }


def _workflow(*steps):
    return {"id": "test_flow", "version": "1.0.0", "steps": list(steps)}


def test_cycle_is_rejected():
    result = validate_workflow(_workflow(
        _step("first", depends_on=["second"]),
        _step("second", depends_on=["first"]),
    ))

    assert result.status == "rejected"
    assert result.error["code"] == "invalid_dependency_graph"


def test_inactive_skill_is_blocked_without_dispatch(monkeypatch, tmp_path):
    flow = _workflow({
        "id": "review",
        "depends_on": [],
        "skill": {"id": "architecture.assess", "version": "1.0.0"},
        "input_mapping": {},
        "output_mapping": {},
    })

    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: calls.append(args))
    result = execute_workflow(flow, permission_check=None, state_store=ExecutionStateStore(tmp_path / "state.sqlite"), idempotency_key="inactive", max_attempts=1, time_limit_seconds=5)

    assert result["status"] == "blocked"
    assert result["error"]["code"] == "inactive_skill"
    assert calls == []


def test_failed_dependency_prevents_downstream_dispatch(monkeypatch, tmp_path):
    calls = []

    def dispatcher(invocation, *, permission_check):
        calls.append(invocation["tool_id"])
        return {"status": "failed", "error": {"code": "binding_call_failed"}, "result": None}

    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatcher)
    result = execute_workflow(
        _workflow(_step("first"), _step("second", depends_on=["first"])),
        permission_check=None,
        state_store=ExecutionStateStore(tmp_path / "state.sqlite"), idempotency_key="failed-dependency", max_attempts=1, time_limit_seconds=5,
    )

    assert result["status"] == "failed"
    assert result["completed_steps"] == []
    assert calls == ["schema.validate"]


def test_valid_dag_runs_in_order_with_declared_mappings(monkeypatch, tmp_path):
    calls = []

    def dispatcher(invocation, *, permission_check):
        calls.append(invocation["tool_id"])
        if len(calls) == 1:
            return {"status": "success", "result": {"valid": True}}
        assert invocation["payload"] == {"previous_valid": True}
        return {"status": "success", "result": {"valid": True, "complete": True}}

    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatcher)
    second = _step(
        "second",
        depends_on=["first"],
        input_mapping={"previous_valid": {"from_step": "first", "path": ["valid"]}},
        output_mapping={"complete": ["complete"]},
        predicate={"from_step": "first", "path": ["valid"], "equals": True},
    )
    flow = _workflow(second, _step("first", output_mapping={"valid": ["valid"]}))

    result = execute_workflow(flow, permission_check=None, state_store=ExecutionStateStore(tmp_path / "state.sqlite"), idempotency_key="valid-dag", max_attempts=1, time_limit_seconds=5)

    assert result["status"] == "success"


@pytest.mark.parametrize("business_status", [
    "blocked", "failed", "denied", "cancelled", "uncertain",
    "missing_authorization", "unsupported_milestone", "blocked_environment",
    "not_verified", "proposed", "pending_postcheck", "needs_clarification", "incomplete",
])
def test_unsuccessful_business_result_prevents_downstream_dispatch(
    monkeypatch, tmp_path, business_status,
):
    calls = []
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    flow = _workflow(_step("first"), _step("second", depends_on=["first"]))

    def dispatcher(invocation, *, permission_check):
        calls.append(invocation["tool_id"])
        return {"status": "success", "result": {"status": business_status}}

    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatcher)
    result = execute_workflow(
        flow, permission_check=None, state_store=store, idempotency_key="business-outcome",
        max_attempts=2, time_limit_seconds=5,
    )

    assert result["status"] != "success"
    if business_status in {"blocked_environment", "not_verified", "proposed", "pending_postcheck"}:
        assert result["status"] == "blocked"
    assert result["completed_steps"] == []
    expected_status = "needs_clarification" if business_status == "incomplete" else business_status
    assert result["error"]["business_status"] == expected_status
    if business_status in {"incomplete", "needs_clarification"}:
        assert result["status"] == "needs_clarification"
    assert store.get_execution(result["execution_id"]).status != "completed"
    assert calls == ["schema.validate"]


def test_improve_rig_runs_full_selected_sequence_with_isolated_test_grants_and_mocked_ai(monkeypatch, tmp_path):
    flow = json.loads((ROOT / "workflows/improve_rig.json").read_text())
    flow["status"] = "active"  # in-memory candidate only; source manifest remains planned
    grants = {
        "backlog.read", "delivery.plan", "ai.execute_coding", "ai.invoke", "filesystem.read",
        "filesystem.write", "filesystem.create", "network.external", "telemetry.publish", "approval.read",
    }
    calls = []

    monkeypatch.setattr(workflow_module, "_tool_manifest", lambda _root, tool_id: {
        "id": tool_id, "version": "1.0.0", "status": "active", "side_effects": [], "recovery": "none",
        "input_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-output.v1.schema.json",
    })
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, *, permission_check: _mock_granted_dispatch(invocation, permission_check, grants, calls))

    result = execute_workflow(
        flow, permission_check=lambda permission, _scope: permission in grants,
        state_store=ExecutionStateStore(tmp_path / "isolated-test-grants/state.db"),
        idempotency_key="improve-rig-mocked-selected", max_attempts=1, time_limit_seconds=10,
        input_payload=_improve_rig_input(),
    )
    assert result["status"] == "success"
    assert result["completed_steps"] == ["select_self_task", "execute_scoped_coding_task"]
    assert [item["tool_id"] for item in calls] == ["delivery.select_next_self", "ai.execute_coding_task"]
    ai_call = calls[1]
    assert ai_call["payload"]["task_id"] == "RIG-0008.3"
    assert ai_call["payload"]["workflow_id"] == "improve_rig"
    assert ai_call["mocked_ai_response"]["status"] == "succeeded"
    assert "network.external" in ai_call["granted_permissions"]


def test_improve_rig_no_work_skips_ai_step(monkeypatch, tmp_path):
    flow = json.loads((ROOT / "workflows/improve_rig.json").read_text())
    flow["status"] = "active"
    calls = []
    monkeypatch.setattr(workflow_module, "_tool_manifest", lambda _root, tool_id: {
        "id": tool_id, "version": "1.0.0", "status": "active", "side_effects": [], "recovery": "none",
        "input_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-output.v1.schema.json",
    })
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, *, permission_check: calls.append(invocation["tool_id"]) or {
        "status": "success", "result": {"status": "no_work", "selected": None, "exclusions": [],
        "dependency_requirements": [], "trace": {"agent_id": "delivery", "display_name": "David",
        "tool_id": "delivery.select_next_self", "ai_invocations": 0, "repository_mutations": 0}, "error": None}})
    result = execute_workflow(flow, permission_check=None,
        state_store=ExecutionStateStore(tmp_path / "isolated-no-work/state.db"),
        idempotency_key="improve-rig-no-work", max_attempts=1, time_limit_seconds=10,
        input_payload=_improve_rig_input())
    assert result["status"] == "success"
    assert calls == ["delivery.select_next_self"]
    assert result["outputs"]["execute_scoped_coding_task"]["status"] == "skipped"


def test_improve_rig_candidate_remains_inactive_without_activation_approval(monkeypatch, tmp_path):
    flow = json.loads((ROOT / "workflows/improve_rig.json").read_text())
    flow["status"] = "planned"  # explicitly test inactive fixture, not the live registry
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: calls.append(args))
    result = execute_workflow(flow, permission_check=None,
        state_store=ExecutionStateStore(tmp_path / "inactive-candidate/state.db"),
        idempotency_key="improve-rig-planned", max_attempts=1, time_limit_seconds=10,
        input_payload=_improve_rig_input())
    assert result["status"] == "blocked"
    assert result["error"]["code"] == "inactive_workflow"
    assert calls == []


@pytest.mark.parametrize("tool_id,status", [
    ("request.parse", "parsed"), ("request.classify", "routed"),
    ("request.check_completeness", "complete"), ("workspace.discover", "discovered"),
    ("workspace.resolve", "resolved"), ("git.worktree", "created"), ("git.worktree", "reused"),
    ("testing.run", "passed"), ("git.commit", "committed"),
    ("quality.evaluate_rules", "passed"), ("quality.evaluate_rules", "accepted_exception"),
    ("release.build_manifest", "prepared"), ("ai.execute_coding_task", "succeeded"),
    ("delivery.select_next", "selected"), ("delivery.select_next", "no_work"),
    ("delivery.select_next_self", "selected"), ("delivery.select_next_self", "no_work"),
])
def test_explicit_tool_business_success(tool_id, status):
    binding = {"id": tool_id, "version": "1.0.0"}
    assert workflow_module._business_failure(binding, {"status": status}) is None
    assert workflow_module._business_failure(binding, {"status": "new_unknown_status"})
    assert workflow_module._business_failure(binding, {}) == "unknown"
    assert workflow_module._business_failure(binding, {"status": status, "outcome": "failed"}) == "uncertain"


@pytest.mark.parametrize("tool_id,result", [
    ("schema.validate", {"valid": False}),
    ("schema.validate", {"valid": True, "status": "new_unknown_status"}),
    ("request.classify", {"status": "parsed"}),
    ("workspace.resolve", {"status": "ambiguous"}),
    ("workspace.resolve", {"status": "not_found"}),
    ("testing.run", {}),
    ("quality.evaluate_rules", {"status": "passed", "outcome": "failed"}),
    ("unregistered.tool", {"status": "passed"}),
])
def test_unknown_or_wrong_tool_outcome_stops_downstream(monkeypatch, tmp_path, tool_id, result):
    # Exercise the workflow boundary with a successful dispatcher envelope.
    monkeypatch.setattr(workflow_module, "_tool_manifest", lambda _root, name: {
        "id": name, "version": "1.0.0", "status": "active", "side_effects": [], "recovery": "none",
        "input_schema_id": "https://automation-rig.local/contracts/tool-schema-validate-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/tool-schema-validate-output.v1.schema.json",
    })
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, **kwargs:
                        calls.append(invocation) or {"status": "success", "result": result})
    response = execute_workflow(
        _workflow(_step("first", binding={"id": tool_id, "version": "1.0.0"}),
                  _step("second", depends_on=["first"])),
        permission_check=None, state_store=ExecutionStateStore(tmp_path / "state.db"),
        idempotency_key="wrong-business-outcome", max_attempts=1, time_limit_seconds=5,
    )
    assert response["status"] != "success"
    assert response["completed_steps"] == []
    assert len(calls) == (0 if tool_id == "unregistered.tool" else 1)


def test_planner_no_work_skips_descendants_and_survives_resume(monkeypatch, tmp_path):
    monkeypatch.setattr(workflow_module, "_tool_manifest", lambda _root, name: {
        "id": name, "version": "1.0.0", "status": "active", "side_effects": [], "recovery": "none",
        "input_schema_id": "https://automation-rig.local/contracts/tool-schema-validate-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-select-next-output.v1.schema.json",
    })
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, **kwargs:
                        calls.append(invocation) or {"status": "success", "result": {"status": "no_work", "selected": None}})
    flow = _workflow(_step("plan", binding={"id": "delivery.select_next", "version": "1.0.0"},
                           output_mapping={"choice": ["selected"]}),
                     _step("mutate", depends_on=["plan"]), _step("release", depends_on=["mutate"]))
    store = ExecutionStateStore(tmp_path / "state.db")
    for _ in range(2):
        response = execute_workflow(flow, permission_check=None, state_store=store,
                                    idempotency_key="no-work-resume", max_attempts=1, time_limit_seconds=5)
        assert response["status"] == "success"
        assert response["outputs"]["release"]["reason"] == "dependency_no_work"
    assert len(calls) == 1


def _improve_rig_input():
    return {
        "execution_id": "execution-test-1", "workspace_root": str(ROOT),
        "repository_path": str(ROOT), "worktree_path": str(ROOT / "rig-build"),
        "branch": "test/rig-0008.3", "provider": "openai", "model": "gpt-6-luna",
        "task_prompt": "Implement a deterministic test change", "reason": "Exercise mocked workflow",
        "approval_id": "isolated-test-approval", "cancellation_token": "test-cancel",
        "edit_scope": ["tests/test_sample.py"],
        "budget": {"max_invocations": 1, "max_input_tokens": 100, "max_output_tokens": 50,
                    "timeout_seconds": 30, "max_retries": 0},
    }


def _mock_granted_dispatch(invocation, permission_check, grants, calls):
    tool_id = invocation["tool_id"]
    required = ("backlog.read", "delivery.plan") if tool_id == "delivery.select_next_self" else (
        "ai.execute_coding", "ai.invoke", "filesystem.read", "filesystem.write", "filesystem.create",
        "network.external", "telemetry.publish", "approval.read")
    if any(permission not in grants or not permission_check(permission, {"isolated_test_grant": True}) for permission in required):
        return {"status": "denied", "error": {"code": "test_grant_denied"}, "evidence": None}
    calls.append({"tool_id": tool_id, "payload": invocation["payload"], "granted_permissions": list(required)})
    if tool_id == "delivery.select_next_self":
        return {"status": "success", "result": {"status": "selected", "selected": {"id": "RIG-0008.3"},
            "exclusions": [], "dependency_requirements": [], "trace": {"agent_id": "delivery",
            "display_name": "David", "tool_id": tool_id, "ai_invocations": 0, "repository_mutations": 0}, "error": None}}
    response = {"status": "succeeded", "task_id": invocation["payload"]["task_id"],
                "execution_id": invocation["payload"]["execution_id"], "provider": "openai", "model": "gpt-6-luna",
                "changed_files": [], "usage": {"input_tokens": 10, "cached_tokens": 0, "output_tokens": 5,
                "reasoning_tokens": 0, "duration_ms": 15, "cost_amount": None, "cost_currency": None}, "error_code": None}
    calls[-1]["mocked_ai_response"] = response
    return {"status": "success", "result": response}
    assert result["completed_steps"] == ["first", "second"]
    assert result["outputs"] == {"first": {"valid": True}, "second": {"complete": True}}
    assert calls == ["schema.validate", "schema.validate"]


def test_restart_resumes_safe_running_step(tmp_path, monkeypatch):
    flow = _workflow(_step("first"))
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution("resume", {"workflow": flow}, {"tool:schema.validate": "1.0.0", "manifest:schema.validate": __import__("hashlib").sha256((ROOT / "tools/schema/manifests/validate.json").read_bytes()).hexdigest()})
    store.start_step(execution.execution_id, "first", idempotent=True, checkpoint={"attempts": 1})
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, *, permission_check: calls.append(invocation) or {"status": "success", "result": {"valid": True}, "evidence": {"proof": "saved"}})

    result = execute_workflow(flow, permission_check=None, state_store=store, idempotency_key="resume", max_attempts=3, time_limit_seconds=5)

    assert result["status"] == "success"
    assert result["completed_steps"] == ["first"]
    assert len(calls) == 1
    saved = store.get_execution(execution.execution_id)
    assert saved.status == "completed"
    assert saved.steps[0]["checkpoint"]["attempts"] == 2
    assert saved.steps[0]["checkpoint"]["dispatch_evidence"] == {"proof": "saved"}


def test_changed_registry_blocks_resume(tmp_path, monkeypatch):
    flow = _workflow(_step("first"))
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    store.begin_execution("changed-registry", {"workflow": flow}, {"tool:schema.validate": "0.9.0"})
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: calls.append(args))

    result = execute_workflow(flow, permission_check=None, state_store=store, idempotency_key="changed-registry", max_attempts=1, time_limit_seconds=5)

    assert result["status"] == "blocked"
    assert result["error"]["code"] == "registry_changed"
    assert calls == []


def test_repeated_failure_stops_at_attempt_limit(tmp_path, monkeypatch):
    flow = _workflow(_step("first"))
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        return {"status": "failed", "error": {"code": "temporary"}, "evidence": {"attempt": len(calls)}}

    monkeypatch.setattr(workflow_module, "dispatch_tool", fail)
    result = execute_workflow(flow, permission_check=None, state_store=store, idempotency_key="repeat-failure", max_attempts=2, time_limit_seconds=5)

    assert result["status"] == "failed"
    assert result["error"]["code"] == "retry_limit_reached"
    assert len(calls) == 2
    saved = store.get_execution_by_key("repeat-failure")
    assert saved.status == "interrupted"
    assert saved.steps[0]["checkpoint"]["attempts"] == 2


def test_mapping_source_must_be_a_declared_dependency():
    flow = _workflow(
        _step("first"),
        _step("second", input_mapping={"value": {"from_step": "first", "path": ["valid"]}}),
    )

    result = validate_workflow(flow)

    assert result.status == "rejected"
    assert result.error["code"] == "invalid_dependency_graph"


def test_tool_binding_version_must_match_registered_manifest():
    flow = _workflow(_step("first", binding={"id": "schema.validate", "version": "2.0.0"}))

    result = validate_workflow(flow)

    assert result.status == "rejected"
    assert result.error["code"] == "tool_version_mismatch"


def _agent_manifest(skill_id):
    return {
        "id": "demo_agent",
        "name": "Demo Agent",
        "version": "1.0.0",
        "purpose": "Resolve a deterministic supported skill subset",
        "skills": [skill_id],
        "active_skills": [skill_id],
        "scope": "test only",
        "status": "active",
    }


def _resolution_root(tmp_path, *, tool_status="active", skill_status="active"):
    contracts = tmp_path / "contracts"
    contracts.mkdir()
    for name in ("agent-manifest.v1.schema.json", "skill-manifest.v1.schema.json"):
        shutil.copy(ROOT / "contracts" / name, contracts / name)
    input_id = "urn:test:input"
    output_id = "urn:test:output"
    (contracts / "input.json").write_text(json.dumps({
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": input_id,
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }))
    (contracts / "output.json").write_text(json.dumps({
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": output_id,
        "type": "object",
        "properties": {"result": {"type": "string"}},
        "required": ["result"],
        "additionalProperties": False,
    }))
    manifest_dir = tmp_path / "tools" / "demo" / "manifests"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "run.json").write_text(json.dumps({
        "id": "demo.run",
        "version": "1.0.0",
        "status": tool_status,
        "execution_type": "deterministic",
        "entrypoint": "tools.demo.run:run" if tool_status == "active" else None,
    }))
    skill_dir = tmp_path / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    skill = {
        "id": "demo.skill",
        "version": "1.0.0",
        "status": skill_status,
        "execution_type": "non_generative",
        "proposed_tool_sequence": ["demo.run"],
    }
    if skill_status == "active":
        skill["bindings"] = [{
            "id": "run",
            "tool_id": "demo.run",
            "tool_version": "1.0.0",
            "input_schema_id": input_id,
            "output_schema_id": output_id,
            "depends_on": [],
            "input_mapping": {"value": {"literal": "ok"}},
            "output_mapping": {"result": ["result"]},
        }]
    (skill_dir / "skill.json").write_text(json.dumps(skill))
    return tmp_path


@pytest.mark.parametrize("skill_id,skill_status", [("missing.skill", None), ("demo.skill", "planned")])
def test_active_agent_request_for_unregistered_or_planned_skill_is_blocked(tmp_path, skill_id, skill_status):
    root = _resolution_root(tmp_path, skill_status="planned")
    if skill_status is None:
        (root / "skills/demo/skill.json").unlink()

    result = resolve_agent_skill_subset(_agent_manifest(skill_id), root)

    assert result.status == "blocked"
    assert result.error["code"] in {"unregistered_skill", "inactive_skill"}


def test_active_skill_with_planned_tool_is_blocked(tmp_path):
    root = _resolution_root(tmp_path, tool_status="planned")

    result = resolve_agent_skill_subset(_agent_manifest("demo.skill"), root)

    assert result.status == "blocked"
    assert result.error["code"] == "inactive_tool"


def test_valid_active_deterministic_subset_resolves_without_ai_or_dispatch(tmp_path, monkeypatch):
    root = _resolution_root(tmp_path)
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("resolver must not dispatch")))

    result = resolve_agent_skill_subset(_agent_manifest("demo.skill"), root)

    assert result.status == "resolved"
    assert [skill["id"] for skill in result.skills] == ["demo.skill"]
    assert [binding["tool"]["id"] for binding in result.skills[0]["bindings"]] == ["demo.run"]


def test_registered_skill_input_mapping_uses_schema_checked_paths(tmp_path):
    root = _resolution_root(tmp_path)
    skill_path = root / "skills/demo/skill.json"
    skill = json.loads(skill_path.read_text())
    skill["input_schema_id"] = "urn:test:input"
    skill["bindings"][0]["input_mapping"] = {"value": {"from_input": True, "path": ["value"]}}
    skill_path.write_text(json.dumps(skill))
    assert resolve_agent_skill_subset(_agent_manifest("demo.skill"), root).status == "resolved"

    skill["bindings"][0]["input_mapping"]["value"]["path"] = ["missing"]
    skill_path.write_text(json.dumps(skill))
    rejected = resolve_agent_skill_subset(_agent_manifest("demo.skill"), root)
    assert rejected.status == "rejected"
    assert rejected.error["code"] == "invalid_skill_field_mapping"


def _candidate_intake_registry(tmp_path, monkeypatch, *, second_tool="request.classify", active=True):
    import engine.dispatch as dispatch_module

    root = tmp_path / "candidate"
    for name in ("contracts", "agents", "skills", "tools", "engine"):
        shutil.copytree(ROOT / name, root / name)
    (root / "rig-build/architecture").mkdir(parents=True)
    shutil.copy(ROOT / "rig-build/architecture/permission-vocabulary.json", root / "rig-build/architecture/permission-vocabulary.json")
    monkeypatch.setattr(workflow_module, "ROOT", root)
    monkeypatch.setattr(dispatch_module, "ROOT", root)
    agent_path = root / "agents/intake.json"
    agent = json.loads(agent_path.read_text())
    agent.update(status="active", active_skills=["intake.parse"])
    agent_path.write_text(json.dumps(agent))
    skill_path = root / "skills/intake/parse.json"
    skill = {
        "id": "intake.parse", "version": "1.0.0", "status": "active",
        "execution_type": "non_generative",
        "input_schema_id": "https://automation-rig.local/contracts/request-parse-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/request-classify-output.v1.schema.json",
        "proposed_tool_sequence": ["request.parse", second_tool],
        "bindings": [
            {
                "id": "parse", "tool_id": "request.parse", "tool_version": "1.0.0",
                "input_schema_id": "https://automation-rig.local/contracts/request-parse-input.v1.schema.json",
                "output_schema_id": "https://automation-rig.local/contracts/request-parse-output.v1.schema.json",
                "depends_on": [], "input_mapping": {"request": {"from_input": True, "path": ["request"]}},
                "output_mapping": {"status": ["status"], "request": ["request"], "issues": ["issues"], "error": ["error"]},
            },
            {
                "id": "classify", "tool_id": second_tool, "tool_version": "1.0.0",
                "input_schema_id": "https://automation-rig.local/contracts/request-classify-input.v1.schema.json",
                "output_schema_id": "https://automation-rig.local/contracts/request-classify-output.v1.schema.json",
                "depends_on": ["parse"], "predicate": {"from_step": "parse", "path": ["status"], "equals": "parsed"},
                "input_mapping": {"request": {"from_step": "parse", "path": ["request"]}},
                "output_mapping": {"status": ["status"], "route_id": ["route_id"], "issues": ["issues"], "error": ["error"]},
            },
        ],
    }
    if not active:
        agent["status"] = "planned"
        agent_path.write_text(json.dumps(agent))
    skill_path.write_text(json.dumps(skill))
    registry_errors = workflow_module.validate_registry(root)
    if second_tool == "request.missing":
        assert len(registry_errors) == 2
        assert any("references unknown tool 'request.missing'" in error for error in registry_errors)
        assert any("bindings.1.tool_id: unknown tool 'request.missing'" in error for error in registry_errors)
    else:
        assert registry_errors == []
    return root, agent, skill


def _candidate_request():
    return {"request": {"request_id": "R-1", "intent": "new_project", "workspace_id": "rig-build"}}


def _skill_run(root, agent, *, permission_check, input_payload=None, key="skill-run"):
    return execute_registered_skill(
        agent, "intake.parse", _candidate_request() if input_payload is None else input_payload,
        workflow_id="adam.intake", permission_check=permission_check,
        state_store=ExecutionStateStore(root / ".rig/state.sqlite"), idempotency_key=key,
        max_attempts=1, time_limit_seconds=10, repo_root=root,
    )


def test_registered_skill_maps_input_and_runs_sequential_tools_through_dispatcher(tmp_path, monkeypatch):
    from engine.permissions import PermissionDecision
    root, agent, _ = _candidate_intake_registry(tmp_path, monkeypatch)
    result = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"))

    assert result["status"] == "success"
    assert result["completed_steps"] == ["parse", "classify"]
    assert result["output"]["route_id"] == "new_project"
    assert result["trace"]["ai_invocations"] == 0
    assert result["trace"]["evidence_persisted"] is True
    saved = ExecutionStateStore(root / ".rig/state.sqlite").get_execution(result["execution_id"])
    assert all(step["checkpoint"].get("dispatch_evidence") for step in saved.steps)


def test_registered_skill_rejects_invalid_input_and_missing_output_mapping(tmp_path, monkeypatch):
    from engine.permissions import PermissionDecision
    root, agent, skill = _candidate_intake_registry(tmp_path, monkeypatch)
    invalid = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"), input_payload={})
    assert invalid["status"] == "rejected"
    assert invalid["error"]["code"] == "invalid_skill_input"

    skill["bindings"][0]["output_mapping"]["missing"] = ["does_not_exist"]
    (root / "skills/intake/parse.json").write_text(json.dumps(skill))
    bad_mapping = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"), key="bad-mapping")
    assert bad_mapping["status"] == "rejected"
    assert bad_mapping["error"]["code"] == "invalid_skill_field_mapping"


def test_registered_skill_rejects_unknown_tool_and_blocks_inactive_agent(tmp_path, monkeypatch):
    from engine.permissions import PermissionDecision
    root, agent, _ = _candidate_intake_registry(tmp_path, monkeypatch, second_tool="request.missing")
    unknown = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"))
    assert unknown["status"] == "rejected"
    assert unknown["error"]["code"] == "unregistered_tool"

    root, agent, _ = _candidate_intake_registry(tmp_path / "inactive", monkeypatch, active=False)
    inactive = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"), key="inactive")
    assert inactive["status"] == "blocked"
    assert inactive["error"]["code"] == "inactive_agent"


def test_registered_skill_propagates_permission_and_cross_workspace_denials(tmp_path, monkeypatch):
    from engine.permissions import PermissionDecision, evaluate_permission
    root, agent, _ = _candidate_intake_registry(tmp_path, monkeypatch)

    denied = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(False, "grant_missing"), key="missing-permission")
    assert denied["status"] == "blocked"
    assert denied["error"]["detail"]["code"] == "permission_denied"

    def cross_workspace(request):
        decision = evaluate_permission(
            principal="intake", workflow="adam.intake", workspace="another-workspace",
            permission=request["permission"], scope=request["scope"],
            grant_sets={"agent": [], "workflow": [], "workspace": []},
            tool_registration=request["tool_registration"],
        )
        return decision

    crossed = _skill_run(root, agent, permission_check=cross_workspace, key="cross-workspace")
    assert crossed["status"] == "blocked"
    assert crossed["error"]["detail"]["code"] == "permission_denied"


def test_registered_skill_propagates_step_failure_and_clarification(tmp_path, monkeypatch):
    from engine.permissions import PermissionDecision
    root, agent, _ = _candidate_intake_registry(tmp_path, monkeypatch)
    calls = []
    def fail_second(_request):
        calls.append(1)
        return PermissionDecision(len(calls) == 1, "allowed" if len(calls) == 1 else "grant_missing")
    failed = _skill_run(root, agent, permission_check=fail_second, key="failure-propagation")
    assert failed["status"] == "blocked"
    assert failed["completed_steps"] == ["parse"]
    assert len(calls) == 2

    clarification_input = {"request": "Please help me plan this"}
    clarification = _skill_run(root, agent, permission_check=lambda _request: PermissionDecision(True, "allowed"), input_payload=clarification_input, key="clarification")
    assert clarification["status"] == "needs_clarification"
    assert clarification["output"]["status"] == "rejected"
    assert clarification["output"]["issues"][0]["code"] == "invalid_json"


def test_candidate_david_self_skill_runs_registered_read_only_tool(tmp_path, monkeypatch, live_fixture_store):
    import json
    import shutil

    from engine.cli import _permission_check
    from engine.grants import load_grant_store
    import engine.dispatch as dispatch_module

    candidate = tmp_path / "candidate"
    for directory in ("contracts", "agents", "skills", "tools", "engine"):
        shutil.copytree(ROOT / directory, candidate / directory)
    (candidate / "governance/decisions").mkdir(parents=True)
    shutil.copy(ROOT / "governance/decisions/README.md", candidate / "governance/decisions/README.md")
    for relative in (
        "rig-build/backlog.json",
        "rig-build/delivery/epics.json",
        "rig-build/delivery/milestones.json",
        "rig-build/delivery/releases.json",
        "rig-build/requirements/functional.json",
        "rig-build/requirements/acceptance_criteria.json",
        "rig-build/requirements/test_specifications.json",
        "rig-build/architecture/approved-extensions.json",
        "rig-build/architecture/permission-vocabulary.json",
    ):
        path = candidate / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / relative, path)

    agent_path = candidate / "agents/delivery.json"
    agent = json.loads(agent_path.read_text())
    agent["active_skills"] = list(dict.fromkeys([*agent.get("active_skills", []), "delivery.plan_self"]))
    agent_path.write_text(json.dumps(agent, indent=2) + "\n")
    skill_path = candidate / "skills/delivery/plan_self.json"
    skill = json.loads(skill_path.read_text())
    skill["status"] = "active"
    skill_path.write_text(json.dumps(skill, indent=2) + "\n")
    tool_path = candidate / "tools/delivery/manifests/select_next_self.json"
    tool = json.loads(tool_path.read_text())
    tool["status"] = "active"
    tool_path.write_text(json.dumps(tool, indent=2) + "\n")

    monkeypatch.setattr(dispatch_module, "ROOT", candidate)
    monkeypatch.setattr(workflow_module, "ROOT", candidate)
    store = live_fixture_store
    result = execute_registered_skill(
        agent,
        "delivery.plan_self",
        {"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
        workflow_id="david.plan_self_development",
        permission_check=_permission_check(store, "delivery", "david.plan_self_development", "rig-build"),
        state_store=ExecutionStateStore(tmp_path / "state.sqlite"),
        idempotency_key="candidate-self-plan",
        max_attempts=1,
        time_limit_seconds=20,
        repo_root=candidate,
    )

    assert result["status"] == "success", result.get("error")
    assert result["output"]["status"] in {"selected", "no_work"}
    assert result["output"]["trace"]["tool_id"] == "delivery.select_next_self"
    assert result["output"]["trace"]["ai_invocations"] == 0
    assert result["output"]["trace"]["repository_mutations"] == 0
    assert result["trace"]["ai_invocations"] == 0
    assert result["trace"]["evidence_persisted"] is True


@pytest.fixture
def idris_offline(tmp_path, monkeypatch, request):
    """Actual registered binding with disposable manifests, grants and ledger."""
    import hashlib
    import subprocess
    from engine import dispatch
    from engine.approvals import ApprovalStore
    from engine.permissions import evaluate_permission
    from providers.codex_cli import CodexCLIAdapter
    from providers.openai_responses import OpenAIResponsesAdapter

    stable = tmp_path / 'registry'
    for directory in ('agents','skills','tools','contracts','config','governance','engine'):
        shutil.copytree(ROOT / directory, stable / directory, ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    vocabulary='rig-build/architecture/permission-vocabulary.json'
    (stable/vocabulary).parent.mkdir(parents=True)
    shutil.copy2(ROOT/vocabulary,stable/vocabulary)
    from engine.registry import validate_registry
    assert validate_registry(stable)==[]
    monkeypatch.setattr(workflow_module,'ROOT',stable)
    monkeypatch.setattr(dispatch,'ROOT',stable)
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    repository = workspace / 'repo'; repository.mkdir()
    candidate = workspace / 'candidate'
    def git(*args):
        subprocess.run(['git','-C',str(repository),*args],check=True,capture_output=True)
    git('init','-q')
    (repository/'module.py').write_text('before\n')
    git('add','module.py')
    git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
    branch='rig/rig-build/implementation/RIG-0008.9'
    git('worktree','add','-qb',branch,str(candidate))
    state=tmp_path/'state-root'; (state/'state').mkdir(parents=True)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    home=tmp_path/'operator-home'; home.mkdir(mode=0o700)
    auth=tmp_path/'provider-auth'; auth.mkdir(mode=0o700)
    (auth/'auth.json').write_text('{"synthetic_fixture_only":true}'); (auth/'auth.json').chmod(0o600)
    monkeypatch.setenv('HOME',str(home)); monkeypatch.setenv('CODEX_HOME',str(home/'.codex'))
    monkeypatch.setenv('RIG_CODEX_AUTH_HOME',str(auth))
    executable=tmp_path/'codex'; executable.write_text('#!/bin/sh\nexit 99\n'); executable.chmod(0o700)
    config_path=stable/'config/providers.json'; config=json.loads(config_path.read_text())
    config['providers']['openai']['enabled']=True
    config['providers']['openai']['transports']['cli']['executable']=str(executable)
    assert config['providers']['openai']['transports']['api']['enabled'] is False
    config_path.write_text(json.dumps(config))
    agent_path=stable/'agents/development.json'; skill_path=stable/'skills/development/implement.json'
    tool_path=stable/'tools/ai/manifests/execute_coding_task.json'
    for path in (agent_path,skill_path,tool_path):
        manifest=json.loads(path.read_text())
        manifest['status']='active'
        if path == agent_path:
            manifest['active_skills']=['development.implement']
        path.write_text(json.dumps(manifest))
    agent=json.loads(agent_path.read_text())
    previous=hashlib.sha256((candidate/'module.py').read_bytes()).hexdigest()
    payload={'execution_id':'offline-idris-execution','workspace_id':'rig-build','task_id':'RIG-0008.9',
        'workflow_id':'improve_rig','workspace_root':str(workspace),'repository_path':str(repository),
        'worktree_path':str(candidate),'branch':branch,'provider':'openai','model':'subscription-default',
        'task_prompt':'Change module.py','reason':'Novel change','approval_id':'fixture-idris',
        'cancellation_token':'fixture-cancel','edit_scope':['module.py'],'transport_mode':'cli_only',
        'budget':{'max_invocations':1,'max_input_tokens':1024,'max_output_tokens':256,'timeout_seconds':60,
                  # Approve the complete enriched proposal contract, not only the prompt.
                  'max_retries':0,'max_local_context_bytes':getattr(request, 'param', 4096)},'deterministic_edit':None}
    approval=ApprovalStore(state/'state/approvals.db')
    assert approval.record({'approval_ref':payload['approval_id'],'principal':'development','action':'ai.execute_coding',
        'approval_kind':'workflow_continuation','resource':{'execution_id':payload['execution_id'],
        'provider':payload['provider'],'model':payload['model'],'workflow_id':payload['workflow_id'],
        'workspace_id':payload['workspace_id'],'task_id':payload['task_id'],
        'edit_scope':json.dumps(payload['edit_scope'],separators=(',',':')),'transport':'cli',
        'budget':json.dumps(payload['budget'],sort_keys=True,separators=(',',':'))},
        'fingerprint':'a'*64,'source_fingerprint':'a'*64,'target_fingerprint':'a'*64,'approved_by':'fixture-human',
        'rationale':'Disposable offline fixture only','created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}).status=='stored'
    calls=[]
    def external_provider(self,provider_payload,**kwargs):
        assert self._process_policy_factory is not None
        calls.append((provider_payload,kwargs))
        return {'output':{'summary':'mocked external provider','changes':[{'path':'module.py',
            'previous_sha256':previous,'content':'after\n'}]},'usage':{}}
    monkeypatch.setattr(CodexCLIAdapter,'invoke',external_provider)
    monkeypatch.setattr(OpenAIResponsesAdapter,'invoke',lambda *a,**k:pytest.fail('API fallback attempted'))
    def run(*,deny=None,authenticated=True):
        try: scopes=dispatch._ai_coding_permission_scopes(payload) or {}
        except KeyError: scopes={}
        grants=[{'principal':'development','workflow':'improve_rig','workspace':'rig-build','permission':permission,
            'scope':scope,'effect':'allow','validity':{'expires_at':'2099-01-01T00:00:00Z'}}
            for permission,scope in scopes.items() if permission!=deny]
        def check(request):
            return evaluate_permission(principal='development',workflow='improve_rig',workspace='rig-build',
                permission=request['permission'],scope=request['scope'],tool_registration=request['tool_registration'],
                grant_sets={layer:grants for layer in ('agent','workflow','workspace')})
        return execute_registered_skill(agent,'development.implement',payload,workflow_id='improve_rig',
            permission_check=check,state_store=ExecutionStateStore(state/'workflow.db'),idempotency_key='fixture-idris',
            max_attempts=1,time_limit_seconds=30,repo_root=stable,cli_authenticated=authenticated)
    return {'payload':payload,'run':run,'calls':calls,'previous':previous,'candidate':candidate,'repository':repository,
        'state':state,'skill_path':skill_path,'tool_path':tool_path}


def test_idris_registered_deterministic_path(idris_offline):
    x=idris_offline
    x['payload']['deterministic_edit']={'previous_sha256':x['previous'],'before':'before','after':'after'}
    result=x['run'](authenticated=False)
    assert result['status']=='success',result
    assert result['trace']['ai_invocations']==0 and x['calls']==[]
    assert (x['candidate']/'module.py').read_text()=='after\n'
    assert (x['repository']/'module.py').read_text()=='before\n'


def test_idris_registered_novel_path(idris_offline):
    import sqlite3
    x=idris_offline; result=x['run']()
    assert result['status']=='success',result
    assert result['trace']['ai_invocations']==1
    assert result['trace']['agent_id']=='development' and result['trace']['skill_id']=='development.implement'
    assert len(x['calls'])==1 and x['calls'][0][1]['max_output_tokens']==256
    assert result['output']['usage']['input_tokens'] is None and result['output']['usage']['cost_amount'] is None
    assert (x['candidate']/'module.py').read_text()=='after\n'
    assert (x['repository']/'module.py').read_text()=='before\n'
    with sqlite3.connect(x['state']/'state/rig.db') as connection:
        assert connection.execute('select generation_attempts,in_flight from ai_budget_executions').fetchone()==(1,0)


@pytest.mark.parametrize('idris_offline', [1024], indirect=True)
def test_idris_registered_context_budget_denies_without_call(idris_offline):
    x=idris_offline; result=x['run']()
    assert result['status']=='blocked', result
    assert result['output']['implement']['error_code']=='cli_local_context_limit_exceeded'
    assert result['trace']['ai_invocations']==0 and x['calls']==[]
    assert (x['candidate']/'module.py').read_text()=='before\n'
    assert (x['repository']/'module.py').read_text()=='before\n'


@pytest.mark.parametrize('missing',['budget','edit_scope'])
def test_idris_registered_missing_budget_or_scope(idris_offline,missing):
    x=idris_offline; x['payload'].pop(missing); result=x['run']()
    assert result['status'] in {'blocked','rejected'},result
    assert x['calls']==[] and (x['candidate']/'module.py').read_text()=='before\n'


@pytest.mark.parametrize('denial',['inactive_skill','inactive_tool','invalid_grant','missing_approval','no_auth','stale_edit'])
def test_idris_registered_denies_without_call(idris_offline,denial):
    x=idris_offline
    if denial.startswith('inactive_'):
        path=x['skill_path' if denial=='inactive_skill' else 'tool_path']
        manifest=json.loads(path.read_text()); manifest['status']='planned'; path.write_text(json.dumps(manifest))
    if denial=='missing_approval': x['payload']['approval_id']='unrecorded'
    if denial=='stale_edit': x['payload']['deterministic_edit']={'previous_sha256':'0'*64,'before':'before','after':'after'}
    result=x['run'](deny='ai.invoke' if denial=='invalid_grant' else None,authenticated=denial!='no_auth')
    assert result['status'] in {'blocked','rejected'},result
    assert x['calls']==[] and (x['candidate']/'module.py').read_text()=='before\n'
