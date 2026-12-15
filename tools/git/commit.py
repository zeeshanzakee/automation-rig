"""Trusted dispatcher adapter for an exact pre-staged Git changeset commit."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Mapping

from engine.git_lifecycle import commit_scoped_changeset
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy


def run(payload: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    """Commit only the caller's exact staged tree after trusted dispatch grants."""
    scopes = context.get("_trusted_permission_scopes")
    permission_check = context.get("_trusted_permission_check")
    if not isinstance(scopes, Mapping) or not callable(permission_check):
        return _denied("permission_unavailable")
    try:
        workspace = Path(payload["workspace_root"]).resolve(strict=True)
        repository = Path(payload["repository_path"]).resolve(strict=True)
        git_value = shutil.which("git")
        if git_value is None:
            return _denied("git_unavailable")
        git = Path(git_value).resolve(strict=True)
        if not repository.is_relative_to(workspace):
            return _denied("repository_scope_mismatch")
        process_scope = scopes["process.execute"]
        argv_rules = json.loads(process_scope["argv_rules"])
        if (not isinstance(argv_rules, list) or not argv_rules
                or any(not isinstance(rule, list) or not rule
                       or not all(isinstance(item, str) for item in rule) for rule in argv_rules)):
            return _denied("process_scope_invalid")
        expected_argv = [tuple(rule) for rule in argv_rules]

        def process_permission(request: Mapping[str, Any]) -> PermissionDecision:
            if (request.get("permission") != "process.execute"
                    or request.get("executable") != str(git)
                    or request.get("cwd") != str(repository)
                    or tuple(request.get("argv", ())) not in expected_argv):
                return PermissionDecision(False, "explicit_deny")
            decision = permission_check("process.execute", process_scope)
            return decision if isinstance(decision, PermissionDecision) else PermissionDecision(False, "policy_unavailable")

        policy = ProcessPolicy(
            workspace_root=workspace,
            allowed_cwd_roots=(repository,),
            executable_argv_allowlist={str(git): argv_rules},
            allowed_environment_keys=frozenset({
                "TMPDIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                "GIT_COMMITTER_EMAIL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL",
            }),
            permission_check=process_permission,
        )

        def git_permission(permission: str, resource: str | Path, operation: str) -> PermissionDecision:
            expected_operation = "inspect_commit" if permission == "git.read" else "commit_changeset"
            if (permission not in {"git.read", "git.commit"} or operation != expected_operation
                    or Path(resource).resolve(strict=True) != repository):
                return PermissionDecision(False, "explicit_deny")
            decision = permission_check(permission, scopes[permission])
            return decision if isinstance(decision, PermissionDecision) else PermissionDecision(False, "policy_unavailable")

        result = commit_scoped_changeset(
            repository_path=repository,
            expected_repository_id=payload["expected_repository_id"],
            expected_branch=payload["expected_branch"],
            allowed_paths=payload["allowed_paths"],
            expected_staged_tree=payload["expected_staged_tree"],
            backlog_id=payload["backlog_id"],
            evidence_refs=payload["evidence_refs"],
            author_name=payload["author_name"],
            author_email=payload["author_email"],
            git_executable=git,
            process_policy=policy,
            permission_check=git_permission,
        )
        return result.to_dict()
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return _denied("invalid_commit_request")


def _denied(reason_code: str) -> dict[str, Any]:
    return {
        "status": "denied", "reason_code": reason_code, "commit_sha": None,
        "staged_tree": None, "staged_paths": [], "evidence_refs": [],
    }
