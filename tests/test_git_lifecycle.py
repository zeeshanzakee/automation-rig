from engine.git_lifecycle import plan_branch_allocation, valid_git_ref


SHA = "fa17d07142e09d106a5105ed5e7029df29bcfcd3"


def _mapping(**overrides):
    value = {
        "workspace_id": "RIG-0001",
        "workspace_type": "project",
        "backlog_id": "RIG-0014.1",
        "repository_id": "repo:automation-rig",
        "branch": "codex/rig-0001",
        "baseline_sha": SHA,
    }
    value.update(overrides)
    return value


def _plan(**overrides):
    values = {
        "workspace_id": "RIG-0001",
        "workspace_type": "project",
        "backlog_id": "RIG-0014.1",
        "baseline_sha": SHA,
        "repository_id": "repo:automation-rig",
        "current_repository_id": "repo:automation-rig",
        "current_branch": "codex/rig-0001",
    }
    values.update(overrides)
    return plan_branch_allocation(**values)


def test_rig_0001_existing_codex_branch_is_reused():
    result = _plan(existing_mapping=_mapping())

    assert result.status == "reused"
    assert result.branch == "codex/rig-0001"
    assert result.action == "reuse"


def test_invalid_ref_is_rejected():
    assert not valid_git_ref("bad branch")
    result = _plan(current_branch="bad branch")

    assert result.status == "rejected"
    assert result.error["code"] == "invalid_current_ref"


def test_changed_baseline_requires_replan():
    result = _plan(existing_mapping=_mapping(baseline_sha="0" * 40))

    assert result.status == "replan"
    assert result.branch == "rig/rig-0001/project/rig-0014-1"
    assert result.baseline_sha == SHA


def test_unrelated_worktree_is_denied():
    result = _plan(current_repository_id="repo:unrelated")

    assert result.status == "denied"
    assert result.error["code"] == "unrelated_worktree"


def test_new_branch_is_provider_independent_and_read_only():
    result = _plan(existing_mapping=None, current_branch="main")

    assert result.status == "planned"
    assert result.branch == "rig/rig-0001/project/rig-0014-1"
    assert result.action == "create"


# Integration coverage uses a throwaway repository and an exact Git argv allow-list.
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy
from engine.git_lifecycle import (commit_scoped_changeset, create_or_reuse_worktree,
                                 inspect_candidate_merge, integrate_candidate_merge, remove_worktree_if_safe,
                                 stage_scoped_changeset)


def _git_executable() -> Path:
    value = shutil.which("git")
    if value is None:
        pytest.skip("Git is unavailable in this test environment")
    return Path(value).resolve()


def _temporary_repository(tmp_path: Path) -> tuple[Path, Path, str]:
    git = _git_executable()
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run([str(git), "init", "--quiet", str(repository)], check=True, shell=False)
    (repository / "tracked.txt").write_text("worktree fixture\n")
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "Rig Test", "GIT_AUTHOR_EMAIL": "rig-test@example.invalid",
        "GIT_COMMITTER_NAME": "Rig Test", "GIT_COMMITTER_EMAIL": "rig-test@example.invalid",
    })
    subprocess.run([str(git), "-C", str(repository), "add", "tracked.txt"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(repository), "commit", "--quiet", "-m", "initial"], check=True, shell=False, env=env)
    baseline = subprocess.run(
        [str(git), "-C", str(repository), "rev-parse", "HEAD"],
        check=True, shell=False, capture_output=True, text=True,
    ).stdout.strip()
    return git, repository.resolve(), baseline


def _policy(tmp_path: Path, git: Path, repository: Path, target: Path, baseline: str, extra_rules=()) -> ProcessPolicy:
    prefix = lambda path: ["-C", str(path)]
    rules = [
        [*prefix(repository), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        [*prefix(repository), "symbolic-ref", "--short", "HEAD"],
        [*prefix(repository), "worktree", "add", "--quiet", "-b", "rig/rig-0006/project/rig-0006-1", str(target), baseline],
    ]
    for path in (repository, target):
        rules.extend([
            [*prefix(path), "rev-parse", "--path-format=absolute", "--show-toplevel"],
            [*prefix(path), "symbolic-ref", "--short", "HEAD"],
            [*prefix(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            [*prefix(path), "rev-parse", "HEAD"],
            [*prefix(path), "status", "--porcelain", "--untracked-files=all"],
        ])
    rules.extend(list(extra_rules))
    return ProcessPolicy(
        workspace_root=tmp_path.resolve(),
        allowed_cwd_roots=(tmp_path.resolve(),),
        executable_argv_allowlist={str(git): rules},
        allowed_environment_keys=frozenset({"TMPDIR"}),
        permission_check=lambda _: PermissionDecision(True, "allowed"),
    )


def _git_permissions(permission: str, resource: Path, operation: str) -> PermissionDecision:
    allowed = {
        "git.worktree": {"create_or_reuse", "remove_worktree"},
        "git.read": {"read_repository", "verify_integration"},
        "git.branch": {"create_branch", "inspect_branch"},
    }
    return PermissionDecision(permission in allowed and operation in allowed[permission], "allowed" if permission in allowed and operation in allowed[permission] else "explicit_deny")


def _stage_policy(tmp_path: Path, git: Path, repository: Path, allowed_paths: tuple[str, ...]) -> ProcessPolicy:
    prefix = ["-C", str(repository)]
    rules = [
        [*prefix, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        [*prefix, "symbolic-ref", "--short", "HEAD"],
        [*prefix, "diff", "--cached", "--name-only", "-z"],
        [*prefix, "add", "-A", "--", *allowed_paths],
        [*prefix, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        [*prefix, "write-tree"],
    ]
    return ProcessPolicy(
        workspace_root=tmp_path.resolve(),
        allowed_cwd_roots=(tmp_path.resolve(),),
        executable_argv_allowlist={str(git): rules},
        allowed_environment_keys=frozenset({"TMPDIR"}),
        permission_check=lambda _: PermissionDecision(True, "allowed"),
    )


def _stage_permissions(permission: str, resource: Path, operation: str) -> PermissionDecision:
    allowed = ((permission == "git.read" and operation == "inspect_changeset")
               or (permission == "git.stage" and operation == "stage_path"))
    return PermissionDecision(allowed, "allowed" if allowed else "explicit_deny")


def _commit_policy(tmp_path: Path, git: Path, repository: Path, commit_message: str) -> ProcessPolicy:
    prefix = ["-C", str(repository)]
    rules = [
        [*prefix, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        [*prefix, "symbolic-ref", "--short", "HEAD"],
        [*prefix, "diff", "--cached", "--name-only", "-z"],
        [*prefix, "write-tree"],
        [*prefix, "config", "--local", "--get", "core.hooksPath"],
        [*prefix, "config", "--local", "--get", "commit.gpgSign"],
        [*prefix, "commit", "-m", commit_message],
        [*prefix, "rev-parse", "HEAD"],
        [*prefix, "rev-parse", "HEAD^{tree}"],
    ]
    return ProcessPolicy(
        workspace_root=tmp_path.resolve(), allowed_cwd_roots=(tmp_path.resolve(),),
        executable_argv_allowlist={str(git): rules},
        allowed_environment_keys=frozenset({"TMPDIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                            "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                                            "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}),
        permission_check=lambda _: PermissionDecision(True, "allowed"),
    )


def _commit_permissions(permission: str, resource: Path, operation: str) -> PermissionDecision:
    allowed = ((permission == "git.read" and operation == "inspect_commit")
               or (permission == "git.commit" and operation == "commit_changeset"))
    return PermissionDecision(allowed, "allowed" if allowed else "explicit_deny")


def _commit_message(backlog_id="RIG-0016.2", refs=("rig-build/builds/RIG-0016/evidence/test.json",)):
    return f"{backlog_id}: implementation update\n\nEvidence: " + ", ".join(sorted(set(refs)))


def _create_worktree(tmp_path: Path):
    git, repository, baseline = _temporary_repository(tmp_path)
    target = tmp_path / "isolated" / "rig-0006-1"
    target.parent.mkdir()
    target = target.resolve()
    policy = _policy(tmp_path, git, repository, target, baseline)
    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        permission_check=_git_permissions,
    )
    return git, repository, target, baseline, policy, result


def test_temporary_repository_creation_isolated_and_uses_pinned_baseline(tmp_path):
    git, repository, target, baseline, _, result = _create_worktree(tmp_path)

    assert result.status == "created"
    assert result.reason_code == "isolated_worktree_created"
    assert target.is_dir()
    assert (target / ".git").is_file()
    assert result.baseline_sha == baseline
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True, shell=False, capture_output=True, text=True).stdout.strip() == baseline
    assert subprocess.run([str(git), "-C", str(repository), "branch", "--show-current"], check=True, shell=False, capture_output=True, text=True).stdout.strip() != result.branch


def test_valid_existing_mapped_worktree_is_reused(tmp_path):
    git, repository, target, baseline, policy, created = _create_worktree(tmp_path)
    mapping = {
        "workspace_id": "RIG-0006", "workspace_type": "project", "backlog_id": "RIG-0006.1",
        "repository_id": created.repository_id, "target_path": str(target),
        "branch": created.branch, "baseline_sha": baseline,
    }

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        existing_mapping=mapping,
        permission_check=lambda permission, resource, operation: PermissionDecision(
            permission != "git.branch", "allowed" if permission != "git.branch" else "explicit_deny"
        ),
    )

    assert result.status == "reused"
    assert result.reason_code == "valid_mapping_reused"


def test_dirty_mapped_worktree_is_blocked(tmp_path):
    git, repository, target, baseline, policy, created = _create_worktree(tmp_path)
    mapping = {
        "workspace_id": "RIG-0006", "workspace_type": "project", "backlog_id": "RIG-0006.1",
        "repository_id": created.repository_id, "target_path": str(target),
        "branch": created.branch, "baseline_sha": baseline,
    }
    (target / "tracked.txt").write_text("uncommitted\n")

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        existing_mapping=mapping, permission_check=_git_permissions,
    )

    assert result.status == "blocked"
    assert result.reason_code == "dirty_worktree"


def test_target_outside_approved_root_is_denied(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    target = tmp_path.parent / "outside-rig-worktree"
    policy = _policy(tmp_path, git, repository, tmp_path / "placeholder", baseline)

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        permission_check=_git_permissions,
    )

    assert result.status == "denied"
    assert result.reason_code == "target_outside_root_or_unsafe"


def test_missing_git_permission_denies_worktree_creation(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    target = tmp_path / "worktree"
    policy = _policy(tmp_path, git, repository, target, baseline)

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        permission_check=lambda *_: PermissionDecision(False, "explicit_deny"),
    )

    assert result.status == "denied"
    assert result.reason_code == "permission_denied"
    assert not target.exists()


def test_symlinked_target_escape_is_denied(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    outside = tmp_path.parent / "outside-target-root"
    outside.mkdir()
    alias = tmp_path / "linked-outside"
    alias.symlink_to(outside, target_is_directory=True)
    policy = _policy(tmp_path, git, repository, alias / "worktree", baseline)

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=alias / "worktree",
        baseline_sha=baseline, git_executable=git, process_policy=policy,
        permission_check=_git_permissions,
    )

    assert result.status == "denied"
    assert result.reason_code == "target_outside_root_or_unsafe"
    assert not (outside / "worktree").exists()


def test_process_permission_denial_blocks_git_invocation(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    target = (tmp_path / "worktree").resolve()
    policy = _policy(tmp_path, git, repository, target, baseline)
    denied_policy = ProcessPolicy(
        workspace_root=policy.workspace_root,
        allowed_cwd_roots=policy.allowed_cwd_roots,
        executable_argv_allowlist=policy.executable_argv_allowlist,
        allowed_environment_keys=policy.allowed_environment_keys,
        permission_check=lambda _: PermissionDecision(False, "explicit_deny"),
    )

    result = create_or_reuse_worktree(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        baseline_sha=baseline, git_executable=git, process_policy=denied_policy,
        permission_check=_git_permissions,
    )

    assert result.status == "blocked"
    assert result.reason_code == "process_permission_denied"
    assert not target.exists()


def test_unrelated_staged_file_blocks_scoped_changeset_without_changing_index(tmp_path):
    git, repository, _ = _temporary_repository(tmp_path)
    (repository / "tracked.txt").write_text("approved change\n")
    (repository / "unrelated.txt").write_text("unrelated change\n")
    subprocess.run([str(git), "-C", str(repository), "add", "--", "unrelated.txt"], check=True, shell=False)
    before = subprocess.run([str(git), "-C", str(repository), "diff", "--cached", "--name-only", "-z"],
                            check=True, shell=False, capture_output=True).stdout
    policy = _stage_policy(tmp_path, git, repository, ("tracked.txt",))
    result = stage_scoped_changeset(
        repository_path=repository,
        expected_repository_id=str(repository / ".git"),
        expected_branch=subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                                       check=True, shell=False, capture_output=True, text=True).stdout.strip(),
        allowed_paths=["tracked.txt"], git_executable=git, process_policy=policy,
        permission_check=_stage_permissions,
    )
    after = subprocess.run([str(git), "-C", str(repository), "diff", "--cached", "--name-only", "-z"],
                           check=True, shell=False, capture_output=True).stdout
    assert (result.status, result.reason_code) == ("blocked", "unrelated_staged_path")
    assert after == before


def test_only_approved_path_is_staged_and_fingerprinted(tmp_path):
    git, repository, _ = _temporary_repository(tmp_path)
    (repository / "tracked.txt").write_text("approved change\n")
    (repository / "untracked.txt").write_text("new approved source\n")
    paths = ("tracked.txt", "untracked.txt")
    policy = _stage_policy(tmp_path, git, repository, paths)
    branch = subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    result = stage_scoped_changeset(
        repository_path=repository,
        expected_repository_id=str(repository / ".git"), expected_branch=branch,
        allowed_paths=list(paths), git_executable=git, process_policy=policy,
        permission_check=_stage_permissions,
    )
    assert (result.status, result.reason_code) == ("staged", "scoped_changeset_staged")
    assert result.staged_paths == tuple(sorted(paths))
    assert result.staged_tree
    assert result.source_fingerprint["files"]["untracked.txt"]


def test_path_traversal_and_missing_stage_permission_are_denied(tmp_path):
    git, repository, _ = _temporary_repository(tmp_path)
    branch = subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    policy = _stage_policy(tmp_path, git, repository, ("tracked.txt",))
    common = {
        "repository_path": repository, "expected_repository_id": str(repository / ".git"),
        "expected_branch": branch, "git_executable": git, "process_policy": policy,
    }
    traversal = stage_scoped_changeset(**common, allowed_paths=["../outside"], permission_check=_stage_permissions)
    assert (traversal.status, traversal.reason_code) == ("denied", "path_outside_scope")
    denied = stage_scoped_changeset(
        **common, allowed_paths=["tracked.txt"],
        permission_check=lambda permission, _resource, _operation: PermissionDecision(
            permission == "git.read", "allowed" if permission == "git.read" else "explicit_deny"),
    )
    assert (denied.status, denied.reason_code) == ("denied", "permission_denied")


def test_empty_changeset_and_missing_identity_do_not_commit(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    branch = subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    message = _commit_message()
    policy = _commit_policy(tmp_path, git, repository, message)
    expected_tree = subprocess.run([str(git), "-C", str(repository), "write-tree"],
                                   check=True, shell=False, capture_output=True, text=True).stdout.strip()
    common = {
        "repository_path": repository, "expected_repository_id": str(repository / ".git"),
        "expected_branch": branch, "allowed_paths": ["tracked.txt"],
        "expected_staged_tree": expected_tree, "backlog_id": "RIG-0016.2",
        "evidence_refs": ["rig-build/builds/RIG-0016/evidence/test.json"],
        "git_executable": git, "process_policy": policy, "permission_check": _commit_permissions,
    }
    empty = commit_scoped_changeset(**common, author_name="Rig Test", author_email="rig@example.invalid")
    assert (empty.status, empty.reason_code) == ("rejected", "empty_changeset")
    missing = commit_scoped_changeset(**common, author_name="", author_email="rig@example.invalid")
    assert (missing.status, missing.reason_code) == ("blocked", "commit_identity_missing")
    head = subprocess.run([str(git), "-C", str(repository), "rev-parse", "HEAD"],
                          check=True, shell=False, capture_output=True, text=True).stdout.strip()
    assert head == baseline


def test_authorised_staged_tree_commits_only_scoped_files_and_preserves_user_change(tmp_path):
    git, repository, baseline = _temporary_repository(tmp_path)
    (repository / "tracked.txt").write_text("approved staged change\n")
    (repository / "unrelated.txt").write_text("user working change\n")
    subprocess.run([str(git), "-C", str(repository), "add", "--", "tracked.txt"], check=True, shell=False)
    expected_tree = subprocess.run([str(git), "-C", str(repository), "write-tree"],
                                   check=True, shell=False, capture_output=True, text=True).stdout.strip()
    refs = ["rig-build/builds/RIG-0016/evidence/implementation.json"]
    message = _commit_message(refs=tuple(refs))
    policy = _commit_policy(tmp_path, git, repository, message)
    branch = subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    result = commit_scoped_changeset(
        repository_path=repository, expected_repository_id=str(repository / ".git"),
        expected_branch=branch, allowed_paths=["tracked.txt"], expected_staged_tree=expected_tree,
        backlog_id="RIG-0016.2", evidence_refs=refs, author_name="Rig Test",
        author_email="rig@example.invalid", git_executable=git, process_policy=policy,
        permission_check=_commit_permissions,
    )
    assert (result.status, result.reason_code) == ("committed", "scoped_commit_created")
    assert result.commit_sha and result.commit_sha != baseline
    assert result.staged_tree == expected_tree
    assert result.staged_paths == ("tracked.txt",)
    assert result.evidence_refs == tuple(refs)
    assert (repository / "unrelated.txt").read_text() == "user working change\n"
    status = subprocess.run([str(git), "-C", str(repository), "status", "--porcelain"],
                            check=True, shell=False, capture_output=True, text=True).stdout
    assert "?? unrelated.txt" in status


def test_unrelated_staged_path_and_missing_commit_permission_are_denied(tmp_path):
    git, repository, _ = _temporary_repository(tmp_path)
    (repository / "unrelated.txt").write_text("user staged change\n")
    subprocess.run([str(git), "-C", str(repository), "add", "--", "unrelated.txt"], check=True, shell=False)
    branch = subprocess.run([str(git), "-C", str(repository), "symbolic-ref", "--short", "HEAD"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    expected_tree = subprocess.run([str(git), "-C", str(repository), "write-tree"],
                                   check=True, shell=False, capture_output=True, text=True).stdout.strip()
    message = _commit_message()
    policy = _commit_policy(tmp_path, git, repository, message)
    common = {
        "repository_path": repository, "expected_repository_id": str(repository / ".git"),
        "expected_branch": branch, "allowed_paths": ["tracked.txt"],
        "expected_staged_tree": expected_tree, "backlog_id": "RIG-0016.2",
        "evidence_refs": ["rig-build/builds/RIG-0016/evidence/test.json"],
        "author_name": "Rig Test", "author_email": "rig@example.invalid",
        "git_executable": git, "process_policy": policy,
    }
    blocked = commit_scoped_changeset(**common, permission_check=_commit_permissions)
    assert (blocked.status, blocked.reason_code) == ("blocked", "unrelated_staged_path")
    denied = commit_scoped_changeset(
        **common,
        permission_check=lambda permission, _resource, _operation: PermissionDecision(
            permission == "git.read", "allowed" if permission == "git.read" else "explicit_deny"),
    )
    assert (denied.status, denied.reason_code) == ("denied", "permission_denied")


def _cleanup_mapping(created, target: Path):
    return {
        "workspace_id": "RIG-0006", "workspace_type": "project", "backlog_id": "RIG-0006.1",
        "repository_id": created.repository_id, "target_path": str(target),
        "branch": created.branch, "baseline_sha": created.baseline_sha,
    }


def _commit_worktree_change(git: Path, target: Path) -> str:
    (target / "change.txt").write_text("integrated worktree change\n")
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "Rig Test", "GIT_AUTHOR_EMAIL": "rig-test@example.invalid",
        "GIT_COMMITTER_NAME": "Rig Test", "GIT_COMMITTER_EMAIL": "rig-test@example.invalid",
    })
    subprocess.run([str(git), "-C", str(target), "add", "change.txt"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(target), "commit", "--quiet", "-m", "worktree change"], check=True, shell=False, env=env)
    return subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True, shell=False, capture_output=True, text=True).stdout.strip()


def _cleanup(git, repository, target, baseline, integration_sha, policy, mapping, *, active=False, permission_check=_git_permissions):
    return remove_worktree_if_safe(
        workspace_id="RIG-0006", workspace_type="project", backlog_id="RIG-0006.1",
        repository_path=repository, approved_worktree_root=target.parents[1], target_path=target,
        integration_sha=integration_sha, git_executable=git, process_policy=policy,
        existing_mapping=mapping, permission_check=permission_check,
        active_execution_check=lambda _workspace, _target: active,
    )


def test_dirty_worktree_cleanup_is_refused(tmp_path):
    git, repository, target, baseline, policy, created = _create_worktree(tmp_path)
    mapping = _cleanup_mapping(created, target)
    (target / "tracked.txt").write_text("dirty\n")

    result = _cleanup(git, repository, target, baseline, baseline, policy, mapping)

    assert result.status == "blocked"
    assert result.reason_code == "dirty_worktree"
    assert target.is_dir()


def test_unmerged_worktree_cleanup_is_refused(tmp_path):
    git, repository, target, baseline, _, created = _create_worktree(tmp_path)
    head = _commit_worktree_change(git, target)
    mapping = _cleanup_mapping(created, target)
    branch = created.branch
    extra = [
        ["-C", str(repository), "merge-base", "--is-ancestor", head, baseline],
        ["-C", str(repository), "worktree", "remove", str(target)],
    ]
    policy = _policy(tmp_path, git, repository, target, baseline, extra)

    result = _cleanup(git, repository, target, baseline, baseline, policy, mapping)

    assert result.status == "blocked"
    assert result.reason_code == "worktree_not_integrated"
    assert target.is_dir()
    assert subprocess.run([str(git), "-C", str(repository), "branch", "--show-current"], check=True, shell=False, capture_output=True, text=True).stdout.strip() != branch


def test_active_execution_prevents_worktree_cleanup(tmp_path):
    git, repository, target, baseline, policy, created = _create_worktree(tmp_path)
    mapping = _cleanup_mapping(created, target)

    result = _cleanup(git, repository, target, baseline, baseline, policy, mapping, active=True)

    assert result.status == "blocked"
    assert result.reason_code == "execution_active"
    assert target.is_dir()


def test_missing_worktree_permission_prevents_cleanup(tmp_path):
    git, repository, target, baseline, policy, created = _create_worktree(tmp_path)
    mapping = _cleanup_mapping(created, target)

    result = _cleanup(
        git, repository, target, baseline, baseline, policy, mapping,
        permission_check=lambda *_: PermissionDecision(False, "explicit_deny"),
    )

    assert result.status == "denied"
    assert result.reason_code == "permission_denied"
    assert target.is_dir()


def test_clean_merged_temporary_worktree_is_removed_without_force(tmp_path):
    git, repository, target, baseline, _, created = _create_worktree(tmp_path)
    head = _commit_worktree_change(git, target)
    subprocess.run([str(git), "-C", str(repository), "merge", "--ff-only", "--quiet", created.branch], check=True, shell=False)
    integration_sha = subprocess.run([str(git), "-C", str(repository), "rev-parse", "HEAD"], check=True, shell=False, capture_output=True, text=True).stdout.strip()
    mapping = _cleanup_mapping(created, target)
    extra = [
        ["-C", str(repository), "merge-base", "--is-ancestor", head, integration_sha],
        ["-C", str(repository), "worktree", "remove", str(target)],
    ]
    policy = _policy(tmp_path, git, repository, target, baseline, extra)

    result = _cleanup(git, repository, target, baseline, integration_sha, policy, mapping)

    assert result.status == "removed"
    assert result.reason_code == "verified_integrated_worktree_removed"
    assert not target.exists()


def _commit_file(git: Path, directory: Path, filename: str, contents: str, message: str) -> str:
    (directory / filename).write_text(contents)
    env = dict(os.environ, GIT_AUTHOR_NAME="Rig Test", GIT_AUTHOR_EMAIL="rig-test@example.invalid",
               GIT_COMMITTER_NAME="Rig Test", GIT_COMMITTER_EMAIL="rig-test@example.invalid")
    subprocess.run([str(git), "-C", str(directory), "add", "--", filename], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(directory), "commit", "--quiet", "-m", message], check=True, shell=False, env=env)
    return subprocess.run([str(git), "-C", str(directory), "rev-parse", "HEAD"], check=True,
                          shell=False, capture_output=True, text=True).stdout.strip()


def _merge_probe(tmp_path: Path, *, dirty=False):
    git, repository, target, baseline, _, created = _create_worktree(tmp_path)
    source_sha = _commit_file(git, repository, "tracked.txt", "source version\n", "source change")
    target_sha = _commit_file(git, target, "tracked.txt", "candidate version\n", "candidate change")
    if dirty:
        (target / "dirty.txt").write_text("preserve me\n")
    prefix = lambda path: ["-C", str(path)]
    args = [
        (repository, ("rev-parse", "--path-format=absolute", "--git-common-dir")),
        (target, ("rev-parse", "--path-format=absolute", "--git-common-dir")),
        (target, ("rev-parse", "--path-format=absolute", "--show-toplevel")),
        (target, ("symbolic-ref", "--short", "HEAD")),
        (target, ("rev-parse", "HEAD")),
        (target, ("status", "--porcelain", "--untracked-files=all")),
        (repository, ("cat-file", "-e", f"{source_sha}^{{commit}}")),
        (target, ("merge", "--no-commit", "--no-ff", source_sha)),
        (target, ("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD")),
        (target, ("diff", "--name-only", "--diff-filter=U", "-z")),
        (target, ("merge", "--abort")),
    ]
    args.extend([
        (target, ("rev-parse", "HEAD")),
        (target, ("status", "--porcelain", "--untracked-files=all")),
    ])
    rules = [[*prefix(directory), *argv] for directory, argv in args]
    policy = ProcessPolicy(workspace_root=tmp_path.resolve(), allowed_cwd_roots=(tmp_path.resolve(),),
                           executable_argv_allowlist={str(git): rules},
                           allowed_environment_keys=frozenset({"TMPDIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                                              "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                                                              "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}),
                           permission_check=lambda _: PermissionDecision(True, "allowed"))
    return git, repository, target, created, baseline, target_sha, source_sha, policy


def _merge_permissions(permission, resource, operation):
    allowed = ((permission == "git.read" and operation == "inspect_candidate_merge")
               or (permission == "git.merge" and operation == "inspect_candidate_merge"))
    return PermissionDecision(allowed, "allowed" if allowed else "explicit_deny")


def test_candidate_merge_conflict_is_reported_and_original_candidate_restored(tmp_path):
    git, repository, target, created, _, target_sha, source_sha, policy = _merge_probe(tmp_path)
    result = inspect_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path / "isolated", target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_merge_permissions,
    )

    assert result.status == "conflict"
    assert result.reason_code == "merge_conflict"
    assert result.conflict_paths == ("tracked.txt",)
    assert result.restored is True
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True, shell=False,
                          capture_output=True, text=True).stdout.strip() == target_sha
    assert subprocess.run([str(git), "-C", str(target), "status", "--porcelain"], check=True, shell=False,
                          capture_output=True, text=True).stdout == ""


def test_dirty_candidate_merge_is_blocked_before_merge_command(tmp_path):
    from dataclasses import replace

    git, repository, target, created, _, target_sha, source_sha, policy = _merge_probe(tmp_path, dirty=True)
    requests = []
    policy = replace(policy, permission_check=lambda request: requests.append(request) or PermissionDecision(True, "allowed"))
    result = inspect_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path / "isolated", target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_merge_permissions,
    )

    assert result.status == "blocked"
    assert result.reason_code == "dirty_target"
    assert not any("merge" in request.get("argv", []) for request in requests)
    assert (target / "dirty.txt").read_text() == "preserve me\n"
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True, shell=False,
                          capture_output=True, text=True).stdout.strip() == target_sha


def test_missing_git_merge_permission_denies_before_process_execution(tmp_path):
    from dataclasses import replace

    git, repository, target, created, _, target_sha, source_sha, policy = _merge_probe(tmp_path)
    process_calls = []
    policy = replace(policy, permission_check=lambda request: process_calls.append(request) or PermissionDecision(True, "allowed"))
    result = inspect_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path / "isolated", target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy,
        permission_check=lambda permission, resource, operation: PermissionDecision(
            permission == "git.read", "allowed" if permission == "git.read" else "explicit_deny"
        ),
    )

    assert result.status == "denied"
    assert result.reason_code == "permission_denied"
    assert process_calls == []


def _integration_probe(tmp_path: Path, *, conflict=False):
    from dataclasses import replace

    git, repository, target, baseline, _, created = _create_worktree(tmp_path)
    if conflict:
        source_sha = _commit_file(git, repository, "tracked.txt", "source version\n", "source change")
        target_sha = _commit_file(git, target, "tracked.txt", "candidate version\n", "candidate change")
    else:
        source_sha = _commit_file(git, repository, "source-only.txt", "source version\n", "source change")
        target_sha = baseline
    prefix = lambda path: ["-C", str(path)]
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    rules = [
        [*prefix(repository), *common],
        [*prefix(target), *common],
        [*prefix(target), "rev-parse", "--path-format=absolute", "--show-toplevel"],
        [*prefix(target), "symbolic-ref", "--short", "HEAD"],
        [*prefix(target), "rev-parse", "HEAD"],
        [*prefix(target), "status", "--porcelain", "--untracked-files=all"],
        [*prefix(repository), "cat-file", "-e", f"{source_sha}^{{commit}}"],
        [*prefix(target), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
         "merge", "--no-verify", "--no-ff", "--no-edit", source_sha],
        [*prefix(target), "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"],
        [*prefix(target), "diff", "--name-only", "--diff-filter=U", "-z"],
        [*prefix(target), "merge", "--abort"],
        [*prefix(target), "rev-list", "--parents", "-n", "1", "HEAD"],
    ]
    policy = ProcessPolicy(
        workspace_root=tmp_path.resolve(), allowed_cwd_roots=(tmp_path.resolve(),),
        executable_argv_allowlist={str(git): rules},
        allowed_environment_keys=frozenset({"TMPDIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                            "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                                            "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}),
        permission_check=lambda _: PermissionDecision(True, "allowed"),
    )
    return git, repository, target, created, target_sha, source_sha, policy


def _integration_permissions(permission, resource, operation):
    allowed = ((permission == "git.read" and operation == "integrate_candidate")
               or (permission == "git.merge" and operation == "integrate_candidate"))
    return PermissionDecision(allowed, "allowed" if allowed else "explicit_deny")


def test_changed_candidate_target_is_denied_before_gate_evidence_or_merge(tmp_path):
    git, repository, target, created, target_sha, source_sha, policy = _integration_probe(tmp_path)
    gate_calls = []
    result = integrate_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha="0" * len(target_sha), source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_integration_permissions,
        gate_evidence_check=lambda source, target_head: gate_calls.append((source, target_head)) or True,
    )

    assert (result.status, result.reason_code) == ("denied", "target_identity_mismatch")
    assert gate_calls == []
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True,
                          shell=False, capture_output=True, text=True).stdout.strip() == target_sha


def test_stable_branch_is_denied_before_candidate_merge(tmp_path):
    git, repository, target, created, target_sha, source_sha, policy = _integration_probe(tmp_path)
    subprocess.run([str(git), "-C", str(target), "branch", "-m", "release/0.1.1"], check=True, shell=False)
    result = integrate_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch="release/0.1.1",
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_integration_permissions,
        gate_evidence_check=lambda _source, _target: True,
    )

    assert (result.status, result.reason_code) == ("denied", "stable_branch_protected")
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True,
                          shell=False, capture_output=True, text=True).stdout.strip() == target_sha


def test_authorised_candidate_merge_remains_pending_postcheck(tmp_path):
    git, repository, target, created, target_sha, source_sha, policy = _integration_probe(tmp_path)
    gate_calls = []
    result = integrate_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_integration_permissions,
        gate_evidence_check=lambda source, target_head: gate_calls.append((source, target_head)) or
            (source == source_sha and target_head == target_sha),
    )

    assert (result.status, result.reason_code) == ("pending_postcheck", "candidate_merge_pending_postcheck")
    assert result.merge_sha
    assert gate_calls == [(source_sha, target_sha)]
    assert (target / "source-only.txt").read_text() == "source version\n"
    assert subprocess.run([str(git), "-C", str(target), "status", "--porcelain"], check=True,
                          shell=False, capture_output=True, text=True).stdout == ""


def test_candidate_merge_conflict_is_not_verified_and_target_is_restored(tmp_path):
    git, repository, target, created, target_sha, source_sha, policy = _integration_probe(tmp_path, conflict=True)
    result = integrate_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy, permission_check=_integration_permissions,
        gate_evidence_check=lambda source, target_head: source == source_sha and target_head == target_sha,
    )

    assert (result.status, result.reason_code) == ("not_verified", "merge_conflict")
    assert result.conflict_paths == ("tracked.txt",)
    assert subprocess.run([str(git), "-C", str(target), "rev-parse", "HEAD"], check=True,
                          shell=False, capture_output=True, text=True).stdout.strip() == target_sha
    assert subprocess.run([str(git), "-C", str(target), "status", "--porcelain"], check=True,
                          shell=False, capture_output=True, text=True).stdout == ""


def test_candidate_merge_requires_exact_git_merge_permission(tmp_path):
    git, repository, target, created, target_sha, source_sha, policy = _integration_probe(tmp_path)
    from dataclasses import replace
    process_calls = []
    policy = replace(policy, permission_check=lambda request: process_calls.append(request) or
                     PermissionDecision(True, "allowed"))
    result = integrate_candidate_merge(
        repository_path=repository, approved_worktree_root=tmp_path, target_path=target,
        expected_repository_id=created.repository_id, expected_target_branch=created.branch,
        expected_target_sha=target_sha, source_sha=source_sha, git_executable=git,
        process_policy=policy,
        permission_check=lambda permission, _resource, _operation: PermissionDecision(
            permission == "git.read", "allowed" if permission == "git.read" else "explicit_deny"),
        gate_evidence_check=lambda _source, _target: True,
    )

    assert (result.status, result.reason_code) == ("denied", "permission_denied")
    assert process_calls == []
