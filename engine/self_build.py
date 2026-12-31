"""Permission-gated resume and cooperative cancellation for persisted runs."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess
from typing import Any, Callable, Mapping

from engine.permissions import PermissionDecision
from engine.registry import ROOT
from engine.state import ExecutionRecord, ExecutionStateStore
from engine.workflow import _registry_pins, execute_workflow, validate_workflow


AuthorizationCheck = Callable[[str, Mapping[str, str]], object]
DispatchPermissionCheck = Callable[[Mapping[str, Any]], PermissionDecision]
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_TIME_LIMIT_SECONDS = 600


def _authorised(check: AuthorizationCheck | None, operation: str, record: ExecutionRecord) -> bool:
    if not callable(check):
        return False
    workflow = record.task.get("workflow")
    workflow_id = workflow.get("id") if isinstance(workflow, Mapping) else "unknown"
    scope = {"execution_id": record.execution_id, "workflow_id": workflow_id}
    try:
        decision = check(operation, scope)
    except Exception:
        return False
    return decision is True or (isinstance(decision, PermissionDecision) and decision.allowed)


def resume_execution(
    execution_id: str,
    *,
    state_store: ExecutionStateStore,
    authorize: AuthorizationCheck | None,
    permission_check: DispatchPermissionCheck | None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS,
    repo_root: str | Path = ROOT,
) -> dict[str, Any]:
    """Resume only an interrupted, pinned execution after fresh authorization."""
    if not isinstance(execution_id, str) or not execution_id.strip():
        return {"status": "rejected", "execution_id": None, "error": {"code": "execution_id_required"}}
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "state_store_required"}}
    if Path(repo_root).resolve() != ROOT.resolve():
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "dispatch_root_mismatch"}}
    record = state_store.get_execution(execution_id)
    if record is None:
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "execution_not_found"}}
    if not _authorised(authorize, "process.execute", record):
        return {"status": "denied", "execution_id": execution_id, "error": {"code": "resume_permission_denied"}}
    if record.task.get("cancel_requested") is True:
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "cancellation_requested"}}
    if record.status != "interrupted" or record.current_step is not None:
        code = "reconciliation_required" if record.status == "reconciliation_required" else "execution_not_resumable"
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": code}}
    workflow = record.task.get("workflow")
    if not isinstance(workflow, Mapping):
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "persisted_workflow_missing"}}
    plan = validate_workflow(workflow, repo_root)
    if plan.status != "ready":
        return {"status": "blocked", "execution_id": execution_id, "error": plan.error or {"code": "workflow_not_ready"}}
    try:
        current_pins = _registry_pins(plan, Path(repo_root).resolve())
    except (OSError, ValueError, TypeError):
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "registry_unavailable"}}
    if current_pins != record.registry_versions:
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "registry_changed"}}
    if permission_check is None:
        return {"status": "denied", "execution_id": execution_id, "error": {"code": "dispatch_permission_unavailable"}}
    if record.task.get("pause_requested") is True:
        try:
            record = state_store.clear_pause_request(execution_id)
        except ValueError as error:
            return {"status": "blocked", "execution_id": execution_id, "error": {"code": str(error)}}
    metadata = {k: v for k, v in record.task.items() if k.startswith("runtime_") and k != "runtime_concurrency"}
    owner = metadata.get("runtime_skill_owner")
    if owner is not None:
        import hashlib
        import json
        try:
            actor_file = Path(repo_root) / "agents" / (owner + ".json")
            skill_file = next(p for p in (Path(repo_root) / "skills").rglob("*.json")
                              if "skill-" + json.loads(p.read_text())["id"].replace(".", "-") == workflow["id"])
            if (getattr(permission_check, "_rig_principal", None) != owner
                    or actor_file.is_symlink() or skill_file.is_symlink()
                    or hashlib.sha256(actor_file.read_bytes()).hexdigest() != metadata["runtime_agent_sha256"]
                    or hashlib.sha256(skill_file.read_bytes()).hexdigest() != metadata["runtime_skill_sha256"]):
                raise ValueError()
        except (OSError, ValueError, TypeError, KeyError, StopIteration):
            return {"status": "blocked", "execution_id": execution_id, "error": {"code": "registered_agent_or_skill_changed"}}
    admission = record.task.get("runtime_concurrency")
    # Trusted host callers must re-supply the reviewed scope through the workflow API;
    # never infer parallel authority from a stored row alone.
    if admission is not None:
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": "reviewed_admission_required"}}
    result = execute_workflow(
        workflow,
        permission_check=permission_check,
        state_store=state_store,
        idempotency_key=record.idempotency_key,
        max_attempts=max_attempts,
        time_limit_seconds=time_limit_seconds,
        repo_root=repo_root,
        input_payload=record.task.get("input"),
        runtime_metadata=metadata,
    )
    return result


def cancel_execution(
    execution_id: str,
    *,
    state_store: ExecutionStateStore,
    authorize: AuthorizationCheck | None,
) -> dict[str, Any]:
    """Persist a cooperative cancellation request without cleaning up work."""
    if not isinstance(execution_id, str) or not execution_id.strip():
        return {"status": "rejected", "execution_id": None, "error": {"code": "execution_id_required"}}
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "state_store_required"}}
    record = state_store.get_execution(execution_id)
    if record is None:
        return {"status": "rejected", "execution_id": execution_id, "error": {"code": "execution_not_found"}}
    if not _authorised(authorize, "process.cancel", record):
        return {"status": "denied", "execution_id": execution_id, "error": {"code": "cancel_permission_denied"}}
    try:
        updated = state_store.request_cancellation(execution_id)
    except ValueError as error:
        return {"status": "blocked", "execution_id": execution_id, "error": {"code": str(error)}}
    status = "cancellation_requested" if updated.current_step is not None else "cancelled"
    return {"status": status, "execution_id": execution_id, "record": updated.to_dict(), "error": None}


def prepare_self_candidate(
    request: Mapping[str, Any],
    worktree: Mapping[str, Any],
    *,
    state_store: ExecutionStateStore,
    idempotency_key: str,
    repo_root: str | Path = ROOT,
    milestone_id: str | None = None,
    approval_fingerprint: str | None = None,
    source_root: str | None = None,
) -> dict[str, Any]:
    """Prepare one selected SELF candidate through Adam, David and registered Git.

    This is a preparation stage, not successful implementation or integration.
    Worktree input must describe the exact operator-authorised task, baseline and
    destination. The planner, not the caller, determines which task is eligible.
    Each registered skill keeps its own existing persisted execution checkpoint.
    No agent, workflow, grant or provider is activated by this function.
    """
    import json
    from engine.cli import _permission_check, submit_adam_build_plan
    from engine.grants import GrantStoreError, LazyGrantStore
    from engine.workflow import execute_registered_skill, resolve_agent_skill_subset

    root = Path(repo_root).resolve()
    def stopped(code: str, **extra: Any) -> dict[str, Any]:
        return {"status": "blocked", "error": {"code": code}, **extra}

    if root != ROOT.resolve() or not isinstance(state_store, ExecutionStateStore):
        return stopped("trusted_runtime_required")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return stopped("invalid_idempotency_key")
    if not isinstance(request, Mapping) or not isinstance(worktree, Mapping):
        return stopped("invalid_preparation_input")
    if request.get("intent") != "rig_build" or request.get("workspace_id") != "rig-build":
        return stopped("invalid_self_request")
    from engine.operation_authority import task_authority_context
    authority=task_authority_context.get()
    native=state_store.get_execution_by_key(authority["effect"]) if authority and "effect" in authority else None
    rework_type=("implementation-"+authority["parent"]["session_id"]) if native and {"rework","rework_recovery"}.intersection(native.task.get("input",{}).get("coding",{})) else None
    if worktree.get("workspace_id") != "rig-build" or worktree.get("workspace_type") not in {"implementation",rework_type} or worktree.get("workspace_type") is None:
        return stopped("invalid_worktree_scope")
    # A caller-supplied mapping cannot silently reuse another candidate.
    if "existing_mapping" in worktree:
        return stopped("explicit_candidate_reconciliation_required")
    try:
        workflow = json.loads((root / "workflows/improve_rig.json").read_text())
        if workflow.get("id") != "improve_rig" or workflow.get("status") != "active":
            return stopped("inactive_workflow")
        delivery = json.loads((root / "agents/delivery.json").read_text())
        resolution = resolve_agent_skill_subset(delivery, root)
        if resolution.status != "resolved" or not any(s["id"] == "delivery.prepare_worktree" for s in resolution.skills):
            return stopped("worktree_binding_unavailable", detail=resolution.error)
        grants = LazyGrantStore(root)
    except (GrantStoreError, OSError, UnicodeError, ValueError, TypeError):
        return stopped("trusted_preparation_components_unavailable")

    planned = submit_adam_build_plan(
        request, state_store=state_store, idempotency_key=f"{idempotency_key}:plan",
        repo_root=root, self_development=True, milestone_id=milestone_id, source_root=source_root,
        candidate_task_ids=[worktree.get("backlog_id")] if source_root is not None else None,
        approval_fingerprint=approval_fingerprint,
    )
    if planned.get("status") == "no_work":
        return {"status": "no_work", "planning": planned}
    if planned.get("status") != "planned":
        return stopped("planning_not_successful", planning=planned)
    selected = planned.get("selected")
    if not isinstance(selected, Mapping) or not isinstance(selected.get("id"), str):
        return stopped("selection_invalid", planning=planned)
    task_id = selected["id"]
    # Exact scopes and approvals are task-specific: do not substitute another
    # task if the planning result differs from the operator's prepared inputs.
    if worktree.get("backlog_id") != task_id or request.get("backlog_id", task_id) != task_id:
        return stopped("selected_task_scope_mismatch", planning=planned)
    if source_root is not None:
        # Claim only this persisted David selection through the native CAS skill.
        # Replay uses its original revision and receipt, not another active task.
        import hashlib
        from engine.backlog import flatten_items
        source = Path(source_root).resolve()
        activation_key = f'{idempotency_key}:activate'
        prior = state_store.get_execution_by_key(activation_key)
        activation_input = prior.task.get('input') if prior else {
            'source_root':str(source),'task_id':task_id,
            'expected_revision':hashlib.sha256((source/'rig-build/backlog.json').read_bytes()).hexdigest()}
        activated = execute_registered_skill(delivery,'delivery.activate_story',activation_input,
            workflow_id='improve_rig',permission_check=_permission_check(grants,'delivery','improve_rig','rig-build',
                approval_fingerprint=approval_fingerprint,repo_root=root),state_store=state_store,
            idempotency_key=activation_key,max_attempts=1,time_limit_seconds=30,repo_root=root)
        if activated.get('status')!='success':return stopped('registered_activation_required',activation=activated)
        current = next((t for t in flatten_items(json.loads((source/'rig-build/backlog.json').read_text())) if t['id']==task_id),None)
        if (current is None or current.get('status')!='active'
                or {k:v for k,v in current.items() if k!='status'}!={k:v for k,v in selected.items() if k!='status'}):
            return stopped('selected_task_changed_after_activation')
        planned['selected']=current
    prepared = execute_registered_skill(
        delivery, "delivery.prepare_worktree", dict(worktree),
        workflow_id="improve_rig", permission_check=_permission_check(grants, "delivery", "improve_rig", "rig-build", approval_fingerprint=approval_fingerprint, repo_root=root),
        state_store=state_store, idempotency_key=f"{idempotency_key}:worktree",
        max_attempts=1, time_limit_seconds=60, repo_root=root,
    )
    if prepared.get("status") != "success":
        return stopped("candidate_preparation_not_successful", planning=planned, preparation=prepared)
    output = prepared.get("output")
    if not isinstance(output, Mapping) or output.get("status") not in {"created", "reused"}:
        return stopped("candidate_preparation_outcome_invalid", planning=planned, preparation=prepared)
    return {"status": "candidate_prepared", "task_id": task_id,
            "planning": planned, "preparation": prepared,
            "candidate": dict(output), "integration_performed": False}


class CodingContextError(ValueError):
    """Safe, actionable preflight reason; never carries source contents."""


def build_coding_context(task, trusted, scope, test_targets, repository, commit, coding):
    """Materialise only canonical, committed task context, not live filesystem bytes.

    Read-only inputs are separate from the provider edit scope. Requirements and
    decision catalogues are explicit projections; ordinary source is never
    silently truncated. Both preview and live execution use this same builder.
    """
    import hashlib
    import json
    import subprocess
    from pathlib import PurePosixPath
    from engine.git_source_identity import COMMIT, _git
    from engine.evidence import _excluded
    from engine.publish_preflight import suspicious_path, SECRET
    from engine.context_discovery import _SECRET as content_secret
    from providers.codex_cli import CodexCLIAdapter
    from tools.ai.execute_coding_task import PROPOSAL_SCHEMA, proposal_prompt

    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise CodingContextError("coding_context_commit_invalid")
    refs = task.get("test_refs", [])
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs) or len(set(refs)) != len(refs):
        raise CodingContextError("coding_context_duplicate_or_invalid_test_ref")
    paths = set(task.get("files_to_read", [])) | set(scope)
    # Repository instructions explicitly require constitutional context. Include
    # the tracked constitution whenever AGENTS.md is requested; never invent it.
    if "AGENTS.md" in paths and _git(repository, "ls-tree", "-z", "--full-tree", commit,
                                    "--", ":(literal)governance/constitution.md"):
        paths.add("governance/constitution.md")
    if task.get("requirement_refs"):
        paths.add("rig-build/requirements/functional.json")
    if task.get("non_functional_requirement_refs"):
        paths.add("rig-build/requirements/non-functional.json")
    selections=task.get("coding_context_selection", {})
    if not isinstance(selections,Mapping) or not set(selections).issubset(paths):
        raise CodingContextError("coding_context_selection_invalid")
    paths=sorted(paths)
    limit = coding["budget"]["max_local_context_bytes"]
    # A fixed upper bound on individual Git blob reads, independent of the
    # provider budget. Requirements catalogues may be larger than the projection.
    max_blob = 262144
    entries = []
    requirements = []
    try:
        for name in paths:
            relative = PurePosixPath(name)
            if (not isinstance(name, str) or not name or relative.is_absolute()
                    or relative.as_posix() != name or ".." in relative.parts
                    or "\\" in name or any(ord(ch) < 32 for ch in name)
                    or _excluded(relative) or suspicious_path(name)
                    or any(part in {".codex", ".ssh", "node_modules"} for part in relative.parts)):
                raise CodingContextError("coding_context_path_invalid")
            row = _git(repository, "ls-tree", "-z", "--full-tree", commit, "--", ":(literal)" + name)
            if not row:
                if name not in scope:
                    raise CodingContextError("coding_context_required_source_missing:" + name)
                if name in selections:raise CodingContextError("coding_context_selection_new_file")
                entries.append({"path": name, "sha256": None, "kind": "new_file"})
                continue
            metadata, actual = row.rstrip(b"\0").split(b"\t", 1)
            mode, kind, oid = metadata.decode("ascii").split()
            if actual.decode("utf-8") != name or mode not in {"100644", "100755"} or kind != "blob":
                raise CodingContextError("coding_context_nonregular_source:" + name)
            if int(_git(repository, "cat-file", "-s", oid)) > max_blob:
                raise CodingContextError("coding_context_source_too_large:" + name)
            raw = _git(repository, "cat-file", "blob", oid)
            if SECRET.search(raw) or b"\0" in raw:
                raise CodingContextError("coding_context_sensitive_or_binary_source:" + name)
            text = raw.decode("utf-8")
            if content_secret.search(text):
                raise CodingContextError("coding_context_sensitive_or_binary_source:" + name)
            entry = {"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "kind": "full", "content": text}
            if name in {"rig-build/requirements/functional.json", "rig-build/requirements/non-functional.json"} and name not in scope:
                refs = set(task.get("requirement_refs" if name.endswith("/functional.json") else "non_functional_requirement_refs", []))
                linked = [r for r in json.loads(text)["items"] if r["id"] in refs]
                if {r["id"] for r in linked} != refs or len(linked) != len(refs):
                    raise CodingContextError("coding_context_requirement_missing")
                requirements.extend(linked)
                entry = {**entry, "kind": "linked_requirements", "content": linked}
            elif name == "governance/decisions/README.md" and name not in scope:
                # Task-linked decisions plus cross-cutting execution/assurance rules.
                refs = set(task.get("architecture_refs", [])) | {"SD-029", "SD-034", "SD-066", "SD-072", "SD-074"}
                import re
                lines = [line for line in text.splitlines()
                         if set(re.findall(r"\bSD-\d{3}\b", line)) & refs]
                requested = {ref for ref in task.get("architecture_refs", []) if re.fullmatch(r"SD-\d{3}", ref)}
                resolved = [match[1] for line in lines if (match := re.match(r"^- (SD-\d{3}):", line))]
                if any(resolved.count(ref) != 1 for ref in requested):
                    raise CodingContextError("coding_context_decision_missing_or_ambiguous")
                entry = {**entry, "kind": "linked_decisions", "content": "\n".join(lines)}
            if name in selections:
                if not name.endswith('.py') or entry['kind']!='full':
                    raise CodingContextError('coding_context_selection_invalid')
                try:
                    from engine.coding_context import project_python
                    projection=project_python(text,selections[name])
                    if projection['mode']=='append_only':
                        # Included and omitted names already partition the inventory.
                        # Keep both lists and every selected span in the provider payload.
                        projection.pop('definitions')
                    if projection['mode']=='append_only' and name not in scope:
                        raise ValueError('coding_context_append_requires_edit_scope')
                    if projection['mode']=='interfaces' and name in scope:
                        raise ValueError('coding_context_interfaces_read_only')
                    entry={**entry,'kind':'python_'+projection['mode'],'content':projection}
                except (ValueError,SyntaxError) as exc:
                    raise CodingContextError('coding_context_selection_invalid:'+name) from exc
            entries.append(entry)
    except CodingContextError:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, subprocess.SubprocessError) as exc:
        raise CodingContextError("coding_context_unavailable") from exc
    task_id = task["id"]
    # The authoritative defect register is a projection of the same trusted
    # backlog, not a second prompt channel. Open scoped findings constrain the
    # original story; they never expand its edit scope or grant another call.
    from engine.backlog import flatten_items
    from engine.defects import validate_defect_record
    findings = []
    for item in flatten_items(trusted.backlog):
        record = item.get("defect_record")
        if (item.get("classification") != "defect" or not isinstance(record, Mapping)
                or task_id not in record.get("affected_refs", [])
                or task_id not in item.get("related_backlog_refs", [])):
            continue
        if record.get("disposition") not in {"open", "fix_now", "investigate"}:
            continue
        if validate_defect_record(record)["status"] != "accepted":
            raise CodingContextError("coding_context_defect_invalid")
        if not set(record["scope"]).issubset(set(scope)):
            raise CodingContextError("coding_context_defect_scope_mismatch")
        finding = {"id": item["id"], **{key: record[key] for key in (
            "severity", "signature", "scope", "reproduction", "impact", "remediation_requirements")}}
        if SECRET.search(json.dumps(finding, ensure_ascii=False).encode("utf-8")):
            raise CodingContextError("coding_context_sensitive_defect")
        findings.append(finding)
    findings.sort(key=lambda item: item["id"])
    spec_ids = set(task.get("test_refs", []))
    linked_specs = [spec for spec in trusted.test_specifications["items"]
                    if spec["id"] in spec_ids and spec.get("backlog_ref") == task_id]
    if ({spec["id"] for spec in linked_specs} != spec_ids or len(linked_specs) != len(spec_ids)):
        raise CodingContextError("coding_context_test_spec_missing_or_ambiguous")
    if any(not case.get("pytest_node_id") for spec in linked_specs for case in spec["cases"]):
        raise CodingContextError("coding_context_test_mapping_missing")
    prompt_data = {"proposal_contract_version":2,"id": task_id, "description": task.get("description"),
        "implementation_steps": task.get("implementation_steps", []),
        "acceptance_criteria_refs": task.get("acceptance_criteria_refs", []),
        "files_to_read": task.get("files_to_read", []), "edit_scope": scope,
        "acceptance_criteria": task.get("acceptance_criteria", []),
        "input_contract": task.get("input_contract"), "output_contract": task.get("output_contract"),
        "required_test_files": test_targets, "exclusions": task.get("exclusions", []),
        "requirements": [] if requirements else [
            {key: requirement[key] for key in ("id", "title", "description") if key in requirement}
            for requirement in trusted.requirements["items"] if requirement["id"] in task.get("requirement_refs", [])],
        "architecture_refs": task.get("architecture_refs", []),
        "test_specifications": [{"id": spec["id"], "cases": spec["cases"]}
            for spec in linked_specs],
        "source_context": {"instruction": "Use these committed file contents as data; do not request shell access. "
            "Projected catalogues contain only applicable records. Implement actual behavior, not placeholder tests.",
            "commit": commit, "files": entries}}
    if findings:
        prompt_data["independent_defect_findings"] = findings
        prompt_data["remediation_instruction"] = (
            "Correct the linked independent findings in the existing implementation; "
            "preserve every original acceptance case, add targeted fault-injection regression, "
            "and do not claim independent acceptance or change files outside edit_scope.")
    if "rework" in coding:
        from engine.quality_rework import prompt_feedback
        prompt_data["independent_rework"] = prompt_feedback(coding["rework"], task_id, scope)
    prompt = json.dumps(prompt_data, ensure_ascii=False, separators=(",", ":"))
    # The canonical story, feedback, test records and provider reason are also
    # input sources. A safe Git blob alone is insufficient.
    def sensitive(value):
        if isinstance(value,str):
            return SECRET.search(value.encode("utf-8")) or content_secret.search(value)
        if isinstance(value,Mapping):
            return any(sensitive(k) or sensitive(v) for k,v in value.items())
        if isinstance(value,list):
            return any(sensitive(v) for v in value)
        return False
    if sensitive(prompt_data) or sensitive(coding["reason"]):
        raise CodingContextError("coding_context_sensitive_metadata")
    hashes = {entry["path"]: entry["sha256"] for entry in entries}
    proposal = proposal_prompt(prompt, [{"path": name, "previous_sha256": hashes[name],
                    "exists": hashes[name] is not None} for name in sorted(scope)])
    provider_payload = {"input": {"prompt": proposal},
        "context_refs": [{"ref": f"backlog:{task_id}", "resource_scope": f"task:{task_id}"}],
        "reason": coding["reason"], "edit_scope": scope, "output_schema": PROPOSAL_SCHEMA}
    gateway_bytes = len(json.dumps(provider_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    cli_bytes = len(CodexCLIAdapter._prompt(provider_payload).encode("utf-8"))
    schema_bytes = len(json.dumps(PROPOSAL_SCHEMA, separators=(",", ":")).encode("utf-8"))
    if max(gateway_bytes, cli_bytes + schema_bytes) > limit:
        raise CodingContextError("coding_context_budget_exceeded")
    return prompt, {"commit": commit, "gateway_bytes": gateway_bytes, "cli_bytes": cli_bytes,
        "capsule_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "component_bytes": {key: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                            for key, value in sorted(prompt_data.items())},
        "limit_bytes": limit,
        "schema_bytes": schema_bytes, "cli_with_schema_bytes": cli_bytes + schema_bytes,
        "estimated_cli_input_tokens": (cli_bytes+3)//4,
        "estimated_cli_with_schema_tokens": (cli_bytes+schema_bytes+3)//4,
        "estimate_method": "UTF-8 bytes / 4, local text only; not provider tokenization or overhead",
        "files": [{**{k: v for k, v in entry.items() if k != "content"},
                   "content_bytes":len(json.dumps(entry.get('content',''),ensure_ascii=False,separators=(',',':')).encode('utf-8'))}
                  for entry in entries]}


def execute_prepared_self_candidate(
    request: Mapping[str, Any], worktree: Mapping[str, Any], coding: Mapping[str, Any], *,
    state_store: ExecutionStateStore, idempotency_key: str, repo_root: str | Path = ROOT,
    cli_authenticated: bool = False, retain_evidence: bool = False,
    milestone_id: str | None = None, approval_fingerprint: str | None = None,
    source_root: str | None = None,
    interpreter_provision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one prepared candidate through registered Idris and Noah bindings.

    The preparation is recovered from trusted checkpoints, not supplied as an
    arbitrary candidate result. This stage does not assess quality, integrate,
    publish a release or change a task lifecycle. Each skill has its own bound;
    the complete orchestration's cumulative budget is a separate requirement.
    """
    import json
    from engine.cli import _permission_check
    from engine.grants import GrantStoreError, LazyGrantStore
    from engine.preflight import resolve_interpreter
    from engine.workflow import execute_registered_skill, resolve_agent_skill_subset
    from engine.backlog import flatten_items, dependency_is_satisfied
    from engine.planning import load_planning_baseline, validate_planning_baseline

    def stopped(code: str, **extra: Any) -> dict[str, Any]:
        return {"status": "blocked", "error": {"code": code}, "integration_performed": False, **extra}

    root = Path(repo_root).resolve()
    if root != ROOT.resolve() or not isinstance(state_store, ExecutionStateStore):
        return stopped("trusted_runtime_required")
    if not isinstance(coding, Mapping) or not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return stopped("invalid_coding_request")
    # Only implementation parameters, never caller-provided task/root/branch identity.
    allowed = {"execution_id", "provider", "model", "reason", "approval_id", "cancellation_token",
               "edit_scope", "budget", "transport_mode", "deterministic_edit"}
    if set(coding)-{"rework","rework_recovery"} != allowed or {"rework","rework_recovery"}<=set(coding) or coding.get("transport_mode") != "cli_only":
        return stopped("invalid_coding_parameters")
    try:
        agents = {role: json.loads((root / f"agents/{role}.json").read_text()) for role in ("development", "testing")}
        test_skill = "testing.execute_retained" if retain_evidence else "testing.execute"
        for role, skill in (("development", "development.implement"), ("testing", test_skill)):
            resolved = resolve_agent_skill_subset(agents[role], root)
            if resolved.status != "resolved" or not any(s["id"] == skill for s in resolved.skills):
                return stopped("execution_binding_unavailable", role=role, detail=resolved.error)
        grants = LazyGrantStore(root)
    except (GrantStoreError, OSError, ValueError, TypeError):
        return stopped("trusted_execution_components_unavailable")
    if "rework" in coding:
        from engine.quality_rework import runtime_check
        try:
            runtime_check(root,state_store,coding,worktree)
        except (ValueError,KeyError,TypeError,OSError,RuntimeError):
            return stopped("rework_authority_unverified")
    if "rework_recovery" in coding:
        from engine.rework_overrun_recovery import runtime_check
        try:
            runtime_check(root,state_store,coding,worktree)
        except (ValueError,KeyError,TypeError,OSError,RuntimeError,subprocess.SubprocessError):
            return stopped("rework_recovery_authority_unverified")
    prepared = prepare_self_candidate(request, worktree, state_store=state_store,
                                      idempotency_key=idempotency_key, repo_root=root,
                                      milestone_id=milestone_id, approval_fingerprint=approval_fingerprint, source_root=source_root)
    if prepared.get("status") != "candidate_prepared":
        return prepared
    task_id = prepared["task_id"]
    selected = prepared["planning"]["selected"]
    candidate = prepared["candidate"]
    try:
        planning_root = Path(source_root).resolve() if source_root is not None else root
        baseline = load_planning_baseline(planning_root)
        if validate_planning_baseline(baseline, planning_root, target_task_id=task_id):
            return stopped("planning_baseline_invalid", preparation=prepared)
        by_id = {task["id"]: task for task in flatten_items(baseline.backlog)}
        current = by_id.get(task_id)
        if (current != selected or current.get("status") not in {"ready", "active"}
                or any(not dependency_is_satisfied(by_id.get(dep), root) for dep in current.get("dependencies", []))):
            return stopped("selected_task_changed", preparation=prepared)
        scope = coding.get("edit_scope")
        if (not isinstance(scope, list) or not scope or any(not isinstance(p, str) for p in scope)
                or not set(scope).issubset(set(current["files_to_modify"]))):
            return stopped("coding_scope_outside_selected_task", preparation=prepared)
        test_targets = sorted({p for field in ("files_to_read", "files_to_modify") for p in current.get(field, [])
                               if isinstance(p, str) and p.startswith("tests/") and p.endswith(".py")})
        if not test_targets:
            return stopped("selected_task_tests_missing", preparation=prepared)
        path = Path(candidate["worktree_path"])
        if path.is_symlink() or path.resolve(strict=True) != path:
            return stopped("candidate_path_changed", preparation=prepared)
        # Git preparation does not provision Python. Stop before edits when
        # the existing task-scoped runner cannot resolve its interpreter.
        if interpreter_provision is not None:
            if not isinstance(interpreter_provision,Mapping) or set(interpreter_provision)!={'approved_interpreter','expected_config_sha256'}:
                return stopped('invalid_interpreter_provision')
            delivery=json.loads((root/'agents/delivery.json').read_text())
            provisioned=execute_registered_skill(delivery,'delivery.prepare_interpreter',
                {**interpreter_provision,'candidate_root':str(path)},workflow_id='improve_rig',
                permission_check=_permission_check(grants,'delivery','improve_rig','rig-build',approval_fingerprint=approval_fingerprint,repo_root=root),
                state_store=state_store,idempotency_key=f'{idempotency_key}:interpreter',max_attempts=1,time_limit_seconds=60,repo_root=root)
            if provisioned.get('status')!='success':return stopped('registered_interpreter_provision_failed',detail=provisioned)
        if resolve_interpreter(path).source != "workspace_venv":
            return stopped("candidate_interpreter_unavailable", preparation=prepared)
        # The trusted task, not candidate-supplied planning data, defines tests.
        candidate_backlog = json.loads((path / "rig-build/backlog.json").read_text())
        candidate_task = next((t for t in flatten_items(candidate_backlog) if t["id"] == task_id), None)
        if not isinstance(candidate_task, Mapping) or any(candidate_task.get(field) != current.get(field)
                for field in ("files_to_read", "files_to_modify", "scope")):
            return stopped("candidate_task_scope_mismatch", preparation=prepared)
        prompt_data = {"id": task_id, "description": current.get("description"),
            "implementation_steps": current.get("implementation_steps", []),
            "acceptance_criteria_refs": current.get("acceptance_criteria_refs", []),
            "files_to_read": current.get("files_to_read", []), "edit_scope": scope}
        from engine.external_change import is_external, native_external_authority, compile_change, ZERO_BUDGET
        external=coding.get("deterministic_edit")
        if is_external(external):
            if (not native_external_authority(task_id,external) or coding.get("budget")!=ZERO_BUDGET or external["baseline_commit"]!=worktree["baseline_sha"]
                    or external!=compile_change(planning_root,worktree["baseline_sha"],external["origin_commit"],scope)):
                return stopped("external_git_change_mismatch", preparation=prepared)
        if coding.get("deterministic_edit") is None:
            trusted = load_planning_baseline(root)
            prompt, context_preview = build_coding_context(current, trusted, scope, test_targets,
                path, worktree["baseline_sha"], coding)
        else:
            prompt = json.dumps(prompt_data, ensure_ascii=False)
    except CodingContextError as exc:
        return stopped(str(exc), preparation=prepared)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError, AttributeError):
        return stopped("candidate_execution_preflight_failed", preparation=prepared)
    payload = {**{k:v for k,v in coding.items() if k not in {"rework","rework_recovery"}}, "workspace_id": "rig-build", "task_id": task_id, "workflow_id": "improve_rig",
               "workspace_root": worktree["workspace_root"], "repository_path": worktree["repository_path"],
               "worktree_path": str(path), "branch": candidate["branch"], "task_prompt": prompt}
    implementation = execute_registered_skill(
        agents["development"], "development.implement", payload, workflow_id="improve_rig",
        permission_check=_permission_check(grants, "development", "improve_rig", "rig-build", approval_fingerprint=approval_fingerprint, repo_root=root),
        state_store=state_store, idempotency_key=f"{idempotency_key}:implement", max_attempts=1,
        time_limit_seconds=600, repo_root=root, cli_authenticated=cli_authenticated,
    )
    if implementation.get("status") != "success":
        return stopped("implementation_not_successful", preparation=prepared, implementation=implementation)
    # The implementation contract must be satisfied before invoking Noah.
    # Keep its strict dynamic binding; absence is a deliverable failure, not a
    # testing permission failure. Check only canonical declared test targets.
    missing_tests = [target for target in test_targets
                     if not (path / target).is_file() or (path / target).is_symlink()]
    if missing_tests:
        return stopped("implementation_test_files_missing", preparation=prepared,
                       implementation=implementation, missing_test_files=missing_tests)
    import hashlib
    testing_input = {"workspace_id": "rig-build", "workspace_root": str(path),
                     "task_id": task_id, "test_targets": test_targets}
    if retain_evidence:
        testing_input["evidence_label"] = hashlib.sha256(f"{idempotency_key}:test".encode()).hexdigest()[:24]
    testing = execute_registered_skill(
        agents["testing"], test_skill, testing_input, workflow_id="improve_rig",
        permission_check=_permission_check(grants, "testing", "improve_rig", "rig-build", approval_fingerprint=approval_fingerprint, repo_root=root),
        state_store=state_store, idempotency_key=f"{idempotency_key}:test", max_attempts=1,
        time_limit_seconds=900, repo_root=root,
    )
    record = (testing.get("output") or {}).get("evidence_record")
    if testing.get("status") != "success" or not isinstance(record, Mapping) or record.get("task_id") != task_id:
        return stopped("testing_not_successful", preparation=prepared, implementation=implementation, testing=testing)
    return {"status": "candidate_tested", "task_id": task_id, "preparation": prepared,
            "implementation": implementation, "testing": testing, "integration_performed": False,
            "evidence_current_at_capture": True, "freshness_recheck_required": True}


def _candidate_failure_summary(tested: Mapping[str, Any], state_store: ExecutionStateStore) -> dict[str, Any]:
    """Project trusted machine codes, never provider text or arbitrary checkpoints."""
    import re
    def code(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value) else None
    error = tested.get("error")
    reason = code(error.get("code")) if isinstance(error, Mapping) else None
    reason = reason or code(tested.get("reason_code")) or "candidate_preparation_not_successful"
    stage = ("implementation" if reason.startswith("implementation_") else
             "testing" if reason.startswith("testing_") else "preparation")
    child = tested.get(stage)
    child = child if isinstance(child, Mapping) else {}
    implementation = tested.get("implementation")
    implementation = implementation if isinstance(implementation, Mapping) else {}
    trace = implementation.get("trace")
    invocations = trace.get("ai_invocations") if isinstance(trace, Mapping) else None
    summary = {"stage": stage, "reason_code": reason,
               "provider_invocations": invocations if type(invocations) is int and invocations >= 0 else None}
    if child.get("skill_id") in {"development.implement", "testing.execute", "testing.execute_retained"}:
        summary["skill_id"] = child["skill_id"]
    if code(child.get("execution_id")):
        summary["execution_id"] = child["execution_id"]
        record = state_store.get_execution(child["execution_id"])
        if record is not None and record.steps:
            last = record.steps[-1].get("checkpoint", {}).get("last_outcome", {})
            cause = last.get("error") if isinstance(last, Mapping) else None
            if isinstance(cause, Mapping) and code(cause.get("code")):
                summary["cause_code"] = cause["code"]
    if reason == "implementation_test_files_missing":
        summary["missing_test_files"] = list(tested.get("missing_test_files", []))
    return summary


def run_bounded_self_candidate(
    request: Mapping[str, Any], worktree: Mapping[str, Any], coding: Mapping[str, Any],
    integration: Mapping[str, Any], *, state_store: ExecutionStateStore, idempotency_key: str,
    author_name: str, author_email: str, quality_request: Mapping[str, Any] | None = None,
    merge_gate_ref: str | None = None, manifest_request: Mapping[str, Any] | None = None,
    max_items: int = 1, max_ai_invocations: int = 1, time_limit_seconds: int = 1800,
    cli_authenticated: bool = False, repo_root: str | Path = ROOT,
    milestone_id: str | None = None, approval_fingerprint: str | None = None,
    source_root: str | None = None,
    interpreter_provision: Mapping[str, Any] | None = None,
    retained_origin: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One isolated candidate; resume by the same key with exact endorsed inputs.

    This coordinator uses registered skills and the existing trusted ledger. It
    does not author assessments, approvals, grants, or release readiness. An
    integrated candidate is not an accepted story; lifecycle reconciliation
    must use the authoritative checkout and its ordinary acceptance contract.
    The deadline includes pauses and is cooperative for in-process Python work.
    """
    import hashlib
    import json
    from datetime import datetime, timezone
    from engine.cli import _permission_check
    from engine.grants import GrantStoreError, LazyGrantStore
    from engine.evidence import source_fingerprint
    from engine.regression import validate_candidate_test_run
    from engine.preflight import resolve_interpreter
    from engine.process import _execution_stop_check
    from engine.workflow import execute_registered_skill, resolve_agent_skill_subset

    parent_stop_check = _execution_stop_check.get()
    result: dict[str, Any] = {"integration_performed": False, "lifecycle_changed": False}
    def finish(status: str, reason: str, **details: Any) -> dict[str, Any]:
        return {**result, **details, "status": status, "reason_code": reason}
    root = Path(repo_root).resolve()
    if root != ROOT.resolve() or not isinstance(state_store, ExecutionStateStore):
        return finish("blocked", "trusted_runtime_required")
    if (type(max_items) is not int or max_items != 1 or type(max_ai_invocations) is not int
            or max_ai_invocations not in {0, 1} or type(time_limit_seconds) is not int
            or not 0 < time_limit_seconds <= 172800 or not isinstance(idempotency_key, str)
            or not idempotency_key.strip()):
        return finish("rejected", "invalid_execution_bounds")
    if not all(isinstance(value, Mapping) for value in (request, worktree, coding, integration)):
        return finish("rejected", "invalid_execution_input")
    budget = coding.get("budget")
    from engine.external_change import is_external, ZERO_BUDGET
    external=is_external(coding.get("deterministic_edit"))
    if (not isinstance(budget, Mapping) or type(budget.get("max_invocations")) is not int
            or (external and (budget!=ZERO_BUDGET or max_ai_invocations!=0))
            or (not external and budget["max_invocations"] != 1) or budget.get("max_retries") != 0
            or (max_ai_invocations == 0 and retained_origin is None and not isinstance(coding.get("deterministic_edit"), Mapping))
            or (retained_origin is not None and max_ai_invocations != 0)):
        return finish("stopped", "invocation_budget_exhausted")
    try:
        from engine.operation_authority import task_authority_context
        authority=task_authority_context.get()
        recovered_type=('integration-'+authority['parent']['session_id']) if (retained_origin is not None or 'rework' in coding or 'rework_recovery' in coding) and authority else None
        if (not isinstance(integration.get("workspace_type"),str) or integration.get("workspace_type") not in {"integration",recovered_type} or integration.get("workspace_id") != "rig-build"
                or any(integration.get(k) != worktree.get(k) for k in
                       ("backlog_id", "workspace_root", "repository_path", "worktree_root", "baseline_sha"))
                or integration.get("target_path") == worktree.get("target_path") or "existing_mapping" in integration):
            return finish("blocked", "integration_scope_mismatch")
        key = f"{idempotency_key}:bounded"
        pinned = {"workflow": {"id": "improve_rig"}, "input": {"request": dict(request), "worktree": dict(worktree),
                  "coding": dict(coding), "integration": dict(integration), "author_name": author_name,
                  "author_email": author_email, "max_items": max_items, "max_ai_invocations": max_ai_invocations,
                  "time_limit_seconds": time_limit_seconds}}
        # The additional host-authorised selectors are part of the durable
        # identity, so an existing key cannot resume into another milestone.
        if milestone_id is not None or approval_fingerprint is not None or source_root is not None:
            pinned["input"].update(milestone_id=milestone_id, approval_fingerprint=approval_fingerprint, source_root=source_root)
        if interpreter_provision is not None:
            pinned['input']['interpreter_provision']=dict(interpreter_provision)
        if retained_origin is not None:
            pinned['input']['retained_origin']=dict(retained_origin)
        old = state_store.get_execution_by_key(key)
        if old and old.task.get("cancel_requested") is True:
            return finish("stopped", "cancellation_requested", execution_id=old.execution_id)
        run = state_store.begin_execution(key, pinned, {"bounded_coordinator": "1.0.0"})
        result["execution_id"] = run.execution_id
        deadline = datetime.fromisoformat(run.created_at).timestamp() + time_limit_seconds
        def stop_reason() -> str | None:
            if callable(parent_stop_check) and parent_stop_check():
                return "parent_execution_stopped"
            latest = state_store.get_execution(run.execution_id)
            if latest is None or latest.task.get("cancel_requested") is True:
                return "cancellation_requested"
            if latest.task.get("pause_requested") is True:
                return "pause_requested"
            if datetime.now(timezone.utc).timestamp() >= deadline:
                return "time_limit_reached"
            return None
        if stop_reason():
            return finish("stopped", stop_reason())
        grants = LazyGrantStore(root)
        agents = {role: json.loads((root / f"agents/{role}.json").read_text())
                  for role in ("delivery", "development", "testing", "quality")}
        # Fail before edits if required continuation bindings are inactive.
        for role, required in {"delivery": {"delivery.prepare_worktree"},
                "development": {"development.implement", "development.prepare_changeset", "development.commit_changeset", "development.integrate_candidate"},
                "testing": {"testing.execute_retained"}, "quality": {"quality.evaluate_gate"}}.items():
            resolved = resolve_agent_skill_subset(agents[role], root)
            if resolved.status != "resolved" or not required.issubset({s["id"] for s in resolved.skills}):
                return finish("blocked", "execution_binding_unavailable", role=role)
    except (GrantStoreError, OSError, RuntimeError, ValueError, KeyError, TypeError):
        return finish("blocked", "bounded_preflight_failed")

    def invoke(role: str, skill: str, payload: Mapping[str, Any], suffix: str) -> dict[str, Any]:
        if stop_reason():
            return {"status": "blocked", "error": {"code": stop_reason()}}
        return execute_registered_skill(agents[role], skill, dict(payload), workflow_id="improve_rig",
            permission_check=_permission_check(grants, role, "improve_rig", "rig-build", approval_fingerprint=approval_fingerprint, repo_root=root),
            state_store=state_store, idempotency_key=f"{idempotency_key}:{suffix}", max_attempts=1,
            time_limit_seconds=max(0.001, deadline - datetime.now(timezone.utc).timestamp()), repo_root=root)
    def failed(stage: str, response: Mapping[str, Any]) -> dict[str, Any]:
        if stage == "merge":
            # A failed/uncertain effect requires reconciliation, not a claim
            # that Git definitely did not change the integration worktree.
            result["integration_performed"] = None
        return finish("stopped" if stop_reason() else "blocked", stop_reason() or f"{stage}_not_successful", detail=response)
    def retained(output: Mapping[str, Any], path: Path, task_id: str) -> tuple[str, dict[str, Any]]:
        reference, record = output["record_ref"], output["evidence_record"]
        if (not isinstance(reference, str) or Path(reference).is_absolute() or ".." in Path(reference).parts
                or record.get("task_id") != task_id or record.get("actor") != "Noah"):
            raise ValueError("test_record_identity_invalid")
        file = path / reference
        if file.resolve(strict=True) != file or json.loads(file.read_text()) != record:
            raise ValueError("test_record_changed")
        validation = validate_candidate_test_run(path, root, task_id, record, source=source_fingerprint(path))
        if validation["status"] != "eligible":
            raise ValueError("candidate_test_gate:" + validation["reason_code"])
        return reference, record
    token = _execution_stop_check.set(lambda: stop_reason() is not None)
    try:
        if retained_origin is not None:
            from engine.retained_continuation import recover
            try:
                tested = recover(root, state_store, retained_origin, worktree, coding, idempotency_key)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.Error, subprocess.SubprocessError) as error:
                return finish("blocked", "retained_adoption_failed", detail=str(error))
            result["retained_origin"] = dict(retained_origin)
        else:
            tested = execute_prepared_self_candidate(request, worktree, coding, state_store=state_store,
                idempotency_key=idempotency_key, repo_root=root, cli_authenticated=cli_authenticated, retain_evidence=True,
                milestone_id=milestone_id, approval_fingerprint=approval_fingerprint, source_root=source_root,
                interpreter_provision=interpreter_provision)
        if tested.get("status") != "candidate_tested":
            failure = _candidate_failure_summary(tested, state_store)
            reason = stop_reason()
            return finish("stopped" if reason else "blocked", reason or failure.get("cause_code", failure["reason_code"]),
                          detail=tested, failure=failure)
        task_id = tested["task_id"]
        result["task_id"] = task_id
        result["ai_invocations"] = tested["implementation"]["trace"]["ai_invocations"]
        if type(result["ai_invocations"]) is not int or result["ai_invocations"] > max_ai_invocations:
            return finish("stopped", "invocation_budget_exhausted")
        candidate = tested["preparation"]["candidate"]
        path = Path(candidate["worktree_path"])
        ref, record = retained(tested["testing"]["output"], path, task_id)
        if retained_origin is not None and not tested["testing"].get("test_targets"):
            return finish("blocked", "retained_postcheck_targets_missing")
        digest = record["source_fingerprint"]["digest"]
        result.update(candidate_path=str(path), test_evidence_ref=ref, source_fingerprint=digest)
        if quality_request is None or not quality_request.get("assessment_approval_ref"):
            return finish("paused", "independent_quality_approval_required")
        if (quality_request.get("source_root") != str(path) or quality_request.get("task_id") != task_id
                or quality_request.get("implementer") != "development" or quality_request.get("evaluator") != "quality"
                or quality_request.get("source_fingerprint") != digest or quality_request.get("current_source_fingerprint") != digest
                or not any(isinstance(c, Mapping) and c.get("category") == "tests" and c.get("mandatory") is True
                           and c.get("evidence_ref") == ref for c in quality_request.get("checks", []))):
            return finish("blocked", "quality_request_scope_mismatch")
        # Exact request identity permits a later independent endorsement without
        # replaying a failed side effect or changing the original assessment.
        qkey = hashlib.sha256(json.dumps(quality_request, sort_keys=True).encode()).hexdigest()
        quality = invoke("quality", "quality.evaluate_gate", {"request": quality_request}, f"quality:{qkey}")
        if quality.get("status") != "success" or quality.get("output", {}).get("status") != "passed":
            return failed("quality", quality)
        retained(tested["testing"]["output"], path, task_id)
        if tested.get('retained_commit'):
            # The historical proof authenticates the exact commit, tree and
            # scoped stage receipt. Never stage or commit the same bytes again.
            source_sha=tested['retained_commit']['commit_sha']
        else:
            stage_input = {"workspace_id": "rig-build", "workspace_root": worktree["workspace_root"],
                "repository_path": str(path), "expected_repository_id": candidate["repository_id"],
                "expected_branch": candidate["branch"], "allowed_paths": sorted(coding["edit_scope"])}
            stage = invoke("development", "development.prepare_changeset", stage_input, "stage")
            if stage.get("status") != "success" or stage.get("output", {}).get("status") != "staged":
                return failed("stage", stage)
            retained(tested["testing"]["output"], path, task_id)
            commit = invoke("development", "development.commit_changeset", {**stage_input,
                "expected_staged_tree": stage["output"]["staged_tree"], "backlog_id": task_id,
                "evidence_refs": sorted({ref, *quality["output"]["evidence_refs"]}),
                "author_name": author_name, "author_email": author_email}, "commit")
            if commit.get("status") != "success" or commit.get("output", {}).get("status") != "committed":
                return failed("commit", commit)
            source_sha = commit["output"]["commit_sha"]
        result["source_sha"] = source_sha
        retained(tested["testing"]["output"], path, task_id)
        target = invoke("delivery", "delivery.prepare_worktree", integration, "integration-worktree")
        if target.get("status") != "success" or target.get("output", {}).get("status") not in {"created", "reused"}:
            return failed("integration_preparation", target)
        destination = target["output"]
        integrated = Path(destination["worktree_path"])
        result.update(integration_path=str(integrated), target_sha=destination["baseline_sha"])
        if interpreter_provision is not None:
            provisioned=invoke('delivery','delivery.prepare_interpreter',
                {**interpreter_provision,'candidate_root':str(integrated)},'integration-interpreter')
            if provisioned.get('status')!='success':return failed('integration_interpreter_provision',provisioned)
        if resolve_interpreter(integrated).source != "workspace_venv":
            return finish("paused", "integration_interpreter_unavailable")
        if not merge_gate_ref:
            return finish("paused", "exact_merge_approval_required")
        # Gate bytes and exact merge identity are revalidated by the real Git tool.
        gate = {"task_id": task_id, "status": "passed", "source_sha": source_sha,
                "target_sha": destination["baseline_sha"], "agent_id": "quality",
                "skill_id": "quality.evaluate_gate", "evidence_ref": merge_gate_ref,
                "source_root": str(path), "test_evidence_ref": ref}
        merged = invoke("development", "development.integrate_candidate", {"workspace_id": "rig-build",
            "workspace_root": worktree["workspace_root"], "repository_path": worktree["repository_path"],
            "approved_worktree_root": worktree["worktree_root"], "target_path": str(integrated),
            "expected_repository_id": destination["repository_id"], "expected_target_branch": destination["branch"],
            "expected_target_sha": destination["baseline_sha"], "source_sha": source_sha, "gate_evidence": gate}, "merge")
        if merged.get("status") != "success" or merged.get("output", {}).get("status") != "pending_postcheck":
            return failed("merge", merged)
        result.update(integration_performed=True, merge_sha=merged["output"]["result"]["merge_sha"], postcheck_passed=False)
        # Both worktrees started at the same pinned baseline: the integrated
        # source must equal the source actually assessed, not arbitrary edits.
        if source_fingerprint(integrated)["digest"] != digest:
            return finish("blocked", "integrated_source_mismatch")
        # A retained continuation has no new candidate-test child. Its exact
        # target list was recovered from the completed original Noah receipt,
        # bound into the reviewed receipt digest, before any integration effect.
        targets = tested["testing"].get("test_targets") if retained_origin is not None else record.get("test_targets")
        if targets is None:
            if retained_origin is not None:
                return finish("blocked", "retained_postcheck_targets_missing")
            saved = state_store.get_execution_by_key(f"{idempotency_key}:test")
            targets = saved.task["input"]["test_targets"]
        post = invoke("testing", "testing.execute_retained", {"workspace_id": "rig-build", "workspace_root": str(integrated),
            "task_id": task_id, "test_targets": targets,
            "evidence_label": hashlib.sha256(f"{idempotency_key}:postcheck".encode()).hexdigest()[:24]}, "postcheck")
        if post.get("status") != "success":
            return failed("postcheck", post)
        post_ref, post_record = retained(post["output"], integrated, task_id)
        if post_record["source_fingerprint"]["digest"] != digest:
            return finish("blocked", "postcheck_source_mismatch")
        result.update(postcheck_passed=True, postcheck_evidence_ref=post_ref)
        # Engineering acceptance is independent of the release closure. The
        # retained registered child checkpoints are the source of this result;
        # it is not a release manifest or an independent acceptance verdict.
        if stop_reason():
            return finish("stopped", stop_reason())
        result["engineering_candidate"] = {
            "task_id": task_id, "source_fingerprint": digest,
            "source_sha": source_sha, "target_sha": destination["baseline_sha"],
            "merge_sha": result["merge_sha"], "candidate_path": str(path),
            "integration_path": str(integrated), "test_evidence_ref": ref,
            "postcheck_evidence_ref": post_ref,
            "quality_approval_ref": quality_request["assessment_approval_ref"],
            "merge_gate_ref": merge_gate_ref, "promotion_performed": False,
        }
        result["release_preparation"] = {"status": "not_requested", "reason_code": "separate_release_checkpoint"}
        # Compatibility: a caller may explicitly request the existing Moshe
        # operation, but its result cannot invalidate the engineering outcome.
        # Canonical release gates remain inside the registered manifest tool.
        if manifest_request is not None:
            try:
                if (manifest_request.get("workspace_root") != str(integrated) or manifest_request.get("source_fingerprint") != digest
                        or manifest_request.get("candidate_mode") is not True or post_ref not in manifest_request.get("test_evidence_refs", [])):
                    result["release_preparation"] = {"status": "blocked", "reason_code": "manifest_scope_mismatch"}
                else:
                    agents["release"] = json.loads((root / "agents/release.json").read_text())
                    resolved = resolve_agent_skill_subset(agents["release"], root)
                    if resolved.status != "resolved" or not any(s["id"] == "release.prepare_integrated_manifest" for s in resolved.skills):
                        result["release_preparation"] = {"status": "blocked", "reason_code": "release_binding_unavailable"}
                    else:
                        manifest_key = hashlib.sha256(json.dumps(manifest_request, sort_keys=True).encode()).hexdigest()
                        manifest = invoke("release", "release.prepare_integrated_manifest", manifest_request, f"manifest:{manifest_key}")
                        result["release_preparation"] = {
                            "status": "prepared" if manifest.get("status") == "success" and manifest.get("output", {}).get("status") == "prepared" else "blocked",
                            "detail": manifest,
                        }
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
                result["release_preparation"] = {"status": "blocked", "reason_code": "release_preparation_reconciliation_required", "detail": str(error)}
        return finish("engineering_candidate_ready", "authoritative_lifecycle_reconciliation_required")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
        return finish("stopped" if stop_reason() else "blocked", stop_reason() or "bounded_execution_reconciliation_required",
                      detail=str(error))
    finally:
        _execution_stop_check.reset(token)


def reconcile_engineering_story(*, source_root, task_id, test_evidence_ref,
        independent_review_ref, expected_revision, permission_check, repo_root=ROOT):
    """Accept actual integrated tests and independent whole-task review via native CAS.

    Historical verdicts are preserved. Neither engineering completion nor a model
    assertion replaces the existing independently endorsed scope contract.
    """
    import json
    import hashlib
    from engine.backlog import flatten_items, update_task_status, _safe_file
    from engine.evidence import source_fingerprint, validate_recorded_test_run
    from engine.regression import accepted_independent_review, trusted_approval_store, validate_candidate_test_run
    from tools.release.build_manifest import _ensure_output_directory, _write_immutable
    root=Path(source_root).resolve()
    policy=Path(repo_root).resolve()
    def blocked(reason):return {'status':'blocked','task_id':task_id,'reason_code':reason}
    try:
        if policy != ROOT.resolve() or root == policy or root.name.lower() in {'main','stable','rig-stable'}:
            return blocked('protected_source_root')
        for permission,resource in [('backlog.transition','backlog_task'),('evidence.write','task_acceptance'),('evidence.read','test_evidence'),('git.read','git_repository')]:
            decision=permission_check(permission,{'resource':resource,'workspace_id':'rig-build','task_id':task_id,'path':str(root)})
            if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
                return blocked('lifecycle_permission_denied')
        # Only an isolated Git worktree can be accepted by this candidate path.
        git=root/'.git'
        if git.is_symlink() or not git.is_file():return blocked('isolated_integration_required')
        marker=git.read_text().strip()
        if not marker.startswith('gitdir: '):return blocked('integration_git_identity_invalid')
        gitdir=(root/marker.removeprefix('gitdir: ')).resolve()
        branch=(gitdir/'HEAD').read_text().strip()
        if not branch.startswith('ref: refs/heads/rig/') or branch.rsplit('/',1)[-1] in {'main','master','stable'}:
            return blocked('protected_integration_branch')
        backlog=json.loads((root/'rig-build/backlog.json').read_text())
        task=next((t for t in flatten_items(backlog) if t['id']==task_id),None)
        if not task or task.get('status') not in {'active','verified'}:return blocked('task_not_active')
        if task.get('subtasks') or task.get('type')!='implementation':return blocked('implementation_leaf_required')
        evidence_file=_safe_file(root,test_evidence_ref)
        if evidence_file is None:return blocked('test_evidence_unavailable')
        record=json.loads(evidence_file.read_text())
        source=source_fingerprint(root)
        if record.get('actor')!='Noah' or validate_candidate_test_run(root,policy,task_id,record,source=source)['status']!='eligible':
            return blocked('integrated_test_evidence_invalid')
        from engine.runtime_paths import shared_state_root
        approval_scope={'resource':'approval_store','workspace_id':'rig-build',
                        'path':str(shared_state_root(policy)/'state/approvals.db'),'action':'quality.assess'}
        decision=permission_check('approval.read',approval_scope)
        if not isinstance(decision,PermissionDecision) or not decision.allowed or decision.reason_code!='allowed':
            return blocked('independent_approval_read_denied')
        store=trusted_approval_store(policy)
        if store is None or not accepted_independent_review(root,source,task,independent_review_ref,store):
            return blocked('independent_whole_task_acceptance_required')
        # Retain Noah's captured record untouched; write a separately derived
        # acceptance record only after actual tests and scope review validate.
        accepted={**record,'verification_status':'passed'}
        if validate_recorded_test_run(accepted,repo_root=root,current_source_fingerprint=source)['status']!='eligible':
            return blocked('acceptance_evidence_invalid')
        encoded=(json.dumps(accepted,sort_keys=True,indent=2)+'\n').encode()
        identity=hashlib.sha256(encoded+independent_review_ref.encode()).hexdigest()
        reference=f"rig-build/builds/{task['parent_id']}/evidence/accepted-{task_id}-{identity}.json"
        if task.get('status')=='verified':
            return {'status':'verified','task_id':task_id,'evidence_ref':reference,'reason_code':'already_reconciled',
                    'backlog_revision':hashlib.sha256((root/'rig-build/backlog.json').read_bytes()).hexdigest(),
                    'retained_evidence':{ref:hashlib.sha256(_safe_file(root,ref).read_bytes()).hexdigest()
                        for ref in [reference,test_evidence_ref,record['junit_xml']['path'],store.lookup(independent_review_ref)['resource']['evidence_ref']]}} if task.get('evidence_ref')==reference else blocked('verification_identity_conflict')
        # Preserve CAS before producing an orphan acceptance artifact on conflict.
        if hashlib.sha256((root/'rig-build/backlog.json').read_bytes()).hexdigest()!=expected_revision:
            return blocked('revision_conflict')
        path=_ensure_output_directory(root,reference)
        if path.exists():
            if path.read_bytes()!=encoded:return blocked('acceptance_artifact_conflict')
        elif _write_immutable(path,encoded)!='manifest_prepared':return blocked('acceptance_artifact_write_failed')
        result=update_task_status(root/'rig-build',task_id,'verified',expected_revision,evidence_ref=reference,repo_root=root)
        return {'status':'verified' if result.success else 'blocked','task_id':task_id,'reason_code':result.reason_code,
                'evidence_ref':reference,'backlog_revision':result.revision,
                'retained_evidence':{ref:hashlib.sha256(_safe_file(root,ref).read_bytes()).hexdigest()
                    for ref in [reference,test_evidence_ref,record['junit_xml']['path'],store.lookup(independent_review_ref)['resource']['evidence_ref']]}}
    except (OSError,RuntimeError,ValueError,KeyError,TypeError,AttributeError):
        return blocked('lifecycle_reconciliation_invalid')


def continue_backlog(envelope, source_root, *, state_store, repo_root=ROOT):
    """Persistently compose David selection and registered engineering workflows.

    Canonical tasks bind their native registered engineering workflow and input in
    ``execution_plan``. Missing plans or individual approvals stop durably; this
    coordinator never generates substitute assessments or orchestration scripts.
    """
    from engine.platform_support import posix_locks, NativePlatformUnavailable
    try:
        fcntl = posix_locks()
    except NativePlatformUnavailable:
        return {'status':'blocked','reason_code':'platform_native_effects_unavailable'}
    import json, hashlib, os, subprocess
    from datetime import datetime, timezone
    from jsonschema import Draft202012Validator, FormatChecker
    from engine.cli import _permission_check
    from engine.grants import (LazyGrantStore, envelope_fingerprint, provision_operating_envelope,
                               release_operating_envelope, GrantStoreError)
    from engine.regression import trusted_approval_store
    from engine.budgets import DurableBudgetStore, BudgetStoreError, session_budget_context
    from engine.evidence import source_fingerprint
    from engine.git_source_identity import verify_checkout, read_owner_priorities, priority_projection, read_owner_plan
    from engine.backlog import flatten_items, evidence_is_current
    from engine.workflow import execute_registered_skill
    from engine.runtime import operate
    from engine.process import _execution_stop_check
    root=Path(repo_root).resolve(); source=Path(source_root).resolve()
    def fail(reason,**details):return {'status':'blocked','reason_code':reason,**details}
    if root!=ROOT.resolve() or not isinstance(state_store,ExecutionStateStore):return fail('trusted_runtime_required')
    try:
        schema=json.loads((root/'contracts/operating-envelope.v1.schema.json').read_text())
        if not Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(envelope):return fail('operating_envelope_invalid')
        from engine.machine_policy import verify_binding
        def policy_current():
            try:
                verify_binding(root,envelope)
                return True
            except (ValueError,OSError,RuntimeError,KeyError,TypeError):
                return False
        if not policy_current():return fail('machine_policy_changed')
        registration=json.loads((root/'tools/process/manifests/execute.json').read_text())
        if registration['status']!='active':return fail('runtime_inactive')
        fingerprint=envelope_fingerprint(envelope)
        grants=LazyGrantStore(root)
        check=_permission_check(grants,'operator_runtime','registered_workflow_runtime','rig-build',approval_fingerprint=fingerprint,repo_root=root)
        scope={'resource':'continuation_session','workspace_id':'rig-build','session_id':envelope['session_id'],'source_root':str(source)}
        decision=check({'permission':'process.execute','scope':scope,'tool_registration':registration})
        if not isinstance(decision,PermissionDecision) or not decision.allowed:return fail('session_authority_denied')
        if source==root or not source.is_relative_to(Path(envelope['workspace_root']).resolve()) or source.name.lower() in {'main','stable','rig-stable'}:
            return fail('protected_source_root')
        key='continuation:'+envelope['session_id']
        existing=state_store.get_execution_by_key(key)
        git_mode='controller_commit' in envelope
        if git_mode:
            if not verify_checkout(root,envelope['controller_commit']):return fail('trusted_controller_commit_changed')
            if existing is None and not verify_checkout(source,envelope['initial_baseline_sha']):return fail('initial_git_source_changed')
        else:
            if existing is None and source_fingerprint(source)['digest']!=envelope['target_fingerprint']:return fail('initial_source_changed')
            if source_fingerprint(root)['digest']!=envelope['source_fingerprint']:return fail('trusted_source_changed')
        task={'workflow':{'id':'continue_backlog'},'envelope':envelope,'initial_source_root':str(source),'runtime_approval_fingerprint':fingerprint}
        pins={'continuation':'1.0.0','trusted_source':envelope['source_fingerprint']}
        if git_mode:pins['controller_commit']=envelope['controller_commit']
        if existing is not None:
            identity={k:v for k,v in existing.task.items() if k not in {'pause_requested','cancel_requested'}}
            if identity!=task or existing.registry_versions!=pins:return fail('session_identity_changed')
            run=existing
        else:
            run=state_store.begin_execution(key,task,pins)
        lockpath=state_store.database.parent/('continuation-'+hashlib.sha256(key.encode()).hexdigest()+'.lock')
        fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd);return fail('session_writer_active',execution_id=run.execution_id)
        try:
            from engine.session_retirement import retirement
            if retirement(state_store.database,envelope['session_id']):return fail('session_retired',execution_id=run.execution_id)
            limits={k:envelope['limits'].get(k,0) for k in ['max_stories','max_duration_seconds','max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd']}
            budgets=DurableBudgetStore(state_store.database,'continuation-runtime')
            expiry=datetime.fromisoformat(envelope['expires_at'].replace('Z','+00:00')).timestamp()
            snapshot=budgets.begin_session(key,limits,expiry)
            budgets._session_check(snapshot)
            if budgets.session_snapshot(key)['pending_provider_effects']:
                return fail('session_provider_reconciliation_required',execution_id=run.execution_id)
            if run.task.get('cancel_requested'):return fail('cancellation_requested',execution_id=run.execution_id)
            if run.task.get('pause_requested') and run.current_step is None:
                run=state_store.clear_pause_request(run.execution_id)
            cp=run.steps[0].get('checkpoint',{}) if run.steps else {'completed':[],'source_root':str(source),'source_digest':envelope['target_fingerprint'],'active':None,'excluded':{},'reason_code':None}
            cp.setdefault('excluded',{})
            if 'source_digest' not in cp:
                if cp['completed']:return fail('source_lineage_reconciliation_required',execution_id=run.execution_id)
                cp['source_digest']=envelope['target_fingerprint']
            if run.status=='completed':return {'status':'completed','execution_id':run.execution_id,'checkpoint':cp}
            if (run.steps and run.steps[0]['status']=='completed' and cp.get('active') is None
                    and cp.get('reason_code')=='session_story_limit_reached'
                    and len(cp['completed'])==limits['max_stories']):
                state_store.complete_execution(run.execution_id)
                return {'status':'completed','execution_id':run.execution_id,'checkpoint':cp}
            if run.current_step:
                run=state_store.interrupt_step(run.execution_id)
                if run.task.get('pause_requested'):
                    run=state_store.clear_pause_request(run.execution_id)
            run=state_store.start_step(run.execution_id,'session',idempotent=True,checkpoint=cp)
            def save():state_store.save_checkpoint(run.execution_id,cp)
            def public_checkpoint():
                active=cp.get('active')
                return {'completed':list(cp['completed']),'source_root':cp['source_root'],'excluded':dict(cp['excluded']),
                        'active_task_id':active.get('task_id') if active else None,
                        'phase':active.get('phase') if active else None,'reason_code':cp.get('reason_code'),
                        **{k:cp[k] for k in ('priority_revision','priority_warning','retained_remote_claims','waiting_dependencies') if k in cp}}
            def stop(reason):
                active=cp.get('active')
                if active and active.get('receipt'):
                    release_operating_envelope(active['receipt']['envelope_fingerprint'],active['receipt']['grant_ids'],repo_root=root)
                    if active['phase']!='reconciled':active['phase']='selected'
                cp['reason_code']=reason;save();state_store.interrupt_step(run.execution_id)
                runtime_result=(active or {}).get('runtime_result') or {}
                failure=runtime_result.get('failure')
                return fail(reason,execution_id=run.execution_id,checkpoint=public_checkpoint(),
                            **({'failure':failure} if isinstance(failure,dict) else {}))
            approval_reader=trusted_approval_store(root)
            def live_admission():
                if approval_reader and approval_reader.lookup(envelope['session_id']+'-solomon-stop'):
                    return 'solomon_delegation_revoked'
                if not policy_current():return 'machine_policy_changed'
                latest=state_store.get_execution(run.execution_id)
                if latest.task.get('cancel_requested'):return 'cancellation_requested'
                if latest.task.get('pause_requested'):return 'pause_requested'
                try:budgets._session_check(budgets.session_snapshot(key))
                except BudgetStoreError as e:return str(e)
                d=check({'permission':'process.execute','scope':scope,'tool_registration':registration})
                if not isinstance(d,PermissionDecision) or not d.allowed:return 'session_authority_revoked'
                return None
            def admission():
                reason=live_admission()
                if reason:return reason
                if git_mode:
                    if not verify_checkout(root,envelope['controller_commit']):return 'trusted_controller_commit_changed'
                    if not verify_checkout(cp['source_root'],cp.get('last_source_commit',envelope['initial_baseline_sha']),allow_lifecycle=True):
                        return 'authoritative_git_source_changed'
                else:
                    if source_fingerprint(root)['digest']!=envelope['source_fingerprint']:return 'trusted_source_changed'
                    if source_fingerprint(cp['source_root'])['digest']!=cp['source_digest']:return 'authoritative_source_changed'
                return None
            def gated(request):
                reason=admission()
                return PermissionDecision(False,reason) if reason else check(request)
            session_token=session_budget_context.set((budgets,key))
            # Poll live controls while an already-dispatched process runs.
            # Check the trusted checkout and integration lineage at effect
            # boundaries. Feature worktrees remain mutable within their scope.
            stop_token=_execution_stop_check.set(lambda:live_admission() is not None)
            priority_token=priority_projection.set({})
            try:
                while True:
                    reason=admission()
                    if reason:return stop(reason)
                    if len(cp['completed'])>=limits['max_stories']:
                        cp['reason_code']='session_story_limit_reached';save()
                        state_store.complete_step(run.execution_id,'session',cp)
                        state_store.complete_execution(run.execution_id)
                        return {'status':'completed','execution_id':run.execution_id,'checkpoint':public_checkpoint()}
                    source=Path(cp['source_root'])
                    active=cp.get('active')
                    if active is None:
                        # Read one owner-committed scheduling snapshot per selection.
                        # It never changes the approved task, readiness or resource scope.
                        priority_revision='local'
                        priority_projection.set({})
                        if envelope.get('live_priority_ref'):
                            try:
                                priority_revision, priorities=read_owner_priorities(root,envelope['live_priority_ref'])
                                priority_projection.set(priorities)
                                cp['priority_revision']=priority_revision
                                cp.pop('priority_warning',None)
                            except ValueError:
                                cp['priority_warning']='owner_priority_unavailable_using_source_order'
                                cp.pop('priority_revision',None)
                            save()
                        candidates=[t for t in envelope['task_allowlist'] if t not in cp['completed'] and t not in cp['excluded']]
                        if not candidates:return stop('all_authorised_stories_blocked' if cp['excluded'] else 'no_eligible_authorised_story')
                        from engine.dependency_queue import pending_dependencies
                        waiting=pending_dependencies(json.loads((source/'rig-build/backlog.json').read_text()),candidates)
                        cp['waiting_dependencies']=waiting
                        candidates=[tid for tid in candidates if tid not in waiting]
                        if not candidates:return stop('waiting_for_dependencies')
                        candidate_digest=hashlib.sha256(json.dumps(sorted(candidates)).encode()).hexdigest()
                        agent=json.loads((root/'agents/delivery.json').read_text())
                        choices=[]
                        backlog_revision=hashlib.sha256((source/'rig-build/backlog.json').read_bytes()).hexdigest()
                        priority_key=':'+priority_revision if envelope.get('live_priority_ref') else ''
                        for milestone in envelope['milestone_allowlist']:
                            source_digest=cp.get('last_source_commit',envelope.get('initial_baseline_sha')) if git_mode else source_fingerprint(source)['digest']
                            outcome=execute_registered_skill(agent,'delivery.plan_session',{'workspace_id':'rig-build','milestone_id':milestone,'source_root':str(source),'candidate_task_ids':candidates},
                                workflow_id='david.plan_next',permission_check=_permission_check(grants,'delivery','david.plan_next','rig-build',approval_fingerprint=fingerprint,repo_root=root),
                                state_store=state_store,idempotency_key=f'{key}:select:{len(cp["completed"])}:{milestone}:{source_digest}:{candidate_digest}:{backlog_revision}{priority_key}',max_attempts=1,time_limit_seconds=30,repo_root=root)
                            if outcome.get('status')=='success' and isinstance(outcome.get('output',{}).get('selected'),dict):
                                choices.append(outcome['output']['selected'])
                        if not choices:
                            from engine.delivery import order_candidates,load_priority_groups,_release_sequence
                            from engine.planning import load_planning_baseline
                            from engine.operation_authority import task_authority_context
                            baseline=load_planning_baseline(source)
                            from engine.backlog import dependency_hold_is_recheckable
                            proposed=[t for t in flatten_items(dict(baseline.backlog)) if t['id'] in candidates and (t['status']=='proposed' or dependency_hold_is_recheckable(t))]
                            proposed=order_candidates(proposed,load_priority_groups(source),_release_sequence(baseline))
                            if not proposed:return stop('no_eligible_authorised_story')
                            prospective=proposed[0]['id'];refine_key=f'{key}:refine:{prospective}:{backlog_revision}'
                            context={'parent':envelope,'task':envelope,'task_id':prospective,'effect':refine_key,
                                'state_store':state_store,'source_root':str(source),'repo_root':str(root),'admission':admission}
                            token=task_authority_context.set(context)
                            try:
                                refined=execute_registered_skill(agent,'delivery.refine_source',{
                                    'source_root':str(source),'task_id':prospective,'expected_revision':backlog_revision},
                                    workflow_id='david.refine_session',permission_check=_permission_check(grants,'delivery','david.refine_session','rig-build',approval_fingerprint=fingerprint,repo_root=root),
                                    state_store=state_store,idempotency_key=refine_key,max_attempts=1,time_limit_seconds=30,repo_root=root)
                            finally:task_authority_context.reset(token)
                            if refined.get('status')=='success':continue
                            reason='registered_readiness_blocked:'+prospective
                            cp.setdefault('readiness_blockers',{})[prospective]={
                                'error':refined.get('error',{}),'outputs':refined.get('outputs',{})}
                            cp['excluded'][prospective]=reason;save()
                            if envelope.get('continue_independent_when_blocked') is True:continue
                            return stop(reason)
                        from engine.delivery import order_candidates,load_priority_groups,_release_sequence
                        from engine.planning import load_planning_baseline
                        ranked=order_candidates(choices,load_priority_groups(source),_release_sequence(load_planning_baseline(source)))
                        if not ranked:return stop('canonical_priority_order_unavailable')
                        task=ranked[0]
                        task_id=task['id']
                        if task_id not in envelope['task_allowlist']:return stop('selected_story_outside_envelope')
                        if task_id in cp['completed']:return stop('completed_story_reselected')
                        plan=task.get('execution_plan')
                        observed_plan_digest=None
                        descriptor=envelope.get('execution_plans',{}).get(task_id)
                        if descriptor is not None:
                            from engine.runtime_paths import shared_state_root
                            authority_root=(shared_state_root(root)/'plans').resolve()
                            plan_file=Path(descriptor['path'])
                            if (not plan_file.is_absolute() or plan_file.is_symlink() or plan_file.resolve()!=plan_file
                                    or not plan_file.is_relative_to(authority_root)):
                                return stop('execution_plan_boundary_invalid:'+task_id)
                            read_scope={'resource':'execution_plan','workspace_id':'rig-build','task_id':task_id,'path':str(plan_file)}
                            permitted=check({'permission':'approval.read','scope':read_scope,'tool_registration':registration})
                            if not isinstance(permitted,PermissionDecision) or not permitted.allowed:
                                return stop('execution_plan_read_denied:'+task_id)
                            owner_managed=envelope.get('execution_plan_mode')=='owner_managed'
                            try:
                                plan_bytes=read_owner_plan(plan_file,authority_root) if owner_managed else plan_file.read_bytes()
                                observed_plan_digest=hashlib.sha256(plan_bytes).hexdigest()
                                if not owner_managed and observed_plan_digest!=descriptor['sha256']:
                                    return stop('execution_plan_fingerprint_changed:'+task_id)
                                plan=json.loads(plan_bytes)
                            except (OSError,ValueError):
                                if envelope.get('continue_independent_when_blocked') is True:
                                    cp['excluded'][task_id]='execution_plan_unavailable:'+task_id;save();continue
                                return stop('execution_plan_unavailable:'+task_id)
                        if not isinstance(plan,dict) or set(plan)!={'workflow_id','input','next_source_root','task_envelope','provisioning_approval_ref'}:
                            reason='canonical_registered_engineering_plan_required:'+task_id
                            if envelope.get('continue_independent_when_blocked') is True:
                                cp['excluded'][task_id]=reason;save();continue
                            return stop(reason)
                        if plan['workflow_id']!='engineering_story':return stop('native_engineering_workflow_required:'+task_id)
                        if envelope.get('execution_plan_mode')=='owner_managed':
                            from engine.session_prepare import validate_pending_input
                            if (not validate_pending_input(plan['input'],root,source,cp.get('last_source_commit',envelope.get('initial_baseline_sha')))
                                    or not Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(plan['task_envelope'])
                                    or not isinstance(plan['next_source_root'],str)
                                    or not isinstance(plan['provisioning_approval_ref'],str)):
                                if envelope.get('continue_independent_when_blocked') is True:
                                    cp['excluded'][task_id]='owner_plan_contract_invalid:'+task_id;save();continue
                                return stop('owner_plan_contract_invalid:'+task_id)
                        origins=plan.get('input',{})
                        if 'retained_origin' in origins and 'postmerge_origin' in origins:
                            return stop('retained_origin_conflict:'+task_id)
                        origin=origins.get('postmerge_origin',origins.get('retained_origin'))
                        if origin is not None and (envelope.get('execution_plan_mode')=='owner_managed'
                                or descriptor is None or not envelope.get('coordination')
                                or observed_plan_digest!=descriptor['sha256']):
                            return stop('retained_frozen_plan_required:'+task_id)
                        active={'task_id':task_id,'plan':plan,'phase':'selected','observed_plan_digest':observed_plan_digest}
                        if envelope.get('coordination'):
                            from engine.task_claims import acquire_for_session
                            from engine.git_lifecycle import _slug
                            try:
                                branch=f'rig/rig-build/{_slug(origins["worktree"]["workspace_type"])}/{_slug(task_id)}' if {'rework','rework_recovery'}.intersection(origins.get('coding',{})) else f'rig/rig-build/implementation/{_slug(task_id)}'
                                if 'rework' in origins.get('coding',{}):
                                    if envelope.get('execution_plan_mode')=='owner_managed' or descriptor is None or observed_plan_digest!=descriptor['sha256']:
                                        return stop('rework_frozen_plan_required:'+task_id)
                                    from engine.quality_rework import transferred
                                    claim=transferred(root,state_store,envelope,origins['coding'],origins['worktree'])
                                elif 'rework_recovery' in origins.get('coding',{}):
                                    if envelope.get('execution_plan_mode')=='owner_managed' or descriptor is None or observed_plan_digest!=descriptor['sha256']:
                                        return stop('rework_recovery_frozen_plan_required:'+task_id)
                                    from engine.rework_overrun_recovery import transferred
                                    claim=transferred(root,state_store,envelope,origins['coding'],origins['worktree'])
                                elif origin is not None:
                                    from engine.retained_continuation import transferred_claim
                                    claim=transferred_claim(root,envelope['coordination'],task_id,envelope['session_id'],origin,branch)
                                else:
                                    claim=acquire_for_session(root,envelope['coordination'],task_id,envelope['session_id'],branch)
                            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                                return stop('remote_task_claim_unavailable:'+task_id)
                            if claim.get('status')!='acquired':
                                cp['excluded'][task_id]='remote_task_'+str(claim.get('status','unavailable'));save();continue
                            active['remote_claim']=claim
                        cp['active']=active;save()
                    task_id=active['task_id'];plan=active['plan'];effect=f'{key}:story:{task_id}'
                    if envelope.get('coordination'):
                        from engine.task_claims import read_claim
                        try:
                            observed=read_claim(root,envelope['coordination']['remote'],task_id)
                        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                            return stop('remote_task_claim_unavailable:'+task_id)
                        if not active.get('remote_claim') or observed!=active['remote_claim']['commit']:
                            return stop('remote_task_claim_lost:'+task_id)
                    if active['phase']=='selected':
                        if plan['task_envelope'].get('controller_commit')!=envelope.get('controller_commit'):
                            return stop('task_controller_identity_mismatch')
                        try:budgets.reserve_session_effect(key,effect,stories=1)
                        except BudgetStoreError as error:return stop(str(error))
                        task_envelope=plan['task_envelope']
                        if envelope.get('operation_authority') is not None and (
                                task_envelope.get('operation_authority')!=envelope['operation_authority']
                                or task_envelope.get('authority_role')!='task'
                                or task_envelope.get('source_fingerprint')!=envelope['source_fingerprint']
                                or task_envelope.get('target_fingerprint')!=envelope['target_fingerprint']
                                or task_envelope.get('controller_commit')!=envelope.get('controller_commit')
                                or (git_mode and task_envelope.get('initial_baseline_sha')!=envelope['initial_baseline_sha'])
                                or plan['workflow_id']!='engineering_story'):
                            return stop('task_operation_authority_mismatch')
                        if (task_envelope.get('task_allowlist')!=[task_id] or task_envelope.get('workspace_root')!=envelope['workspace_root']
                                or task_envelope.get('worktree_root')!=envelope['worktree_root']
                                or datetime.fromisoformat(task_envelope['expires_at'].replace('Z','+00:00')).timestamp()>expiry):
                            return stop('task_authority_exceeds_session')
                        def capability_identity(cap):
                            return json.dumps({k:v for k,v in cap.items() if k!='approval_ref'},sort_keys=True)
                        allowed_capabilities={capability_identity(c) for c in envelope['capabilities']}
                        if any(capability_identity(c) not in allowed_capabilities for c in task_envelope.get('capabilities',[])):
                            return stop('task_capability_outside_session')
                        # Only independently pre-approved task capabilities can be installed.
                        try:
                            receipt=provision_operating_envelope(task_envelope,approval_ref=plan['provisioning_approval_ref'],approval_store=trusted_approval_store(root),repo_root=root)
                        except GrantStoreError as error:return stop(error.code)
                        active.update(phase='provisioned',receipt=receipt);save()
                    if active['phase']=='provisioned':
                        next_source=Path(plan['next_source_root'])
                        if not next_source.is_relative_to(Path(envelope['worktree_root'])) or next_source==root:return stop('next_source_outside_envelope')
                        remaining=min(expiry,snapshot['started_at']+limits['max_duration_seconds'])-datetime.now(timezone.utc).timestamp()
                        if 'runtime_duration' not in active:
                            active['runtime_duration']=max(1,int(remaining));save()
                        if 'resolved_input' not in active:
                            resolved=json.loads(json.dumps(plan['input']))
                            if plan['workflow_id']=='engineering_story':
                                if resolved.get('source_root')=='$session.source_root':resolved['source_root']=str(source)
                                if resolved.get('source_root')!=str(source):return stop('story_source_lineage_mismatch')
                                baseline=cp.get('last_source_commit',envelope.get('initial_baseline_sha'))
                                for part in ['worktree','integration']:
                                    if resolved[part].get('baseline_sha')=='$session.baseline_sha':
                                        if baseline is None:return stop('initial_baseline_receipt_required')
                                        resolved[part]['baseline_sha']=baseline
                                    if baseline is not None and resolved[part].get('baseline_sha')!=baseline:
                                        return stop('story_baseline_lineage_mismatch')
                                    if (resolved[part].get('backlog_id')!=task_id
                                            or resolved[part].get('workspace_root')!=envelope['workspace_root']
                                            or resolved[part].get('worktree_root')!=envelope['worktree_root']):
                                        return stop('story_worktree_scope_mismatch')
                                if resolved['integration'].get('target_path')!=str(next_source):return stop('story_integration_target_mismatch')
                            active['resolved_input']=resolved;save()
                        from engine.operation_authority import task_authority_context
                        authority={'parent':envelope,'task':plan['task_envelope'],'task_id':task_id,'source_root':str(source),
                            'effect':effect,'state_store':state_store,'admission':admission,'live_admission':live_admission,'repo_root':str(root),
                            'interpreter_environment':str(Path(active['resolved_input'].get('interpreter_provision',{}).get('approved_interpreter','/nonexistent/bin/python')).parent.parent)}
                        authority_token=task_authority_context.set(authority)
                        try:
                            task_check=_permission_check(grants,'operator_runtime','registered_workflow_runtime','rig-build',approval_fingerprint=envelope_fingerprint(plan['task_envelope']),repo_root=root)
                            def task_gate(request):
                                reason=admission()
                                return PermissionDecision(False,reason) if reason else task_check(request)
                            outcome=operate({'operation':'start','workflow_id':plan['workflow_id'],'idempotency_key':effect,
                                'input':active['resolved_input'],'max_duration_seconds':active['runtime_duration'],
                                'approval_fingerprint':envelope_fingerprint(plan['task_envelope'])},state_store=state_store,permission_check=task_gate,repo_root=root)
                        finally:task_authority_context.reset(authority_token)
                        # Persist actual dispatch identity before acceptance checks or cleanup.
                        active['runtime_result']=outcome;save()
                        reason=admission()
                        if reason:return stop(reason)
                        if outcome.get('status')!='success':return stop(outcome.get('reason_code',(outcome.get('error') or {}).get('code','registered_engineering_workflow_stopped'))+':'+task_id)
                        if plan['workflow_id']=='engineering_story':
                            receipt=state_store.get_execution(outcome.get('metadata_commit_execution_id',''))
                            if (outcome.get('task_id')!=task_id or outcome.get('source_root')!=str(next_source)
                                    or receipt is None or receipt.status!='completed'
                                    or receipt.idempotency_key!=effect+':native:metadata:commit'
                                    or receipt.task.get('workflow',{}).get('id')!='skill-development-commit_changeset'
                                    or receipt.task.get('input',{}).get('repository_path')!=str(next_source)
                                    or receipt.task.get('input',{}).get('backlog_id')!=task_id
                                    or receipt.steps[-1].get('checkpoint',{}).get('output',{}).get('commit_sha')!=outcome.get('commit_sha')):
                                return stop('native_source_commit_receipt_required')
                            active['source_commit']=outcome['commit_sha'];active['source_receipt']=receipt.execution_id;save()
                        current=json.loads((next_source/'rig-build/backlog.json').read_text())
                        accepted=next((t for t in flatten_items(current) if t['id']==task_id),None)
                        if accepted is None or accepted.get('status')!='verified' or not evidence_is_current(accepted,next_source):
                            return stop('native_lifecycle_reconciliation_required:'+task_id)
                        active['phase']='reconciled';save()
                    if active['phase']=='reconciled':
                        release_operating_envelope(active['receipt']['envelope_fingerprint'],active['receipt']['grant_ids'],repo_root=root)
                        if git_mode:
                            if not verify_checkout(plan['next_source_root'],active.get('source_commit')):
                                return stop('integrated_git_commit_mismatch')
                        else:
                            cp['source_digest']=source_fingerprint(plan['next_source_root'])['digest']
                        if active.get('source_commit'):
                            cp['last_source_commit']=active['source_commit'];cp['last_source_receipt']=active['source_receipt']
                        if active.get('remote_claim'):
                            # Retain ownership until the integrated result is published to the
                            # authoritative remote branch and an operator explicitly releases it.
                            cp.setdefault('retained_remote_claims',{})[task_id]=active['remote_claim']
                        cp['completed'].append(task_id);cp['source_root']=plan['next_source_root'];cp['active']=None;save()
            finally:
                priority_projection.reset(priority_token)
                _execution_stop_check.reset(stop_token);session_budget_context.reset(session_token)
        finally:os.close(fd)
    except BudgetStoreError as error:
        return fail(str(error))
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
        return fail('continuation_reconciliation_required',detail=type(error).__name__)


def commit_integrated_lifecycle(source_root, *, reconciliation_execution_id, integration_execution_id,
        state_store, idempotency_key, author_name, author_email, workspace_root,
        approval_fingerprint=None, repo_root=ROOT):
    """Commit native lifecycle metadata and its exact retained acceptance evidence.

    The state ledger supplies identities and the exact post-CAS revision. Caller
    narration, candidate files and a global source fingerprint cannot replace it.
    """
    import json,hashlib
    from engine.backlog import flatten_items,evidence_is_current
    from engine.evidence import source_fingerprint
    from engine.cli import _permission_check
    from engine.grants import LazyGrantStore
    from engine.workflow import execute_registered_skill
    root=Path(repo_root).resolve();source=Path(source_root).resolve()
    def blocked(code):return {'status':'blocked','reason_code':code}
    try:
        if root!=ROOT.resolve() or source==root or not isinstance(state_store,ExecutionStateStore):return blocked('trusted_runtime_required')
        receipt=state_store.get_execution(reconciliation_execution_id)
        integration=state_store.get_execution(integration_execution_id)
        if (receipt is None or receipt.status!='completed' or receipt.task.get('workflow',{}).get('id')!='skill-delivery-reconcile_story'
                or receipt.task.get('input',{}).get('source_root')!=str(source)
                or integration is None or integration.status!='completed'
                or integration.task.get('workflow',{}).get('id')!='skill-delivery-prepare_worktree'):
            return blocked('native_lifecycle_receipt_required')
        reconciled=receipt.steps[-1].get('checkpoint',{}).get('output',{})
        target=integration.steps[-1].get('checkpoint',{}).get('output',{})
        if reconciled.get('status')!='verified' or target.get('worktree_path')!=str(source):return blocked('native_receipt_scope_mismatch')
        branch=target.get('branch')
        if not isinstance(branch,str) or not branch.startswith('rig/') or branch.rsplit('/',1)[-1] in {'main','stable','master'}:
            return blocked('protected_integration_branch')
        backlog=source/'rig-build/backlog.json'
        current_hash=hashlib.sha256(backlog.read_bytes()).hexdigest()
        task_id=receipt.task['input']['task_id']
        task=next((t for t in flatten_items(json.loads(backlog.read_text())) if t['id']==task_id),None)
        if current_hash!=reconciled.get('backlog_revision'):return blocked('lifecycle_metadata_changed_after_reconciliation')
        if not task or task.get('evidence_ref')!=reconciled.get('evidence_ref') or not evidence_is_current(task,source):
            return blocked('lifecycle_evidence_not_current')
        before=source_fingerprint(source)
        agent=json.loads((root/'agents/development.json').read_text());grants=LazyGrantStore(root)
        check=_permission_check(grants,'development','improve_rig','rig-build',approval_fingerprint=approval_fingerprint,repo_root=root)
        from engine.backlog import _safe_file
        retained=reconciled.get('retained_evidence')
        if not isinstance(retained,dict) or not retained:return blocked('retained_acceptance_evidence_required')
        for ref,digest in retained.items():
            file=_safe_file(source,ref)
            if file is None or 'evidence' not in Path(ref).parts or hashlib.sha256(file.read_bytes()).hexdigest()!=digest:
                return blocked('retained_acceptance_evidence_changed')
        stage_input={'workspace_id':'rig-build','workspace_root':workspace_root,'repository_path':str(source),
                     'expected_repository_id':target['repository_id'],'expected_branch':branch,
                     'allowed_paths':sorted(['rig-build/backlog.json',*retained])}
        staged=execute_registered_skill(agent,'development.prepare_changeset',stage_input,workflow_id='improve_rig',
              permission_check=check,state_store=state_store,idempotency_key=idempotency_key+':stage',max_attempts=1,time_limit_seconds=60,repo_root=root)
        if staged.get('status')!='success':return {**blocked('lifecycle_metadata_stage_failed'),'detail':staged}
        committed=execute_registered_skill(agent,'development.commit_changeset',{**stage_input,
              'expected_staged_tree':staged['output']['staged_tree'],'backlog_id':task_id,
              'evidence_refs':[reconciled['evidence_ref']],'author_name':author_name,'author_email':author_email},
              workflow_id='improve_rig',permission_check=check,state_store=state_store,
              idempotency_key=idempotency_key+':commit',max_attempts=1,time_limit_seconds=60,repo_root=root)
        if committed.get('status')!='success':return {**blocked('lifecycle_metadata_commit_failed'),'detail':committed}
        if source_fingerprint(source)['digest']!=before['digest']:return blocked('lifecycle_commit_changed_semantic_source')
        return {'status':'committed','task_id':task_id,'source_root':str(source),'commit_sha':committed['output']['commit_sha'],
                'reconciliation_execution_id':receipt.execution_id,'commit_execution_id':committed['execution_id']}
    except (OSError,ValueError,TypeError,KeyError,RuntimeError):return blocked('lifecycle_metadata_commit_invalid')


def execute_engineering_story(payload, *, state_store, idempotency_key, checkpoint,
        save_checkpoint, approval_fingerprint, time_limit_seconds, repo_root=ROOT):
    """Compose the existing one-story engineering and native acceptance paths.

    Independent decisions are read from one explicitly scoped artifact. Changing
    it cannot grant authority: the registered quality and lifecycle tools still
    authenticate the exact source/evidence-bound ApprovalStore records.
    """
    import json,hashlib
    from engine.cli import _permission_check
    from engine.grants import LazyGrantStore
    from engine.backlog import _safe_file,flatten_items
    from engine.regression import trusted_approval_store
    from engine.workflow import execute_registered_skill
    root=Path(repo_root).resolve();grants=LazyGrantStore(root)
    def finish(status,reason,**details):return {'status':status,'reason_code':reason,**details}
    if root!=ROOT.resolve() or not isinstance(state_store,ExecutionStateStore):return finish('blocked','trusted_runtime_required')
    checkpoint.setdefault('phase','engineering')
    checkpoint.setdefault('native_time_limit',time_limit_seconds);save_checkpoint()
    args={k:payload[k] for k in ['request','worktree','coding','integration','author_name','author_email','source_root','milestone_id','interpreter_provision','max_ai_invocations']}
    # Authentication readiness is derived from trusted host configuration,
    # never from the candidate's workflow input. Actual login is checked by Codex.
    import os
    from engine.candidate_isolation import provider_auth_home_ready
    from engine.external_change import is_external
    from engine.machine_policy import AUTH, host_reference
    args['cli_authenticated'] = not is_external(payload['coding'].get('deterministic_edit')) and provider_auth_home_ready(host_reference(root,AUTH)) is not None
    if 'retained_origin' in payload:
        args['retained_origin']=payload['retained_origin']
        args['cli_authenticated']=False
    args.update(state_store=state_store,idempotency_key=idempotency_key,repo_root=root,
                approval_fingerprint=approval_fingerprint,time_limit_seconds=checkpoint['native_time_limit'])
    def invoke(role,skill,input,suffix):
        actor=json.loads((root/f'agents/{role}.json').read_text())
        return execute_registered_skill(actor,skill,input,workflow_id='improve_rig',
            permission_check=_permission_check(grants,role,'improve_rig','rig-build',approval_fingerprint=approval_fingerprint,repo_root=root),
            state_store=state_store,idempotency_key=idempotency_key+':'+suffix,max_attempts=1,
            time_limit_seconds=time_limit_seconds,repo_root=root)
    def decisions(candidate):
        file=_safe_file(Path(candidate),payload['decisions_ref'])
        if file is None:return {}
        registration=json.loads((root/'tools/quality/manifests/evaluate_rules.json').read_text())
        check=_permission_check(grants,'quality','improve_rig','rig-build',approval_fingerprint=approval_fingerprint,repo_root=root)
        d=check({'permission':'filesystem.read','scope':{'resource':'evidence_artifact','workspace_id':'rig-build','path':str(file)},'tool_registration':registration})
        if not isinstance(d,PermissionDecision) or not d.allowed:raise ValueError('independent_decision_read_denied')
        value=json.loads(file.read_text())
        if not isinstance(value,dict) or set(value)-{'quality_request','merge_gate_ref','independent_review_ref'}:
            raise ValueError('independent_decision_document_invalid')
        return value
    def await_decisions(candidate,field):
        import time
        from engine.process import execution_stop_requested
        deadline=time.monotonic()+payload.get('approval_wait_seconds',0)
        while True:
            value=decisions(candidate)
            if value.get(field) or time.monotonic()>=deadline or execution_stop_requested():return value
            # Waiting for an external independent decision never retries an
            # engineering effect or consumes a new provider generation.
            time.sleep(0.02)
    try:
        postmerge=payload.get('postmerge_origin')
        if postmerge is not None:
            from engine.postmerge_recovery import authorised, preparation, SUCCESSOR_FP
            from engine.evidence import source_fingerprint
            targets=authorised(root,state_store,payload,idempotency_key)
            if checkpoint['phase']=='engineering':
                result=preparation(root,state_store,payload,idempotency_key,invoke,targets)
                checkpoint['engineering_result']=result
                checkpoint['phase']='reconciliation';save_checkpoint()
            if checkpoint['phase'] in {'reconciliation','metadata_commit','completed'}:
                recovery=checkpoint['engineering_result']
                if (recovery.get('postmerge_origin')!=postmerge or recovery.get('merge_replayed') is not False
                        or recovery.get('integration_path')!=payload['integration']['target_path']
                        or source_fingerprint(Path(recovery['integration_path']))['digest']!=SUCCESSOR_FP):
                    return finish('blocked','postmerge_reconciliation_source_changed')
            else:
                return finish('blocked','postmerge_checkpoint_phase_invalid')
        if checkpoint['phase']=='engineering':
            # First discover actual test evidence through the existing coordinator.
            # Its child keys are stable, so this never replays completed effects.
            probe=run_bounded_self_candidate(**args)
            checkpoint['last_native_result']=probe;save_checkpoint()
            if probe.get('status') not in {'paused','engineering_candidate_ready'}:
                return finish('blocked',probe.get('reason_code','native_engineering_stopped'),
                              **({'failure':probe['failure']} if isinstance(probe.get('failure'),dict) else {}))
            candidate=probe.get('candidate_path')
            if not candidate:return finish('blocked','native_candidate_identity_missing')
            # New positively approved review capability prepares the real
            # candidate facts before the independent owner endorsement.
            from engine.operation_authority import task_authority_context
            authority=task_authority_context.get()
            already_reviewed=decisions(candidate).get('quality_request')
            if not already_reviewed and authority and any(c['scope'].get('tool_id')=='quality.prepare_review'
                                 for c in authority['task']['capabilities']):
                fp=probe['source_fingerprint'];ref=probe['test_evidence_ref']
                seed={'task_id':payload['worktree']['backlog_id'],'source_root':candidate,
                      'implementer':'development','evaluator':'quality','source_fingerprint':fp,
                      'current_source_fingerprint':fp,'coverage_applicable':False,'exceptions':[],
                      'checks':[{'check_id':'tests','category':'tests','mandatory':True,'status':'passed',
                                 'source_fingerprint':fp,'evidence_ref':ref,'summary':'Current registered Noah evidence'}]}
                prepared=invoke('quality','quality.prepare_review',{'request':seed},'assessment-preparation')
                if prepared.get('status')!='success' or prepared.get('output',{}).get('status')!='prepared':
                    return finish('blocked','quality_review_preparation_failed',detail=prepared)
            assessment=await_decisions(candidate,'quality_request')
            if not assessment.get('quality_request'):
                return finish('paused','independent_quality_approval_required',candidate_path=candidate,
                              test_evidence_ref=probe.get('test_evidence_ref'))
            result=run_bounded_self_candidate(**args,quality_request=assessment['quality_request'],merge_gate_ref=assessment.get('merge_gate_ref'))
            if result.get('status')=='paused' and result.get('reason_code')=='exact_merge_approval_required':
                later=await_decisions(candidate,'merge_gate_ref')
                if later.get('merge_gate_ref'):
                    result=run_bounded_self_candidate(**args,quality_request=later['quality_request'],merge_gate_ref=later['merge_gate_ref'])
            checkpoint['last_native_result']=result;save_checkpoint()
            if result.get('status')!='engineering_candidate_ready':
                return finish('paused' if result.get('status')=='paused' else 'blocked',result.get('reason_code','native_engineering_stopped'))
            checkpoint['engineering_result']=result;checkpoint['phase']='activation';save_checkpoint()
        result=checkpoint['engineering_result'];source=Path(result['integration_path']);task_id=result['task_id']
        if checkpoint['phase']=='activation':
            task=next(t for t in flatten_items(json.loads((source/'rig-build/backlog.json').read_text())) if t['id']==task_id)
            if task['status']=='proposed':
                refine_key=idempotency_key+':integrated-readiness';previous=state_store.get_execution_by_key(refine_key)
                readiness=previous.task['input'] if previous else {'source_root':str(source),'task_id':task_id,
                    'expected_revision':hashlib.sha256((source/'rig-build/backlog.json').read_bytes()).hexdigest()}
                ready=invoke('delivery','delivery.refine_source',readiness,'integrated-readiness')
                if ready.get('status')!='success':return finish('blocked','integrated_story_readiness_required')
            key=idempotency_key+':integrated-activation';previous=state_store.get_execution_by_key(key)
            activation=previous.task['input'] if previous else {'source_root':str(source),'task_id':task_id,
                'expected_revision':hashlib.sha256((source/'rig-build/backlog.json').read_bytes()).hexdigest()}
            active=invoke('delivery','delivery.activate_story',activation,'integrated-activation')
            if active.get('status')!='success':return finish('blocked','integrated_story_activation_required')
            checkpoint['phase']='reconciliation';save_checkpoint()
        if checkpoint['phase']=='reconciliation':
            assessment=await_decisions(result['candidate_path'],'independent_review_ref');ref=assessment.get('independent_review_ref')
            if not isinstance(ref,str) or not ref:return finish('paused','independent_whole_task_acceptance_required')
            # A missing endorsement is a wait, not a failed effect/retry.
            store=trusted_approval_store(root)
            if store is None:return finish('blocked','trusted_approval_store_unavailable')
            registration=json.loads((root/'tools/delivery/manifests/reconcile_story.json').read_text())
            from engine.runtime_paths import shared_state_root
            read_scope={'resource':'approval_store','workspace_id':'rig-build','action':'quality.assess','path':str(shared_state_root(root)/'state/approvals.db')}
            d=_permission_check(grants,'delivery','improve_rig','rig-build',approval_fingerprint=approval_fingerprint,repo_root=root)(
                {'permission':'approval.read','scope':read_scope,'tool_registration':registration})
            if not isinstance(d,PermissionDecision) or not d.allowed:return finish('blocked','independent_approval_read_denied')
            endorsement=store.lookup(ref)
            if endorsement is None:return finish('paused','independent_whole_task_acceptance_required')
            identity=hashlib.sha256(json.dumps(endorsement,sort_keys=True).encode()).hexdigest()
            key=idempotency_key+':reconcile:'+identity;previous=state_store.get_execution_by_key(key)
            reconcile_input=previous.task['input'] if previous else {'source_root':str(source),'task_id':task_id,
                'test_evidence_ref':result['postcheck_evidence_ref'],'independent_review_ref':ref,
                'expected_revision':hashlib.sha256((source/'rig-build/backlog.json').read_bytes()).hexdigest()}
            accepted=invoke('delivery','delivery.reconcile_story',reconcile_input,'reconcile:'+identity)
            if accepted.get('status')!='success':return finish('blocked','native_lifecycle_reconciliation_required')
            checkpoint['reconciliation_execution_id']=accepted['execution_id'];checkpoint['phase']='metadata_commit';save_checkpoint()
        if checkpoint['phase']=='metadata_commit':
            integration=state_store.get_execution_by_key(idempotency_key+':integration-worktree')
            if integration is None:return finish('blocked','native_integration_receipt_missing')
            committed=commit_integrated_lifecycle(source,reconciliation_execution_id=checkpoint['reconciliation_execution_id'],
                integration_execution_id=integration.execution_id,state_store=state_store,idempotency_key=idempotency_key+':metadata',
                author_name=payload['author_name'],author_email=payload['author_email'],workspace_root=payload['worktree']['workspace_root'],
                approval_fingerprint=approval_fingerprint,repo_root=root)
            if committed.get('status')!='committed':return finish('blocked',committed.get('reason_code','metadata_commit_stopped'))
            checkpoint['commit']=committed;checkpoint['phase']='completed';save_checkpoint()
        origin=payload['coding'].get('deterministic_edit')
        provenance={'external_origin':{'commit':origin['origin_commit'],'baseline_commit':origin['baseline_commit'],
                                       'rig_provider_invocations':0,'external_token_usage':None}} if is_external(origin) else {}
        return finish('success','native_engineering_lifecycle_completed',task_id=task_id,source_root=str(source),
                      commit_sha=checkpoint['commit']['commit_sha'],metadata_commit_execution_id=checkpoint['commit']['commit_execution_id'],
                      reconciliation_execution_id=checkpoint['reconciliation_execution_id'],**provenance)
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as error:
        return finish('blocked',str(error) if isinstance(error,ValueError) else 'engineering_story_reconciliation_required')
