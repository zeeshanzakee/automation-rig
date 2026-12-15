"""Structured Adam submission and read-only David planning CLI tests."""

import hashlib
import pytest
import json
from pathlib import Path

import engine.cli as cli
from engine.cli import build_plan_self_development, main, submit_adam_build_plan
import engine.delivery as delivery
from engine.delivery import SelectionResult
from engine.state import ExecutionStateStore


@pytest.fixture(autouse=True)
def isolated_current_grants(tmp_path, monkeypatch, grant_data):
    # Existing explicitly scoped fixture records, never the operator's runtime state.
    from engine.runtime_paths import runtime_grant_path
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path / "grant-state"))
    destination = runtime_grant_path(cli.ROOT)
    destination.parent.mkdir(parents=True)
    for grant in grant_data["grants"]:
        grant["validity"] = {"expires_at": "2099-01-01T00:00:00Z"}
    destination.write_text(json.dumps(grant_data))
    destination.chmod(0o600)


def _request(**overrides):
    request = {
        "request_id": "cli-request-1",
        "intent": "rig_build",
        "workspace_id": "rig-build",
    }
    request.update(overrides)
    return request


def test_submit_runs_registered_adam_then_david_and_returns_selected_leaf(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        delivery,
        "select_next_item",
        lambda *args, **kwargs: SelectionResult(
            {"id": "RIG-0005.11", "title": "Adam entrypoint"}, "selected"
        ),
    )
    state = ExecutionStateStore(tmp_path / "state.sqlite")
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")

    assert main(["submit", "--request-json", json.dumps(_request())]) == 0
    output = json.loads(capsys.readouterr().out)

    assert output["status"] == "planned"
    assert output["request_id"] == "cli-request-1"
    assert output["selected"]["id"] == "RIG-0005.11"
    assert [trace["skill_id"] for trace in output["trace"]["skills"]] == [
        "intake.parse", "intake.classify", "intake.resolve_target",
        "intake.validate", "delivery.manage_backlog",
    ]
    assert all(trace["tool_ids"] for trace in output["trace"]["skills"])
    assert output["trace"]["ai_invocations"] == 0
    assert output["trace"]["repository_mutations"] == 0
    assert state.get_execution(output["trace"]["skills"][0]["execution_id"]) is not None


def test_unknown_intent_is_rejected_before_david_selection(tmp_path, monkeypatch):
    called = False

    def unexpected_selection(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("unsupported intent reached David")

    monkeypatch.setattr(delivery, "select_next_item", unexpected_selection)
    result = submit_adam_build_plan(
        _request(intent="unregistered_intent"),
        state_store=ExecutionStateStore(tmp_path / "state.sqlite"),
        idempotency_key="unknown-intent-test",
    )

    assert result["status"] == "rejected"
    assert result["selected"] is None
    assert result["issues"][0]["code"] == "unknown_intent"
    assert called is False
    assert result["trace"]["ai_invocations"] == 0
    assert result["trace"]["repository_mutations"] == 0


def test_invalid_json_is_rejected_without_execution(capsys):
    assert main(["submit", "--request-json", "{"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "rejected"
    assert result["issues"] == [{"code": "invalid_json", "path": "request"}]
    assert result["trace"]["skills"] == []


def test_assurance_plan_preserves_authorized_scope_and_assessment(tmp_path):
    milestone_id = "MS-0.1.1-ASSURE"
    state = ExecutionStateStore(tmp_path / "assurance.sqlite")
    result = cli.build_plan_next(state_store=state, milestone_id=milestone_id)

    assert result["preflight"]["milestone_id"] == milestone_id
    assert result["counts"]["total"] == 9
    assert result["status"] in {"proposed", "blocked", "no_work"}
    if result["status"] == "no_work":
        assert result["counts"]["verified"] == result["counts"]["total"] == 9
    assert any(row["task_id"] == "RIG-0007.14" for row in result["exclusions"])

    wrong_scope = cli.build_plan_next(state_store=state, milestone_id="MS-0.2")
    assert wrong_scope["status"] == "blocked"
    assert "counts" not in wrong_scope


def test_generic_plan_keeps_unsupported_milestone_outcome(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "execute_registered_skill", lambda *_args, **_kwargs: {
        "status": "rejected",
        "output": {"select_next": {"status": "unsupported_milestone", "selected": None}},
    })
    plan = cli.build_plan_next(
        milestone_id="MS-UNKNOWN", state_store=ExecutionStateStore(tmp_path / "plan.db"),
    )
    assert plan["status"] == "unsupported_milestone"
    assert plan["preflight"]["milestone_id"] == "MS-UNKNOWN"


def test_build_plan_next_emits_stable_read_only_plan(tmp_path, monkeypatch, capsys):
    received = {}

    def registered_skill(*args, **kwargs):
        received["workflow_id"] = kwargs["workflow_id"]
        received["permission_check"] = kwargs["permission_check"]
        return {
            "status": "success",
            "output": {
                "status": "selected",
                "selected": {
                    "id": "RIG-0002.1",
                    "title": "Example leaf",
                    "status": "ready",
                    "dependencies": ["RIG-0001.1"],
                    "requirement_refs": ["REQ-002"],
                    "implementation_steps": ["implement the specified change"],
                },
            },
        }

    monkeypatch.setattr(cli, "execute_registered_skill", registered_skill)
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")
    backlog = Path(cli.ROOT) / "rig-build/backlog.json"
    backlog_before = hashlib.sha256(backlog.read_bytes()).hexdigest()

    assert main(["build", "plan", "--next"]) == 0
    output = json.loads(capsys.readouterr().out)

    assert output["status"] == "selected"
    assert output["selected_id"] == "RIG-0002.1"
    assert output["dependency_reasons"] == [{
        "task_id": "RIG-0001.1", "status": "satisfied",
        "reason": "verified_lifecycle_status",
    }]
    assert output["preflight"]["definition_of_ready"] == "passed_by_registered_selector"
    assert output["planned_workflow"] == {
        "status": "plan_only", "steps": ["implement the specified change"]
    }
    assert output["side_effects"] == {"source_writes": 0, "provider_calls": 0}
    assert received["workflow_id"] == "david.plan_next"
    assert callable(received["permission_check"])
    assert hashlib.sha256(backlog.read_bytes()).hexdigest() == backlog_before


def test_build_plan_next_reports_explicit_no_work(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "execute_registered_skill",
        lambda *args, **kwargs: {
            "status": "success", "output": {"status": "no_work", "selected": None}
        },
    )
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")

    assert main(["build", "plan", "--next"]) == 0
    output = json.loads(capsys.readouterr().out)

    assert output["status"] == "no_work"
    assert output["selected_id"] is None
    assert output["preflight"]["status"] == "no_work"
    assert output["planned_workflow"]["steps"] == []
    assert output["side_effects"] == {"source_writes": 0, "provider_calls": 0}


def test_build_plan_next_does_not_turn_rejection_into_no_work(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "execute_registered_skill",
        lambda *args, **kwargs: {
            "status": "success", "output": {"status": "rejected", "selected": None}
        },
    )
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")

    assert main(["build", "plan", "--next"]) == 2
    output = json.loads(capsys.readouterr().out)

    assert output["status"] == "rejected"
    assert output["preflight"]["definition_of_ready"] == "not_passed"


def test_self_plan_uses_dedicated_registered_workflow_and_scope(tmp_path, monkeypatch, capsys):
    received = {}

    def registered_skill(*args, **kwargs):
        received["skill_id"] = args[1]
        received["payload"] = args[2]
        received["workflow_id"] = kwargs["workflow_id"]
        received["permission_check"] = kwargs["permission_check"]
        return {"status": "success", "output": {"status": "no_work", "selected": None}}

    monkeypatch.setattr(cli, "execute_registered_skill", registered_skill)
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")

    result = build_plan_self_development(idempotency_key="self-plan-test")

    assert result["status"] == "no_work"
    assert received["skill_id"] == "delivery.plan_self"
    assert received["payload"] == {"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"}
    assert received["workflow_id"] == "david.plan_self_development"
    assert callable(received["permission_check"])
    assert result["preflight"]["milestone_id"] == "MS-0.1.1-SELF"


def test_build_plan_self_cli_returns_structured_result(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "build_plan_self_development",
        lambda: {"status": "no_work", "selected_id": None, "side_effects": {"source_writes": 0, "provider_calls": 0}},
    )
    monkeypatch.setattr(cli, "STATE_DATABASE", tmp_path / "state.sqlite")

    assert main(["build", "plan-self", "--next"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "no_work"
    assert output["side_effects"] == {"source_writes": 0, "provider_calls": 0}
