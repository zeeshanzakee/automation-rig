"""Registered adapter for the existing permission-gated exact changeset stager."""
from __future__ import annotations
import json
from pathlib import Path
from collections.abc import Mapping
from engine.git_lifecycle import ChangesetResult, stage_scoped_changeset
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy


def run(payload, context):
    from engine.dispatch import _git_stage_permission_scopes
    scopes = _git_stage_permission_scopes(payload)
    check = context.get("_trusted_permission_check")
    if not scopes or scopes != context.get("_trusted_permission_scopes") or not callable(check):
        return ChangesetResult("denied", "stage_scope_invalid").to_dict()
    repository = Path(payload["repository_path"])
    proc = scopes["process.execute"]
    rules = json.loads(proc["argv_rules"])
    paths = sorted(payload["allowed_paths"])
    def checked(permission):
        result = check(permission, scopes[permission])
        return result if isinstance(result, PermissionDecision) else PermissionDecision(False,"policy_unavailable")
    def git_check(permission, resource, operation):
        if (permission == "git.read" and resource == repository and operation == "inspect_changeset") or (
            permission == "git.stage" and operation == "stage_path" and Path(resource) in {repository / p for p in paths}):
            return checked(permission)
        return PermissionDecision(False,"explicit_deny")
    def proc_check(request):
        if (request.get("executable") == proc["executable"] and request.get("cwd") == str(repository)
                and list(request.get("argv",[])) in rules):
            return checked("process.execute")
        return PermissionDecision(False,"explicit_deny")
    policy = ProcessPolicy(workspace_root=Path(payload["workspace_root"]), allowed_cwd_roots=(repository,),
        executable_argv_allowlist={proc["executable"]:rules}, allowed_environment_keys=frozenset({"TMPDIR"}),
        permission_check=proc_check)
    return stage_scoped_changeset(repository_path=repository, expected_repository_id=payload["expected_repository_id"],
        expected_branch=payload["expected_branch"], allowed_paths=paths, git_executable=proc["executable"],
        process_policy=policy,permission_check=git_check).to_dict()
