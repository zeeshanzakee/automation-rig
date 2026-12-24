"""Rig command-line entrypoints, including deterministic Adam planning intake."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid
from typing import Any, Mapping, Sequence

from engine.foundation import ROOT, discover
from engine.delivery import format_read_only_plan
from engine.grants import GrantStoreError, LazyGrantStore
from engine.permissions import PermissionDecision, evaluate_permission
from engine.state import ExecutionStateStore
from engine.runtime_paths import shared_state_database
from engine.workflow import execute_registered_skill


STATE_DATABASE = shared_state_database(ROOT)
_ADAM_SKILLS = ("intake.parse", "intake.classify", "intake.resolve_target", "intake.validate")


def _permission_check(grant_store: Any, principal: str, workflow_id: str, workspace_id: str, *,
                      approval_fingerprint: str | None = None, repo_root: str | Path = ROOT):
    # The fingerprint is supplied by the trusted host coordinator from its
    # exact approved plan, never read from a grant or the candidate's input.
    # Preserve legacy unbound read-only calls; bound sessions require an
    # actual approval for each exact action, checked on every use.
    from engine.operation_authority import task_authority_context, authorised_scope
    authority = task_authority_context.get()
    def check(request: Mapping[str, Any]):
        permission = request.get("permission")
        scope = request.get("scope")
        registration = request.get("tool_registration")
        if not isinstance(permission, str) or not isinstance(scope, Mapping) or not isinstance(registration, Mapping):
            return PermissionDecision(False, "invalid_request")
        try:
            grant_sets = grant_store.grant_sets_for(
                principal=principal, workflow=workflow_id, workspace=workspace_id,
                permission=permission, scope=scope,
            )
            if authority is not None and scope.get('resource')!='continuation_session':
                # Concrete revocations win even when the signed operation view
                # would otherwise allow this request. Grant matching stays exact.
                raw = evaluate_permission(principal=principal,workflow=workflow_id,workspace=workspace_id,
                    permission=permission,scope=scope,grant_sets=grant_sets,tool_registration=registration)
                if raw.reason_code=='explicit_deny':return raw
                scope = authorised_scope(authority,principal,workflow_id,permission,registration,scope)
                grant_sets = grant_store.grant_sets_for(principal=principal,workflow=workflow_id,
                    workspace=workspace_id,permission=permission,scope=scope)
        except GrantStoreError as exc:
            return PermissionDecision(False, exc.code)
        except ValueError as exc:
            return PermissionDecision(False,str(exc))
        store = None
        if approval_fingerprint is not None:
            import re
            from engine.regression import trusted_approval_store
            if not isinstance(approval_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", approval_fingerprint):
                return PermissionDecision(False, "approval_context_mismatch")
            store = trusted_approval_store(Path(repo_root).resolve())
            if store is None:
                return PermissionDecision(False, "approval_store_unavailable")
        return evaluate_permission(
            principal=principal, workflow=workflow_id, workspace=workspace_id,
            permission=permission, scope=scope, grant_sets=grant_sets,
            tool_registration=registration, approval_repository=store,
            approval_required=approval_fingerprint is not None,
            fingerprint=approval_fingerprint,
        )

    check._rig_principal = principal
    return check


def _tool_trace(state_store: ExecutionStateStore, result: Mapping[str, Any]) -> dict[str, Any]:
    execution_id = result.get("execution_id")
    tool_ids: list[str] = []
    if isinstance(execution_id, str):
        record = state_store.get_execution(execution_id)
        if record is not None:
            tool_ids = sorted(
                key.removeprefix("tool:")
                for key in record.registry_versions
                if key.startswith("tool:")
            )
    trace = result.get("trace") if isinstance(result.get("trace"), Mapping) else {}
    return {
        "agent_id": trace.get("agent_id"),
        "skill_id": trace.get("skill_id"),
        "execution_id": execution_id,
        "tool_ids": tool_ids,
        "ai_invocations": trace.get("ai_invocations", 0),
    }


def pause_build_execution(
    execution_id: str,
    *,
    state_store: ExecutionStateStore,
    authorize: Any,
) -> dict[str, Any]:
    """Persist a pause only after a trusted, execution-scoped permission check."""
    if not isinstance(execution_id, str) or not execution_id.strip():
        return {"status": "rejected", "execution_id": None, "error": {"code": "execution_id_required"}}
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "state_store_required"}}
    record = state_store.get_execution(execution_id)
    if record is None:
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "execution_not_found"}}
    workflow = record.task.get("workflow")
    workflow_id = workflow.get("id") if isinstance(workflow, Mapping) else "unknown"
    try:
        decision = authorize("process.cancel", {"execution_id": execution_id, "workflow_id": workflow_id})
    except Exception:
        decision = None
    if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
        return {"status": "denied", "execution_id": execution_id, "error": {"code": "pause_permission_denied"}}
    try:
        paused = state_store.request_pause(execution_id)
    except ValueError as error:
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": str(error)}}
    status = "pause_requested" if paused.current_step is not None else "paused"
    return {"status": status, "execution_id": execution_id,
            "record": {"status": paused.status, "current_step": paused.current_step,
                       "pause_requested": paused.task.get("pause_requested") is True}, "error": None}


def build_execution_status(
    execution_id: str,
    *,
    state_store: ExecutionStateStore,
    authorize: Any,
) -> dict[str, Any]:
    """Return a redacted execution projection after a monitoring permission check."""
    if not isinstance(execution_id, str) or not execution_id.strip():
        return {"status": "rejected", "execution_id": None, "error": {"code": "execution_id_required"}}
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "state_store_required"}}
    record = state_store.get_execution(execution_id)
    if record is None:
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "execution_not_found"}}
    workflow = record.task.get("workflow")
    workflow_id = workflow.get("id") if isinstance(workflow, Mapping) else "unknown"
    try:
        decision = authorize("monitoring.read", {"execution_id": execution_id, "workflow_id": workflow_id})
    except Exception:
        decision = None
    if not isinstance(decision, PermissionDecision) or not decision.allowed or decision.reason_code != "allowed":
        return {"status": "denied", "execution_id": execution_id, "error": {"code": "status_permission_denied"}}
    return {"status": "success", "execution_id": execution_id,
            "execution": {"status": record.status, "current_step": record.current_step,
                           "pause_requested": record.task.get("pause_requested") is True,
                           "cancel_requested": record.task.get("cancel_requested") is True,
                           "steps": [{"step_id": step["step_id"], "status": step["status"]}
                                     for step in record.steps],
                           "created_at": record.created_at, "updated_at": record.updated_at},
            "error": None}


def submit_adam_build_plan(
    request: object,
    *,
    state_store: ExecutionStateStore | None = None,
    idempotency_key: str | None = None,
    repo_root: str | Path = ROOT,
    self_development: bool = False,
    milestone_id: str | None = None,
    source_root: str | None = None,
    candidate_task_ids: list[str] | None = None,
    approval_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Validate one structured request through Adam, then ask David to select."""
    root = Path(repo_root).resolve()
    request_id = request.get("request_id") if isinstance(request, Mapping) else None
    key = idempotency_key or f"adam-submit-{uuid.uuid4().hex}"
    traces: list[dict[str, Any]] = []
    if not isinstance(request, Mapping):
        return {
            "status": "rejected", "request_id": None, "selected": None,
            "issues": [{"code": "structured_request_required", "path": "request"}],
            "trace": {"skills": [], "ai_invocations": 0, "repository_mutations": 0},
        }
    if not isinstance(state_store, ExecutionStateStore):
        try:
            state_path = STATE_DATABASE if root == ROOT.resolve() else shared_state_database(root)
            state_store = ExecutionStateStore(state_path)
        except (OSError, ValueError):
            return {
                "status": "blocked", "request_id": request_id, "selected": None,
                "issues": [], "error": {"code": "execution_state_unavailable"},
                "trace": {"skills": [], "ai_invocations": 0, "repository_mutations": 0},
            }
    try:
        grant_store = LazyGrantStore(root)
        intake_agent = json.loads((root / "agents/intake.json").read_text())
        delivery_agent = json.loads((root / "agents/delivery.json").read_text())
    except (GrantStoreError, OSError, UnicodeError, json.JSONDecodeError):
        return {
            "status": "blocked", "request_id": request_id, "selected": None,
            "issues": [], "error": {"code": "trusted_planning_components_unavailable"},
            "trace": {"skills": [], "ai_invocations": 0, "repository_mutations": 0},
        }

    if milestone_id is not None and (not isinstance(milestone_id, str) or not milestone_id.strip()):
        return {"status": "rejected", "error": {"code": "invalid_milestone_scope"}, "selected": None}
    intake_check = _permission_check(grant_store, "intake", "adam.intake", "rig-build",
                                     approval_fingerprint=approval_fingerprint, repo_root=root)

    def run_adam(skill_id: str, payload: object) -> dict[str, Any]:
        outcome = execute_registered_skill(
            intake_agent, skill_id, payload,
            workflow_id="adam.intake", permission_check=intake_check,
            state_store=state_store, idempotency_key=f"{key}:{skill_id}",
            max_attempts=1, time_limit_seconds=20, repo_root=root,
        )
        traces.append(_tool_trace(state_store, outcome))
        return outcome

    parsed = run_adam("intake.parse", {"request": dict(request)})
    if parsed.get("status") != "success":
        return _intake_failure(request_id, parsed, traces)
    classified = run_adam("intake.classify", {"request": dict(request)})
    if classified.get("status") != "success":
        return _intake_failure(request_id, classified, traces)
    if not isinstance(classified.get("output"), Mapping) or classified["output"].get("route_id") != "improve_rig":
        return {
            "status": "rejected", "request_id": request_id, "selected": None,
            "issues": [{"code": "intent_not_supported_for_build_plan", "path": "intent"}],
            "trace": {"skills": traces, "ai_invocations": 0, "repository_mutations": 0},
        }
    resolved = run_adam("intake.resolve_target", dict(request))
    if resolved.get("status") != "success":
        return _intake_failure(request_id, resolved, traces)
    target_output = resolved.get("output")
    workspace = target_output.get("workspace") if isinstance(target_output, Mapping) else None
    if not isinstance(target_output, Mapping) or target_output.get("status") != "resolved" or not isinstance(workspace, Mapping) or workspace.get("id") != "rig-build":
        return {
            "status": "rejected", "request_id": request_id, "selected": None,
            "issues": target_output.get("issues", []) if isinstance(target_output, Mapping) else [{"code": "workspace_not_authorized_for_build_plan", "path": "workspace_id"}],
            "trace": {"skills": traces, "ai_invocations": 0, "repository_mutations": 0},
        }
    validated = run_adam("intake.validate", {"request": dict(request)})
    if validated.get("status") != "success" or not isinstance(validated.get("output"), Mapping) or validated["output"].get("valid") is not True:
        return _intake_failure(request_id, validated, traces)

    historical_self = self_development and milestone_id is None and source_root is None
    delivery_workflow = "david.plan_self_development" if historical_self else "david.plan_next"
    delivery_skill = "delivery.plan_session" if candidate_task_ids is not None else "delivery.plan_source" if source_root is not None else "delivery.plan_self" if historical_self else "delivery.manage_backlog"
    milestone = milestone_id if milestone_id is not None else ("MS-0.1.1-SELF" if historical_self else "MS-0.1.1-ADAM")
    delivery_check = _permission_check(grant_store, "delivery", delivery_workflow, "rig-build",
                                       approval_fingerprint=approval_fingerprint, repo_root=root)
    selected = execute_registered_skill(
        delivery_agent, delivery_skill,
        {"workspace_id": "rig-build", "milestone_id": milestone, **({"source_root": source_root} if source_root is not None else {}), **({"candidate_task_ids": candidate_task_ids} if candidate_task_ids is not None else {})},
        workflow_id=delivery_workflow, permission_check=delivery_check,
        state_store=state_store, idempotency_key=f"{key}:{delivery_skill}",
        max_attempts=1, time_limit_seconds=20, repo_root=root,
    )
    traces.append(_tool_trace(state_store, selected))
    output = selected.get("output") if isinstance(selected.get("output"), Mapping) else {}
    status = "planned" if selected.get("status") == "success" and output.get("status") == "selected" and isinstance(output.get("selected"), Mapping) else output.get("status")
    if selected.get("status") != "success":
        status = selected.get("status", "blocked")
    if status not in {"planned", "no_work"}:
        status = "blocked" if status not in {"rejected", "needs_clarification", "failed"} else status
    return {
        "status": status,
        "request_id": request_id,
        "selected": output.get("selected") if status == "planned" else None,
        "issues": output.get("exclusions", []),
        "error": selected.get("error"),
        "trace": {"skills": traces, "ai_invocations": 0, "repository_mutations": 0},
    }


def _intake_failure(request_id: Any, outcome: Mapping[str, Any], traces: list[dict[str, Any]]) -> dict[str, Any]:
    output = outcome.get("output") if isinstance(outcome.get("output"), Mapping) else {}
    status = outcome.get("status")
    return {
        "status": status if status in {"needs_clarification", "rejected", "blocked", "failed"} else "blocked",
        "request_id": request_id,
        "selected": None,
        "issues": output.get("issues", []),
        "error": outcome.get("error"),
        "trace": {"skills": traces, "ai_invocations": 0, "repository_mutations": 0},
    }


def build_plan_next(
    *,
    milestone_id: str = "MS-0.1.1-ADAM",
    state_store: ExecutionStateStore | None = None,
    idempotency_key: str | None = None,
    repo_root: str | Path = ROOT,
) -> dict[str, Any]:
    """Ask David's active registered skill for a read-only milestone plan."""
    root = Path(repo_root).resolve()
    try:
        if not isinstance(state_store, ExecutionStateStore):
            state_path = STATE_DATABASE if root == ROOT.resolve() else shared_state_database(root)
            state_store = ExecutionStateStore(state_path)
        grant_store = LazyGrantStore(root)
        delivery_agent = json.loads((root / "agents/delivery.json").read_text())
    except (GrantStoreError, OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return {"status": "blocked", "error": {"code": "trusted_planning_components_unavailable"}}

    outcome = execute_registered_skill(
        delivery_agent,
        "delivery.manage_backlog",
        {"workspace_id": "rig-build", "milestone_id": milestone_id},
        workflow_id="david.plan_next",
        permission_check=_permission_check(grant_store, "delivery", "david.plan_next", "rig-build"),
        state_store=state_store,
        idempotency_key=idempotency_key or f"david-plan-{uuid.uuid4().hex}",
        max_attempts=1,
        time_limit_seconds=20,
        repo_root=root,
    )
    output = outcome.get("output")
    if outcome.get("status") in {"blocked", "rejected"} and isinstance(output, Mapping):
        assessment = output.get("select_next")
        if isinstance(assessment, Mapping) and assessment.get("status") in {
            "blocked", "unsupported_milestone", "missing_authorization", "proposed",
        }:
            return format_read_only_plan(assessment, milestone_id=milestone_id)
    if outcome.get("status") != "success":
        return {
            "status": "blocked",
            "error": outcome.get("error") or {"code": outcome.get("status", "planning_failed")},
        }
    if not isinstance(output, Mapping):
        return {"status": "blocked", "error": {"code": "invalid_selector_output"}}
    return format_read_only_plan(output, milestone_id=milestone_id)


def build_plan_self_development(
    *,
    state_store: ExecutionStateStore | None = None,
    idempotency_key: str | None = None,
    repo_root: str | Path = ROOT,
) -> dict[str, Any]:
    """Ask David's registered SELF skill for a read-only milestone plan."""
    root = Path(repo_root).resolve()
    try:
        if not isinstance(state_store, ExecutionStateStore):
            state_path = STATE_DATABASE if root == ROOT.resolve() else shared_state_database(root)
            state_store = ExecutionStateStore(state_path)
        grant_store = LazyGrantStore(root)
        delivery_agent = json.loads((root / "agents/delivery.json").read_text())
    except (GrantStoreError, OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return {"status": "blocked", "error": {"code": "trusted_planning_components_unavailable"}}

    outcome = execute_registered_skill(
        delivery_agent,
        "delivery.plan_self",
        {"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
        workflow_id="david.plan_self_development",
        permission_check=_permission_check(grant_store, "delivery", "david.plan_self_development", "rig-build"),
        state_store=state_store,
        idempotency_key=idempotency_key or f"david-self-plan-{uuid.uuid4().hex}",
        max_attempts=1,
        time_limit_seconds=20,
        repo_root=root,
    )
    if outcome.get("status") != "success":
        return {
            "status": "blocked",
            "error": outcome.get("error") or {"code": outcome.get("status", "planning_failed")},
        }
    output = outcome.get("output")
    if not isinstance(output, Mapping):
        return {"status": "blocked", "error": {"code": "invalid_selector_output"}}
    return format_read_only_plan(output, milestone_id="MS-0.1.1-SELF")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rig")
    subparsers = parser.add_subparsers(dest="cmd", required=True)
    create = subparsers.add_parser("create-project")
    create.add_argument("slug")
    create.add_argument("--name", required=True)
    create.add_argument("--request-id", help="Stable explicit provisioning request ID")
    subparsers.add_parser("projects")
    subparsers.add_parser("vector-health")
    subparsers.add_parser("catalogue")
    runtime = subparsers.add_parser("runtime", help="operate a registered persistent workflow")
    runtime.add_argument("--request-json", required=True)
    submit = subparsers.add_parser("submit", help="submit a structured request through Adam")
    submit.add_argument("--preview", action="store_true", help="Show exact requested Adam grants without effects")
    submit.add_argument("--request-json", required=True, help="Structured request, provisioning envelope, or text with explicit request/workspace IDs")
    build = subparsers.add_parser("build", help="read-only Rig Build planning commands")
    build_commands = build.add_subparsers(dest="build_cmd", required=True)
    continuation = build_commands.add_parser("continue", help="start or resume a bounded persistent backlog session")
    continuation.add_argument("--envelope-file", required=True)
    continuation.add_argument("--source-root", required=True)
    plan = build_commands.add_parser("plan", help="select a plan without starting execution")
    plan.add_argument("--next", action="store_true", required=True, help="select the next eligible milestone leaf")
    plan.add_argument("--milestone", help="canonical milestone ID (defaults to ADAM)")
    self_plan = build_commands.add_parser("plan-self", help="read-only David plan for the SELF development milestone")
    self_plan.add_argument("--next", action="store_true", required=True, help="select the next eligible SELF milestone leaf")
    resume = build_commands.add_parser("resume", help="resume an interrupted persisted execution")
    resume.add_argument("--execution-id", required=True)
    cancel = build_commands.add_parser("cancel", help="request cooperative cancellation of a persisted execution")
    cancel.add_argument("--execution-id", required=True)
    pause = build_commands.add_parser("pause", help="request a cooperative pause of a persisted execution")
    pause.add_argument("--execution-id", required=True)
    status = build_commands.add_parser("status", help="read the redacted status of a persisted execution")
    status.add_argument("--execution-id", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "build" and args.build_cmd == "continue":
        from engine.self_build import continue_backlog
        try:
            envelope = json.loads(Path(args.envelope_file).read_text())
            result = continue_backlog(envelope, args.source_root,
                state_store=ExecutionStateStore(STATE_DATABASE), repo_root=ROOT)
        except (OSError, ValueError):
            result = {"status": "rejected", "reason_code": "continuation_request_invalid"}
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") == "completed" else 2
    if args.cmd == "runtime":
        from engine.runtime import operate
        try:
            request = json.loads(args.request_json)
            fingerprint = request.get("approval_fingerprint") if isinstance(request, dict) else None
            result = operate(request, state_store=ExecutionStateStore(STATE_DATABASE),
                permission_check=_permission_check(LazyGrantStore(ROOT), "operator_runtime", "registered_workflow_runtime",
                    "rig-build", approval_fingerprint=fingerprint, repo_root=ROOT))
        except (ValueError, OSError):
            result = {"status": "rejected", "error": {"code": "invalid_runtime_request"}}
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") in {"success", "pause_requested", "cancellation_requested"} else 2
    if args.cmd == "create-project":
        from engine.adam_intake import submit_adam_request
        result=submit_adam_request({"request":{"request_id":args.request_id or "create-project:"+args.slug,
                   "intent":"new_project","workspace_id":args.slug},"name":args.name,
                   "initial_requirements":{"items":[]},"initial_backlog":{"items":[]}})
        print(json.dumps(result,indent=2,sort_keys=True))
        return 0 if result.get("status")=="provisioned" else 2
    if args.cmd == "projects":
        print(json.dumps([manifest for _, manifest in discover()], indent=2))
        return 0
    if args.cmd == "vector-health":
        from engine.vector import health

        print(health())
        return 0
    if args.cmd == "submit":
        try:
            request = json.loads(args.request_json)
        except (json.JSONDecodeError, TypeError):
            result = {
                "status": "rejected", "request_id": None, "selected": None,
                "issues": [{"code": "invalid_json", "path": "request"}],
                "trace": {"skills": [], "ai_invocations": 0, "repository_mutations": 0},
            }
        else:
            from engine.adam_intake import submit_adam_request, preview_adam_request
            result = preview_adam_request(request) if args.preview else submit_adam_request(request)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") in {"planned", "no_work", "needs_clarification", "needs_confirmation", "provisioned", "preview", "requirements_updated", "architecture_updated", "architecture_handed_off", "delivery_planned", "delivery_updated", "review_ready"} else 2
    if args.cmd == "build" and args.build_cmd == "plan":
        result = build_plan_next(milestone_id=args.milestone) if args.milestone is not None else build_plan_next()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") in {"selected", "no_work"} else 2
    if args.cmd == "build" and args.build_cmd == "plan-self":
        result = build_plan_self_development()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") in {"selected", "no_work"} else 2
    if args.cmd == "build" and args.build_cmd in {"resume", "cancel", "pause", "status"}:
        operation = {
            "resume": "process.execute", "cancel": "process.cancel",
            "pause": "process.cancel", "status": "monitoring.read",
        }[args.build_cmd]
        result = {
            "status": "denied",
            "execution_id": args.execution_id,
            "error": {"code": "runtime_operation_grant_unavailable", "required_permission": operation},
        }
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    for folder in ("agents", "skills", "tools"):
        print(folder, len(list((ROOT / folder).rglob("*.json"))), "design definitions; see registry status")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
