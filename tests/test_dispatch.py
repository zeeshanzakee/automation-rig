import json
from copy import deepcopy
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import engine.dispatch as dispatch
from engine.permissions import PermissionDecision, evaluate_permission
from engine.registry import ROOT, validate_registry, validate_trusted_registration

TOOL_ID = "schema.validate"
SCHEMA_ID = "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"
VALID_PAYLOAD = {
    "schema_id": SCHEMA_ID,
    "data": {"resource_kind": "filesystem", "reversibility": "reversible"},
}


@pytest.fixture
def runtime_root(tmp_path, monkeypatch):
    for directory in ("contracts", "tools", "skills", "agents", "engine"):
        shutil.copytree(ROOT / directory, tmp_path / directory)
    vocabulary = tmp_path / "rig-build" / "architecture" / "permission-vocabulary.json"
    vocabulary.parent.mkdir(parents=True)
    shutil.copy(ROOT / "rig-build/architecture/permission-vocabulary.json", vocabulary)
    assert validate_registry(tmp_path) == []
    monkeypatch.setattr(dispatch, "ROOT", tmp_path)
    return tmp_path


def _invocation(payload=None, **updates):
    value = {
        "tool_id": TOOL_ID,
        "version": "1.0.0",
        "payload": VALID_PAYLOAD if payload is None else payload,
        "context": {},
    }
    value.update(updates)
    return value


def _set_tool_status(root, status):
    path = root / "tools/schema/manifests/validate.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def _allowed_permission(request):
    permission = request["permission"]
    scope = request["scope"]
    grant = {
        "grant_id": "dispatch-test-grant",
        "principal": "agent.test",
        "workflow": "workflow.test",
        "workspace": "workspace.test",
        "permission": permission,
        "effect": "allow",
        "scope": dict(scope),
        "provenance": "unit test fixture",
        "validity": {"expires_at": "2027-01-01T00:00:00Z"},
    }
    return evaluate_permission(
        principal="agent.test",
        workflow="workflow.test",
        workspace="workspace.test",
        permission=permission,
        scope=scope,
        grant_sets={"agent": [grant], "workflow": [grant], "workspace": [grant]},
        tool_registration=request["tool_registration"],
        now=datetime(2026, 12, 8, tzinfo=timezone.utc),
    )


def _assert_outcome_contract(result, root):
    contract = json.loads((root / "contracts/tool-invocation.v1.schema.json").read_text())
    schema = contract["$defs"]["outcome"]
    assert list(Draft202012Validator(schema).iter_errors(result)) == []


def test_planned_tool_is_not_called(runtime_root, monkeypatch):
    _set_tool_status(runtime_root, "planned")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(_invocation(), permission_check=_allowed_permission)

    assert result["status"] == "denied"
    assert result["error"]["code"] == "tool_not_active"
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_denied_permission_prevents_import_and_call(runtime_root, monkeypatch):
    _set_tool_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _invocation(),
        permission_check=lambda request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"] == [{
        "permission": "filesystem.read", "decision": "deny", "reason_code": "grant_missing"
    }]
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_invalid_input_prevents_import_and_permission_evaluation(runtime_root, monkeypatch):
    _set_tool_status(runtime_root, "active")
    imports = []
    checks = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _invocation(payload={"schema_id": SCHEMA_ID}),
        permission_check=lambda request: checks.append(request),
    )

    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_input"
    assert imports == []
    assert checks == []
    _assert_outcome_contract(result, runtime_root)


def test_invalid_output_is_reported_as_failed(runtime_root, monkeypatch):
    _set_tool_status(runtime_root, "active")
    calls = []

    def invalid_binding(payload, context):
        calls.append((payload, context))
        return {"unexpected": True}

    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: invalid_binding)
    result = dispatch.dispatch_tool(_invocation(), permission_check=_allowed_permission)

    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_output"
    assert calls == [(VALID_PAYLOAD, {})]
    _assert_outcome_contract(result, runtime_root)


def test_manifest_candidate_is_not_imported_when_entrypoint_is_untrusted(runtime_root, monkeypatch):
    _set_tool_status(runtime_root, "active")
    candidate_module = runtime_root / "attacker/module.py"
    candidate_module.parent.mkdir(parents=True)
    candidate_module.write_text("def run(payload, context):\n    raise AssertionError('untrusted candidate imported')\n")
    manifest_path = runtime_root / "tools/schema/manifests/validate.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["entrypoint"] = "attacker.module:run"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(_invocation(), permission_check=_allowed_permission)

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_valid_pure_binding_returns_success_and_output_evidence(runtime_root):
    _set_tool_status(runtime_root, "active")

    result = dispatch.dispatch_tool(_invocation(), permission_check=_allowed_permission)

    assert result["status"] == "success"
    assert result["result"] == {"valid": True, "issues": [], "error": None}
    assert result["evidence"]["binding"] == "tools.schema.validate:run"
    assert result["evidence"]["permission_decisions"][0]["decision"] == "allow"
    assert len(result["evidence"]["output_sha256"]) == 64
    _assert_outcome_contract(result, runtime_root)


def test_live_active_tool_without_matching_grants_is_denied(monkeypatch):
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _invocation(),
        permission_check=lambda request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][0]["reason_code"] == "grant_missing"
    assert imports == []


def test_live_active_tool_with_matching_scoped_grants_succeeds():
    result = dispatch.dispatch_tool(_invocation(), permission_check=_allowed_permission)

    assert result["status"] == "success"
    assert result["result"] == {"valid": True, "issues": [], "error": None}
    assert result["evidence"]["permission_decisions"][0] == {
        "permission": "filesystem.read", "decision": "allow", "reason_code": "allowed"
    }


def _worktree_invocation(workspace, repository, target, baseline):
    return {
        "tool_id": "git.worktree",
        "version": "1.0.0",
        "payload": {
            "workspace_id": "RIG-TEST", "workspace_type": "project", "backlog_id": "RIG-TEST.1",
            "workspace_root": str(workspace), "repository_path": str(repository),
            "worktree_root": str(workspace / "worktrees"),
            "target_path": str(target), "baseline_sha": baseline,
        },
        "context": {},
    }


def _worktree_repository(tmp_path):
    import os
    import subprocess

    git = shutil.which("git")
    assert git
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run([git, "init", "--quiet", str(repo)], check=True, shell=False)
    (repo / "tracked.txt").write_text("initial\n")
    env = dict(os.environ, GIT_AUTHOR_NAME="Rig Test", GIT_AUTHOR_EMAIL="rig@example.invalid", GIT_COMMITTER_NAME="Rig Test", GIT_COMMITTER_EMAIL="rig@example.invalid")
    subprocess.run([git, "-C", str(repo), "add", "tracked.txt"], check=True, shell=False, env=env)
    subprocess.run([git, "-C", str(repo), "commit", "--quiet", "-m", "initial"], check=True, shell=False, env=env)
    baseline = subprocess.run([git, "-C", str(repo), "rev-parse", "HEAD"], check=True, shell=False, capture_output=True, text=True).stdout.strip()
    return repo.resolve(), baseline


def test_git_worktree_binding_creates_scoped_candidate_and_preserves_dirty_source(runtime_root, tmp_path):
    import json

    repo, baseline = _worktree_repository(tmp_path)
    dirty = repo / "tracked.txt"
    dirty.write_text("unrelated local change\n")
    worktree_root = tmp_path / "worktrees"
    worktree_root.mkdir()
    target = worktree_root / "candidate"
    manifest_path = runtime_root / "tools/git/manifests/worktree.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate copy only
    manifest_path.write_text(json.dumps(manifest))

    result = dispatch.dispatch_tool(
        _worktree_invocation(tmp_path, repo, target, baseline),
        permission_check=_allowed_permission,
    )

    assert result["status"] == "success"
    assert result["result"]["status"] == "created"
    assert target.is_dir()
    assert dirty.read_text() == "unrelated local change\n"
    assert {item["permission"] for item in result["evidence"]["permission_decisions"]} == {
        "git.worktree", "git.read", "git.branch", "process.execute"
    }


def test_git_worktree_binding_rejects_repository_outside_workspace_before_grant(runtime_root, tmp_path):
    import json

    repo, baseline = _worktree_repository(tmp_path)
    other = tmp_path.parent / "outside-rig-worktree"
    other.mkdir()
    manifest_path = runtime_root / "tools/git/manifests/worktree.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate copy only
    manifest_path.write_text(json.dumps(manifest))
    payload = _worktree_invocation(tmp_path, repo, tmp_path / "worktrees/candidate", baseline)
    payload["payload"]["workspace_root"] = str(other)
    checks = []

    result = dispatch.dispatch_tool(payload, permission_check=lambda request: checks.append(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert checks == []


@pytest.mark.parametrize("denied_permission", ["git.read", "process.execute"])
def test_git_worktree_binding_missing_scoped_permission_denies_before_import(runtime_root, tmp_path, monkeypatch, denied_permission):
    import json

    repo, baseline = _worktree_repository(tmp_path)
    worktree_root = tmp_path / "worktrees"
    worktree_root.mkdir()
    target = worktree_root / "candidate"
    manifest_path = runtime_root / "tools/git/manifests/worktree.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate copy only
    manifest_path.write_text(json.dumps(manifest))
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    def permission_check(request):
        if request["permission"] == denied_permission:
            return PermissionDecision(False, "grant_missing")
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(
        _worktree_invocation(tmp_path, repo, target, baseline),
        permission_check=permission_check,
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][-1]["permission"] == denied_permission
    assert result["evidence"]["permission_decisions"][-1]["reason_code"] == "grant_missing"
    assert imports == []
    assert not target.exists()


def test_git_worktree_binding_requires_every_permission_and_stays_inactive(runtime_root):
    path = runtime_root / 'tools/git/manifests/worktree.json'
    manifest = json.loads(path.read_text())
    manifest["status"] = "planned"  # explicit inactive fixture
    path.write_text(json.dumps(manifest))
    repo, baseline = _worktree_repository(runtime_root)
    (runtime_root / "worktrees").mkdir()
    calls = []
    active_result = dispatch.dispatch_tool(
        _worktree_invocation(runtime_root, repo, runtime_root / "worktrees/candidate", baseline),
        permission_check=lambda request: calls.append(request),
    )
    assert active_result["status"] == "denied"
    assert active_result["error"]["code"] == "tool_not_active"


def _git_commit_invocation(repo, workspace_root, repository_id, branch, staged_tree, paths=None):
    return {
        "tool_id": "git.commit", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "workspace.test", "workspace_root": str(workspace_root),
            "repository_path": str(repo), "expected_repository_id": str(repository_id),
            "expected_branch": branch, "allowed_paths": ["tracked.txt"] if paths is None else paths,
            "expected_staged_tree": staged_tree, "backlog_id": "RIG-0016.3",
            "evidence_refs": ["rig-build/builds/RIG-0016/evidence/test.json"],
            "author_name": "Rig Test", "author_email": "rig@example.invalid",
        },
    }


def _prepare_commit_repo(tmp_path):
    import os
    import subprocess

    repo, _ = _worktree_repository(tmp_path)
    git = shutil.which("git")
    env = dict(os.environ, GIT_AUTHOR_NAME="Rig Test", GIT_AUTHOR_EMAIL="rig@example.invalid",
               GIT_COMMITTER_NAME="Rig Test", GIT_COMMITTER_EMAIL="rig@example.invalid")
    (repo / "tracked.txt").write_text("approved change\n")
    subprocess.run([git, "-C", str(repo), "add", "tracked.txt"], check=True, shell=False, env=env)
    tree = subprocess.run([git, "-C", str(repo), "write-tree"], check=True, shell=False,
                          capture_output=True, text=True).stdout.strip()
    common = subprocess.run([git, "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            check=True, shell=False, capture_output=True, text=True).stdout.strip()
    branch = subprocess.run([git, "-C", str(repo), "symbolic-ref", "--short", "HEAD"],
                             check=True, shell=False, capture_output=True, text=True).stdout.strip()
    return repo, Path(common).resolve(), branch, tree


def _activate_candidate_commit(root):
    path = root / "tools/git/manifests/commit.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = "active"  # isolated test registry only
    path.write_text(json.dumps(manifest))


def test_git_commit_binding_commits_only_scoped_tree_and_preserves_dirty_file(runtime_root, tmp_path):
    repo, common, branch, tree = _prepare_commit_repo(tmp_path)
    (repo / "unrelated.txt").write_text("keep dirty\n")
    _activate_candidate_commit(runtime_root)

    result = dispatch.dispatch_tool(
        _git_commit_invocation(repo, tmp_path, common, branch, tree),
        permission_check=_allowed_permission,
    )

    assert result["status"] == "success"
    assert result["result"]["status"] == "committed"
    assert result["result"]["staged_tree"] == tree
    assert result["result"]["staged_paths"] == ["tracked.txt"]
    assert result["result"]["commit_sha"]
    assert result["evidence"]["permission_decisions"]
    assert (repo / "unrelated.txt").read_text() == "keep dirty\n"
    message = subprocess.run([shutil.which("git"), "-C", str(repo), "log", "-1", "--format=%B"],
                             check=True, shell=False, capture_output=True, text=True).stdout
    assert "Evidence: rig-build/builds/RIG-0016/evidence/test.json" in message


@pytest.mark.parametrize("denied_permission", ["git.commit", "git.read", "process.execute"])
def test_git_commit_binding_missing_grant_denies_before_import(runtime_root, tmp_path, monkeypatch, denied_permission):
    repo, common, branch, tree = _prepare_commit_repo(tmp_path)
    _activate_candidate_commit(runtime_root)
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    def permission_check(request):
        if request["permission"] == denied_permission:
            return PermissionDecision(False, "grant_missing")
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(
        _git_commit_invocation(repo, tmp_path, common, branch, tree),
        permission_check=permission_check,
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert imports == []
    assert _git_head(repo) != ""


def _git_head(repo):
    import subprocess

    return subprocess.run([shutil.which("git"), "-C", str(repo), "rev-parse", "HEAD"], check=True,
                          shell=False, capture_output=True, text=True).stdout.strip()


def test_git_commit_binding_rejects_wrong_repository_scope(runtime_root, tmp_path):
    repo, common, branch, tree = _prepare_commit_repo(tmp_path)
    outside = tmp_path.parent / "outside-commit-workspace"
    outside.mkdir()
    _activate_candidate_commit(runtime_root)
    checks = []

    result = dispatch.dispatch_tool(
        _git_commit_invocation(repo, outside, common, branch, tree),
        permission_check=lambda request: checks.append(request),
    )

    assert result["status"] == "denied"
    assert checks == []


def test_git_commit_candidate_remains_inactive_and_default_denied(runtime_root, tmp_path):
    path = runtime_root / 'tools/git/manifests/commit.json'
    manifest = json.loads(path.read_text())
    manifest["status"] = "planned"  # explicit inactive fixture
    path.write_text(json.dumps(manifest))
    repo, common, branch, tree = _prepare_commit_repo(tmp_path)
    result = dispatch.dispatch_tool(
        _git_commit_invocation(repo, tmp_path, common, branch, tree),
        permission_check=_allowed_permission,
    )
    manifest = json.loads((runtime_root / "tools/git/manifests/commit.json").read_text())
    assert result["status"] == "denied"
    assert result["error"]["code"] == "tool_not_active"
    assert manifest["status"] == "planned"


def _testing_workspace(root):
    import os
    import subprocess

    (root / "tests").mkdir()
    (root / "tests/test_smoke.py").write_text("def test_smoke():\n    assert True\n")
    (root / "tests/test_dispatch.py").write_text("def test_unapproved_target():\n    assert True\n")
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    # Use the running interpreter's environment only inside this disposable fixture.
    import sys
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").symlink_to(Path(sys.executable).resolve())
    if (Path(sys.prefix) / "pyvenv.cfg").is_file():
        shutil.copy2(Path(sys.prefix) / "pyvenv.cfg", root / ".venv/pyvenv.cfg")
        (root / ".venv/lib").symlink_to(Path(sys.prefix) / "lib", target_is_directory=True)
    (root / "rig-build").mkdir(exist_ok=True)
    backlog = json.loads((ROOT / "rig-build/backlog.json").read_text())
    for package in backlog["items"]:
        for task in package.get("subtasks", []):
            if task.get("id") == "RIG-0007.11":
                task["files_to_read"] = []
                task["files_to_modify"] = ["tests/test_smoke.py"]
                task["scope"] = ["tests/test_smoke.py"]
                task["scope_consistency_required"] = False
                task.pop("approved_scope", None)
                task.pop("acceptance_criteria_edit_paths", None)
                task.pop("scope_corrections", None)
                task.pop("implementation_scope_reconciliation", None)
    (root / "rig-build/backlog.json").write_text(json.dumps(backlog))
    subprocess.run([shutil.which("git"), "init", "--quiet", str(root)], check=True, shell=False, env=dict(os.environ))


@pytest.mark.integration
def test_testing_run_candidate_executes_only_task_declared_target_and_records_xml(runtime_root, monkeypatch):
    from engine import evidence

    executions = []
    execute = evidence.run_process

    def observe(*args, **kwargs):
        result = execute(*args, **kwargs)
        executions.append(result)
        return result

    monkeypatch.setattr(evidence, "run_process", observe)
    _testing_workspace(runtime_root)
    manifest_path = runtime_root / "tools/testing/manifests/run.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate registry only
    manifest_path.write_text(json.dumps(manifest))
    invocation = {
        "tool_id": "testing.run", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(runtime_root),
            "task_id": "RIG-0007.11", "test_targets": ["tests/test_smoke.py"],
        },
    }

    result = dispatch.dispatch_tool(invocation, permission_check=_allowed_permission)

    assert result["status"] == "success"
    if sys.platform != "darwin":
        # Unsupported hosts must not execute an unconfined candidate or report a pass.
        assert result["result"]["status"] == "blocked_environment"
        assert result["result"]["reason_code"] == "candidate_isolation_unavailable"
        assert len(executions) == 1
        assert executions[0].status == "blocked_environment"
        assert executions[0].exit_code is None
        assert not list(runtime_root.glob("rig-build/builds/**/noah-test-run-*.xml"))
        return
    assert result["result"]["status"] == "passed", (result["result"]["reason_code"], executions)
    assert result["result"]["evidence"]["total_count"] == 1
    assert result["result"]["evidence"]["passed_count"] == 1
    assert result["result"]["evidence"]["source_fingerprint"]
    assert result["result"]["evidence"]["junit_sha256"]
    assert (runtime_root / result["result"]["evidence"]["junit_path"]).is_file()
    assert result["result"]["trace"] == {
        "agent_id": "testing", "display_name": "Noah", "skill_id": "testing.execute", "ai_invocations": 0
    }


def test_testing_run_rejects_target_outside_task_scope(runtime_root):
    _testing_workspace(runtime_root)
    manifest_path = runtime_root / "tools/testing/manifests/run.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate registry only
    manifest_path.write_text(json.dumps(manifest))
    invocation = {
        "tool_id": "testing.run", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(runtime_root),
            "task_id": "RIG-0007.11", "test_targets": ["tests/test_dispatch.py"],
        },
    }
    result = dispatch.dispatch_tool(invocation, permission_check=_allowed_permission)

    assert result["status"] == "success"
    assert result["result"]["status"] == "denied"
    assert result["result"]["reason_code"] == "test_targets_not_approved_for_task"


@pytest.mark.parametrize("denied_permission", ["testing.execute", "process.execute", "filesystem.read", "evidence.write"])
def test_testing_run_missing_outer_permission_denies_before_import(runtime_root, monkeypatch, denied_permission):
    _testing_workspace(runtime_root)
    manifest_path = runtime_root / "tools/testing/manifests/run.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate registry only
    manifest_path.write_text(json.dumps(manifest))
    invocation = {
        "tool_id": "testing.run", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(runtime_root),
            "task_id": "RIG-0007.11", "test_targets": ["tests/test_smoke.py"],
        },
    }
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    def permission_check(request):
        if request["permission"] == denied_permission:
            return PermissionDecision(False, "grant_missing")
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(invocation, permission_check=permission_check)

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][-1]["permission"] == denied_permission
    assert imports == []


def test_testing_run_missing_exact_source_enumeration_process_grant_blocks_environment(runtime_root):
    _testing_workspace(runtime_root)
    manifest_path = runtime_root / "tools/testing/manifests/run.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["status"] = "active"  # isolated candidate registry only
    manifest_path.write_text(json.dumps(manifest))
    invocation = {
        "tool_id": "testing.run", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(runtime_root),
            "task_id": "RIG-0007.11", "test_targets": ["tests/test_smoke.py"],
        },
    }

    def permission_check(request):
        scope = request["scope"]
        if request["permission"] == "process.execute" and "ls-files" in scope.get("argv", ""):
            return PermissionDecision(False, "grant_missing")
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(invocation, permission_check=permission_check)

    assert result["status"] == "success"
    assert result["result"]["status"] == "blocked_environment"
    assert result["result"]["reason_code"] == "source_fingerprint_failed"


def _delivery_invocation(payload=None):
    return {
        "tool_id": "delivery.select_next",
        "version": "1.0.0",
        "payload": payload or {"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
        "context": {},
    }


def _set_delivery_tool_status(root, status):
    path = root / "tools/delivery/manifests/select_next.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_delivery_tool_missing_grant_denies_before_import(runtime_root, monkeypatch):
    _set_delivery_tool_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _delivery_invocation(),
        permission_check=lambda _request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][0]["reason_code"] == "grant_missing"
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_delivery_tool_passes_exact_tool_scopes_and_returns_trace(runtime_root):
    _set_delivery_tool_status(runtime_root, "active")
    requests = []

    def allow(request):
        requests.append(request)
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(_delivery_invocation(), permission_check=allow)

    assert result["status"] == "success"
    assert result["tool_id"] == "delivery.select_next"
    assert [request["scope"] for request in requests] == [
        {"resource": "backlog", "workspace_id": "rig-build"},
        {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"},
    ]
    assert result["result"]["trace"] == {
        "agent_id": "delivery", "display_name": "David", "tool_id": "delivery.select_next",
        "ai_invocations": 0, "repository_mutations": 0,
    }
    assert result["evidence"]["binding"] == "tools.delivery.select_next:run"
    _assert_outcome_contract(result, runtime_root)


def test_delivery_tool_authorizes_requested_assurance_milestone_by_exact_scope(runtime_root):
    _set_delivery_tool_status(runtime_root, "active")
    invocation = _delivery_invocation({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"})
    requests = []

    def allow(request):
        requests.append(request)
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(invocation, permission_check=allow)

    assert result["status"] == "success"
    assert [item["scope"] for item in requests] == [
        {"resource": "backlog", "workspace_id": "rig-build"},
        {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"},
    ]
    assert result["result"]["status"] in {"proposed", "blocked", "no_work"}
    if result["result"]["status"] == "no_work":
        assert result["result"]["counts"]["verified"] == result["result"]["counts"]["total"] == 9
    assert result["result"]["counts"]["total"] == 9
    assert result["result"]["error"] is None
    _assert_outcome_contract(result, runtime_root)


@pytest.mark.parametrize("permission,task_allowed", [
    ("backlog.read", False), ("backlog.read", True), ("filesystem.write", True),
])
def test_planning_checks_task_permission_without_inheriting_milestone_grant(
    runtime_root, monkeypatch, permission, task_allowed,
):
    from engine.backlog import flatten_items
    from engine.planning import load_planning_baseline

    baseline = load_planning_baseline()
    task = next(item for item in flatten_items(baseline.backlog) if item["id"] == "RIG-0007.13")
    task.update(status="ready", dispatchable=True, priority_group="self_development",
                required_permissions=[permission])
    monkeypatch.setattr("engine.planning.load_planning_baseline", lambda _root: baseline)
    task_requests = []

    def policy(request):
        if request["scope"]["resource"] == "task":
            task_requests.append(request)
            if not task_allowed:
                return PermissionDecision(False, "grant_missing")
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(
        _delivery_invocation({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ASSURE"}),
        permission_check=policy,
    )

    assert result["status"] == "success"
    if permission == "backlog.read" and task_allowed:
        assert result["result"]["status"] == "selected"
        assert result["result"]["selected"]["id"] == task["id"]
    else:
        assert result["result"]["selected"] is None
        reason = next(row["reason"] for row in result["result"]["exclusions"] if row["task_id"] == task["id"])
        assert "permission_unavailable" in reason
    if permission == "backlog.read":
        assert task_requests[0]["scope"] == {
            "resource": "task", "workspace_id": "rig-build",
            "milestone_id": "MS-0.1.1-ASSURE", "task_id": task["id"],
        }
    else:
        assert task_requests == []


def test_delivery_tool_rejects_invalid_scope_before_permission_check(runtime_root):
    _set_delivery_tool_status(runtime_root, "active")
    checks = []

    result = dispatch.dispatch_tool(
        _delivery_invocation({"workspace_id": "other", "milestone_id": "MS-0.1.1-ADAM"}),
        permission_check=lambda request: checks.append(request),
    )

    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_input"
    assert checks == []


def test_delivery_tool_invalid_trusted_scope_fails_closed(runtime_root, monkeypatch):
    _set_delivery_tool_status(runtime_root, "active")
    binding = deepcopy(dispatch._TRUSTED_BINDINGS["delivery.select_next"])
    binding["scope_resolver"] = "unknown_resolver"
    monkeypatch.setitem(dispatch._TRUSTED_BINDINGS, "delivery.select_next", binding)
    imports = []
    checks = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(_delivery_invocation(), permission_check=lambda request: checks.append(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert checks == []
    assert imports == []


def _self_delivery_invocation(payload=None):
    return {
        "tool_id": "delivery.select_next_self",
        "version": "1.0.0",
        "payload": payload or {"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
        "context": {},
    }


def _set_self_delivery_tool_status(root, status):
    path = root / "tools/delivery/manifests/select_next_self.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_self_delivery_tool_requires_grants_before_import(runtime_root, monkeypatch):
    _set_self_delivery_tool_status(runtime_root, "active")
    imports = []
    checks = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _self_delivery_invocation(),
        permission_check=lambda request: checks.append(request) or PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert checks[0]["permission"] == "backlog.read"
    assert checks[0]["scope"] == {
        "resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"
    }
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_self_delivery_tool_uses_exact_scoped_grants_and_read_only_binding(runtime_root):
    _set_self_delivery_tool_status(runtime_root, "active")
    requests = []

    def allow(request):
        requests.append(request)
        return _allowed_permission(request)

    result = dispatch.dispatch_tool(_self_delivery_invocation(), permission_check=allow)

    assert result["status"] == "success"
    assert result["tool_id"] == "delivery.select_next_self"
    assert [request["scope"] for request in requests] == [
        {"resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
        {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
    ]
    assert result["result"]["trace"] == {
        "agent_id": "delivery", "display_name": "David", "tool_id": "delivery.select_next_self",
        "ai_invocations": 0, "repository_mutations": 0,
    }
    assert result["evidence"]["binding"] == "tools.delivery.select_next_self:run"
    _assert_outcome_contract(result, runtime_root)


def test_self_delivery_tool_rejects_adam_scope_before_permission_check(runtime_root):
    _set_self_delivery_tool_status(runtime_root, "active")
    checks = []
    result = dispatch.dispatch_tool(
        _self_delivery_invocation({"workspace_id": "rig-build", "milestone_id": "MS-0.1.1-ADAM"}),
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_input"
    assert checks == []


def test_self_delivery_tool_rejects_other_workspace_before_permission_check(runtime_root):
    _set_self_delivery_tool_status(runtime_root, "active")
    checks = []
    result = dispatch.dispatch_tool(
        _self_delivery_invocation({"workspace_id": "other", "milestone_id": "MS-0.1.1-SELF"}),
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_input"
    assert checks == []


def _request_invocation(payload=None):
    return {
        "tool_id": "request.parse",
        "version": "1.0.0",
        "payload": {"request": json.dumps({"request_id": "r-1", "intent": "rig_build", "workspace_id": "rig-build"})} if payload is None else payload,
        "context": {},
    }


def _set_request_tool_status(root, status):
    path = root / "tools/request/manifests/parse.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_request_parse_missing_grant_denies_before_import(runtime_root, monkeypatch):
    _set_request_tool_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _request_invocation(),
        permission_check=lambda _request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][0]["reason_code"] == "grant_missing"
    assert imports == []


def test_request_parse_dispatch_uses_canonical_schema_scope(runtime_root):
    _set_request_tool_status(runtime_root, "active")
    requests = []

    result = dispatch.dispatch_tool(_request_invocation(), permission_check=lambda request: requests.append(request) or _allowed_permission(request))

    assert result["status"] == "success"
    assert result["result"]["status"] == "parsed"
    assert requests[0]["scope"] == {
        "resource": "filesystem",
        "path": str((runtime_root / "contracts/request.v1.schema.json").resolve()),
    }


def test_request_parse_invalid_scope_is_rejected_before_permission(runtime_root, monkeypatch):
    _set_request_tool_status(runtime_root, "active")
    binding = deepcopy(dispatch._TRUSTED_BINDINGS["request.parse"])
    binding["permission_scopes"]["filesystem.read"]["path"] = "../outside.json"
    monkeypatch.setitem(dispatch._TRUSTED_BINDINGS, "request.parse", binding)
    checks = []
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(_request_invocation(), permission_check=lambda request: checks.append(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert checks == []
    assert imports == []


def test_request_parse_inactive_and_invalid_input_do_not_import(runtime_root, monkeypatch):
    _set_request_tool_status(runtime_root, "planned")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))
    planned = dispatch.dispatch_tool(_request_invocation(), permission_check=_allowed_permission)
    assert planned["status"] == "denied"
    assert planned["error"]["code"] == "tool_not_active"

    _set_request_tool_status(runtime_root, "active")
    invalid = dispatch.dispatch_tool(_request_invocation({"unexpected": "field"}), permission_check=_allowed_permission)
    assert invalid["status"] == "failed"
    assert invalid["error"]["code"] == "invalid_input"
    assert imports == []


def _classify_invocation(payload=None):
    return {
        "tool_id": "request.classify",
        "version": "1.0.0",
        "payload": {"request": {"request_id": "r-1", "intent": "rig_build", "workspace_id": "rig-build"}} if payload is None else payload,
        "context": {},
    }


def _set_request_classify_status(root, status):
    path = root / "tools/request/manifests/classify.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_request_classify_missing_grant_denies_before_import(runtime_root, monkeypatch):
    _set_request_classify_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _classify_invocation(),
        permission_check=lambda _request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert result["evidence"]["permission_decisions"][0]["reason_code"] == "grant_missing"
    assert imports == []


def test_request_classify_dispatch_uses_canonical_schema_scope_and_fixed_route(runtime_root):
    _set_request_classify_status(runtime_root, "active")
    requests = []

    result = dispatch.dispatch_tool(
        _classify_invocation(),
        permission_check=lambda request: requests.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    assert result["result"]["route_id"] == "improve_rig"
    assert requests[0]["scope"] == {
        "resource": "filesystem",
        "path": str((runtime_root / "contracts/request.v1.schema.json").resolve()),
    }
    assert result["evidence"]["binding"] == "tools.request.classify:run"


def test_request_classify_inactive_invalid_and_unregistered_input_do_not_execute(runtime_root, monkeypatch):
    imports = []
    trusted_import = dispatch._import_trusted_binding
    _set_request_classify_status(runtime_root, "planned")
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))
    inactive = dispatch.dispatch_tool(_classify_invocation(), permission_check=_allowed_permission)
    assert inactive["status"] == "denied"
    assert inactive["error"]["code"] == "tool_not_active"

    _set_request_classify_status(runtime_root, "active")
    invalid = dispatch.dispatch_tool(_classify_invocation({"unexpected": True}), permission_check=_allowed_permission)
    assert imports == []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", trusted_import)
    unsupported = dispatch.dispatch_tool(
        _classify_invocation({"request": {"request_id": "r-2", "intent": "assessment", "workspace_id": "rig-build"}}),
        permission_check=_allowed_permission,
    )
    assert invalid["status"] == "failed"
    assert invalid["error"]["code"] == "invalid_input"
    assert unsupported["status"] == "success"
    assert unsupported["result"]["status"] == "rejected"
    assert unsupported["result"]["route_id"] is None
    assert len(imports) == 0


def _completeness_invocation(payload=None):
    return {
        "tool_id": "request.check_completeness",
        "version": "1.0.0",
        "payload": {"request": {"request_id": "r-1", "intent": "rig_build", "workspace_id": "rig-build"}} if payload is None else payload,
        "context": {},
    }


def _set_completeness_status(root, status):
    path = root / "tools/request/manifests/check_completeness.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_completeness_missing_grant_denies_before_import(runtime_root, monkeypatch):
    _set_completeness_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _completeness_invocation(),
        permission_check=lambda _request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert imports == []


def test_completeness_dispatch_uses_existing_permission_and_canonical_scope(runtime_root):
    _set_completeness_status(runtime_root, "active")
    requests = []

    result = dispatch.dispatch_tool(
        _completeness_invocation(),
        permission_check=lambda request: requests.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    assert result["result"]["status"] == "complete"
    assert requests[0]["permission"] == "filesystem.read"
    assert requests[0]["scope"] == {
        "resource": "filesystem",
        "path": str((runtime_root / "contracts/request.v1.schema.json").resolve()),
    }


def test_completeness_inactive_invalid_payload_and_bad_constraints_do_not_execute(runtime_root, monkeypatch):
    _set_completeness_status(runtime_root, "planned")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))
    inactive = dispatch.dispatch_tool(_completeness_invocation(), permission_check=_allowed_permission)
    assert inactive["status"] == "denied"
    assert inactive["error"]["code"] == "tool_not_active"

    _set_completeness_status(runtime_root, "active")
    invalid = dispatch.dispatch_tool(_completeness_invocation({"unexpected": True}), permission_check=_allowed_permission)
    assert invalid["status"] == "failed"
    assert invalid["error"]["code"] == "invalid_input"
    assert imports == []


def _workspace_discover_invocation(payload=None):
    return {
        "tool_id": "workspace.discover",
        "version": "1.0.0",
        "payload": {"workspace_root_id": "rig-build"} if payload is None else payload,
        "context": {},
    }


def _set_workspace_discover_status(root, status):
    path = root / "tools/workspace/manifests/discover.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_workspace_discover_missing_grant_denies_before_import(runtime_root, monkeypatch):
    _set_workspace_discover_status(runtime_root, "active")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _workspace_discover_invocation(),
        permission_check=lambda _request: PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert imports == []


def test_workspace_discover_dispatch_uses_exact_scopes_and_filters_result(runtime_root):
    _set_workspace_discover_status(runtime_root, "active")
    requests = []

    result = dispatch.dispatch_tool(
        _workspace_discover_invocation(),
        permission_check=lambda request: requests.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    assert result["result"]["workspaces"] == [{
        "id": "rig-build", "name": "Automation Rig Build", "type": "rig_development",
    }]
    assert [request["scope"] for request in requests] == [
        {"resource": "workspace", "workspace_id": "rig-build"},
        {"resource": "filesystem", "path": str(runtime_root.resolve())},
    ]


def test_workspace_discover_inactive_and_invalid_input_do_not_execute(runtime_root, monkeypatch):
    _set_workspace_discover_status(runtime_root, "planned")
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))
    inactive = dispatch.dispatch_tool(_workspace_discover_invocation(), permission_check=_allowed_permission)
    assert inactive["status"] == "denied"
    assert inactive["error"]["code"] == "tool_not_active"

    _set_workspace_discover_status(runtime_root, "active")
    invalid = dispatch.dispatch_tool(_workspace_discover_invocation({"workspace_root_id": "../other"}), permission_check=_allowed_permission)
    assert invalid["status"] == "failed"
    assert invalid["error"]["code"] == "invalid_input"
    assert imports == []


def _quality_invocation(root):
    fingerprint = "a" * 64
    reference = "rig-build/builds/RIG-1000/evidence/test.json"
    artifact = root / reference
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(json.dumps({"task_id": "RIG-1000.1",
                                    "verification_status": "passed",
                                    "source_fingerprint": {"digest": fingerprint},
                                    "result": {"outcome": "passed", "exit_code": 0,
                                               "failed_count": 0, "blocked_count": 0,
                                               "skipped_count": 0}}))
    categories = ["tests", "contracts", "traceability", "security", "permission", "architecture"]
    request = {
        "task_id": "RIG-1000.1", "implementer": "developer", "evaluator": "quality",
        "source_fingerprint": fingerprint, "current_source_fingerprint": fingerprint,
        "coverage_applicable": False, "exceptions": [],
        "checks": [{"check_id": category, "category": category, "mandatory": True,
                    "status": "passed", "source_fingerprint": fingerprint,
                    "evidence_ref": reference, "summary": category} for category in categories],
    }
    return {"tool_id": "quality.evaluate_rules", "version": "1.0.0",
            "payload": {"request": request}, "context": {}}


def _set_quality_tool_status(root, status):
    path = root / "tools/quality/manifests/evaluate_rules.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_quality_candidate_binding_is_inactive_and_default_denied(runtime_root, monkeypatch):
    _set_quality_tool_status(runtime_root, "planned")
    imports = []
    checks = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(_quality_invocation(runtime_root),
                                    permission_check=lambda request: checks.append(request) or _allowed_permission(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "tool_not_active"
    assert checks == []
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_quality_binding_scopes_exact_evidence_and_invalid_grant_prevents_call(runtime_root, monkeypatch):
    _set_quality_tool_status(runtime_root, "active")
    imports = []
    checks = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        _quality_invocation(runtime_root),
        permission_check=lambda request: checks.append(request) or PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert checks[0]["permission"] == "quality.assess"
    assert checks[0]["scope"] == {
        "resource": "quality_assessment", "workspace_id": "rig-build", "task_id": "RIG-1000.1",
        "source_fingerprint": "a" * 64,
    }
    assert imports == []
    _assert_outcome_contract(result, runtime_root)


def test_quality_binding_uses_only_explicit_test_grants(runtime_root, monkeypatch):
    from test_quality import _endorse_tool_request
    _set_quality_tool_status(runtime_root, "active")
    checks = []
    invocation = _quality_invocation(runtime_root)
    _endorse_tool_request(runtime_root, invocation["payload"]["request"], monkeypatch)

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    assert result["result"]["outcome"] == "passed"
    assert [request["permission"] for request in checks] == [
        "quality.assess", "backlog.read", "requirements.read", "architecture.read",
        "governance.read", "evidence.read", "filesystem.read", "approval.read", "approval.read"
    ]
    assert checks[5]["scope"]["evidence_refs"] == json.dumps(
        ["rig-build/builds/RIG-1000/evidence/test.json"], separators=(",", ":")
    )
    assert checks[7]["scope"] == checks[8]["scope"]
    assert checks[7]["scope"]["action"] == "quality.assess"
    assert result["result"]["agent_id"] == "quality"
    assert result["result"]["skill_id"] == "quality.evaluate_gate"
    _assert_outcome_contract(result, runtime_root)


@pytest.mark.parametrize("artifact_change", [
    {"verification_status": "failed"},
    {"verification_status": None},
    {"result": {"outcome": "failed", "exit_code": 1, "failed_count": 1}},
    {"result": {"outcome": "passed", "exit_code": 0, "skipped_count": 1}},
    {"source_fingerprint": {"digest": "b" * 64}},
])
def test_quality_binding_caller_pass_cannot_override_artifact(runtime_root, artifact_change):
    _set_quality_tool_status(runtime_root, "active")
    invocation = _quality_invocation(runtime_root)
    artifact = runtime_root / "rig-build/builds/RIG-1000/evidence/test.json"
    record = json.loads(artifact.read_text())
    record.update(artifact_change)
    artifact.write_text(json.dumps(record))
    result = dispatch.dispatch_tool(invocation, permission_check=_allowed_permission)
    assert result["status"] == "success"  # the business gate denies the claim
    assert result["result"]["status"] == "blocked"
    assert result["result"]["outcome"] != "passed"


def test_quality_approval_read_denial_prevents_binding_import(runtime_root, monkeypatch):
    _set_quality_tool_status(runtime_root, "active")
    invocation = _quality_invocation(runtime_root)
    imports = []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))
    result = dispatch.dispatch_tool(invocation, permission_check=lambda request:
        PermissionDecision(False, "grant_missing") if request["permission"] == "approval.read"
        else _allowed_permission(request))
    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert imports == []


def _git_merge_invocation(root):
    git = Path(shutil.which("git")).resolve()
    repository = root / "candidate-repository"
    repository.mkdir()
    subprocess.run([str(git), "init", "--quiet", str(repository)], check=True, shell=False)
    (repository / "base.txt").write_text("base\n")
    env = dict(__import__("os").environ, GIT_AUTHOR_NAME="Rig Test", GIT_AUTHOR_EMAIL="rig@example.invalid",
               GIT_COMMITTER_NAME="Rig Test", GIT_COMMITTER_EMAIL="rig@example.invalid")
    subprocess.run([str(git), "-C", str(repository), "add", "--", "base.txt"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(repository), "commit", "--quiet", "-m", "base"], check=True, shell=False, env=env)
    target_sha = subprocess.run([str(git), "-C", str(repository), "rev-parse", "HEAD"], check=True,
                                shell=False, capture_output=True, text=True).stdout.strip()
    approved_root = root / "approved-worktrees"
    approved_root.mkdir()
    target = approved_root / "candidate"
    branch = "candidate/rig-0017"
    subprocess.run([str(git), "-C", str(repository), "worktree", "add", "--quiet", "-b", branch,
                    str(target), target_sha], check=True, shell=False)
    (repository / "source.txt").write_text("source\n")
    subprocess.run([str(git), "-C", str(repository), "add", "--", "source.txt"], check=True, shell=False, env=env)
    subprocess.run([str(git), "-C", str(repository), "commit", "--quiet", "-m", "source"], check=True, shell=False, env=env)
    source_sha = subprocess.run([str(git), "-C", str(repository), "rev-parse", "HEAD"], check=True,
                                shell=False, capture_output=True, text=True).stdout.strip()
    gate_ref = "rig-build/builds/RIG-0017/evidence/premerge-test.json"
    gate_path = root / gate_ref
    gate_path.parent.mkdir(parents=True)
    gate_path.write_text(json.dumps({"task_id": "RIG-0007.12", "status": "passed",
                                     "source_sha": source_sha, "target_sha": target_sha,
                                     "agent_id": "quality", "skill_id": "quality.evaluate_gate"}))
    return {
        "tool_id": "git.merge", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(root),
            "repository_path": str(repository), "approved_worktree_root": str(approved_root),
            "target_path": str(target), "expected_repository_id": str((repository / ".git").resolve()),
            "expected_target_branch": branch, "expected_target_sha": target_sha,
            "source_sha": source_sha,
            "gate_evidence": {"task_id": "RIG-0007.12", "status": "passed",
                              "source_sha": source_sha, "target_sha": target_sha,
                              "evidence_ref": gate_ref, "agent_id": "quality",
                              "skill_id": "quality.evaluate_gate"},
        },
    }, target


def _set_git_merge_status(root, status):
    path = root / "tools/git/manifests/merge.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def test_git_merge_candidate_tool_is_inactive_and_default_denied(runtime_root, monkeypatch):
    path = runtime_root / 'tools/git/manifests/merge.json'
    manifest = json.loads(path.read_text())
    manifest["status"] = "planned"  # explicit inactive fixture
    path.write_text(json.dumps(manifest))
    invocation, _ = _git_merge_invocation(runtime_root)
    imports, checks = [], []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(invocation,
                                    permission_check=lambda request: checks.append(request) or _allowed_permission(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "tool_not_active"
    assert checks == []
    assert imports == []


def test_git_merge_candidate_tool_requires_exact_grants_before_call(runtime_root, monkeypatch):
    invocation, _ = _git_merge_invocation(runtime_root)
    _set_git_merge_status(runtime_root, "active")
    imports, checks = [], []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or PermissionDecision(False, "grant_missing"),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert checks[0]["permission"] == "git.merge"
    assert checks[0]["scope"]["source_sha"] == invocation["payload"]["source_sha"]
    assert checks[0]["scope"]["target_sha"] == invocation["payload"]["expected_target_sha"]
    assert imports == []


@pytest.mark.parametrize("fault", [None, "expired", "artifact", "identity"])
def test_git_merge_candidate_tool_dispatches_with_exact_test_scopes(runtime_root, monkeypatch, fault):
    invocation, target = _git_merge_invocation(runtime_root)
    _set_git_merge_status(runtime_root, "active")
    from test_quality import _tool_request, _endorse_tool_request
    request = _tool_request(evidence_ref="rig-build/builds/RIG-0017/evidence/tests.json")
    request["task_id"] = invocation["payload"]["gate_evidence"]["task_id"]
    artifact = runtime_root / request["checks"][0]["evidence_ref"]
    artifact.write_text(json.dumps({"task_id": request["task_id"], "verification_status": "passed"}))
    request["checks"][-1].update(check_id="merge_identity", summary=json.dumps({
        "task_id": request["task_id"], "source_sha": invocation["payload"]["source_sha"],
        "target_sha": invocation["payload"]["expected_target_sha"]}, sort_keys=True))
    _endorse_tool_request(runtime_root, request, monkeypatch, **({"expires_at": "2020-01-02T00:00:00Z"} if fault == "expired" else {}))
    if fault == "artifact":
        artifact.write_text(artifact.read_text() + " ")
    if fault == "identity":
        request["checks"][-1]["summary"] = "forged identity"
    gate_path = runtime_root / invocation["payload"]["gate_evidence"]["evidence_ref"]
    gate = json.loads(gate_path.read_text()); gate["quality_request"] = request
    gate_path.write_text(json.dumps(gate))
    from tools.quality import evaluate_rules
    diagnostics = []
    original_run = evaluate_rules._run
    def observe(*args):
        answer = original_run(*args); diagnostics.append(answer); return answer
    monkeypatch.setattr(evaluate_rules, "_run", observe)
    checks = []

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    if fault:
        assert result["result"]["outcome"] == "denied"
        assert not (target / "source.txt").exists()
        return
    assert result["result"]["outcome"] == "pending_postcheck", (result, diagnostics)
    assert result["result"]["skill_id"] == "development.integrate_candidate"
    # The lifecycle rechecks the same grants for each metadata and Git
    # subprocess operation. Every request must remain within the pinned
    # candidate, branch and SHA scope.
    assert {request["permission"] for request in checks} == {"git.merge", "git.read", "process.execute", "approval.read", "evidence.read", "filesystem.read"}
    assert checks[0]["permission"] == "git.merge"
    assert checks[0]["scope"]["target_path"] == str(target.resolve())
    assert checks[0]["scope"]["source_sha"] == invocation["payload"]["source_sha"]
    assert all(request["scope"].get("source_sha") == invocation["payload"]["source_sha"]
               for request in checks if request["permission"] in {"git.merge", "git.read", "process.execute"})
    assert all(request["scope"].get("target_sha") == invocation["payload"]["expected_target_sha"]
               for request in checks if request["permission"] in {"git.merge", "git.read", "process.execute"})
    assert (target / "source.txt").read_text() == "source\n"
    _assert_outcome_contract(result, runtime_root)


def test_git_merge_binding_rejects_target_outside_approved_worktree_before_grants(runtime_root):
    invocation, _ = _git_merge_invocation(runtime_root)
    _set_git_merge_status(runtime_root, "active")
    invocation["payload"]["target_path"] = str(runtime_root / "outside-target")
    checks = []

    result = dispatch.dispatch_tool(invocation,
                                    permission_check=lambda request: checks.append(request) or _allowed_permission(request))

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert checks == []


def _release_manifest_invocation(root, *, include_gate=True):
    release_id = "REL-0.1.1"
    source_fingerprint = "a" * 64
    baseline_fingerprint = "b" * 64
    evidence_dir = root / "rig-build/builds/RIG-0017/evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    test_ref = "rig-build/builds/RIG-0017/evidence/test-result.json"
    gate_ref = "rig-build/builds/RIG-0017/evidence/quality-gate.json"
    (root / test_ref).write_text(json.dumps({
        "task_id": "RIG-0017.3", "verification_status": "captured",
        "source_fingerprint": {"digest": source_fingerprint},
        "result": {"outcome": "passed"},
    }))
    if include_gate:
        (root / gate_ref).write_text(json.dumps({
            "status": "passed", "source_fingerprint": source_fingerprint,
            "target_fingerprint": baseline_fingerprint,
        }))
    return {
        "tool_id": "release.build_manifest", "version": "1.0.0", "context": {},
        "payload": {
            "workspace_id": "rig-build", "workspace_root": str(root),
            "release_id": release_id, "source_fingerprint": source_fingerprint,
            "stable_baseline_fingerprint": baseline_fingerprint,
            "test_evidence_refs": [test_ref], "migration_refs": [],
            "gate_evidence_ref": gate_ref,
            "output_path": "rig-build/builds/REL-0.1.1/evidence/candidate-manifest.json",
        },
    }


def _set_release_manifest_status(root, status):
    path = root / "tools/release/manifests/build_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["status"] = status
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def _set_release_path_planned_for_fixture(root):
    # Preserve genuine inactivity tests after the production path is activated.
    for name in ("agents/release.json", "skills/release/prepare_integrated_manifest.json", "tools/release/manifests/build_manifest.json"):
        path = root / name
        data = json.loads(path.read_text())
        data["status"] = "planned"
        if name == "agents/release.json":
            data.pop("active_skills", None)
        path.write_text(json.dumps(data, indent=2) + "\n")


def test_release_manifest_candidate_is_inactive_and_default_denied(runtime_root, monkeypatch):
    _set_release_path_planned_for_fixture(runtime_root)
    invocation = _release_manifest_invocation(runtime_root)
    imports, checks = [], []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "tool_not_active"
    assert imports == []
    assert checks == []
    _assert_outcome_contract(result, runtime_root)


@pytest.mark.parametrize("missing_permission", [
    "release.prepare", "filesystem.read", "filesystem.write", "evidence.read", "evidence.write", "approval.read",
])
def test_release_manifest_candidate_requires_all_scoped_grants_before_import(runtime_root, monkeypatch, missing_permission):
    invocation = _release_manifest_invocation(runtime_root)
    _set_release_manifest_status(runtime_root, "active")
    imports, checks = [], []
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *args: imports.append(args))

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or (
            PermissionDecision(False, "grant_missing")
            if request["permission"] == missing_permission else _allowed_permission(request)
        ),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "permission_denied"
    assert checks[-1]["permission"] == missing_permission
    assert imports == []


def test_release_manifest_tool_prepares_candidate_with_exact_scopes_and_no_promotion(runtime_root, monkeypatch):
    monkeypatch.setattr("engine.regression.assess_release_checkpoint", lambda *args, **kwargs:
        {"status": "passed", "source_fingerprint": "a" * 64})
    invocation = _release_manifest_invocation(runtime_root)
    _set_release_manifest_status(runtime_root, "active")
    checks = []

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "success"
    assert result["result"]["status"] == "prepared"
    assert result["result"]["promotion_performed"] is False
    assert result["result"]["stable_unchanged"] is True
    assert {request["permission"] for request in checks} == {
        "release.prepare", "filesystem.read", "filesystem.write", "evidence.read", "evidence.write", "approval.read"
    }
    assert all(request["scope"].get("workspace_id") == "rig-build" for request in checks)
    assert all("*" not in json.dumps(request["scope"]) for request in checks)
    manifest_path = runtime_root / result["result"]["manifest_ref"]
    manifest = json.loads(manifest_path.read_text())
    assert manifest["candidate_fingerprint"] == result["result"]["candidate_fingerprint"]
    assert manifest["approval_requirements"] == ["release_promotion"]
    _assert_outcome_contract(result, runtime_root)


def test_release_manifest_missing_gate_blocks_and_wrong_output_path_denies(runtime_root):
    invocation = _release_manifest_invocation(runtime_root, include_gate=False)
    _set_release_manifest_status(runtime_root, "active")
    result = dispatch.dispatch_tool(invocation, permission_check=_allowed_permission)

    assert result["status"] == "success"
    assert result["result"]["status"] == "blocked"
    assert result["result"]["reason_code"] == "candidate_evidence_unavailable"
    assert result["result"]["stable_unchanged"] is True
    invocation["payload"]["output_path"] = "rig-build/builds/REL-0.1.1/evidence/other.json"
    denied = dispatch.dispatch_tool(invocation, permission_check=_allowed_permission)
    assert denied["status"] == "denied"
    assert denied["error"]["code"] == "binding_not_allowed"


def test_release_manifest_binding_rejects_cross_workspace_before_grants(runtime_root):
    invocation = _release_manifest_invocation(runtime_root)
    _set_release_manifest_status(runtime_root, "active")
    invocation["payload"]["workspace_root"] = str(runtime_root.parent)
    checks = []

    result = dispatch.dispatch_tool(
        invocation,
        permission_check=lambda request: checks.append(request) or _allowed_permission(request),
    )

    assert result["status"] == "denied"
    assert result["error"]["code"] == "binding_not_allowed"
    assert checks == []


def test_release_manifest_candidate_registration_is_valid_but_inactive(runtime_root):
    _set_release_path_planned_for_fixture(runtime_root)
    manifest = json.loads((runtime_root / "tools/release/manifests/build_manifest.json").read_text())

    assert validate_registry(runtime_root) == []
    evidence = validate_trusted_registration(manifest, runtime_root)

    assert evidence["validation_result"] == "passed"
    assert evidence["binding_id"] == "release.build_manifest"
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
