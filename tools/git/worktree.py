"""Trusted, scope-checked Git worktree provisioning binding."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Mapping

from engine.git_lifecycle import create_or_reuse_worktree
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy


def _branch_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-") or "item"


def _argv_rules(git: Path, repository: Path, target: Path, branch: str, baseline: str) -> list[list[str]]:
    rules = [
        ["-C", str(repository), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        ["-C", str(repository), "symbolic-ref", "--short", "HEAD"],
        ["-C", str(repository), "worktree", "add", "--quiet", "-b", branch, str(target), baseline],
    ]
    for path in (repository, target):
        rules.extend([
            ["-C", str(path), "rev-parse", "--path-format=absolute", "--show-toplevel"],
            ["-C", str(path), "symbolic-ref", "--short", "HEAD"],
            ["-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            ["-C", str(path), "rev-parse", "HEAD"],
            ["-C", str(path), "status", "--porcelain", "--untracked-files=all"],
        ])
    return rules


def run(payload: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    """Create or reuse an isolated worktree through the trusted lifecycle helper.

    The dispatcher supplies the only permission evaluator. No permission data,
    process policy, executable or callback can be provided in the request.
    """
    permission_check = context.get("_trusted_permission_check")
    if not callable(permission_check):
        return {"status": "denied", "reason_code": "permission_evaluator_unavailable", "repository_id": None, "worktree_path": None, "branch": None, "baseline_sha": None}
    try:
        workspace = Path(payload["workspace_root"]).resolve(strict=True)
        repository = Path(payload["repository_path"]).resolve(strict=True)
        worktree_root = Path(payload["worktree_root"]).resolve(strict=True)
        target = Path(payload["target_path"])
        if not target.is_absolute() or ".." in target.parts or not target.parent.resolve(strict=True).is_relative_to(worktree_root):
            raise ValueError("target scope invalid")
        target = target.parent.resolve(strict=True) / target.name
        if not repository.is_relative_to(workspace) or not worktree_root.is_relative_to(workspace):
            raise ValueError("workspace scope invalid")
        git_value = shutil.which("git")
        if git_value is None:
            raise ValueError("git unavailable")
        git = Path(git_value).resolve(strict=True)
        branch = f"rig/{_branch_slug(payload['workspace_id'])}/{_branch_slug(payload['workspace_type'])}/{_branch_slug(payload['backlog_id'])}"
        rules = _argv_rules(git, repository, target, branch, payload["baseline_sha"])

        def process_permission(request: Mapping[str, Any]) -> PermissionDecision:
            scope = {
                "resource": "process", "workspace_id": payload["workspace_id"],
                "repository_id": str(repository), "worktree": str(target),
                "executable": request["executable"], "cwd": request["cwd"],
                "argv": json.dumps(request["argv"], separators=(",", ":"), ensure_ascii=False),
            }
            return permission_check("process.execute", scope)

        policy = ProcessPolicy(
            workspace_root=workspace,
            allowed_cwd_roots=(workspace,),
            executable_argv_allowlist={str(git): rules},
            allowed_environment_keys=frozenset({"TMPDIR"}),
            permission_check=process_permission,
        )

        def lifecycle_permission(permission: str, resource: str | Path, operation: str) -> PermissionDecision:
            resource_path = str(resource)
            if permission == "git.worktree":
                scope = {"resource": "git_worktree", "workspace_id": payload["workspace_id"], "repository_id": str(repository), "root": str(worktree_root), "path": str(target), "operation": operation}
            elif permission == "git.read":
                scope = {"resource": "git_repository", "workspace_id": payload["workspace_id"], "repository_id": str(repository), "path": resource_path}
            elif permission == "git.branch":
                scope = {"resource": "git_branch", "workspace_id": payload["workspace_id"], "repository_id": str(repository), "ref": resource_path}
            else:
                return PermissionDecision(False, "explicit_deny")
            return permission_check(permission, scope)

        result = create_or_reuse_worktree(
            workspace_id=payload["workspace_id"], workspace_type=payload["workspace_type"],
            backlog_id=payload["backlog_id"], repository_path=repository,
            approved_worktree_root=worktree_root, target_path=target,
            baseline_sha=payload["baseline_sha"], git_executable=git,
            process_policy=policy, existing_mapping=payload.get("existing_mapping"),
            permission_check=lifecycle_permission,
        )
        return result.to_dict()
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return {"status": "denied", "reason_code": "invalid_or_unsafe_scope", "repository_id": None, "worktree_path": None, "branch": None, "baseline_sha": None}
