"""Trusted adapter for permission-scoped candidate-only Git integration."""

from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import shutil
from typing import Any, Mapping

from engine.git_lifecycle import CandidateIntegrationResult, integrate_candidate_merge, valid_git_ref
from engine.process import ProcessPolicy, run_process

ROOT = Path(__file__).resolve().parents[2]
_PROCESS_ENV = frozenset({"TMPDIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                          "GIT_COMMITTER_EMAIL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"})


def _canonical_directory(value: str, workspace: Path) -> Path | None:
    supplied = Path(value)
    try:
        if supplied.is_symlink():
            return None
        canonical = supplied.resolve(strict=True)
        canonical.relative_to(workspace)
        return canonical if canonical.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _gate_record(root: Path, gate: Mapping[str, Any], source_sha: str,
                 target_sha: str, context: object = None) -> bool:
    reference = gate.get("evidence_ref")
    if not isinstance(reference, str):
        return False
    relative = PurePosixPath(reference)
    if (relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts)
            or len(relative.parts) < 5 or relative.parts[:2] != ("rig-build", "builds")
            or relative.parts[3] != "evidence" or relative.suffix != ".json"):
        return False
    candidate = root
    try:
        for part in relative.parts:
            candidate = candidate / part
            if candidate.is_symlink():
                return False
        evidence_path = candidate.resolve(strict=True)
        evidence_path.relative_to(root)
        if not evidence_path.is_file():
            return False
        evidence = json.loads(evidence_path.read_text())
    except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError, ValueError):
        return False
    expected = {
        "task_id": gate.get("task_id"), "status": "passed", "source_sha": source_sha,
        "target_sha": target_sha, "agent_id": "quality", "skill_id": "quality.evaluate_gate",
    }
    if not isinstance(evidence, Mapping) or not all(evidence.get(key) == value for key, value in expected.items()):
        return False
    request = evidence.get("quality_request")
    if not isinstance(request, Mapping) or request.get("task_id") != gate.get("task_id"):
        return False
    if "source_root" in gate or "test_evidence_ref" in gate:
        if (not gate.get("source_root") or not gate.get("test_evidence_ref")
                or request.get("source_root") != gate["source_root"]
                or request.get("implementer") != "development" or request.get("evaluator") != "quality"
                or not any(isinstance(c, Mapping) and c.get("category") == "tests"
                    and c.get("mandatory") is True and c.get("evidence_ref") == gate["test_evidence_ref"]
                    for c in request.get("checks", []))):
            return False
    identity = json.dumps({"task_id": gate.get("task_id"), "source_sha": source_sha,
                           "target_sha": target_sha}, sort_keys=True)
    checks = request.get("checks", [])
    if not any(isinstance(check, Mapping) and check.get("check_id") == "merge_identity"
               and check.get("mandatory") is True and check.get("status") == "passed"
               and check.get("summary") == identity for check in checks):
        return False
    from tools.quality.evaluate_rules import _run
    try:
        # Candidate gates resolve mandatory test identities from the actual
        # registered tool's trusted checkout, never the candidate workspace.
        # Preserve the legacy non-candidate contract's evidence root.
        policy_root = ROOT.resolve() if "source_root" in request else root
        return _run({"request": request}, context, policy_root, identity)["status"] == "passed"
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return False


def _argv_rules(repository: Path, target: Path, source_sha: str) -> list[list[str]]:
    repo = ["-C", str(repository)]
    candidate = ["-C", str(target)]
    rules = [
        [*repo, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        [*candidate, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        [*candidate, "rev-parse", "--path-format=absolute", "--show-toplevel"],
        [*candidate, "symbolic-ref", "--short", "HEAD"],
        [*candidate, "rev-parse", "HEAD"],
        [*candidate, "status", "--porcelain", "--untracked-files=all"],
        [*repo, "cat-file", "-e", f"{source_sha}^{{commit}}"],
        [*candidate, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
         "merge", "--no-verify", "--no-ff", "--no-edit", source_sha],
        [*candidate, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"],
        [*candidate, "diff", "--name-only", "--diff-filter=U", "-z"],
        [*candidate, "merge", "--abort"],
        [*candidate, "rev-list", "--parents", "-n", "1", "HEAD"],
    ]
    return rules


def run(payload: object, context: object) -> dict[str, Any]:
    """Integrate one exact source into an isolated candidate under four grants."""
    if not isinstance(payload, Mapping) or not isinstance(context, Mapping):
        return _output("rejected", "invalid_candidate_merge_request", None, None, None)
    try:
        read_check = context.get("_trusted_permission_check")
        read_scopes = context.get("_trusted_permission_scopes")
        if not callable(read_check) or not isinstance(read_scopes, Mapping):
            raise ValueError("permission_context_unavailable")
        for permission in ("evidence.read", "filesystem.read"):
            scope = read_scopes.get(permission)
            decision = read_check(permission, scope) if isinstance(scope, Mapping) else None
            if getattr(decision, "allowed", False) is not True:
                raise ValueError("evidence_read_denied")
        workspace_input = Path(payload["workspace_root"])
        if workspace_input.is_symlink():
            raise ValueError("workspace_invalid")
        workspace = workspace_input.resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError("workspace_invalid")
        repository = _canonical_directory(payload["repository_path"], workspace)
        worktree_root = _canonical_directory(payload["approved_worktree_root"], workspace)
        repository_id = _canonical_directory(payload["expected_repository_id"], workspace)
        target_input = Path(payload["target_path"])
        if (repository is None or worktree_root is None or repository_id is None
                or not target_input.is_absolute() or ".." in target_input.parts):
            raise ValueError("candidate_path_invalid")
        target_parent = target_input.parent.resolve(strict=True)
        target_parent.relative_to(worktree_root)
        target = target_parent / target_input.name
        if target.is_symlink() or not target.is_dir():
            raise ValueError("candidate_target_invalid")
        target = target.resolve(strict=True)
        target.relative_to(worktree_root)
        git_value = shutil.which("git")
        if git_value is None:
            raise ValueError("git_unavailable")
        git = Path(git_value).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            raise ValueError("git_unavailable")
        gate = payload["gate_evidence"]
        if not isinstance(gate, Mapping) or not _gate_record(
            workspace, gate, payload["source_sha"], payload["expected_target_sha"], context
        ):
            raise ValueError("gate_evidence_invalid")
        trusted_check = context.get("_trusted_permission_check")
        scopes = context.get("_trusted_permission_scopes")
        if not callable(trusted_check) or not isinstance(scopes, Mapping):
            raise ValueError("permission_context_unavailable")
        source_scope = {k: scopes["filesystem.read"][k] for k in ("source_root",) if k in scopes.get("filesystem.read", {})}
        source_path = Path(source_scope["source_root"]) if source_scope else None
        if source_path is not None and (source_path.resolve(strict=True) != source_path or source_path == target
                                        or not source_path.is_relative_to(worktree_root)):
            raise ValueError("source_path_invalid")
        expected = {
            "git.read": {"resource": "git_repository", "workspace_id": "rig-build",
                         "repository_id": str(repository_id), "path": str(repository),
                         "branch": payload["expected_target_branch"],
                         "gate_evidence_ref": gate["evidence_ref"],
                         "source_sha": payload["source_sha"],
                         "target_sha": payload["expected_target_sha"]},
            "git.merge": {"resource": "git_merge", "workspace_id": "rig-build",
                          "repository_id": str(repository_id), "target_path": str(target),
                          "branch": payload["expected_target_branch"],
                          "target_sha": payload["expected_target_sha"],
                          "source_sha": payload["source_sha"],
                          "evidence_ref": gate["evidence_ref"]},
            "process.execute": {"resource": "process", "workspace_id": "rig-build",
                                "executable": str(git), "repository_id": str(repository_id),
                                "target_path": str(target), "branch": payload["expected_target_branch"],
                                "source_sha": payload["source_sha"],
                                "target_sha": payload["expected_target_sha"],
                                "argv_profile": "git.merge.v1", **source_scope},
        }
        if any(scopes.get(permission) != value for permission, value in expected.items()):
            raise ValueError("permission_scope_mismatch")

        def permission_check(permission: str, resource: str | Path, operation: str):
            if operation != "integrate_candidate":
                return _deny("operation_not_allowed")
            expected_resource = repository if permission == "git.read" else target
            if permission not in {"git.read", "git.merge"} or Path(resource) != expected_resource:
                return _deny("resource_scope_mismatch")
            try:
                return trusted_check(permission, expected[permission])
            except Exception:
                return _deny("policy_unavailable")

        def process_permission(request: Mapping[str, Any]):
            if (not isinstance(request, Mapping) or request.get("permission") != "process.execute"
                    or request.get("executable") != str(git)
                    or request.get("cwd") not in {str(repository), str(target), str(source_path)}):
                return _deny("process_scope_mismatch")
            try:
                return trusted_check("process.execute", expected["process.execute"])
            except Exception:
                return _deny("policy_unavailable")

        rules = _argv_rules(repository, target, payload["source_sha"])
        source_commands = []
        if source_path is not None:
            source_commands = [["-C", str(source_path), *args] for args in (
                ["rev-parse", "HEAD"], ["rev-parse", "--path-format=absolute", "--git-common-dir"],
                ["diff", "--name-only", "HEAD", "--"], ["ls-files", "--others", "--exclude-standard", "-z"],
            )]
            rules += source_commands
        policy = ProcessPolicy(
            workspace_root=workspace, allowed_cwd_roots=(repository, target, source_path) if source_path else (repository, target),
            executable_argv_allowlist={str(git): rules},
            allowed_environment_keys=_PROCESS_ENV, permission_check=process_permission,
        )
        def source_matches_commit():
            if source_path is None:
                return True  # Existing non-SELF legacy merge contract unchanged.
            from engine.evidence import _excluded
            if not getattr(trusted_check("git.read", expected["git.read"]), "allowed", False):
                return False
            outputs = []
            for args in source_commands:
                result = run_process({"argv": [str(git), *args], "cwd": str(source_path), "env": {"TMPDIR": "/tmp"},
                                      "timeout_seconds": 15, "max_output_bytes": 1048576}, policy=policy)
                if result.status != "succeeded" or result.exit_code != 0 or result.output_truncated:
                    return False
                outputs.append(result.output.strip())
            return (outputs[0] == payload["source_sha"] and outputs[1] == str(repository_id) and not outputs[2]
                    and all(_excluded(PurePosixPath(p)) for p in outputs[3].split("\0") if p))
        if not source_matches_commit():
            return _output("blocked", "reviewed_source_not_exact_commit", gate["task_id"], gate["evidence_ref"], None)
        result = integrate_candidate_merge(
            repository_path=repository, approved_worktree_root=worktree_root,
            target_path=target, expected_repository_id=str(repository_id),
            expected_target_branch=payload["expected_target_branch"],
            expected_target_sha=payload["expected_target_sha"], source_sha=payload["source_sha"],
            git_executable=git, process_policy=policy, permission_check=permission_check,
            gate_evidence_check=lambda source, target_sha: (
                source == payload["source_sha"] and target_sha == payload["expected_target_sha"]
                and source_matches_commit()
                and _gate_record(workspace, gate, source, target_sha, context)
            ),
        )
        return _output(result.status, result.reason_code, gate["task_id"], gate["evidence_ref"], result.to_dict())
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        # Stable diagnostic codes only; never emit arbitrary filesystem errors.
        known = {"permission_context_unavailable", "evidence_read_denied", "workspace_invalid",
                 "candidate_path_invalid", "candidate_target_invalid", "git_unavailable",
                 "gate_evidence_invalid", "source_path_invalid", "permission_scope_mismatch"}
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) in known else "candidate_merge_scope_invalid"
        return _output("denied", reason, None, None, None)


def _deny(reason: str):
    from engine.permissions import PermissionDecision
    return PermissionDecision(False, reason)


def _output(status: str, reason: str, task_id: str | None,
            evidence_ref: str | None, result: Mapping[str, Any] | None) -> dict[str, Any]:
    allowed = {"pending_postcheck", "denied", "blocked", "rejected", "not_verified"}
    if status not in allowed:
        status = "denied"
    reason = reason or "candidate_merge_unavailable"
    return {
        "status": status, "outcome": status, "reason_code": reason,
        "task_id": task_id, "evidence_ref": evidence_ref,
        "agent_id": "development", "skill_id": "development.integrate_candidate",
        "result": dict(result or {"status": status, "reason_code": reason}),
    }
