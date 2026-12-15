import os
from pathlib import Path
import shutil
import subprocess

import pytest

from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy
from engine.preflight import inspect_git_workspace

pytestmark = pytest.mark.integration


def _git_executable() -> Path:
    value = shutil.which("git")
    if value is None:
        pytest.skip("Git is unavailable in this test environment")
    return Path(value).resolve()


def _git_argv(workspace: Path) -> list[list[str]]:
    workspace = workspace.resolve(strict=True)
    prefix = ["-C", str(workspace)]
    return [
        [*prefix, "rev-parse", "--show-toplevel"],
        [*prefix, "rev-parse", "--absolute-git-dir"],
        [*prefix, "rev-parse", "--git-common-dir"],
        [*prefix, "worktree", "list", "--porcelain"],
    ]


def _policy(scope: Path, workspace: Path, git: Path, *, permission=None) -> ProcessPolicy:
    return ProcessPolicy(
        workspace_root=scope,
        allowed_cwd_roots=(scope,),
        executable_argv_allowlist={str(git): _git_argv(workspace)},
        allowed_environment_keys=frozenset(),
        permission_check=permission or (lambda _: PermissionDecision(True, "allowed")),
    )


def _create_linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    git = _git_executable()
    repository = tmp_path / "repository"
    linked = tmp_path / "linked"
    repository.mkdir()
    subprocess.run([str(git), "init", "--quiet", str(repository)], check=True, shell=False)
    (repository / "tracked.txt").write_text("preflight\n")
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "Rig Test", "GIT_AUTHOR_EMAIL": "rig-test@example.invalid", "GIT_COMMITTER_NAME": "Rig Test", "GIT_COMMITTER_EMAIL": "rig-test@example.invalid"})
    subprocess.run([str(git), "-C", str(repository), "add", "tracked.txt"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(repository), "commit", "--quiet", "-m", "initial"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(repository), "worktree", "add", "--quiet", "-b", "preflight-linked", str(linked)], check=True, shell=False, env=env)
    return git, linked


def test_valid_linked_worktree_is_identified_read_only(tmp_path):
    git, linked = _create_linked_worktree(tmp_path)

    result = inspect_git_workspace(linked, git, process_policy=_policy(tmp_path, linked, git))

    assert result.status == "identified"
    assert result.reason_code == "git_metadata_identified"
    assert result.repository_root == str(linked.resolve())
    assert result.current_worktree is True
    assert result.linked_worktree is True
    assert str(linked.resolve()) in result.worktree_paths
    assert result.write_capability == "unknown"


@pytest.mark.parametrize("repository_kind", ["bare", "nonrepo"])
def test_bare_or_nonrepository_is_reported_failed(tmp_path, repository_kind):
    git = _git_executable()
    workspace = tmp_path / repository_kind
    if repository_kind == "bare":
        subprocess.run([str(git), "init", "--quiet", "--bare", str(workspace)], check=True, shell=False)
    else:
        workspace.mkdir()

    result = inspect_git_workspace(workspace, git, process_policy=_policy(tmp_path, workspace, git))

    assert (result.status, result.reason_code) == ("failed", "git_metadata_unavailable")
    assert result.write_capability == "unknown"


def test_process_permission_denial_is_reported_blocked(tmp_path):
    git, linked = _create_linked_worktree(tmp_path)
    policy = _policy(
        tmp_path,
        linked,
        git,
        permission=lambda _: PermissionDecision(False, "explicit_deny"),
    )

    result = inspect_git_workspace(linked, git, process_policy=policy)

    assert (result.status, result.reason_code, result.detail) == (
        "blocked",
        "process_permission_denied",
        "policy_denied",
    )
    assert result.write_capability == "unknown"


def test_read_only_git_metadata_does_not_claim_write_capability(tmp_path):
    git, linked = _create_linked_worktree(tmp_path)

    result = inspect_git_workspace(linked, git, process_policy=_policy(tmp_path, linked, git))

    assert result.status == "identified"
    assert result.write_capability == "unknown"
