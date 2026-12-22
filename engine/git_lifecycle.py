"""Read-only, deterministic Git planning primitives."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from engine.platform_support import posix_locks
import os
from pathlib import Path
import re
import stat
from typing import Any, Callable, Iterator, Mapping

from engine.evidence import source_fingerprint
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, ProcessResult, run_process


_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_SLUG = re.compile(r"[^a-z0-9-]+")


@dataclass(frozen=True)
class BranchPlan:
    status: str
    branch: str | None
    baseline_sha: str | None
    action: str
    error: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "branch": self.branch,
            "baseline_sha": self.baseline_sha,
            "action": self.action,
            "error": self.error,
        }


@dataclass(frozen=True)
class WorktreeResult:
    """Structured result for a permission-checked isolated worktree operation."""

    status: str
    reason_code: str
    repository_id: str | None = None
    worktree_path: str | None = None
    branch: str | None = None
    baseline_sha: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "repository_id": self.repository_id,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "baseline_sha": self.baseline_sha,
        }


@dataclass(frozen=True)
class ChangesetResult:
    """Result of staging and fingerprinting one explicit Git changeset."""

    status: str
    reason_code: str
    repository_id: str | None = None
    branch: str | None = None
    staged_paths: tuple[str, ...] = ()
    staged_tree: str | None = None
    source_fingerprint: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "repository_id": self.repository_id,
            "branch": self.branch,
            "staged_paths": list(self.staged_paths),
            "staged_tree": self.staged_tree,
            "source_fingerprint": dict(self.source_fingerprint) if self.source_fingerprint else None,
        }


@dataclass(frozen=True)
class CommitResult:
    """Traceable result for one exact staged changeset commit."""

    status: str
    reason_code: str
    commit_sha: str | None = None
    staged_tree: str | None = None
    staged_paths: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "commit_sha": self.commit_sha,
            "staged_tree": self.staged_tree,
            "staged_paths": list(self.staged_paths),
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class MergeResult:
    """Conflict inspection result for one pinned candidate merge attempt."""

    status: str
    reason_code: str
    repository_id: str | None = None
    target_path: str | None = None
    target_branch: str | None = None
    target_sha: str | None = None
    source_sha: str | None = None
    conflict_paths: tuple[str, ...] = ()
    restored: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "reason_code": self.reason_code,
            "repository_id": self.repository_id, "target_path": self.target_path,
            "target_branch": self.target_branch, "target_sha": self.target_sha,
            "source_sha": self.source_sha, "conflict_paths": list(self.conflict_paths),
            "restored": self.restored,
        }


@dataclass(frozen=True)
class CandidateIntegrationResult:
    """Outcome of one gated merge into an isolated candidate branch."""

    status: str
    reason_code: str
    repository_id: str | None = None
    target_path: str | None = None
    target_branch: str | None = None
    target_sha: str | None = None
    source_sha: str | None = None
    merge_sha: str | None = None
    conflict_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "reason_code": self.reason_code,
            "repository_id": self.repository_id, "target_path": self.target_path,
            "target_branch": self.target_branch, "target_sha": self.target_sha,
            "source_sha": self.source_sha, "merge_sha": self.merge_sha,
            "conflict_paths": list(self.conflict_paths),
        }


def _canonical_root(path: object) -> Path | None:
    if not isinstance(path, (str, os.PathLike)):
        return None
    supplied = Path(path)
    try:
        if supplied.is_symlink():
            return None
        canonical = supplied.resolve(strict=True)
        if not canonical.is_dir():
            return None
        return canonical
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _target_under_root(root: Path, target: object) -> Path | None:
    if not isinstance(target, (str, os.PathLike)):
        return None
    supplied = Path(target)
    if not supplied.is_absolute() or ".." in supplied.parts or supplied.name in {"", ".", ".."}:
        return None
    try:
        parent = supplied.parent.resolve(strict=True)
        relative_parent = parent.relative_to(root)
        current = root
        for part in relative_parent.parts:
            current = current / part
            if stat.S_ISLNK(current.lstat().st_mode):
                return None
        candidate = parent / supplied.name
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            return candidate
        if stat.S_ISLNK(mode):
            return None
        canonical_candidate = candidate.resolve(strict=True)
        canonical_candidate.relative_to(root)
        return canonical_candidate
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


@contextmanager
def _worktree_lock(root: Path) -> Iterator[None]:
    fcntl = posix_locks()
    lock_path = root / ".rig-worktree.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _invoke_git(
    git_executable: Path,
    repository: Path,
    arguments: tuple[str, ...],
    process_policy: ProcessPolicy,
    *,
    env: Mapping[str, str] | None = None,
) -> ProcessResult:
    argv = [str(git_executable), "-C", str(repository), *arguments]
    return run_process(
        {
            "argv": argv,
            "cwd": str(repository),
            "env": {"TMPDIR": "/tmp", **(dict(env) if env else {})},
            "timeout_seconds": 60,
            "max_output_bytes": 65536,
        },
        policy=process_policy,
    )


def _git_output(result: ProcessResult) -> str | None:
    if result.status != "succeeded" or result.exit_code != 0 or result.output_truncated:
        return None
    return result.output.strip()


def create_or_reuse_worktree(
    *,
    workspace_id: str,
    workspace_type: str,
    backlog_id: str,
    repository_path: str | os.PathLike[str],
    approved_worktree_root: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    baseline_sha: str,
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    existing_mapping: Mapping[str, Any] | None = None,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None = None,
) -> WorktreeResult:
    """Create or reuse an isolated Git worktree under explicit scoped permissions.

    All subprocesses use the trusted process runner and its exact executable/argv
    allow-list. The caller supplies the permission evaluator for the approved
    git.worktree, git.read, and git.branch resources; missing checks deny.
    """
    values = (workspace_id, workspace_type, backlog_id)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        return WorktreeResult("rejected", "invalid_identity")
    if not isinstance(baseline_sha, str) or not _SHA.fullmatch(baseline_sha):
        return WorktreeResult("rejected", "invalid_baseline_sha")
    root = _canonical_root(approved_worktree_root)
    if root is None:
        return WorktreeResult("denied", "invalid_worktree_root")
    target = _target_under_root(root, target_path)
    if target is None:
        return WorktreeResult("denied", "target_outside_root_or_unsafe")
    repository = _canonical_root(repository_path)
    if repository is None:
        return WorktreeResult("denied", "invalid_repository_path")
    if not isinstance(git_executable, (str, os.PathLike)):
        return WorktreeResult("denied", "invalid_git_executable")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return WorktreeResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return WorktreeResult("denied", "invalid_git_executable")
    if not isinstance(process_policy, ProcessPolicy) or not callable(permission_check):
        return WorktreeResult("denied", "required_permission_check_missing")

    expected_branch = f"rig/{_slug(workspace_id)}/{_slug(workspace_type)}/{_slug(backlog_id)}"
    required_permissions = [
        ("git.worktree", target, "create_or_reuse"),
        ("git.read", repository, "read_repository"),
    ]
    if not target.exists() and existing_mapping is None:
        required_permissions.append(("git.branch", f"refs/heads/{expected_branch}", "create_branch"))
    for permission, resource, operation in required_permissions:
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        if not isinstance(decision, PermissionDecision) or not decision.allowed:
            return WorktreeResult("denied", "permission_denied")

    try:
        with _worktree_lock(root):
            common_result = _invoke_git(
                git, repository, ("rev-parse", "--path-format=absolute", "--git-common-dir"), process_policy
            )
            common_text = _git_output(common_result)
            if common_text is None:
                if common_result.reason_code == "policy_denied":
                    return WorktreeResult("blocked", "process_permission_denied")
                return WorktreeResult("blocked", "git_metadata_unavailable")
            common_dir = Path(common_text).resolve(strict=True)
            repository_id = str(common_dir)
            if target.exists():
                if existing_mapping is None:
                    return WorktreeResult("denied", "unmapped_target_exists", repository_id, str(target))
                identity = {
                    "workspace_id": workspace_id,
                    "workspace_type": workspace_type,
                    "backlog_id": backlog_id,
                    "repository_id": repository_id,
                    "target_path": str(target),
                }
                if any(existing_mapping.get(key) != value for key, value in identity.items()):
                    return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target))
                mapped_branch = existing_mapping.get("branch")
                if not valid_git_ref(mapped_branch) or mapped_branch != expected_branch:
                    return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target))
                if existing_mapping.get("baseline_sha") != baseline_sha:
                    return WorktreeResult("replan", "baseline_changed", repository_id, str(target), mapped_branch, baseline_sha)
                top_result = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--show-toplevel"), process_policy)
                branch_result = _invoke_git(git, target, ("symbolic-ref", "--short", "HEAD"), process_policy)
                common_worktree = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--git-common-dir"), process_policy)
                head_result = _invoke_git(git, target, ("rev-parse", "HEAD"), process_policy)
                status_result = _invoke_git(git, target, ("status", "--porcelain", "--untracked-files=all"), process_policy)
                top = _git_output(top_result)
                branch = _git_output(branch_result)
                worktree_common = _git_output(common_worktree)
                head = _git_output(head_result)
                status_text = _git_output(status_result)
                if None in (top, branch, worktree_common, head, status_text):
                    return WorktreeResult("blocked", "worktree_validation_failed", repository_id, str(target))
                if Path(top).resolve(strict=True) != target or Path(worktree_common).resolve(strict=True) != common_dir:
                    return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target))
                if branch != mapped_branch:
                    return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target))
                if status_text:
                    return WorktreeResult("blocked", "dirty_worktree", repository_id, str(target), branch, head)
                if head != baseline_sha or existing_mapping.get("baseline_sha") != baseline_sha:
                    return WorktreeResult("replan", "baseline_changed", repository_id, str(target), branch, baseline_sha)
                return WorktreeResult("reused", "valid_mapping_reused", repository_id, str(target), branch, baseline_sha)

            if existing_mapping is not None:
                return WorktreeResult("denied", "mapped_target_missing", repository_id, str(target))
            current_result = _invoke_git(
                git, repository, ("symbolic-ref", "--short", "HEAD"), process_policy
            )
            current_branch = _git_output(current_result)
            if current_branch is None:
                return WorktreeResult("blocked", "current_branch_unavailable", repository_id)
            plan = plan_branch_allocation(
                workspace_id=workspace_id,
                workspace_type=workspace_type,
                backlog_id=backlog_id,
                baseline_sha=baseline_sha,
                repository_id=repository_id,
                current_repository_id=repository_id,
                current_branch=current_branch,
            )
            if plan.status != "planned":
                return WorktreeResult(plan.status, (plan.error or {}).get("code", plan.status), repository_id, str(target), plan.branch, plan.baseline_sha)
            add_result = _invoke_git(
                git,
                repository,
                ("worktree", "add", "--quiet", "-b", plan.branch or "", str(target), baseline_sha),
                process_policy,
            )
            if add_result.status != "succeeded" or add_result.exit_code != 0:
                if add_result.reason_code == "policy_denied":
                    return WorktreeResult("blocked", "process_permission_denied", repository_id, str(target), plan.branch, baseline_sha)
                return WorktreeResult("blocked", "worktree_creation_failed", repository_id, str(target), plan.branch, baseline_sha)
            top_result = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--show-toplevel"), process_policy)
            branch_result = _invoke_git(git, target, ("symbolic-ref", "--short", "HEAD"), process_policy)
            common_worktree = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--git-common-dir"), process_policy)
            head_result = _invoke_git(git, target, ("rev-parse", "HEAD"), process_policy)
            status_result = _invoke_git(git, target, ("status", "--porcelain", "--untracked-files=all"), process_policy)
            top = _git_output(top_result)
            branch = _git_output(branch_result)
            worktree_common = _git_output(common_worktree)
            head = _git_output(head_result)
            status_text = _git_output(status_result)
            if None in (top, branch, worktree_common, head, status_text):
                return WorktreeResult("blocked", "created_worktree_validation_failed", repository_id, str(target), plan.branch, baseline_sha)
            if (Path(top).resolve(strict=True) != target or Path(worktree_common).resolve(strict=True) != common_dir
                    or branch != plan.branch or head != baseline_sha or status_text):
                return WorktreeResult("blocked", "created_worktree_validation_failed", repository_id, str(target), plan.branch, baseline_sha)
            return WorktreeResult("created", "isolated_worktree_created", repository_id, str(target), branch, head)
    except (OSError, RuntimeError, ValueError):
        return WorktreeResult("blocked", "worktree_operation_failed")


def remove_worktree_if_safe(
    *,
    workspace_id: str,
    workspace_type: str,
    backlog_id: str,
    repository_path: str | os.PathLike[str],
    approved_worktree_root: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    integration_sha: str,
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    existing_mapping: Mapping[str, Any] | None,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None,
    active_execution_check: Callable[[str, Path], bool] | None,
) -> WorktreeResult:
    """Remove only an exact, clean, inactive worktree whose HEAD is integrated.

    The removal command never uses ``--force``. Git identity, branch, and clean
    state are rechecked under the worktree lock immediately before removal.
    """
    if any(not isinstance(value, str) or not value.strip() for value in (workspace_id, workspace_type, backlog_id)):
        return WorktreeResult("rejected", "invalid_identity")
    if (not isinstance(integration_sha, str) or not _SHA.fullmatch(integration_sha)
            or not isinstance(existing_mapping, Mapping)):
        return WorktreeResult("rejected", "invalid_cleanup_mapping")
    root = _canonical_root(approved_worktree_root)
    target = _target_under_root(root, target_path) if root is not None else None
    repository = _canonical_root(repository_path)
    if root is None or target is None or repository is None or not target.is_dir():
        return WorktreeResult("denied", "invalid_cleanup_target")
    if not isinstance(git_executable, (str, os.PathLike)):
        return WorktreeResult("denied", "invalid_git_executable")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return WorktreeResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return WorktreeResult("denied", "invalid_git_executable")
    if not isinstance(process_policy, ProcessPolicy) or not callable(permission_check) or not callable(active_execution_check):
        return WorktreeResult("denied", "required_cleanup_check_missing")
    expected_branch = f"rig/{_slug(workspace_id)}/{_slug(workspace_type)}/{_slug(backlog_id)}"
    mapped_branch = existing_mapping.get("branch")
    if not valid_git_ref(mapped_branch) or mapped_branch != expected_branch:
        return WorktreeResult("denied", "unrelated_worktree")
    try:
        active = active_execution_check(workspace_id, target)
    except Exception:
        return WorktreeResult("denied", "execution_state_unavailable")
    if not isinstance(active, bool):
        return WorktreeResult("denied", "execution_state_unavailable")
    if active:
        return WorktreeResult("blocked", "execution_active")

    for permission, resource, operation in (
        ("git.worktree", target, "remove_worktree"),
        ("git.read", repository, "verify_integration"),
        ("git.branch", f"refs/heads/{mapped_branch}", "inspect_branch"),
    ):
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        if not isinstance(decision, PermissionDecision) or not decision.allowed:
            return WorktreeResult("denied", "permission_denied")

    identity = {
        "workspace_id": workspace_id,
        "workspace_type": workspace_type,
        "backlog_id": backlog_id,
        "target_path": str(target),
    }
    if any(existing_mapping.get(key) != value for key, value in identity.items()):
        return WorktreeResult("denied", "unrelated_worktree")
    try:
        with _worktree_lock(root):
            common_result = _invoke_git(git, repository, ("rev-parse", "--path-format=absolute", "--git-common-dir"), process_policy)
            common_text = _git_output(common_result)
            if common_text is None:
                return WorktreeResult("blocked", "process_permission_denied" if common_result.reason_code == "policy_denied" else "git_metadata_unavailable")
            common_dir = Path(common_text).resolve(strict=True)
            repository_id = str(common_dir)
            if existing_mapping.get("repository_id") != repository_id:
                return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target))
            top_result = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--show-toplevel"), process_policy)
            worktree_common = _invoke_git(git, target, ("rev-parse", "--path-format=absolute", "--git-common-dir"), process_policy)
            branch_result = _invoke_git(git, target, ("symbolic-ref", "--short", "HEAD"), process_policy)
            head_result = _invoke_git(git, target, ("rev-parse", "HEAD"), process_policy)
            status_result = _invoke_git(git, target, ("status", "--porcelain", "--untracked-files=all"), process_policy)
            top = _git_output(top_result)
            worktree_common_text = _git_output(worktree_common)
            branch = _git_output(branch_result)
            head = _git_output(head_result)
            status_text = _git_output(status_result)
            if None in (top, worktree_common_text, branch, head, status_text):
                return WorktreeResult("blocked", "worktree_validation_failed", repository_id, str(target))
            if (Path(top).resolve(strict=True) != target
                    or Path(worktree_common_text).resolve(strict=True) != common_dir
                    or branch != mapped_branch):
                return WorktreeResult("denied", "unrelated_worktree", repository_id, str(target), branch)
            if status_text:
                return WorktreeResult("blocked", "dirty_worktree", repository_id, str(target), branch, head)
            if not isinstance(existing_mapping.get("baseline_sha"), str) or not _SHA.fullmatch(existing_mapping["baseline_sha"]):
                return WorktreeResult("denied", "invalid_cleanup_mapping", repository_id, str(target), branch)
            integration_result = _invoke_git(
                git, repository, ("merge-base", "--is-ancestor", head, integration_sha), process_policy
            )
            if integration_result.status != "succeeded" or integration_result.exit_code != 0:
                if integration_result.status == "failed" and integration_result.exit_code == 1:
                    return WorktreeResult("blocked", "worktree_not_integrated", repository_id, str(target), branch, head)
                return WorktreeResult("blocked", "integration_verification_failed", repository_id, str(target), branch, head)

            try:
                active = active_execution_check(workspace_id, target)
            except Exception:
                return WorktreeResult("denied", "execution_state_unavailable", repository_id, str(target), branch, head)
            if active is not False:
                return WorktreeResult("blocked" if active is True else "denied", "execution_active" if active is True else "execution_state_unavailable", repository_id, str(target), branch, head)
            try:
                decision = permission_check("git.worktree", target, "remove_worktree")
            except Exception:
                decision = None
            if not isinstance(decision, PermissionDecision) or not decision.allowed:
                return WorktreeResult("denied", "permission_denied", repository_id, str(target), branch, head)

            removal = _invoke_git(git, repository, ("worktree", "remove", str(target)), process_policy)
            if removal.status != "succeeded" or removal.exit_code != 0:
                if removal.reason_code == "policy_denied":
                    return WorktreeResult("blocked", "process_permission_denied", repository_id, str(target), branch, head)
                return WorktreeResult("blocked", "worktree_removal_failed", repository_id, str(target), branch, head)
            if target.exists():
                return WorktreeResult("blocked", "worktree_removal_unverified", repository_id, str(target), branch, head)
            return WorktreeResult("removed", "verified_integrated_worktree_removed", repository_id, str(target), branch, head)
    except (OSError, RuntimeError, ValueError):
        return WorktreeResult("blocked", "worktree_operation_failed")


def stage_scoped_changeset(
    *,
    repository_path: str | os.PathLike[str],
    expected_repository_id: str,
    expected_branch: str,
    allowed_paths: list[str] | tuple[str, ...],
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None,
) -> ChangesetResult:
    """Stage only explicit scoped paths and return a stable source inventory.

    Existing staged paths are inspected first and any path outside the supplied
    allow-list blocks the operation without changing the index. Git subprocesses
    retain the canonical executable, exact argv rules, and process.execute gate.
    """
    repository = _canonical_root(repository_path)
    if repository is None:
        return ChangesetResult("denied", "invalid_repository_path")
    if (not isinstance(expected_repository_id, str) or not expected_repository_id.strip()
            or not isinstance(expected_branch, str) or not valid_git_ref(expected_branch)
            or not isinstance(allowed_paths, (list, tuple)) or not allowed_paths
            or not isinstance(process_policy, ProcessPolicy) or not callable(permission_check)):
        return ChangesetResult("rejected", "invalid_changeset_request")
    if not isinstance(git_executable, (str, os.PathLike)):
        return ChangesetResult("denied", "invalid_git_executable")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return ChangesetResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return ChangesetResult("denied", "invalid_git_executable")

    canonical_paths: list[str] = []
    for value in allowed_paths:
        if (not isinstance(value, str) or not value or "\x00" in value):
            return ChangesetResult("denied", "invalid_changeset_path")
        relative = Path(value)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() in {"", "."}:
            return ChangesetResult("denied", "path_outside_scope")
        candidate = repository
        try:
            for part in relative.parts[:-1]:
                candidate = candidate / part
                if candidate.is_symlink():
                    return ChangesetResult("denied", "symlinked_changeset_path")
            parent = (repository / relative.parent).resolve(strict=True)
            parent.relative_to(repository)
            target = parent / relative.name
            if target.is_symlink():
                return ChangesetResult("denied", "symlinked_changeset_path")
            if target.exists() and not target.is_file():
                return ChangesetResult("denied", "non_file_changeset_path")
            canonical = target.relative_to(repository).as_posix()
        except (OSError, RuntimeError, ValueError):
            return ChangesetResult("denied", "path_outside_scope")
        canonical_paths.append(canonical)
    if len(set(canonical_paths)) != len(canonical_paths):
        return ChangesetResult("rejected", "duplicate_changeset_path")

    def check(permission: str, resource: str | Path, operation: str) -> bool:
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        return isinstance(decision, PermissionDecision) and decision.allowed

    if not check("git.read", repository, "inspect_changeset"):
        return ChangesetResult("denied", "permission_denied")

    def git_command(arguments: tuple[str, ...]) -> ProcessResult:
        return _invoke_git(git, repository, arguments, process_policy)

    common_result = git_command(("rev-parse", "--path-format=absolute", "--git-common-dir"))
    common_dir_text = _git_output(common_result)
    if common_dir_text is None:
        return ChangesetResult("blocked", "git_metadata_unavailable")
    try:
        repository_id = str(Path(common_dir_text).resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return ChangesetResult("blocked", "git_metadata_unavailable")
    if repository_id != expected_repository_id:
        return ChangesetResult("denied", "repository_scope_mismatch", repository_id)

    branch_result = git_command(("symbolic-ref", "--short", "HEAD"))
    branch = _git_output(branch_result)
    if branch is None:
        return ChangesetResult("blocked", "branch_unavailable", repository_id)
    if branch != expected_branch:
        return ChangesetResult("denied", "branch_scope_mismatch", repository_id, branch)

    cached_result = git_command(("diff", "--cached", "--name-only", "-z"))
    cached_text = _git_output(cached_result)
    if cached_text is None:
        return ChangesetResult("blocked", "staged_inventory_unavailable", repository_id, branch)
    cached_paths = tuple(sorted(path for path in cached_text.split("\x00") if path))
    allowed_set = set(canonical_paths)
    if any(path not in allowed_set for path in cached_paths):
        return ChangesetResult("blocked", "unrelated_staged_path", repository_id, branch, cached_paths)

    for relative in canonical_paths:
        target = repository / relative
        if not check("git.stage", target, "stage_path"):
            return ChangesetResult("denied", "permission_denied", repository_id, branch, cached_paths)
    stage_result = git_command(("add", "-A", "--", *canonical_paths))
    if stage_result.status != "succeeded" or stage_result.exit_code != 0:
        return ChangesetResult("blocked", "git_stage_failed", repository_id, branch, cached_paths)

    after_result = git_command(("diff", "--cached", "--name-only", "-z"))
    after_text = _git_output(after_result)
    if after_text is None:
        return ChangesetResult("blocked", "staged_inventory_unavailable", repository_id, branch)
    staged_paths = tuple(sorted(path for path in after_text.split("\x00") if path))
    if any(path not in allowed_set for path in staged_paths):
        return ChangesetResult("blocked", "unrelated_staged_path", repository_id, branch, staged_paths)
    if not staged_paths:
        return ChangesetResult("rejected", "empty_changeset", repository_id, branch)

    status_result = git_command(("status", "--porcelain=v1", "-z", "--untracked-files=all"))
    status_text = _git_output(status_result)
    if status_text is None:
        return ChangesetResult("blocked", "git_status_unavailable", repository_id, branch, staged_paths)
    for record in status_text.split("\x00"):
        if len(record) >= 4 and record[3:] in set(staged_paths) and record[1] != " ":
            return ChangesetResult("blocked", "staged_source_changed", repository_id, branch, staged_paths)

    tree_result = git_command(("write-tree",))
    staged_tree = _git_output(tree_result)
    if staged_tree is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", staged_tree):
        return ChangesetResult("blocked", "staged_tree_unavailable", repository_id, branch, staged_paths)
    fingerprint = source_fingerprint(repository, paths=staged_paths)
    return ChangesetResult("staged", "scoped_changeset_staged", repository_id, branch,
                           staged_paths, staged_tree, fingerprint)


def commit_scoped_changeset(
    *,
    repository_path: str | os.PathLike[str],
    expected_repository_id: str,
    expected_branch: str,
    allowed_paths: list[str] | tuple[str, ...],
    expected_staged_tree: str,
    backlog_id: str,
    evidence_refs: list[str] | tuple[str, ...],
    author_name: str,
    author_email: str,
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None,
) -> CommitResult:
    """Commit one pre-staged allow-listed tree with local identity and refs.

    This function never stages, pushes, changes global identity, or commits an
    empty tree. It rejects unknown staged paths and repositories with configured
    or executable hooks, so only the exact trusted Git command is run.
    """
    repository = _canonical_root(repository_path)
    if repository is None:
        return CommitResult("denied", "invalid_repository_path")
    if (not isinstance(author_name, str) or not author_name.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in author_name)):
        return CommitResult("blocked", "commit_identity_missing")
    if not isinstance(author_email, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+", author_email):
        return CommitResult("blocked", "commit_identity_missing")
    if not re.fullmatch(r"RIG-[0-9]+(?:\.[0-9]+)*", backlog_id or ""):
        return CommitResult("rejected", "invalid_backlog_identity")
    if (not isinstance(expected_repository_id, str) or not expected_repository_id.strip()
            or not isinstance(expected_branch, str) or not valid_git_ref(expected_branch)
            or not isinstance(allowed_paths, (list, tuple)) or not allowed_paths
            or not isinstance(evidence_refs, (list, tuple)) or not evidence_refs
            or not isinstance(expected_staged_tree, str)
            or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected_staged_tree)
            or not isinstance(process_policy, ProcessPolicy) or not callable(permission_check)):
        return CommitResult("rejected", "invalid_commit_request")
    paths: list[str] = []
    for value in allowed_paths:
        if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts or "\x00" in value:
            return CommitResult("denied", "invalid_changeset_path")
        paths.append(Path(value).as_posix())
    if len(set(paths)) != len(paths):
        return CommitResult("rejected", "duplicate_changeset_path")
    refs: list[str] = []
    for value in evidence_refs:
        if (not isinstance(value, str) or not value or not value.startswith("rig-build/")
                or Path(value).is_absolute() or ".." in Path(value).parts
                or not re.fullmatch(r"[A-Za-z0-9._/-]+", value)):
            return CommitResult("rejected", "invalid_evidence_reference")
        refs.append(Path(value).as_posix())
    refs = sorted(set(refs))
    if not isinstance(git_executable, (str, os.PathLike)):
        return CommitResult("denied", "invalid_git_executable")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return CommitResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return CommitResult("denied", "invalid_git_executable")

    def check(permission: str, resource: str | Path, operation: str) -> bool:
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        return isinstance(decision, PermissionDecision) and decision.allowed

    if not check("git.read", repository, "inspect_commit"):
        return CommitResult("denied", "permission_denied", evidence_refs=tuple(refs))
    if not check("git.commit", repository, "commit_changeset"):
        return CommitResult("denied", "permission_denied", evidence_refs=tuple(refs))

    def invoke(arguments: tuple[str, ...], *, env: Mapping[str, str] | None = None) -> ProcessResult:
        request_env = {"TMPDIR": "/tmp"}
        if env:
            request_env.update(env)
        return run_process(
            {"argv": [str(git), "-C", str(repository), *arguments], "cwd": str(repository),
             "env": request_env, "timeout_seconds": 60, "max_output_bytes": 65536},
            policy=process_policy,
        )

    common_result = invoke(("rev-parse", "--path-format=absolute", "--git-common-dir"))
    common_text = _git_output(common_result)
    if common_text is None:
        return CommitResult("blocked", "git_metadata_unavailable", evidence_refs=tuple(refs))
    try:
        repository_id = str(Path(common_text).resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return CommitResult("blocked", "git_metadata_unavailable", evidence_refs=tuple(refs))
    if repository_id != expected_repository_id:
        return CommitResult("denied", "repository_scope_mismatch", evidence_refs=tuple(refs))
    branch_result = invoke(("symbolic-ref", "--short", "HEAD"))
    branch = _git_output(branch_result)
    if branch is None:
        return CommitResult("blocked", "branch_unavailable", evidence_refs=tuple(refs))
    if branch != expected_branch:
        return CommitResult("denied", "branch_scope_mismatch", evidence_refs=tuple(refs))

    cached_result = invoke(("diff", "--cached", "--name-only", "-z"))
    cached_text = _git_output(cached_result)
    if cached_text is None:
        return CommitResult("blocked", "staged_inventory_unavailable", evidence_refs=tuple(refs))
    staged_paths = tuple(sorted(path for path in cached_text.split("\x00") if path))
    if not staged_paths:
        return CommitResult("rejected", "empty_changeset", evidence_refs=tuple(refs))
    if any(path not in set(paths) for path in staged_paths):
        return CommitResult("blocked", "unrelated_staged_path", staged_paths=staged_paths,
                            evidence_refs=tuple(refs))
    tree_result = invoke(("write-tree",))
    staged_tree = _git_output(tree_result)
    if staged_tree is None or staged_tree != expected_staged_tree:
        return CommitResult("blocked", "staged_changeset_changed", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))

    hooks_config = invoke(("config", "--local", "--get", "core.hooksPath"))
    if hooks_config.status == "succeeded":
        return CommitResult("blocked", "configured_git_hooks", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    if hooks_config.exit_code not in {1, 0}:
        return CommitResult("blocked", "git_config_unavailable", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    signing_config = invoke(("config", "--local", "--get", "commit.gpgSign"))
    if signing_config.status == "succeeded" and signing_config.output.strip().lower() == "true":
        return CommitResult("blocked", "configured_commit_signing", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    if signing_config.exit_code not in {1, 0}:
        return CommitResult("blocked", "git_config_unavailable", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    hooks_dir = Path(repository_id) / "hooks"
    try:
        if hooks_dir.is_dir() and any(
            path.is_file() and os.access(path, os.X_OK) and not path.name.endswith(".sample")
            for path in hooks_dir.iterdir()
        ):
            return CommitResult("blocked", "executable_git_hooks_present", staged_paths=staged_paths,
                                staged_tree=staged_tree, evidence_refs=tuple(refs))
    except OSError:
        return CommitResult("blocked", "git_hooks_unavailable", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))

    message = f"{backlog_id}: implementation update\n\nEvidence: " + ", ".join(refs)
    identity_env = {
        "GIT_AUTHOR_NAME": author_name.strip(), "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": author_name.strip(), "GIT_COMMITTER_EMAIL": author_email,
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    # The process runner has no stdin forwarding; use an exact, immutable -m
    # argument rather than a shell or user-supplied command string.
    commit = invoke(("commit", "-m", message), env=identity_env)
    if commit.status != "succeeded" or commit.exit_code != 0:
        return CommitResult("blocked", "git_commit_failed", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    head_result = invoke(("rev-parse", "HEAD"))
    commit_sha = _git_output(head_result)
    if commit_sha is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit_sha):
        return CommitResult("blocked", "commit_sha_unavailable", staged_paths=staged_paths,
                            staged_tree=staged_tree, evidence_refs=tuple(refs))
    committed_tree = invoke(("rev-parse", "HEAD^{tree}"))
    committed_tree_sha = _git_output(committed_tree)
    if committed_tree_sha != expected_staged_tree:
        return CommitResult("blocked", "commit_tree_mismatch", commit_sha, staged_tree,
                            staged_paths, tuple(refs))
    return CommitResult("committed", "scoped_commit_created", commit_sha, staged_tree,
                        staged_paths, tuple(refs))


def inspect_candidate_merge(
    *,
    repository_path: str | os.PathLike[str],
    approved_worktree_root: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    expected_repository_id: str,
    expected_target_branch: str,
    expected_target_sha: str,
    source_sha: str,
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None,
) -> MergeResult:
    """Probe a pinned source merge in one clean isolated candidate and restore it.

    No merge commit is created. A dirty target is rejected before any merge
    command. If a merge is started, abort is attempted only when MERGE_HEAD
    names the exact source SHA started by this call; the original HEAD and
    clean state are verified before reporting restoration.
    """
    repository = _canonical_root(repository_path)
    worktree_root = _canonical_root(approved_worktree_root)
    target = _target_under_root(worktree_root, target_path) if worktree_root is not None else None
    if (repository is None or worktree_root is None or target is None or not target.is_dir()
            or target == repository or not target.is_relative_to(worktree_root)):
        return MergeResult("denied", "invalid_candidate_target")
    if (not isinstance(expected_repository_id, str) or not expected_repository_id.strip()
            or not valid_git_ref(expected_target_branch)
            or not isinstance(expected_target_sha, str) or not _SHA.fullmatch(expected_target_sha)
            or not isinstance(source_sha, str) or not _SHA.fullmatch(source_sha)
            or not isinstance(process_policy, ProcessPolicy) or not callable(permission_check)):
        return MergeResult("rejected", "invalid_merge_request")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return MergeResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return MergeResult("denied", "invalid_git_executable")

    def permitted(permission: str, resource: str | Path, operation: str) -> bool:
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        return isinstance(decision, PermissionDecision) and decision.allowed

    if not permitted("git.read", repository, "inspect_candidate_merge"):
        return MergeResult("denied", "permission_denied")
    if not permitted("git.merge", target, "inspect_candidate_merge"):
        return MergeResult("denied", "permission_denied")

    def invoke(cwd: Path, args: tuple[str, ...], *, env: Mapping[str, str] | None = None) -> ProcessResult:
        return _invoke_git(git, cwd, args, process_policy, env=env)

    try:
        common_text = _git_output(invoke(repository, ("rev-parse", "--path-format=absolute", "--git-common-dir")))
        target_common_text = _git_output(invoke(target, ("rev-parse", "--path-format=absolute", "--git-common-dir")))
        top_text = _git_output(invoke(target, ("rev-parse", "--path-format=absolute", "--show-toplevel")))
        branch = _git_output(invoke(target, ("symbolic-ref", "--short", "HEAD")))
        target_sha = _git_output(invoke(target, ("rev-parse", "HEAD")))
        target_status = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
        if None in (common_text, target_common_text, top_text, branch, target_sha, target_status):
            return MergeResult("blocked", "candidate_metadata_unavailable")
        common = Path(common_text).resolve(strict=True)
        if (str(common) != expected_repository_id
                or Path(target_common_text).resolve(strict=True) != common
                or Path(top_text).resolve(strict=True) != target):
            return MergeResult("denied", "repository_scope_mismatch")
        if branch != expected_target_branch or target_sha != expected_target_sha:
            return MergeResult("denied", "target_identity_mismatch", str(common), str(target), branch,
                               target_sha, source_sha)
        if target_status:
            return MergeResult("blocked", "dirty_target", str(common), str(target), branch,
                               target_sha, source_sha)
        source_check = invoke(repository, ("cat-file", "-e", f"{source_sha}^{{commit}}"))
        if source_check.status != "succeeded" or source_check.exit_code != 0:
            return MergeResult("rejected", "source_commit_unavailable", str(common), str(target),
                               branch, target_sha, source_sha)

        merge = invoke(
            target, ("merge", "--no-commit", "--no-ff", source_sha),
            env={"GIT_AUTHOR_NAME": "Automation Rig Merge Probe",
                 "GIT_AUTHOR_EMAIL": "merge-probe@invalid.example",
                 "GIT_COMMITTER_NAME": "Automation Rig Merge Probe",
                 "GIT_COMMITTER_EMAIL": "merge-probe@invalid.example",
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )
        merge_head_result = invoke(target, ("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
        merge_head_value = _git_output(merge_head_result)
        if merge_head_value is None:
            return MergeResult("blocked", "merge_metadata_unavailable", str(common), str(target),
                               branch, target_sha, source_sha)
        merge_head = Path(merge_head_value)
        if merge_head.is_symlink():
            return MergeResult("denied", "invalid_candidate_metadata", str(common), str(target),
                               branch, target_sha, source_sha)
        started_here = False
        if merge_head.is_file():
            try:
                started_here = merge_head.read_text().strip() == source_sha
            except OSError:
                started_here = False
        if not started_here:
            status_text = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
            if merge.status == "succeeded" and merge.exit_code == 0 and not status_text:
                return MergeResult("clean", "no_conflict", str(common), str(target), branch,
                                   target_sha, source_sha, (), True)
            return MergeResult("blocked", "merge_state_not_recorded" if not merge_head.exists() else "merge_state_not_owned", str(common), str(target),
                               branch, target_sha, source_sha)

        unmerged_result = invoke(target, ("diff", "--name-only", "--diff-filter=U", "-z"))
        unmerged_output = _git_output(unmerged_result)
        conflict_paths = tuple(sorted({path for path in (unmerged_output or "").split("\x00") if path})) if unmerged_output is not None else ()
        abort = invoke(target, ("merge", "--abort"))
        restored_head = _git_output(invoke(target, ("rev-parse", "HEAD")))
        restored_status = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
        restored = (abort.status == "succeeded" and abort.exit_code == 0
                    and restored_head == expected_target_sha and restored_status == "")
        if not restored:
            return MergeResult("blocked", "merge_abort_unverified", str(common), str(target), branch,
                               target_sha, source_sha, conflict_paths, False)
        if conflict_paths:
            return MergeResult("conflict", "merge_conflict", str(common), str(target), branch,
                               target_sha, source_sha, conflict_paths, True)
        if merge.status == "succeeded" and merge.exit_code == 0:
            return MergeResult("clean", "no_conflict_after_probe", str(common), str(target), branch,
                               target_sha, source_sha, (), True)
        return MergeResult("blocked", "merge_failed_aborted", str(common), str(target), branch,
                           target_sha, source_sha, (), True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return MergeResult("blocked", "candidate_merge_failed")


def integrate_candidate_merge(
    *,
    repository_path: str | os.PathLike[str],
    approved_worktree_root: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    expected_repository_id: str,
    expected_target_branch: str,
    expected_target_sha: str,
    source_sha: str,
    git_executable: str | os.PathLike[str],
    process_policy: ProcessPolicy,
    permission_check: Callable[[str, str | Path, str], PermissionDecision] | None,
    gate_evidence_check: Callable[[str, str], bool] | None,
) -> CandidateIntegrationResult:
    """Merge a pinned source into an authorised isolated candidate.

    The gate callback must establish passing, independent pre-merge evidence
    for the exact source and target SHAs. The target is locked and all identity
    checks are repeated under that lock. A successful merge is deliberately
    reported as pending postcheck; this function never promotes a candidate.
    """
    repository = _canonical_root(repository_path)
    worktree_root = _canonical_root(approved_worktree_root)
    target = _target_under_root(worktree_root, target_path) if worktree_root is not None else None
    if (repository is None or worktree_root is None or target is None or not target.is_dir()
            or target == repository or not target.is_relative_to(worktree_root)):
        return CandidateIntegrationResult("denied", "invalid_candidate_target")
    if (not isinstance(expected_repository_id, str) or not expected_repository_id.strip()
            or not valid_git_ref(expected_target_branch)
            or not isinstance(expected_target_sha, str) or not _SHA.fullmatch(expected_target_sha)
            or not isinstance(source_sha, str) or not _SHA.fullmatch(source_sha)
            or not isinstance(process_policy, ProcessPolicy)
            or not callable(permission_check) or not callable(gate_evidence_check)):
        return CandidateIntegrationResult("rejected", "invalid_candidate_merge_request")
    if _is_stable_branch(expected_target_branch):
        return CandidateIntegrationResult("denied", "stable_branch_protected")
    try:
        git = Path(git_executable).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return CandidateIntegrationResult("denied", "invalid_git_executable")
    except (OSError, RuntimeError, TypeError, ValueError):
        return CandidateIntegrationResult("denied", "invalid_git_executable")

    def permitted(permission: str, resource: str | Path, operation: str) -> bool:
        try:
            decision = permission_check(permission, resource, operation)
        except Exception:
            decision = None
        return isinstance(decision, PermissionDecision) and decision.allowed

    if not permitted("git.read", repository, "integrate_candidate"):
        return CandidateIntegrationResult("denied", "permission_denied")
    if not permitted("git.merge", target, "integrate_candidate"):
        return CandidateIntegrationResult("denied", "permission_denied")

    def invoke(cwd: Path, args: tuple[str, ...], *, env: Mapping[str, str] | None = None) -> ProcessResult:
        return _invoke_git(git, cwd, args, process_policy, env=env)

    try:
        with _worktree_lock(worktree_root):
            common_text = _git_output(invoke(repository, ("rev-parse", "--path-format=absolute", "--git-common-dir")))
            target_common_text = _git_output(invoke(target, ("rev-parse", "--path-format=absolute", "--git-common-dir")))
            top_text = _git_output(invoke(target, ("rev-parse", "--path-format=absolute", "--show-toplevel")))
            branch = _git_output(invoke(target, ("symbolic-ref", "--short", "HEAD")))
            target_sha = _git_output(invoke(target, ("rev-parse", "HEAD")))
            target_status = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
            if None in (common_text, target_common_text, top_text, branch, target_sha, target_status):
                return CandidateIntegrationResult("blocked", "candidate_metadata_unavailable")
            common = Path(common_text).resolve(strict=True)
            if (str(common) != expected_repository_id
                    or Path(target_common_text).resolve(strict=True) != common
                    or Path(top_text).resolve(strict=True) != target):
                return CandidateIntegrationResult("denied", "repository_scope_mismatch")
            if _is_stable_branch(branch):
                return CandidateIntegrationResult("denied", "stable_branch_protected", str(common), str(target), branch,
                                                  target_sha, source_sha)
            if branch != expected_target_branch or target_sha != expected_target_sha:
                return CandidateIntegrationResult("denied", "target_identity_mismatch", str(common), str(target),
                                                  branch, target_sha, source_sha)
            if target_status:
                return CandidateIntegrationResult("blocked", "dirty_target", str(common), str(target),
                                                  branch, target_sha, source_sha)
            source_check = invoke(repository, ("cat-file", "-e", f"{source_sha}^{{commit}}"))
            if source_check.status != "succeeded" or source_check.exit_code != 0:
                return CandidateIntegrationResult("rejected", "source_commit_unavailable", str(common),
                                                  str(target), branch, target_sha, source_sha)
            try:
                gate_passed = gate_evidence_check(source_sha, target_sha)
            except Exception:
                gate_passed = False
            if gate_passed is not True:
                return CandidateIntegrationResult("denied", "premerge_gate_not_current", str(common),
                                                  str(target), branch, target_sha, source_sha)

            merge = invoke(
                target,
                ("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                 "merge", "--no-verify", "--no-ff", "--no-edit", source_sha),
                env={"GIT_AUTHOR_NAME": "Automation Rig Integrator",
                     "GIT_AUTHOR_EMAIL": "rig-integrator@invalid.example",
                     "GIT_COMMITTER_NAME": "Automation Rig Integrator",
                     "GIT_COMMITTER_EMAIL": "rig-integrator@invalid.example",
                     "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
            )
            if merge.status != "succeeded" or merge.exit_code != 0:
                merge_head_text = _git_output(invoke(target, ("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD")))
                conflict_result = invoke(target, ("diff", "--name-only", "--diff-filter=U", "-z"))
                conflict_output = _git_output(conflict_result)
                paths = tuple(sorted({value for value in (conflict_output or "").split("\x00") if value}))
                merge_head = Path(merge_head_text) if merge_head_text else None
                owned = False
                if merge_head is not None and not merge_head.is_symlink() and merge_head.is_file():
                    owned = merge_head.read_text().strip() == source_sha
                if paths and owned:
                    abort = invoke(target, ("merge", "--abort"))
                    restored_head = _git_output(invoke(target, ("rev-parse", "HEAD")))
                    restored_status = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
                    if abort.status == "succeeded" and abort.exit_code == 0 and restored_head == target_sha and restored_status == "":
                        return CandidateIntegrationResult("not_verified", "merge_conflict", str(common), str(target),
                                                          branch, target_sha, source_sha, None, paths)
                return CandidateIntegrationResult("blocked", "candidate_merge_failed", str(common), str(target),
                                                  branch, target_sha, source_sha, None, paths)

            merge_sha = _git_output(invoke(target, ("rev-parse", "HEAD")))
            parent_text = _git_output(invoke(target, ("rev-list", "--parents", "-n", "1", "HEAD")))
            final_branch = _git_output(invoke(target, ("symbolic-ref", "--short", "HEAD")))
            final_status = _git_output(invoke(target, ("status", "--porcelain", "--untracked-files=all")))
            if (merge_sha is None or not _SHA.fullmatch(merge_sha) or parent_text is None
                    or final_branch != branch or final_status != ""):
                return CandidateIntegrationResult("blocked", "postmerge_state_unverified", str(common), str(target),
                                                  branch, target_sha, source_sha)
            parents = parent_text.split()[1:]
            if len(parents) != 2 or parents[0] != target_sha or parents[1] != source_sha:
                return CandidateIntegrationResult("blocked", "merge_commit_identity_mismatch", str(common),
                                                  str(target), branch, target_sha, source_sha, merge_sha)
            return CandidateIntegrationResult("pending_postcheck", "candidate_merge_pending_postcheck", str(common),
                                              str(target), branch, target_sha, source_sha, merge_sha)
    except (OSError, RuntimeError, TypeError, ValueError):
        return CandidateIntegrationResult("blocked", "candidate_merge_failed")


def _is_stable_branch(branch: object) -> bool:
    if not isinstance(branch, str):
        return False
    normalized = branch.casefold()
    return normalized in {"main", "master", "stable", "production"} or normalized.startswith(
        ("stable/", "release/", "production/")
    )


def valid_git_ref(ref: object) -> bool:
    """Apply Git's documented check-ref-format constraints without invoking Git."""
    if not isinstance(ref, str) or not ref or ref.startswith("-") or ref == "@":
        return False
    if ref.startswith("/") or ref.endswith("/") or ref.endswith(".") or "//" in ref or ".." in ref or "@{" in ref:
        return False
    if any(ord(char) < 32 or ord(char) == 127 or char in " ~^:?*[\\" for char in ref):
        return False
    return all(component and not component.startswith(".") and not component.endswith(".lock") for component in ref.split("/"))


def _slug(value: str) -> str:
    normalized = _SLUG.sub("-", value.strip().lower()).strip("-")
    return normalized or "item"


def plan_branch_allocation(
    *,
    workspace_id: str,
    workspace_type: str,
    backlog_id: str,
    baseline_sha: str,
    repository_id: str,
    current_repository_id: str,
    current_branch: str,
    existing_mapping: Mapping[str, Any] | None = None,
) -> BranchPlan:
    """Derive a branch plan, reusing an exact mapping and never changing Git state."""
    values = (workspace_id, workspace_type, backlog_id, repository_id, current_repository_id)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        return BranchPlan("rejected", None, None, "none", {"code": "invalid_identity"})
    if not isinstance(baseline_sha, str) or not _SHA.fullmatch(baseline_sha):
        return BranchPlan("rejected", None, None, "none", {"code": "invalid_baseline_sha"})
    if repository_id != current_repository_id:
        return BranchPlan("denied", None, baseline_sha, "none", {"code": "unrelated_worktree"})

    expected = f"rig/{_slug(workspace_id)}/{_slug(workspace_type)}/{_slug(backlog_id)}"
    if not valid_git_ref(expected):
        return BranchPlan("rejected", None, baseline_sha, "none", {"code": "invalid_branch_ref"})
    identity = {
        "workspace_id": workspace_id,
        "workspace_type": workspace_type,
        "backlog_id": backlog_id,
        "repository_id": repository_id,
    }
    if existing_mapping is not None:
        if not isinstance(existing_mapping, Mapping) or any(existing_mapping.get(key) != value for key, value in identity.items()):
            return BranchPlan("denied", None, baseline_sha, "none", {"code": "unrelated_worktree"})
        mapped_branch = existing_mapping.get("branch")
        mapped_baseline = existing_mapping.get("baseline_sha")
        if not valid_git_ref(mapped_branch) or current_branch != mapped_branch:
            return BranchPlan("denied", None, baseline_sha, "none", {"code": "unrelated_worktree"})
        if mapped_baseline != baseline_sha:
            return BranchPlan("replan", expected, baseline_sha, "replan", None)
        return BranchPlan("reused", mapped_branch, baseline_sha, "reuse", None)
    if not valid_git_ref(current_branch):
        return BranchPlan("rejected", None, baseline_sha, "none", {"code": "invalid_current_ref"})
    return BranchPlan("planned", expected, baseline_sha, "create", None)
