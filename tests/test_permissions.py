import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from engine.registry import ROOT, validate_registry, validate_tool_manifest
from engine.permissions import (
    PermissionDecision,
    check_endpoint_scope,
    check_executable_scope,
    check_filesystem_scope,
    check_git_scope,
    evaluate_permission,
)


PERMISSION_GRANT_SCHEMA = json.loads(
    (ROOT / "contracts" / "permission-grant.v1.schema.json").read_text()
)
PERMISSION_GRANT_VALIDATOR = Draft202012Validator(
    PERMISSION_GRANT_SCHEMA, format_checker=FormatChecker()
)
PERMISSION_DECISION_SCHEMA = json.loads(
    (ROOT / "contracts" / "permission-decision.v1.schema.json").read_text()
)
Draft202012Validator.check_schema(PERMISSION_DECISION_SCHEMA)
PERMISSION_DECISION_VALIDATOR = Draft202012Validator(
    PERMISSION_DECISION_SCHEMA, format_checker=FormatChecker()
)


def _grant(**updates):
    grant = {
        "grant_id": "grant-001",
        "principal": "agent.idris",
        "workflow": "workflow.rig_build",
        "workspace": "workspace.rig_build",
        "permission": "git.merge",
        "effect": "allow",
        "scope": {"resource": "repository", "branch": "codex/rig-0001"},
        "provenance": "human-approved bootstrap grant",
        "validity": {"expires_at": "2027-01-01T00:00:00Z"},
    }
    grant.update(updates)
    return grant


def _grant_errors(grant):
    return list(PERMISSION_GRANT_VALIDATOR.iter_errors(grant))


def test_unknown_permission_is_rejected_by_grant_contract():
    assert _grant_errors(_grant(permission="unknown.permission"))


def test_missing_workspace_is_rejected_by_grant_contract():
    grant = _grant()
    del grant["workspace"]

    assert _grant_errors(grant)


def test_empty_scope_is_rejected_by_grant_contract():
    assert _grant_errors(_grant(scope={}))


def test_valid_scoped_git_merge_grant_is_accepted():
    assert _grant_errors(_grant()) == []


def test_unknown_grant_fields_are_rejected():
    assert _grant_errors(_grant(unexpected_field="not allowed"))


def test_grant_scope_and_selectors_reject_wildcards():
    assert _grant_errors(_grant(scope={"resource": "*"}))
    assert _grant_errors(_grant(principal="*"))


def test_grant_permission_enum_matches_canonical_vocabulary():
    vocabulary = json.loads(
        (ROOT / "rig-build" / "architecture" / "permission-vocabulary.json").read_text()
    )

    assert PERMISSION_GRANT_SCHEMA["properties"]["permission"]["enum"] == vocabulary["permissions"]


def _evaluator_grant(**updates):
    grant = _grant()
    grant["validity"] = {"expires_at": "2027-01-01T00:00:00Z"}
    grant.update(updates)
    return grant


def _grant_sets(**updates):
    grants = [_evaluator_grant()]
    return {
        "agent": list(updates.get("agent", grants)),
        "workflow": list(updates.get("workflow", grants)),
        "workspace": list(updates.get("workspace", grants)),
    }


def _evaluate(
    grant_sets=None,
    *,
    tool_status="active",
    now="2026-12-08T00:00:00Z",
    approval_repository=None,
    approval_required=False,
    fingerprint=None,
):
    from datetime import datetime

    parsed_now = datetime.fromisoformat(now.replace("Z", "+00:00"))
    return evaluate_permission(
        principal="agent.idris",
        workflow="workflow.rig_build",
        workspace="workspace.rig_build",
        permission="git.merge",
        scope={"resource": "repository", "branch": "codex/rig-0001"},
        grant_sets=_grant_sets() if grant_sets is None else grant_sets,
        tool_registration={"id": "git.merge", "status": tool_status, "permissions": ["git.merge"]},
        now=parsed_now,
        approval_repository=approval_repository,
        approval_required=approval_required,
        fingerprint=fingerprint,
    )


def test_missing_grant_layer_is_denied():
    grant_sets = _grant_sets()
    del grant_sets["workspace"]

    decision = _evaluate(grant_sets)

    assert (decision.allowed, decision.reason_code) == (False, "missing_grant_layer")


def test_matching_allows_at_all_three_layers_are_allowed():
    decision = _evaluate()

    assert (decision.allowed, decision.reason_code) == (True, "allowed")


def test_matching_deny_at_any_layer_overrides_allows():
    grant_sets = _grant_sets(workflow=[_evaluator_grant(effect="deny")])

    decision = _evaluate(grant_sets)

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_inactive_tool_registration_is_denied():
    decision = _evaluate(tool_status="planned")

    assert (decision.allowed, decision.reason_code) == (False, "tool_not_active")


def test_expired_allow_grant_is_denied():
    expired = _evaluator_grant(validity={"expires_at": "2026-12-07T23:59:59Z"})
    decision = _evaluate(_grant_sets(agent=[expired]))

    assert (decision.allowed, decision.reason_code) == (False, "grant_expired")


class _MemoryApprovalLookup:
    def __init__(self, records):
        self._records = records

    def lookup(self, approval_ref):
        return self._records.get(approval_ref)


def _approval(**updates):
    record = {
        "approval_ref": "approval-001",
        "principal": "agent.idris",
        "action": "git.merge",
        "resource": {"resource": "repository", "branch": "codex/rig-0001"},
        "fingerprint": "sha256:source-123",
        "approved_by": "david",
        "expires_at": "2026-12-09T00:00:00Z",
    }
    record.update(updates)
    return record


def _approval_decision(approval_record, *, approver_store=True, now="2026-12-08T00:00:00Z", fingerprint="sha256:source-123"):
    grant_sets = _grant_sets(agent=[_evaluator_grant(approval_ref="approval-001")])
    store = _MemoryApprovalLookup({"approval-001": approval_record}) if approver_store else None
    decision = _evaluate(
        grant_sets,
        now=now,
        approval_repository=store,
        approval_required=True,
        fingerprint=fingerprint,
    )
    return decision


def test_wrong_branch_approval_is_denied():
    record = _approval(resource={"resource": "repository", "branch": "release"})

    decision = _approval_decision(record)

    assert (decision.allowed, decision.reason_code) == (False, "approval_context_mismatch")


def test_fingerprint_mismatch_approval_is_denied():
    decision = _approval_decision(_approval(), fingerprint="sha256:different-source")

    assert (decision.allowed, decision.reason_code) == (False, "approval_context_mismatch")


def test_expired_approval_is_denied():
    decision = _approval_decision(_approval(expires_at="2026-12-07T23:59:59Z"))

    assert (decision.allowed, decision.reason_code) == (False, "approval_expired")


def test_self_issued_approval_is_denied():
    decision = _approval_decision(_approval(approved_by="agent.idris"))

    assert (decision.allowed, decision.reason_code) == (False, "self_approval")


def test_valid_matching_approval_is_allowed():
    decision = _approval_decision(_approval())

    assert (decision.allowed, decision.reason_code) == (True, "allowed")


def test_required_approval_without_repository_fails_closed():
    decision = _approval_decision(_approval(), approver_store=False)

    assert (decision.allowed, decision.reason_code) == (False, "approval_store_unavailable")


def test_required_approval_without_reference_fails_closed():
    decision = _evaluate(approval_required=True)

    assert (decision.allowed, decision.reason_code) == (False, "approval_required")


def test_decision_record_is_valid_and_does_not_echo_secret_input():
    secret = "secret-value-should-not-appear"
    decision = _approval_decision(
        _approval(untrusted_secret=secret),
        fingerprint=secret,
    )
    record = decision.to_record()

    assert list(PERMISSION_DECISION_VALIDATOR.iter_errors(record)) == []
    assert secret not in json.dumps(record)


def test_approval_store_exception_is_redacted_from_denial_record():
    class BrokenStore:
        def lookup(self, approval_ref):
            raise RuntimeError("api_key=secret-value")

    grant_sets = _grant_sets(agent=[_evaluator_grant(approval_ref="approval-001")])
    decision = _evaluate(
        grant_sets,
        approval_repository=BrokenStore(),
        approval_required=True,
        fingerprint="sha256:source-123",
    )

    assert (decision.allowed, decision.reason_code) == (False, "approval_store_unavailable")
    assert "secret-value" not in json.dumps(decision.to_record())


def test_filesystem_scope_allows_path_inside_workspace_with_grant(tmp_path):
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    target = root / "src" / "a.py"
    target.write_text("# safe\n")

    decision = check_filesystem_scope(
        target,
        workspace_root=root,
        grant_root=root / "src",
        operation="filesystem.read",
    )

    assert decision.allowed
    assert decision.canonical_path == target.resolve()

    out_of_grant = check_filesystem_scope(
        root / "private.txt",
        workspace_root=root,
        grant_root=root / "src",
        operation="filesystem.read",
    )
    assert (out_of_grant.allowed, out_of_grant.reason_code) == (False, "explicit_deny")


def test_filesystem_scope_rejects_parent_traversal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    decision = check_filesystem_scope(
        "../outside",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.read",
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_filesystem_scope_rejects_symlink_escape(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    (outside / "a.py").write_text("# external\n")

    decision = check_filesystem_scope(
        root / "escape" / "a.py",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.read",
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_filesystem_scope_rejects_missing_child_under_escaping_symlink(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)

    decision = check_filesystem_scope(
        root / "escape" / "not-created.txt",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.create",
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_filesystem_scope_rejects_unrelated_workspace(tmp_path):
    root = tmp_path / "root"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()

    decision = check_filesystem_scope(
        other / "file.txt",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.read",
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_constitution_write_requires_explicit_approval(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = root / "governance" / "constitution.md"
    canonical_target = target.resolve(strict=False)
    scope = {"resource": "filesystem", "path": str(canonical_target)}
    fingerprint = "sha256:constitution-change"
    approval_grant = _evaluator_grant(
        permission="filesystem.write",
        scope=scope,
        approval_ref="approval-constitution",
    )
    grants = {
        "agent": [approval_grant],
        "workflow": [_evaluator_grant(permission="filesystem.write", scope=scope)],
        "workspace": [_evaluator_grant(permission="filesystem.write", scope=scope)],
    }
    approval = _approval(
        approval_ref="approval-constitution",
        action="filesystem.write",
        resource=scope,
        fingerprint=fingerprint,
    )
    approved = evaluate_permission(
        principal="agent.idris",
        workflow="workflow.rig_build",
        workspace="workspace.rig_build",
        permission="filesystem.write",
        scope=scope,
        grant_sets=grants,
        tool_registration={"id": "filesystem.write", "status": "active", "permissions": ["filesystem.write"]},
        now=datetime.fromisoformat("2026-12-08T00:00:00+00:00"),
        approval_repository=_MemoryApprovalLookup({"approval-constitution": approval}),
        approval_required=True,
        fingerprint=fingerprint,
    )

    denied = check_filesystem_scope(
        "governance/constitution.md",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.write",
    )
    allowed = check_filesystem_scope(
        "governance/constitution.md",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.write",
        approval=approved,
        fingerprint=fingerprint,
    )

    assert (denied.allowed, denied.reason_code) == (False, "approval_required")
    assert allowed.allowed


def test_constitution_write_rejects_approval_for_another_resource(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    mismatched_approval = PermissionDecision(
        True,
        "allowed",
        ("filesystem.write", (("path", "/elsewhere"), ("resource", "filesystem")), "sha256:x"),
    )

    decision = check_filesystem_scope(
        "governance/constitution.md",
        workspace_root=root,
        grant_root=root,
        operation="filesystem.write",
        approval=mismatched_approval,
        fingerprint="sha256:x",
    )

    assert (decision.allowed, decision.reason_code) == (False, "approval_required")


def test_filesystem_scope_can_be_rechecked_after_symlink_change(tmp_path):
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = root / "src" / "new.py"
    before = check_filesystem_scope(
        target,
        workspace_root=root,
        grant_root=root,
        operation="filesystem.create",
    )
    (root / "src").rmdir()
    (root / "src").symlink_to(outside, target_is_directory=True)

    immediately_before_effect = check_filesystem_scope(
        target,
        workspace_root=root,
        grant_root=root,
        operation="filesystem.create",
    )

    assert before.allowed
    assert (immediately_before_effect.allowed, immediately_before_effect.reason_code) == (
        False,
        "explicit_deny",
    )


def _make_git_repo(repo, ref="refs/heads/codex/task"):
    repo.mkdir(parents=True)
    git_dir = repo / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_text(f"ref: {ref}\n")
    return git_dir


def test_candidate_git_branch_is_permitted():
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory) / "repo"
        common_dir = _make_git_repo(repo)

        decision = check_git_scope(
            repo,
            expected_common_dir=common_dir,
            allowed_refs=["refs/heads/codex/task"],
        )

    assert (decision.allowed, decision.reason_code) == (True, "allowed")


def test_main_git_branch_is_denied_when_only_candidate_ref_is_granted(tmp_path):
    repo = tmp_path / "repo"
    common_dir = _make_git_repo(repo, "refs/heads/main")

    decision = check_git_scope(
        repo,
        expected_common_dir=common_dir,
        allowed_refs=["refs/heads/codex/task"],
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_unrelated_git_repository_is_denied(tmp_path):
    expected = tmp_path / "expected"
    unrelated = tmp_path / "unrelated"
    expected_common = _make_git_repo(expected)
    _make_git_repo(unrelated)

    decision = check_git_scope(
        unrelated,
        expected_common_dir=expected_common,
        allowed_refs=["refs/heads/codex/task"],
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_linked_worktree_uses_matching_git_common_dir(tmp_path):
    common_dir = tmp_path / "repo.git"
    worktree = tmp_path / "worktree"
    admin_dir = common_dir / "worktrees" / "task"
    common_dir.mkdir()
    admin_dir.mkdir(parents=True)
    worktree.mkdir()
    (admin_dir / "HEAD").write_text("ref: refs/heads/codex/task\n")
    (admin_dir / "commondir").write_text("../..\n")
    (worktree / ".git").write_text(f"gitdir: {admin_dir}\n")

    decision = check_git_scope(
        worktree,
        expected_common_dir=common_dir,
        allowed_refs=["refs/heads/codex/task"],
    )

    assert (decision.allowed, decision.reason_code) == (True, "allowed")


def _make_executable(path):
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def test_unlisted_executable_is_denied(tmp_path):
    executable = _make_executable(tmp_path / "tool")
    other = _make_executable(tmp_path / "other")

    decision = check_executable_scope(
        executable,
        ["--version"],
        allowed_executables=[other],
        allowed_argv=[["--version"]],
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_listed_executable_requires_matching_argv_rule(tmp_path):
    executable = _make_executable(tmp_path / "tool")

    allowed = check_executable_scope(
        executable,
        ["--version"],
        allowed_executables=[executable],
        allowed_argv=[["--version"]],
    )
    disallowed_argv = check_executable_scope(
        executable,
        ["--config", "untrusted.json"],
        allowed_executables=[executable],
        allowed_argv=[["--version"]],
    )

    assert (allowed.allowed, allowed.reason_code) == (True, "allowed")
    assert (disallowed_argv.allowed, disallowed_argv.reason_code) == (False, "explicit_deny")


def test_unlisted_endpoint_port_is_denied():
    decision = check_endpoint_scope(
        "https://api.example.test:8443/run",
        allowed_endpoints=["https://api.example.test:443"],
    )

    assert (decision.allowed, decision.reason_code) == (False, "explicit_deny")


def test_endpoint_requires_explicit_origin_and_port():
    decision = check_endpoint_scope(
        "https://api.example.test/run",
        allowed_endpoints=["https://api.example.test:443"],
    )

    assert (decision.allowed, decision.reason_code) == (False, "invalid_request")


def test_redirects_must_be_explicitly_allowed_and_listed():
    denied_redirect = check_endpoint_scope(
        "https://api.example.test:443/run",
        allowed_endpoints=["https://api.example.test:443"],
        redirect_to="https://other.example.test:443/result",
    )
    allowed_redirect = check_endpoint_scope(
        "https://api.example.test:443/run",
        allowed_endpoints=["https://api.example.test:443"],
        redirect_to="https://api.example.test:443/result",
        allow_redirects=True,
    )

    assert (denied_redirect.allowed, denied_redirect.reason_code) == (False, "explicit_deny")
    assert (allowed_redirect.allowed, allowed_redirect.reason_code) == (True, "allowed")


def _prepare_root(root: Path, permissions=None):
    for schema_name in (
        "tool-manifest.v1.schema.json",
        "skill-manifest.v1.schema.json",
        "agent-manifest.v1.schema.json",
        "permission-vocabulary.v1.schema.json",
        "tool-side-effects.v1.schema.json",
    ):
        (root / "contracts").mkdir(exist_ok=True)
        shutil.copy(ROOT / "contracts" / schema_name, root / "contracts")
    vocabulary = root / "rig-build" / "architecture" / "permission-vocabulary.json"
    vocabulary.parent.mkdir(parents=True)
    vocabulary.write_text(json.dumps({
        "decision_ref": "SD-029",
        "design_status": "approved",
        "permissions": permissions or ["filesystem.read", "git.merge"],
        "enforcement": "fixture policy",
    }))
    (root / "tools").mkdir(exist_ok=True)
    (root / "skills").mkdir(exist_ok=True)
    (root / "agents").mkdir(exist_ok=True)


def _manifest(**updates):
    value = {
        "id": "demo.run",
        "version": "1.0.0",
        "status": "planned",
        "execution_type": "deterministic",
        "entrypoint": None,
    }
    value.update(updates)
    return value


def test_planned_manifest_may_omit_permissions():
    assert validate_tool_manifest(_manifest()) == []


def test_approved_permission_ids_are_accepted():
    errors = validate_tool_manifest(_manifest(permissions=["filesystem.read", "git.merge"]))

    assert errors == []


@pytest.mark.parametrize("permission", ["filesystem.*", "FILESYSTEM.READ", "unknown.permission"])
def test_noncanonical_permission_ids_are_rejected_at_item(permission):
    errors = validate_tool_manifest(_manifest(permissions=[permission]))

    assert any("permissions.0" in error for error in errors)


def test_duplicate_permission_ids_are_rejected():
    errors = validate_tool_manifest(_manifest(permissions=["filesystem.read", "filesystem.read"]))

    assert any("permissions" in error and "non-unique" in error for error in errors)


def test_permissions_must_be_an_array_of_strings():
    wrong_container = validate_tool_manifest(_manifest(permissions="filesystem.read"))
    wrong_item = validate_tool_manifest(_manifest(permissions=[None]))

    assert any("permissions" in error and "not of type 'array'" in error for error in wrong_container)
    assert any("permissions.0" in error and "not of type 'string'" in error for error in wrong_item)


def test_active_manifest_requires_explicit_permissions():
    errors = validate_tool_manifest(_manifest(
        status="active",
        entrypoint="engine.demo:run",
        side_effects=[],
        recovery="none",
    ))

    assert any("permissions" in error and "required property" in error for error in errors)


def test_active_empty_permissions_are_accepted_with_valid_binding(tmp_path):
    _prepare_root(tmp_path)
    module = tmp_path / "engine" / "demo.py"
    module.parent.mkdir()
    module.write_text("def run():\n    return None\n")
    manifest_dir = tmp_path / "tools" / "demo" / "manifests"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "run.json").write_text(json.dumps(_manifest(
        status="active",
        entrypoint="engine.demo:run",
        permissions=[],
        side_effects=[],
        recovery="none",
    )))

    assert validate_registry(tmp_path) == []


def test_manifest_validation_uses_the_selected_root_vocabulary(tmp_path):
    _prepare_root(tmp_path, permissions=["custom.use"])

    assert validate_tool_manifest(_manifest(permissions=["custom.use"]), root=tmp_path) == []
    errors = validate_tool_manifest(_manifest(permissions=["filesystem.read"]), root=tmp_path)

    assert any("permissions.0" in error for error in errors)


def test_missing_permission_vocabulary_fails_closed(tmp_path):
    _prepare_root(tmp_path)
    (tmp_path / "rig-build" / "architecture" / "permission-vocabulary.json").unlink()

    errors = validate_tool_manifest(_manifest(permissions=["filesystem.read"]), root=tmp_path)

    assert any("permission vocabulary is missing" in error and "fails closed" in error for error in errors)


def test_invalid_permission_vocabulary_fails_closed(tmp_path):
    _prepare_root(tmp_path, permissions=["filesystem.read", "filesystem.read"])

    errors = validate_tool_manifest(_manifest(permissions=["filesystem.read"]), root=tmp_path)

    assert any("canonical permission vocabulary is invalid" in error and "fails closed" in error for error in errors)
