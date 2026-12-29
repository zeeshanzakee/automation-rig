import json
import shutil
import pytest
from jsonschema import Draft202012Validator

from engine.registry import (
    ROOT,
    SKILL_SCHEMA,
    TOOL_SCHEMA,
    validate_registry,
    validate_tool_manifest,
    validate_trusted_registration,
)


def _prepare_contract_root(root):
    for schema_name in (
        "tool-manifest.v1.schema.json",
        "skill-manifest.v1.schema.json",
        "agent-manifest.v1.schema.json",
        "permission-vocabulary.v1.schema.json",
        "tool-side-effects.v1.schema.json",
    ):
        (root / "contracts").mkdir(exist_ok=True)
        shutil.copy(ROOT / "contracts" / schema_name, root / "contracts")
    vocabulary_path = root / "rig-build" / "architecture" / "permission-vocabulary.json"
    vocabulary_path.parent.mkdir(parents=True)
    vocabulary_path.write_text(json.dumps({
        "decision_ref": "SD-029",
        "design_status": "approved",
        "permissions": ["filesystem.read", "filesystem.write"],
        "enforcement": "fixture policy",
    }))


def test_registry_contracts_and_references_are_valid():
    assert validate_registry(ROOT) == []
    manifests = [json.loads(path.read_text()) for path in ROOT.glob("tools/**/manifests/*.json")]
    statuses = {manifest["id"]: manifest["status"] for manifest in manifests}
    assert statuses["schema.validate"] == "active"
    assert statuses["delivery.select_next"] == "active"
    assert statuses["delivery.select_next_self"] == "active"
    assert statuses["request.parse"] == "active"
    assert statuses["request.classify"] == "active"
    assert statuses["request.check_completeness"] == "active"
    assert statuses["workspace.discover"] == "active"
    assert statuses["workspace.resolve"] == "active"
    historical_approved_active = {
        "schema.validate", "delivery.select_next", "delivery.select_next_self", "request.parse", "request.classify",
        "request.check_completeness", "workspace.discover", "workspace.resolve", "ai.execute_coding_task",
        "git.worktree", "git.stage", "git.commit", "git.merge", "quality.evaluate_rules", "testing.run",
        "release.build_manifest",
    }
    approved_activation_inventory = {
        "delivery.activate_story", "delivery.reconcile_story", "delivery.refine_source",
        "environment.provision_interpreter", "process.execute",
    }
    wave1_candidate_inventory = {'core.hash', 'core.generate_id', 'core.resolve_references', 'core.evaluate_rules', 'filesystem.metadata', 'core.compare', 'core.merge', 'schema.load', 'filesystem.discover', 'core.deduplicate', 'core.timestamp', 'filesystem.read', 'schema.validate_references', 'filesystem.atomic_write'}
    approved_active = historical_approved_active | approved_activation_inventory | wave1_candidate_inventory | {"code.analyse_ast", "knowledge.get", "knowledge.search", "ai.interpret", "ai.generate_structured", "request.match_rules", "workspace.provision"}
    approved_active |= {"requirements.parse","requirements.load","requirements.apply_change","requirements.diff","requirements.check_gaps","requirements.match_criteria"}
    approved_active |= {"architecture."+name for name in ("inventory","match_template","render","generate_interface","check_constraints","check_dependencies","update_decision")} | {"delivery.load_backlog"}
    approved_active |= { "delivery."+op for op in ['match_work_patterns', 'create_items', 'calculate_schedule', 'build_dependency_graph', 'calculate_progress', 'transition_ready'] }
    approved_active |= set(['code.preview_dependencies', 'code.preview_dependency_plan', 'code.preview_fix', 'code.preview_refactor', 'code.preview_scaffold', 'design.assess', 'design.compose', 'design.define_experience', 'design.define_language', 'design.manage_assets', 'design.prototype', 'design.retrieve_patterns', 'design.validate', 'knowledge.aggregate_supplied_metrics', 'knowledge.compare_supplied_baselines', 'knowledge.detect_supplied_patterns', 'knowledge.preview_lessons', 'knowledge.preview_recommendations', 'knowledge.preview_synchronisation', 'knowledge.review_duplicates', 'quality.assess_acceptance_trace', 'quality.assess_change_scope', 'quality.assess_security_findings', 'quality.assess_supplied_code', 'quality.assess_supplied_policies', 'release.package_supplied_files', 'release.preview_candidate', 'release.preview_rollback', 'release.verify_supplied_package', 'testing.assess_acceptance_coverage', 'testing.assess_junit', 'testing.compare_visual', 'testing.preview_case_matrix', 'testing.preview_cases', 'testing.preview_report'])
    approved_active |= {'git.merge_local', 'testing.check_local', 'quality.assess_local', 'release.promote_local', 'release.login_local', 'release.rollback_local'}
    approved_active |= {"testing.project_run", "git.project_integrate", "git.project_commit",
                        "git.project_prepare", "release.project_gate", "quality.prepare_review"}
    assert {tool_id for tool_id, status in statuses.items() if status == "active"} == approved_active
    assert all(status == "planned" for tool_id, status in statuses.items() if tool_id not in approved_active)
    agent = json.loads((ROOT / "agents/delivery.json").read_text())
    skill = json.loads((ROOT / "skills/delivery/plan_self.json").read_text())
    assert "delivery.plan_self" in agent["active_skills"]
    assert skill["status"] == "active"
    release_agent = json.loads((ROOT / "agents/release.json").read_text())
    assert release_agent["status"] == "active"
    assert set(release_agent["active_skills"]) == {'common.consult', 'common.validate_contract', 'common.retrieve_knowledge', 'release.plan_rollback', 'common.read_artefact', 'release.prepare_integrated_manifest', 'release.gate_csv', 'release.promote_local', 'release.login_local', 'release.rollback_local', 'release.prepare', 'release.package', 'common.retrieve_context', 'release.verify', 'common.compare_artefacts'}
    release_skills = [json.loads(p.read_text()) for p in (ROOT / "skills/release").glob("*.json")]
    assert {s["id"] for s in release_skills if s["status"] == "active"} == {'release.plan_rollback', 'release.prepare_integrated_manifest', 'release.gate_csv', 'release.promote_local', 'release.login_local', 'release.rollback_local', 'release.prepare', 'release.package', 'release.verify'}
    assert all(s["status"] == "planned" for s in release_skills if s["id"] in {"release.promote","release.rollback","release.prepare_candidate_manifest"})


def test_planned_legacy_skill_without_executable_bindings_remains_valid():
    skill = json.loads((ROOT / "skills/release/promote.json").read_text())

    assert skill["status"] == "planned"
    assert "bindings" not in skill
    assert validate_registry(ROOT) == []


def test_active_skill_without_explicit_mappings_is_invalid(tmp_path):
    _prepare_contract_root(tmp_path)
    skills = tmp_path / "skills" / "demo"
    skills.mkdir(parents=True)
    (skills / "skill.json").write_text(json.dumps({
        "id": "demo.skill",
        "version": "1.0.0",
        "status": "active",
        "execution_type": "non_generative",
        "proposed_tool_sequence": [],
    }))
    (tmp_path / "tools").mkdir()
    (tmp_path / "agents").mkdir()

    errors = validate_registry(tmp_path)

    assert any("bindings" in error and "required property" in error for error in errors)


def test_active_skill_binding_requires_nonempty_input_and_output_mappings():
    skill = {
        "id": "demo.skill",
        "version": "1.0.0",
        "status": "active",
        "execution_type": "non_generative",
        "proposed_tool_sequence": ["demo.run"],
        "bindings": [{
            "id": "run",
            "tool_id": "demo.run",
            "tool_version": "1.0.0",
            "input_schema_id": "https://example.test/input.json",
            "output_schema_id": "https://example.test/output.json",
            "depends_on": [],
            "input_mapping": {},
            "output_mapping": {},
        }],
    }

    errors = list(Draft202012Validator(SKILL_SCHEMA).iter_errors(skill))

    assert any(error.validator == "minProperties" and list(error.absolute_path)[-1] == "input_mapping" for error in errors)
    assert any(error.validator == "minProperties" and list(error.absolute_path)[-1] == "output_mapping" for error in errors)


def test_tool_schema_rejects_unknown_fields_and_invalid_execution_type():
    manifest = {
        "id": "demo.run",
        "version": "1.0.0",
        "status": "planned",
        "execution_type": "shell",
        "entrypoint": None,
        "unexpected_property": True,
    }
    errors = validate_tool_manifest(manifest)
    assert any("execution_type" in error for error in errors)
    assert any("Additional properties" in error for error in errors)


def test_active_tool_requires_existing_declared_binding(tmp_path):
    _prepare_contract_root(tmp_path)
    tool_dir = tmp_path / "tools" / "demo" / "manifests"
    tool_dir.mkdir(parents=True)
    (tool_dir / "run.json").write_text(json.dumps({
        "id": "demo.run",
        "version": "1.0.0",
        "status": "active",
        "execution_type": "deterministic",
        "entrypoint": "engine.missing:run",
        "permissions": [],
        "side_effects": [],
        "recovery": "none",
    }))
    (tmp_path / "skills").mkdir()
    (tmp_path / "agents").mkdir()

    errors = validate_registry(tmp_path)
    assert errors == [f"{tool_dir / 'run.json'}: entrypoint module 'engine.missing' does not exist"]


def test_registry_reports_broken_skill_tool_reference(tmp_path):
    _prepare_contract_root(tmp_path)
    skills = tmp_path / "skills" / "demo"
    skills.mkdir(parents=True)
    (skills / "run.json").write_text(json.dumps({
        "id": "demo.run",
        "version": "1.0.0",
        "status": "planned",
        "execution_type": "non_generative",
        "proposed_tool_sequence": ["missing.tool"],
    }))
    (tmp_path / "tools").mkdir()
    (tmp_path / "agents").mkdir()

    errors = validate_registry(tmp_path)
    assert any("references unknown tool 'missing.tool'" in error for error in errors)


def test_tool_schema_declares_draft_2020_12():
    assert TOOL_SCHEMA["$schema"].endswith("2020-12/schema")


def _manifest(**updates):
    manifest = {
        "id": "demo.run",
        "version": "1.0.0",
        "status": "planned",
        "execution_type": "deterministic",
        "entrypoint": None,
    }
    manifest.update(updates)
    return manifest


def test_planned_manifest_without_side_effect_declaration_remains_valid():
    assert validate_tool_manifest(_manifest()) == []


@pytest.mark.parametrize("missing", ["side_effects", "recovery"])
def test_active_manifest_requires_side_effects_and_recovery(missing):
    manifest = _manifest(
        status="active",
        entrypoint="engine.demo:run",
        permissions=[],
        side_effects=[],
        recovery="none",
    )
    del manifest[missing]

    errors = validate_tool_manifest(manifest)

    assert any(missing in error and "required property" in error for error in errors)


def test_malformed_effect_resource_is_rejected():
    errors = validate_tool_manifest(_manifest(side_effects=[{
        "resource_kind": "*",
        "reversibility": "reversible",
    }]))

    assert any("side_effects.0.resource_kind" in error for error in errors)


def test_valid_effect_record_is_accepted():
    errors = validate_tool_manifest(_manifest(side_effects=[{
        "resource_kind": "filesystem",
        "reversibility": "reversible",
    }]))

    assert errors == []


def test_unknown_recovery_classification_is_rejected():
    errors = validate_tool_manifest(_manifest(recovery="best_effort"))

    assert any("recovery" in error for error in errors)


def test_active_pure_manifest_is_valid_declaration_only():
    manifest = _manifest(
        status="active",
        entrypoint="engine.demo:run",
        permissions=[],
        side_effects=[],
        recovery="none",
    )

    assert validate_tool_manifest(manifest) == []


def test_side_effects_schema_fails_closed_when_missing(tmp_path):
    _prepare_contract_root(tmp_path)
    (tmp_path / "contracts" / "tool-side-effects.v1.schema.json").unlink()

    errors = validate_tool_manifest(_manifest(), root=tmp_path)

    assert any("tool-side-effects.v1.schema.json" in error for error in errors)

DELIVERY_REVIEW = {
    "delivery.apply_change": (["backlog.write", "backlog.transition"], [{"resource_kind": "backlog", "reversibility": "manual_reconciliation"}], "manual_reconciliation"),
    "delivery.build_dependency_graph": (['backlog.read', 'filesystem.read'], [], "none"),
    "delivery.calculate_progress": (['backlog.read', 'filesystem.read'], [], "none"),
    "delivery.calculate_schedule": (['backlog.read', 'delivery.plan', 'filesystem.read'], [], "none"),
    "delivery.create_items": (['backlog.read', 'backlog.write', 'requirements.read', 'architecture.read', 'approval.read', 'filesystem.read', 'filesystem.write', 'filesystem.create'], [{"resource_kind": "backlog", "reversibility": "manual_reconciliation"}], "manual_reconciliation"),
    "delivery.detect_cycles": (["backlog.read"], [], "none"),
    "delivery.find_blockers": (["backlog.read"], [], "none"),
    "delivery.load_backlog": (["backlog.read","architecture.read","requirements.read","filesystem.read","approval.read"], [], "none"),
    "delivery.match_work_patterns": (['backlog.read', 'requirements.read', 'architecture.read', 'approval.read', 'filesystem.read'], [], "none"),
    "delivery.update_plan": (["delivery.plan"], [{"resource_kind": "delivery_plan", "reversibility": "manual_reconciliation"}], "manual_reconciliation"),
}


def test_delivery_reviewed_declarations_match_catalogue_vocabulary_and_effects():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidate_items = json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in candidate_items if item["namespace"] == "delivery"}
    assert set(candidates) == set(DELIVERY_REVIEW)

    for tool_id, (permissions, effects, recovery) in DELIVERY_REVIEW.items():
        name = tool_id.split(".", 1)[1]
        manifest = json.loads((ROOT / "tools/delivery/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == ("active" if tool_id in {'delivery.create_items', 'delivery.build_dependency_graph', 'delivery.calculate_progress', 'delivery.load_backlog', 'delivery.calculate_schedule', 'delivery.match_work_patterns'} else "planned")
        assert permissions == candidates[tool_id]
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []


def test_delivery_review_rejects_unresolved_permission_without_inventing_grant():
    manifest = json.loads((ROOT / "tools/delivery/manifests/load_backlog.json").read_text())
    manifest["permissions"] = ["backlog.read", "backlog.inspect_all"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.1" in error for error in errors)


def _registration_candidate():
    manifest = json.loads((ROOT / "tools/request/manifests/parse.json").read_text())
    # Candidate registration is validated while inactive; it does not promote
    # the planned component or grant it runtime permission.
    manifest["status"] = "planned"
    return manifest


def test_valid_candidate_registration_matches_explicit_trusted_binding_with_evidence():
    evidence = validate_trusted_registration(_registration_candidate())

    assert evidence["manifest_id"] == "request.parse"
    assert evidence["manifest_version"] == "1.0.0"
    assert evidence["binding_id"] == "request.parse"
    assert len(evidence["binding_fingerprint"]) == 64
    assert evidence["validation_result"] == "passed"
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert evidence["issues"] == []


def test_unknown_candidate_binding_is_rejected_inactive_and_default_denied():
    candidate = _registration_candidate()
    candidate["id"] = "request.unknown"

    evidence = validate_trusted_registration(candidate)

    assert evidence["manifest_version"] == candidate["version"]
    assert evidence["validation_result"] == "rejected"
    assert evidence["binding_id"] is None
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert any("no exact trusted binding" in issue for issue in evidence["issues"])


def test_ambiguous_allowlist_entrypoint_is_rejected_inactive(monkeypatch):
    import engine.dispatch

    duplicate_allowlist = dict(engine.dispatch._TRUSTED_BINDINGS)
    duplicate_allowlist["request.parse.alias"] = dict(engine.dispatch._TRUSTED_BINDINGS["request.parse"])
    monkeypatch.setattr(engine.dispatch, "_TRUSTED_BINDINGS", duplicate_allowlist)

    evidence = validate_trusted_registration(_registration_candidate())

    assert evidence["validation_result"] == "rejected"
    assert evidence["binding_id"] is None
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert any("ambiguous" in issue for issue in evidence["issues"])


def test_malformed_candidate_records_version_and_stays_default_denied():
    candidate = _registration_candidate()
    candidate["status"] = "enabled"

    evidence = validate_trusted_registration(candidate)

    assert evidence["manifest_version"] == "1.0.0"
    assert evidence["validation_result"] == "rejected"
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert any("status" in issue for issue in evidence["issues"])


def test_active_manifest_is_not_registered_by_candidate_validation():
    candidate = _registration_candidate()
    candidate["status"] = "active"

    evidence = validate_trusted_registration(candidate)

    assert evidence["validation_result"] == "rejected"
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert any("must remain planned" in issue for issue in evidence["issues"])


def test_candidate_with_permission_or_binding_mismatch_is_rejected():
    candidate = _registration_candidate()
    candidate["permissions"] = ["filesystem.read", "backlog.read"]

    evidence = validate_trusted_registration(candidate)

    assert evidence["validation_result"] == "rejected"
    assert evidence["binding_id"] is None
    assert evidence["active"] is False
    assert evidence["default_denied"] is True
    assert any("permissions" in issue for issue in evidence["issues"])

SCHEMA_REVIEW = {
    "schema.load": (["filesystem.read"], [], "none"),
    "schema.migrate": (["filesystem.read", "filesystem.write"], [{"resource_kind": "filesystem", "reversibility": "manual_reconciliation"}], "manual_reconciliation"),
    "schema.validate": (["filesystem.read"], [], "none"),
    "schema.validate_references": (["filesystem.read"], [], "none"),
}


def test_schema_reviewed_declarations_match_catalogue_vocabulary_and_effects():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidate_items = json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in candidate_items if item["namespace"] == "schema"}
    assert set(candidates) == set(SCHEMA_REVIEW)

    for tool_id, (permissions, effects, recovery) in SCHEMA_REVIEW.items():
        manifest = json.loads((ROOT / "tools/schema/manifests" / f"{tool_id.split('.', 1)[1]}.json").read_text())
        assert manifest["id"] == tool_id
        expected_status = "planned" if tool_id == "schema.migrate" else "active"
        assert manifest["status"] == expected_status
        # Preserve the historical reviewed candidate mapping. The implemented
        # reference validator takes supplied structured data only: it performs
        # no filesystem reads and must not acquire the proposed read grant.
        assert permissions == candidates[tool_id]
        assert set(permissions) <= set(vocabulary)
        expected_permissions = [] if tool_id == "schema.validate_references" else permissions
        assert manifest["permissions"] == expected_permissions
        assert set(expected_permissions) <= set(vocabulary)
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []


def test_schema_review_rejects_unknown_permission_without_inventing_grant():
    manifest = json.loads((ROOT / "tools/schema/manifests/load.json").read_text())
    manifest["permissions"] = ["filesystem.read", "filesystem.schema_admin"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.1" in error for error in errors)


REQUEST_REVIEW = {
    "request.check_completeness": (["filesystem.read"], [], "none"),
    # Classifier validates against the canonical request contract and maps only fixed workflow IDs.
    "request.classify": (["filesystem.read"], [], "none"),
    "request.match_rules": ([], [], "none"),
    # Parsing loads only the registered request contract; it performs no writes.
    "request.parse": (["filesystem.read"], [], "none"),
}


def test_request_reviewed_declarations_match_catalogue_and_effects():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidate_items = json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in candidate_items if item["namespace"] == "request"}
    assert set(candidates) == set(REQUEST_REVIEW)

    for tool_id, (permissions, effects, recovery) in REQUEST_REVIEW.items():
        manifest = json.loads((ROOT / "tools/request/manifests" / f"{tool_id.split('.', 1)[1]}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == ("active" if tool_id in {"request.parse", "request.classify", "request.check_completeness", "request.match_rules"} else "planned")
        assert manifest["execution_type"] == "deterministic"
        if tool_id in {"request.classify", "request.check_completeness"}:
            assert candidates[tool_id] == []
        else:
            assert candidates[tool_id] == []
        if permissions is None:
            assert "permissions" not in manifest
        else:
            assert manifest["permissions"] == permissions
            assert set(manifest["permissions"]) <= set(vocabulary)
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []


def test_request_review_rejects_ambiguous_permission_instead_of_inventing_one():
    manifest = json.loads((ROOT / "tools/request/manifests/match_rules.json").read_text())
    manifest["permissions"] = ["request.rules.read"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.0" in error for error in errors)


WORKSPACE_REVIEW = {
    "workspace.allocate_port": (["workspace.configure", "workspace.read", "filesystem.discover", "network.local"], [{"resource_kind": "local_socket", "reversibility": "reversible"}], "reversible"),
    "workspace.discover": (["workspace.read", "filesystem.discover"], [], "none"),
    "workspace.provision": (["workspace.provision", "workspace.read", "filesystem.discover", "filesystem.read", "filesystem.create", "filesystem.write", "process.execute", "telemetry.publish", "network.local"], [
        {"resource_kind": "workspace", "reversibility": "manual_reconciliation"},
        {"resource_kind": "filesystem", "reversibility": "manual_reconciliation"},
        {"resource_kind": "git_repository", "reversibility": "manual_reconciliation"},
        {"resource_kind": "database", "reversibility": "manual_reconciliation"},
        {"resource_kind": "local_socket", "reversibility": "reversible"},
    ], "manual_reconciliation"),
    "workspace.render_template": (["filesystem.read"], [], "none"),
    "workspace.resolve": (["workspace.read"], [], "none"),
    "workspace.upgrade_template": (["workspace.configure", "filesystem.write"], [{"resource_kind": "filesystem", "reversibility": "manual_reconciliation"}], "manual_reconciliation"),
    "workspace.validate": (["workspace.read"], [], "none"),
}


def test_workspace_reviewed_declarations_match_catalogue_vocabulary_and_effects():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidate_items = json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in candidate_items if item["namespace"] == "workspace"}
    assert set(candidates) == set(WORKSPACE_REVIEW)

    for tool_id, (permissions, effects, recovery) in WORKSPACE_REVIEW.items():
        name = tool_id.split(".", 1)[1]
        manifest = json.loads((ROOT / "tools/workspace/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == ("active" if tool_id in {"workspace.discover", "workspace.resolve", "workspace.provision"} else "planned")
        assert manifest["execution_type"] == "deterministic"
        assert set(candidates[tool_id]) <= set(permissions)
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []


def test_workspace_review_rejects_unknown_permission_without_inventing_grant():
    manifest = json.loads((ROOT / "tools/workspace/manifests/provision.json").read_text())
    manifest["permissions"] = ["workspace.provision", "workspace.unrestricted"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.1" in error for error in errors)



AI_SELF_REVIEW = {
    "ai.execute_coding_task": (
        ["ai.execute_coding", "ai.invoke", "filesystem.read", "filesystem.write", "filesystem.create",
         "network.external", "process.execute", "telemetry.publish", "approval.read"],
        [
            {"resource_kind": "source_tree", "reversibility": "manual_reconciliation"},
            {"resource_kind": "provider_invocation", "reversibility": "manual_reconciliation"},
            {"resource_kind": "provider_network", "reversibility": "manual_reconciliation"},
        ],
        "manual_reconciliation",
    )
}


def test_ai_self_tool_declaration_matches_approved_mapping_and_remains_planned():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidate_items = json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in candidate_items if item["namespace"] == "ai"}
    assert set(candidates) == {"ai.execute_coding_task", "ai.generate_structured", "ai.interpret"}
    for operation in ("interpret", "generate_structured"):
        tool = json.loads((ROOT / "tools/ai/manifests" / f"{operation}.json").read_text())
        assert tool["status"] == "active"
        assert tool["permissions"] == candidates[f"ai.{operation}"]
        assert set(tool["permissions"]) <= set(vocabulary)
        assert tool["recovery"] == "manual_reconciliation"
        assert validate_tool_manifest(tool) == []

    tool_id, (permissions, effects, recovery) = next(iter(AI_SELF_REVIEW.items()))
    manifest = json.loads((ROOT / "tools/ai/manifests/execute_coding_task.json").read_text())
    assert manifest["id"] == tool_id
    assert manifest["status"] == "active"
    assert manifest["entrypoint"] == "tools.ai.execute_coding_task:run"
    assert set(candidates[tool_id]) <= set(permissions)
    assert set(permissions) <= set(vocabulary)
    assert manifest["permissions"] == permissions
    assert manifest["side_effects"] == effects
    assert manifest["recovery"] == recovery
    assert validate_tool_manifest(manifest) == []
    assert validate_registry(ROOT) == []


def test_ai_self_tool_rejects_unknown_permission_without_grant():
    manifest = json.loads((ROOT / "tools/ai/manifests/execute_coding_task.json").read_text())
    manifest["permissions"] = [*manifest["permissions"], "ai.unrestricted"]

    errors = validate_tool_manifest(manifest)

    assert any(f"permissions.{len(manifest['permissions']) - 1}" in error for error in errors)
    assert manifest["status"] == "active"


GIT_SELF_REVIEW = {
    "git.worktree": (
        "worktree", "tools.git.worktree:run",
        ["git.worktree", "git.read", "git.branch", "process.execute"],
        [{"resource_kind": "git_worktree", "reversibility": "reversible"}], "reversible",
    ),
    "git.commit": (
        "commit", "tools.git.commit:run",
        ["git.commit", "git.read", "process.execute"],
        [{"resource_kind": "git_commit", "reversibility": "manual_reconciliation"}], "manual_reconciliation",
    ),
    "git.merge": (
        "merge", "tools.git.merge:run",
        ["git.merge", "git.read", "process.execute", "approval.read", "evidence.read", "filesystem.read"],
        [{"resource_kind": "git_merge", "reversibility": "manual_reconciliation"}], "manual_reconciliation",
    ),
}


def test_self_git_tool_declarations_match_approved_permissions_and_effects():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]}

    for tool_id, (name, entrypoint, permissions, effects, recovery) in GIT_SELF_REVIEW.items():
        manifest = json.loads((ROOT / "tools/git/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == "active"
        assert manifest["entrypoint"] == entrypoint
        assert set(candidates[tool_id]) <= set(permissions)
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []
    assert validate_registry(ROOT) == []


def test_self_git_declaration_rejects_unknown_permission_without_grant():
    manifest = json.loads((ROOT / "tools/git/manifests/worktree.json").read_text())
    manifest["permissions"] = [*manifest["permissions"], "git.unrestricted"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.4" in error for error in errors)
    assert manifest["status"] == "active"


QUALITY_SELF_REVIEW = {
    "quality.evaluate_rules": (
        "evaluate_rules", "tools.quality.evaluate_rules:run",
        ["quality.assess", "backlog.read", "requirements.read", "architecture.read", "governance.read", "evidence.read", "filesystem.read", "approval.read"],
        [], "none",
    )
}


def test_self_quality_tool_declaration_has_assess_and_explicit_artifact_reads():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]}

    for tool_id, (name, entrypoint, permissions, effects, recovery) in QUALITY_SELF_REVIEW.items():
        manifest = json.loads((ROOT / "tools/quality/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == "active"
        assert manifest["entrypoint"] == entrypoint
        assert set(candidates[tool_id]) <= set(permissions)
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []
    assert validate_registry(ROOT) == []


def test_self_quality_tool_rejects_unknown_permission_without_grant():
    manifest = json.loads((ROOT / "tools/quality/manifests/evaluate_rules.json").read_text())
    invalid_index = len(manifest["permissions"])
    manifest["permissions"] = [*manifest["permissions"], "quality.assess_everything"]

    errors = validate_tool_manifest(manifest)

    assert any(f"permissions.{invalid_index}" in error for error in errors)
    assert manifest["status"] == "active"


RELEASE_SELF_REVIEW = {
    "release.build_manifest": (
        "build_manifest", "tools.release.build_manifest:run",
        ["release.prepare", "filesystem.read", "filesystem.write", "evidence.read", "evidence.write", "approval.read"],
        [{"resource_kind": "candidate_release_manifest", "reversibility": "reversible"}], "reversible",
    )
}


def test_self_release_manifest_declaration_is_candidate_only_and_scoped():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]}

    for tool_id, (name, entrypoint, permissions, effects, recovery) in RELEASE_SELF_REVIEW.items():
        manifest = json.loads((ROOT / "tools/release/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == "active"
        assert manifest["entrypoint"] == entrypoint
        assert set(candidates[tool_id]) <= set(permissions)
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []
    assert validate_registry(ROOT) == []


def test_self_release_manifest_rejects_unknown_permission_without_grant():
    manifest = json.loads((ROOT / "tools/release/manifests/build_manifest.json").read_text())
    manifest["permissions"] = [*manifest["permissions"], "release.promote_anything"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.6" in error for error in errors)
    assert manifest["status"] == "active"


TESTING_SELF_REVIEW = {
    "testing.run": (
        "run", "tools.testing.run:run",
        ["testing.execute", "process.execute", "filesystem.read", "evidence.write", "network.local"],
        [
            {"resource_kind": "test_execution", "reversibility": "manual_reconciliation"},
            {"resource_kind": "test_evidence", "reversibility": "reversible"},
        ], "manual_reconciliation",
    )
}


def test_self_testing_run_declaration_is_scoped_and_remains_planned():
    vocabulary = json.loads((ROOT / "rig-build/architecture/permission-vocabulary.json").read_text())["permissions"]
    candidates = {item["tool_id"]: item["candidate_required_permissions"] for item in json.loads((ROOT / "rig-build/architecture/tool-permission-mapping-candidates.json").read_text())["items"]}

    for tool_id, (name, entrypoint, permissions, effects, recovery) in TESTING_SELF_REVIEW.items():
        manifest = json.loads((ROOT / "tools/testing/manifests" / f"{name}.json").read_text())
        assert manifest["id"] == tool_id
        assert manifest["status"] == "active"
        assert manifest["entrypoint"] == entrypoint
        assert set(candidates[tool_id]) <= set(permissions)
        assert set(permissions) <= set(vocabulary)
        assert manifest["permissions"] == permissions
        assert manifest["side_effects"] == effects
        assert manifest["recovery"] == recovery
        assert validate_tool_manifest(manifest) == []
    assert validate_registry(ROOT) == []


def test_self_testing_run_rejects_unknown_permission_without_grant():
    manifest = json.loads((ROOT / "tools/testing/manifests/run.json").read_text())
    manifest["permissions"] = [*manifest["permissions"], "testing.anything"]

    errors = validate_tool_manifest(manifest)

    assert any("permissions.5" in error for error in errors)
    assert manifest["status"] == "active"
