"""Trusted manifest resolution and permission-checked tool invocation."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource

from engine.permissions import PermissionDecision
from engine.candidate_isolation import CODEX_PROVIDER_DESTINATIONS
from engine.preflight import resolve_interpreter
from engine.registry import ROOT, validate_registry

INVOCATION_SCHEMA_ID = "https://automation-rig.local/contracts/tool-invocation.v1.schema.json"
_INVOCATION_RESULT_SCHEMA_ID = INVOCATION_SCHEMA_ID + "#/$defs/outcome"
_TOOL_INPUT_SCHEMA_ID = "https://automation-rig.local/contracts/tool-schema-validate-input.v1.schema.json"
_TOOL_OUTPUT_SCHEMA_ID = "https://automation-rig.local/contracts/tool-schema-validate-output.v1.schema.json"

# Manifest entrypoints are data, not import instructions. A tool can run only
# when this source-controlled table pins its version and complete binding.
_TRUSTED_BINDINGS: dict[str, dict[str, Any]] = {
    'git.project_prepare': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.native:prepare', 'module': 'tools.project.native', 'source_file': 'tools/project/native.py', 'function': 'prepare', 'input_schema_id': 'https://automation-rig.local/contracts/project-project_prepare-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/project-project_prepare-output.v1.schema.json', 'permissions': ['git.read', 'git.worktree', 'git.stage', 'git.commit', 'process.execute', 'filesystem.read', 'filesystem.create'], 'side_effects': [{'resource_kind': 'git_worktree', 'reversibility': 'manual_reconciliation'}, {'resource_kind': 'git_repository', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'testing.project_run': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.native:test', 'module': 'tools.project.native', 'source_file': 'tools/project/native.py', 'function': 'test', 'input_schema_id': 'https://automation-rig.local/contracts/project-project_run-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/project-project_run-output.v1.schema.json', 'permissions': ['testing.execute', 'process.execute', 'filesystem.read', 'filesystem.create', 'evidence.write'], 'side_effects': [{'resource_kind': 'test_execution', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'git.project_commit': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.native:commit_candidate', 'module': 'tools.project.native', 'source_file': 'tools/project/native.py', 'function': 'commit_candidate', 'input_schema_id': 'https://automation-rig.local/contracts/project-project_commit-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/project-project_commit-output.v1.schema.json', 'permissions': ['git.read', 'git.stage', 'git.commit', 'process.execute', 'filesystem.read', 'evidence.read'], 'side_effects': [{'resource_kind': 'git_repository', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'release.project_gate': {'execution_type': 'deterministic', 'version': '1.0.0', 'entrypoint': 'tools.project.native:gate', 'module': 'tools.project.native', 'source_file': 'tools/project/native.py', 'function': 'gate', 'input_schema_id': 'https://automation-rig.local/contracts/project-project_gate-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/project-project_gate-output.v1.schema.json', 'permissions': ['release.prepare', 'git.read', 'filesystem.read', 'evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'git.merge_local': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:merge_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'merge_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['git.read', 'git.merge', 'git.branch', 'git.commit', 'process.execute', 'filesystem.read', 'filesystem.create', 'filesystem.write', 'approval.read'], 'side_effects': [{'resource_kind': 'git_repository', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'testing.check_local': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:check_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'check_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['testing.execute', 'filesystem.read', 'filesystem.create', 'filesystem.write', 'approval.read'], 'side_effects': [{'resource_kind': 'test_execution', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'quality.assess_local': {'execution_type': 'deterministic', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:assess_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'assess_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['quality.assess', 'evidence.read', 'approval.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'release.promote_local': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:promote_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'promote_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['release.prepare', 'release.promote', 'evidence.read', 'filesystem.create', 'filesystem.read', 'filesystem.write', 'approval.read'], 'side_effects': [{'resource_kind': 'local_release', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'release.login_local': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:login_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'login_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['release.prepare', 'release.promote', 'evidence.read', 'filesystem.create', 'filesystem.read', 'filesystem.write', 'approval.read', 'process.execute', 'network.local'], 'side_effects': [{'resource_kind': 'mac_login_service', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'release.rollback_local': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.local_mac:rollback_local', 'module': 'tools.project.local_mac', 'source_file': 'tools/project/local_mac.py', 'function': 'rollback_local', 'input_schema_id': 'https://automation-rig.local/contracts/local-mac-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/local-mac-output.v1.schema.json', 'permissions': ['release.prepare', 'release.rollback', 'evidence.read', 'filesystem.read', 'filesystem.write', 'approval.read'], 'side_effects': [{'resource_kind': 'local_release', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'git.project_integrate': {'execution_type': 'external', 'version': '1.0.0', 'entrypoint': 'tools.project.native:integrate', 'module': 'tools.project.native', 'source_file': 'tools/project/native.py', 'function': 'integrate', 'input_schema_id': 'https://automation-rig.local/contracts/project-project_integrate-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/project-project_integrate-output.v1.schema.json', 'permissions': ['git.read', 'git.merge', 'git.worktree', 'process.execute', 'filesystem.read', 'filesystem.create', 'evidence.read'], 'side_effects': [{'resource_kind': 'git_repository', 'reversibility': 'manual_reconciliation'}, {'resource_kind': 'git_worktree', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'commissioned_input'},
    'design.assess': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_assess', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_assess', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-assess-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-assess-output.v1.schema.json', 'permissions': ['design.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.retrieve_patterns': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_retrieve_patterns', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_retrieve_patterns', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-retrieve_patterns-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-retrieve_patterns-output.v1.schema.json', 'permissions': ['design.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.define_experience': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_define_experience', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_define_experience', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-define_experience-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-define_experience-output.v1.schema.json', 'permissions': ['design.propose'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.define_language': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_define_language', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_define_language', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-define_language-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-define_language-output.v1.schema.json', 'permissions': ['design.propose'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.compose': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_compose', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_compose', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-compose-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-compose-output.v1.schema.json', 'permissions': ['design.propose'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.prototype': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_prototype', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_prototype', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-prototype-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-prototype-output.v1.schema.json', 'permissions': ['design.propose'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.manage_assets': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_manage_assets', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_manage_assets', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-manage_assets-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-manage_assets-output.v1.schema.json', 'permissions': ['design.propose'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'design.validate': {'version': '1.0.0', 'entrypoint': 'tools.design.commission:registered_validate', 'module': 'tools.design.commission', 'source_file': 'tools/design/commission.py', 'function': 'registered_validate', 'input_schema_id': 'https://automation-rig.local/contracts/commission-design-validate-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-design-validate-output.v1.schema.json', 'permissions': ['design.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'code.preview_dependencies': {'version': '1.0.0', 'entrypoint': 'tools.code.commission:registered_preview_dependencies', 'module': 'tools.code.commission', 'source_file': 'tools/code/commission.py', 'function': 'registered_preview_dependencies', 'input_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_dependencies-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_dependencies-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'code.preview_scaffold': {'version': '1.0.0', 'entrypoint': 'tools.code.commission:registered_preview_scaffold', 'module': 'tools.code.commission', 'source_file': 'tools/code/commission.py', 'function': 'registered_preview_scaffold', 'input_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_scaffold-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_scaffold-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'code.preview_fix': {'version': '1.0.0', 'entrypoint': 'tools.code.commission:registered_preview_fix', 'module': 'tools.code.commission', 'source_file': 'tools/code/commission.py', 'function': 'registered_preview_fix', 'input_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_fix-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_fix-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'code.preview_refactor': {'version': '1.0.0', 'entrypoint': 'tools.code.commission:registered_preview_refactor', 'module': 'tools.code.commission', 'source_file': 'tools/code/commission.py', 'function': 'registered_preview_refactor', 'input_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_refactor-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_refactor-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'code.preview_dependency_plan': {'version': '1.0.0', 'entrypoint': 'tools.code.commission:registered_preview_dependency_plan', 'module': 'tools.code.commission', 'source_file': 'tools/code/commission.py', 'function': 'registered_preview_dependency_plan', 'input_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_dependency_plan-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-code-preview_dependency_plan-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.preview_cases': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_preview_cases', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_preview_cases', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_cases-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_cases-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.preview_case_matrix': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_preview_case_matrix', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_preview_case_matrix', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_case_matrix-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_case_matrix-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.assess_junit': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_assess_junit', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_assess_junit', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-assess_junit-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-assess_junit-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.assess_acceptance_coverage': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_assess_acceptance_coverage', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_assess_acceptance_coverage', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-assess_acceptance_coverage-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-assess_acceptance_coverage-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.preview_report': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_preview_report', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_preview_report', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_report-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-preview_report-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'testing.compare_visual': {'version': '1.0.0', 'entrypoint': 'tools.testing.commission:registered_compare_visual', 'module': 'tools.testing.commission', 'source_file': 'tools/testing/commission.py', 'function': 'registered_compare_visual', 'input_schema_id': 'https://automation-rig.local/contracts/commission-testing-compare_visual-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-testing-compare_visual-output.v1.schema.json', 'permissions': ['evidence.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'quality.assess_supplied_code': {'version': '1.0.0', 'entrypoint': 'tools.quality.commission:registered_assess_supplied_code', 'module': 'tools.quality.commission', 'source_file': 'tools/quality/commission.py', 'function': 'registered_assess_supplied_code', 'input_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_supplied_code-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_supplied_code-output.v1.schema.json', 'permissions': ['quality.assess'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'quality.assess_security_findings': {'version': '1.0.0', 'entrypoint': 'tools.quality.commission:registered_assess_security_findings', 'module': 'tools.quality.commission', 'source_file': 'tools/quality/commission.py', 'function': 'registered_assess_security_findings', 'input_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_security_findings-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_security_findings-output.v1.schema.json', 'permissions': ['quality.assess'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'quality.assess_supplied_policies': {'version': '1.0.0', 'entrypoint': 'tools.quality.commission:registered_assess_supplied_policies', 'module': 'tools.quality.commission', 'source_file': 'tools/quality/commission.py', 'function': 'registered_assess_supplied_policies', 'input_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_supplied_policies-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_supplied_policies-output.v1.schema.json', 'permissions': ['quality.assess'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'quality.assess_acceptance_trace': {'version': '1.0.0', 'entrypoint': 'tools.quality.commission:registered_assess_acceptance_trace', 'module': 'tools.quality.commission', 'source_file': 'tools/quality/commission.py', 'function': 'registered_assess_acceptance_trace', 'input_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_acceptance_trace-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_acceptance_trace-output.v1.schema.json', 'permissions': ['quality.assess'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'quality.assess_change_scope': {'version': '1.0.0', 'entrypoint': 'tools.quality.commission:registered_assess_change_scope', 'module': 'tools.quality.commission', 'source_file': 'tools/quality/commission.py', 'function': 'registered_assess_change_scope', 'input_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_change_scope-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-quality-assess_change_scope-output.v1.schema.json', 'permissions': ['quality.assess'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'release.preview_candidate': {'version': '1.0.0', 'entrypoint': 'tools.release.commission:registered_preview_candidate', 'module': 'tools.release.commission', 'source_file': 'tools/release/commission.py', 'function': 'registered_preview_candidate', 'input_schema_id': 'https://automation-rig.local/contracts/commission-release-preview_candidate-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-release-preview_candidate-output.v1.schema.json', 'permissions': ['release.prepare'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'release.package_supplied_files': {'version': '1.0.0', 'entrypoint': 'tools.release.commission:registered_package_supplied_files', 'module': 'tools.release.commission', 'source_file': 'tools/release/commission.py', 'function': 'registered_package_supplied_files', 'input_schema_id': 'https://automation-rig.local/contracts/commission-release-package_supplied_files-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-release-package_supplied_files-output.v1.schema.json', 'permissions': ['release.prepare'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'release.verify_supplied_package': {'version': '1.0.0', 'entrypoint': 'tools.release.commission:registered_verify_supplied_package', 'module': 'tools.release.commission', 'source_file': 'tools/release/commission.py', 'function': 'registered_verify_supplied_package', 'input_schema_id': 'https://automation-rig.local/contracts/commission-release-verify_supplied_package-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-release-verify_supplied_package-output.v1.schema.json', 'permissions': ['release.prepare'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'release.preview_rollback': {'version': '1.0.0', 'entrypoint': 'tools.release.commission:registered_preview_rollback', 'module': 'tools.release.commission', 'source_file': 'tools/release/commission.py', 'function': 'registered_preview_rollback', 'input_schema_id': 'https://automation-rig.local/contracts/commission-release-preview_rollback-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-release-preview_rollback-output.v1.schema.json', 'permissions': ['release.prepare'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.preview_lessons': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_preview_lessons', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_preview_lessons', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_lessons-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_lessons-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.review_duplicates': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_review_duplicates', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_review_duplicates', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-review_duplicates-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-review_duplicates-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.aggregate_supplied_metrics': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_aggregate_supplied_metrics', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_aggregate_supplied_metrics', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-aggregate_supplied_metrics-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-aggregate_supplied_metrics-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.detect_supplied_patterns': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_detect_supplied_patterns', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_detect_supplied_patterns', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-detect_supplied_patterns-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-detect_supplied_patterns-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.preview_recommendations': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_preview_recommendations', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_preview_recommendations', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_recommendations-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_recommendations-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.compare_supplied_baselines': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_compare_supplied_baselines', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_compare_supplied_baselines', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-compare_supplied_baselines-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-compare_supplied_baselines-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'knowledge.preview_synchronisation': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.commission:registered_preview_synchronisation', 'module': 'tools.knowledge.commission', 'source_file': 'tools/knowledge/commission.py', 'function': 'registered_preview_synchronisation', 'input_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_synchronisation-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/commission-knowledge-preview_synchronisation-output.v1.schema.json', 'permissions': ['knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'commissioned_input'},
    'architecture.inventory': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:inventory', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'inventory', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-inventory-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-inventory-output.v1.schema.json', 'permissions': ['architecture.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.match_template': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:match_template', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'match_template', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-match-template-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-match-template-output.v1.schema.json', 'permissions': ['architecture.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.render': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:render', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'render', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-render-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-render-output.v1.schema.json', 'permissions': ['architecture.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.generate_interface': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:generate_interface', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'generate_interface', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-generate-interface-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-generate-interface-output.v1.schema.json', 'permissions': ['architecture.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.check_constraints': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:check_constraints', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'check_constraints', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-check-constraints-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-check-constraints-output.v1.schema.json', 'permissions': ['architecture.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.check_dependencies': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:check_dependencies', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'check_dependencies', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-check-dependencies-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-check-dependencies-output.v1.schema.json', 'permissions': ['architecture.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_architecture'},
    'architecture.update_decision': {'version': '1.0.0', 'entrypoint': 'tools.architecture.commission:update_decision', 'module': 'tools.architecture.commission', 'source_file': 'tools/architecture/commission.py', 'function': 'update_decision', 'input_schema_id': 'https://automation-rig.local/contracts/architecture-update-decision-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/architecture-update-decision-output.v1.schema.json', 'permissions': ['architecture.read', 'architecture.propose', 'architecture.write', 'requirements.read', 'filesystem.read', 'filesystem.write', 'filesystem.create', 'approval.read'], 'side_effects': [{'resource_kind': 'filesystem', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'aharon_architecture'},
    'delivery.match_work_patterns': {'version': '1.0.0', 'entrypoint': 'tools.delivery.project_planning:match_work_patterns', 'module': 'tools.delivery.project_planning', 'source_file': 'tools/delivery/project_planning.py', 'function': 'match_work_patterns', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-match-work-patterns-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-match-work-patterns-output.v1.schema.json', 'permissions': ['backlog.read', 'requirements.read', 'architecture.read', 'approval.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'david_project_planning'},
    'delivery.create_items': {'version': '1.0.0', 'entrypoint': 'tools.delivery.project_planning:create_items', 'module': 'tools.delivery.project_planning', 'source_file': 'tools/delivery/project_planning.py', 'function': 'create_items', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-create-items-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-create-items-output.v1.schema.json', 'permissions': ['backlog.read', 'backlog.write', 'requirements.read', 'architecture.read', 'approval.read', 'filesystem.read', 'filesystem.write', 'filesystem.create'], 'side_effects': [{'resource_kind': 'backlog', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'david_project_planning'},
    'delivery.calculate_schedule': {'version': '1.0.0', 'entrypoint': 'tools.delivery.project_planning:calculate_schedule', 'module': 'tools.delivery.project_planning', 'source_file': 'tools/delivery/project_planning.py', 'function': 'calculate_schedule', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-calculate-schedule-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-calculate-schedule-output.v1.schema.json', 'permissions': ['backlog.read', 'delivery.plan', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'david_project_planning'},
    'delivery.build_dependency_graph': {'version': '1.0.0', 'entrypoint': 'tools.delivery.project_planning:build_dependency_graph', 'module': 'tools.delivery.project_planning', 'source_file': 'tools/delivery/project_planning.py', 'function': 'build_dependency_graph', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-build-dependency-graph-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-build-dependency-graph-output.v1.schema.json', 'permissions': ['backlog.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'david_project_planning'},
    'delivery.calculate_progress': {'version': '1.0.0', 'entrypoint': 'tools.delivery.project_planning:calculate_progress', 'module': 'tools.delivery.project_planning', 'source_file': 'tools/delivery/project_planning.py', 'function': 'calculate_progress', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-calculate-progress-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-calculate-progress-output.v1.schema.json', 'permissions': ['backlog.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'david_project_planning'},
    'delivery.load_backlog': {'version': '1.0.0', 'entrypoint': 'tools.delivery.architecture_handoff:load_backlog', 'module': 'tools.delivery.architecture_handoff', 'source_file': 'tools/delivery/architecture_handoff.py', 'function': 'load_backlog', 'input_schema_id': 'https://automation-rig.local/contracts/delivery-load-backlog-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/delivery-load-backlog-output.v1.schema.json', 'permissions': ['backlog.read', 'architecture.read', 'requirements.read', 'filesystem.read', 'approval.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'aharon_delivery'},
    'requirements.parse': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:parse', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'parse', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-parse-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-parse-output.v1.schema.json', 'permissions': ['requirements.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'mary_requirements'},
    'requirements.load': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:load', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'load', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-load-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-load-output.v1.schema.json', 'permissions': ['requirements.read', 'filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'mary_requirements'},
    'requirements.check_gaps': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:check_gaps', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'check_gaps', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-check-gaps-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-check-gaps-output.v1.schema.json', 'permissions': ['requirements.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'mary_requirements'},
    'requirements.match_criteria': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:match_criteria', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'match_criteria', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-match-criteria-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-match-criteria-output.v1.schema.json', 'permissions': ['requirements.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'mary_requirements'},
    'requirements.diff': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:diff', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'diff', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-diff-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-diff-output.v1.schema.json', 'permissions': ['requirements.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'mary_requirements'},
    'requirements.apply_change': {'version': '1.0.0', 'entrypoint': 'tools.requirements.commission:apply_change', 'module': 'tools.requirements.commission', 'source_file': 'tools/requirements/commission.py', 'function': 'apply_change', 'input_schema_id': 'https://automation-rig.local/contracts/requirements-apply-change-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/requirements-apply-change-output.v1.schema.json', 'permissions': ['requirements.read', 'requirements.write', 'requirements.transition', 'filesystem.read', 'filesystem.write', 'filesystem.create', 'approval.read'], 'side_effects': [{'resource_kind': 'filesystem', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'mary_requirements'},
    'code.analyse_ast': {'version': '1.0.0', 'entrypoint': 'tools.code.context:analyse_ast', 'module': 'tools.code.context', 'source_file': 'tools/code/context.py', 'function': 'analyse_ast', 'input_schema_id': 'https://automation-rig.local/contracts/tool-code-analyse_ast-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-code-analyse_ast-output.v1.schema.json', 'permissions': ['filesystem.read', 'git.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_context'},
    'knowledge.get': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.retrieval:get', 'module': 'tools.knowledge.retrieval', 'source_file': 'tools/knowledge/retrieval.py', 'function': 'get', 'input_schema_id': 'https://automation-rig.local/contracts/tool-knowledge-get-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-knowledge-get-output.v1.schema.json', 'permissions': ['filesystem.read', 'knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_knowledge'},
    'knowledge.search': {'version': '1.0.0', 'entrypoint': 'tools.knowledge.retrieval:search', 'module': 'tools.knowledge.retrieval', 'source_file': 'tools/knowledge/retrieval.py', 'function': 'search', 'input_schema_id': 'https://automation-rig.local/contracts/tool-knowledge-search-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-knowledge-search-output.v1.schema.json', 'permissions': ['filesystem.read', 'knowledge.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_knowledge'},
    'core.hash': {'version': '1.0.0', 'entrypoint': 'tools.core.common:hash_value', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'hash_value', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-hash-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-hash-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.generate_id': {'version': '1.0.0', 'entrypoint': 'tools.core.common:generate_id', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'generate_id', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-generate_id-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-generate_id-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.timestamp': {'version': '1.0.0', 'entrypoint': 'tools.core.common:timestamp', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'timestamp', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-timestamp-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-timestamp-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.compare': {'version': '1.0.0', 'entrypoint': 'tools.core.common:compare', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'compare', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-compare-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-compare-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.deduplicate': {'version': '1.0.0', 'entrypoint': 'tools.core.common:deduplicate', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'deduplicate', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-deduplicate-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-deduplicate-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.merge': {'version': '1.0.0', 'entrypoint': 'tools.core.common:merge', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'merge', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-merge-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-merge-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.resolve_references': {'version': '1.0.0', 'entrypoint': 'tools.core.common:resolve_references', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'resolve_references', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-resolve_references-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-resolve_references-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'core.evaluate_rules': {'version': '1.0.0', 'entrypoint': 'tools.core.common:evaluate_rules', 'module': 'tools.core.common', 'source_file': 'tools/core/common.py', 'function': 'evaluate_rules', 'input_schema_id': 'https://automation-rig.local/contracts/tool-core-evaluate_rules-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-core-evaluate_rules-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'schema.load': {'version': '1.0.0', 'entrypoint': 'tools.schema.common:load', 'module': 'tools.schema.common', 'source_file': 'tools/schema/common.py', 'function': 'load', 'input_schema_id': 'https://automation-rig.local/contracts/tool-schema-load-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-schema-load-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none'},
    'schema.validate_references': {'version': '1.0.0', 'entrypoint': 'tools.schema.common:validate_references', 'module': 'tools.schema.common', 'source_file': 'tools/schema/common.py', 'function': 'validate_references', 'input_schema_id': 'https://automation-rig.local/contracts/tool-schema-validate_references-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-schema-validate_references-output.v1.schema.json', 'permissions': [], 'side_effects': [], 'recovery': 'none'},
    'filesystem.read': {'version': '1.0.0', 'entrypoint': 'tools.filesystem.common:read', 'module': 'tools.filesystem.common', 'source_file': 'tools/filesystem/common.py', 'function': 'read', 'input_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-read-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-read-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_filesystem'},
    'filesystem.metadata': {'version': '1.0.0', 'entrypoint': 'tools.filesystem.common:metadata', 'module': 'tools.filesystem.common', 'source_file': 'tools/filesystem/common.py', 'function': 'metadata', 'input_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-metadata-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-metadata-output.v1.schema.json', 'permissions': ['filesystem.read'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_filesystem'},
    'filesystem.discover': {'version': '1.0.0', 'entrypoint': 'tools.filesystem.common:discover', 'module': 'tools.filesystem.common', 'source_file': 'tools/filesystem/common.py', 'function': 'discover', 'input_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-discover-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-discover-output.v1.schema.json', 'permissions': ['filesystem.discover'], 'side_effects': [], 'recovery': 'none', 'scope_resolver': 'common_filesystem'},
    'filesystem.atomic_write': {'version': '1.0.0', 'entrypoint': 'tools.filesystem.common:atomic_write', 'module': 'tools.filesystem.common', 'source_file': 'tools/filesystem/common.py', 'function': 'atomic_write', 'input_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-atomic_write-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-filesystem-atomic_write-output.v1.schema.json', 'permissions': ['filesystem.read', 'filesystem.write', 'filesystem.create'], 'side_effects': [{'resource_kind': 'filesystem', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'scope_resolver': 'common_filesystem'},
    "schema.validate": {
        "version": "1.0.0",
        "entrypoint": "tools.schema.validate:run",
        "module": "tools.schema.validate",
        "source_file": "tools/schema/validate.py",
        "function": "run",
        "input_schema_id": _TOOL_INPUT_SCHEMA_ID,
        "output_schema_id": _TOOL_OUTPUT_SCHEMA_ID,
        "permissions": ["filesystem.read"],
        "side_effects": [],
        "recovery": "none",
    },
    "delivery.transition_ready": {
        "version": "1.0.0", "entrypoint": "tools.delivery.transition_ready:run",
        "module": "tools.delivery.transition_ready", "source_file": "tools/delivery/transition_ready.py", "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-transition-ready-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-transition-ready-output.v1.schema.json",
        "permissions": ["backlog.read", "backlog.transition"], "scope_resolver": "delivery_ready",
        "side_effects": [{"resource_kind": "filesystem", "reversibility": "reversible"}], "recovery": "manual_reconciliation",
    },
    "delivery.reconcile_story": {
        "version": "1.0.0",
        "entrypoint": "tools.delivery.reconcile_story:run",
        "module": "tools.delivery.reconcile_story",
        "source_file": "tools/delivery/reconcile_story.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-reconcile-story-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-reconcile-story-output.v1.schema.json",
        "permissions": ["git.read",
                "backlog.transition",
                "evidence.write",
                "evidence.read",
                "approval.read"
        ],
        "scope_resolver": "delivery_reconcile",
        "side_effects": [
                {
                        "resource_kind": "filesystem",
                        "reversibility": "manual_reconciliation"
                }
        ],
        "recovery": "manual_reconciliation"
},
    "delivery.activate_story": {
        "version": "1.0.0",
        "entrypoint": "tools.delivery.activate_story:run",
        "module": "tools.delivery.activate_story",
        "source_file": "tools/delivery/activate_story.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-activate-story-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-activate-story-output.v1.schema.json",
        "permissions": ["git.read",
                "backlog.read",
                "backlog.transition"
        ],
        "side_effects": [
                {
                        "resource_kind": "filesystem",
                        "reversibility": "manual_reconciliation"
                }
        ],
        "recovery": "manual_reconciliation",
        "scope_resolver": "delivery_activate"
},
    "delivery.refine_source": {
        "version": "1.0.0",
        "entrypoint": "tools.delivery.refine_source:run",
        "module": "tools.delivery.refine_source",
        "source_file": "tools/delivery/refine_source.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-refine-source-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-refine-source-output.v1.schema.json",
        "permissions": ["git.read",
                "backlog.read",
                "backlog.transition"
        ],
        "side_effects": [
                {
                        "resource_kind": "filesystem",
                        "reversibility": "manual_reconciliation"
                }
        ],
        "recovery": "manual_reconciliation",
        "scope_resolver": "delivery_activate"
},
    "environment.provision_interpreter": {
        "version": "1.0.0",
        "entrypoint": "tools.environment.provision_interpreter:run",
        "module": "tools.environment.provision_interpreter",
        "source_file": "tools/environment/provision_interpreter.py",
        "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/environment-provision-interpreter-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/environment-provision-interpreter-output.v1.schema.json",
        "permissions": [
                "filesystem.read",
                "filesystem.create",
                "process.execute"
        ],
        "side_effects": [
                {
                        "resource_kind": "filesystem",
                        "reversibility": "manual_reconciliation"
                }
        ],
        "recovery": "manual_reconciliation",
        "scope_resolver": "interpreter_provision"
},
    "delivery.select_next": {
        "version": "1.0.0",
        "entrypoint": "tools.delivery.select_next:run",
        "module": "tools.delivery.select_next",
        "source_file": "tools/delivery/select_next.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-select-next-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-select-next-output.v1.schema.json",
        "permissions": ["backlog.read", "delivery.plan"],
        "scope_resolver": "delivery_plan",
        "side_effects": [],
        "recovery": "none",
    },
    "delivery.select_next_self": {
        "version": "1.0.0",
        "entrypoint": "tools.delivery.select_next_self:run",
        "module": "tools.delivery.select_next_self",
        "source_file": "tools/delivery/select_next_self.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/delivery-select-self-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/delivery-select-self-output.v1.schema.json",
        "permissions": ["backlog.read", "delivery.plan"],
        "permission_scopes": {
            "backlog.read": {"resource": "backlog", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
            "delivery.plan": {"resource": "delivery", "workspace_id": "rig-build", "milestone_id": "MS-0.1.1-SELF"},
        },
        "side_effects": [],
        "recovery": "none",
    },
    "request.match_rules": {
        "version": "1.0.0", "entrypoint": "tools.request.match_rules:run",
        "module": "tools.request.match_rules", "source_file": "tools/request/match_rules.py", "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/request-match-rules-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/request-match-rules-output.v1.schema.json",
        "permissions": [], "side_effects": [], "recovery": "none",
    },
    "request.parse": {
        "version": "1.0.0",
        "entrypoint": "tools.request.parse:run",
        "module": "tools.request.parse",
        "source_file": "tools/request/parse.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/request-parse-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/request-parse-output.v1.schema.json",
        "permissions": ["filesystem.read"],
        "permission_scopes": {
            "filesystem.read": {"resource": "filesystem", "path": "contracts/request.v1.schema.json"},
        },
        "side_effects": [],
        "recovery": "none",
    },
    "request.classify": {
        "version": "1.0.0",
        "entrypoint": "tools.request.classify:run",
        "module": "tools.request.classify",
        "source_file": "tools/request/classify.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/request-classify-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/request-classify-output.v1.schema.json",
        "permissions": ["filesystem.read"],
        "permission_scopes": {
            "filesystem.read": {"resource": "filesystem", "path": "contracts/request.v1.schema.json"},
        },
        "side_effects": [],
        "recovery": "none",
    },
    "request.check_completeness": {
        "version": "1.0.0",
        "entrypoint": "tools.request.check_completeness:run",
        "module": "tools.request.check_completeness",
        "source_file": "tools/request/check_completeness.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/request-check_completeness-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/request-check_completeness-output.v1.schema.json",
        "permissions": ["filesystem.read"],
        "permission_scopes": {
            "filesystem.read": {"resource": "filesystem", "path": "contracts/request.v1.schema.json"},
        },
        "side_effects": [],
        "recovery": "none",
    },
    "workspace.discover": {
        "version": "1.0.0",
        "entrypoint": "tools.workspace.discover:run",
        "module": "tools.workspace.discover",
        "source_file": "tools/workspace/discover.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/workspace-discover-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/workspace-discover-output.v1.schema.json",
        "permissions": ["workspace.read", "filesystem.discover"],
        "permission_scopes": {
            "workspace.read": {"resource": "workspace", "workspace_id": "rig-build"},
            "filesystem.discover": {"resource": "filesystem", "path": "."},
        },
        "scope_resolver": "workspace_discovery",
        "side_effects": [],
        "recovery": "none",
    },
    "workspace.provision": {
        "version": "1.0.0", "entrypoint": "tools.workspace.provision:run",
        "module": "tools.workspace.provision", "source_file": "tools/workspace/provision.py", "function": "run",
        "execution_type": "deterministic",
        "input_schema_id": "https://automation-rig.local/contracts/workspace-provision-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/workspace-provision-output.v1.schema.json",
        "permissions": ["workspace.provision", "workspace.read", "filesystem.discover", "filesystem.read", "filesystem.create", "filesystem.write", "process.execute", "telemetry.publish", "network.local"],
        "side_effects": [{"resource_kind": "workspace", "reversibility": "manual_reconciliation"}, {"resource_kind": "filesystem", "reversibility": "manual_reconciliation"}, {"resource_kind": "git_repository", "reversibility": "manual_reconciliation"}, {"resource_kind": "database", "reversibility": "manual_reconciliation"}, {"resource_kind": "local_socket", "reversibility": "reversible"}],
        "recovery": "manual_reconciliation", "scope_resolver": "workspace_provision",
    },
    "workspace.resolve": {
        "version": "1.0.0",
        "entrypoint": "tools.workspace.resolve:run",
        "module": "tools.workspace.resolve",
        "source_file": "tools/workspace/resolve.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/workspace-resolve-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/workspace-resolve-output.v1.schema.json",
        "permissions": ["workspace.read"],
        "permission_scopes": {
            "workspace.read": {"resource": "workspace", "workspace_id": "rig-build"},
        },
        "scope_resolver": "workspace_target",
        "side_effects": [],
        "recovery": "none",
    },
    "git.worktree": {
        "version": "1.0.0",
        "entrypoint": "tools.git.worktree:run",
        "module": "tools.git.worktree",
        "source_file": "tools/git/worktree.py",
        "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/git-worktree-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/git-worktree-output.v1.schema.json",
        "permissions": ["git.worktree", "git.read", "git.branch", "process.execute"],
        "side_effects": [{"resource_kind": "git_worktree", "reversibility": "reversible"}],
        "recovery": "reversible",
        "scope_resolver": "git_worktree",
    },
    "testing.run": {
        "version": "1.0.0",
        "entrypoint": "tools.testing.run:run",
        "module": "tools.testing.run",
        "source_file": "tools/testing/run.py",
        "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/testing-run-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/testing-run-output.v1.schema.json",
        "permissions": ["testing.execute", "process.execute", "filesystem.read", "evidence.write", "network.local"],
        "side_effects": [
            {"resource_kind": "test_execution", "reversibility": "manual_reconciliation"},
            {"resource_kind": "test_evidence", "reversibility": "reversible"},
        ],
        "recovery": "manual_reconciliation",
        "scope_resolver": "testing_run",
    },
    "git.stage": {
        "version": "1.0.0", "entrypoint": "tools.git.stage:run",
        "module": "tools.git.stage", "source_file": "tools/git/stage.py", "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/git-stage-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/git-stage-output.v1.schema.json",
        "permissions": ["git.stage", "git.read", "process.execute"],
        "side_effects": [{"resource_kind": "git_index", "reversibility": "manual_reconciliation"}],
        "recovery": "manual_reconciliation", "scope_resolver": "git_stage",
    },
    "git.commit": {
        "version": "1.0.0",
        "entrypoint": "tools.git.commit:run",
        "module": "tools.git.commit",
        "source_file": "tools/git/commit.py",
        "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/git-commit-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/git-commit-output.v1.schema.json",
        "permissions": ["git.commit", "git.read", "process.execute"],
        "side_effects": [{"resource_kind": "git_commit", "reversibility": "manual_reconciliation"}],
        "recovery": "manual_reconciliation",
        "scope_resolver": "git_commit",
    },
    "quality.prepare_review": {
        "version": "1.0.0",
        "entrypoint": "tools.quality.prepare_review:run",
        "module": "tools.quality.prepare_review",
        "source_file": "tools/quality/prepare_review.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/quality-prepare_review-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/quality-prepare_review-output.v1.schema.json",
        "permissions": ["quality.assess", "backlog.read", "requirements.read", "architecture.read",
                        "governance.read", "evidence.read", "filesystem.read", "git.read"],
        "execution_type": "deterministic",
        "side_effects": [],
        "recovery": "none",
        "scope_resolver": "quality_prepare_review",
    },
    "quality.evaluate_rules": {
        "version": "1.0.0",
        "entrypoint": "tools.quality.evaluate_rules:run",
        "module": "tools.quality.evaluate_rules",
        "source_file": "tools/quality/evaluate_rules.py",
        "function": "run",
        "input_schema_id": "https://automation-rig.local/contracts/quality-evaluate_rules-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/quality-evaluate_rules-output.v1.schema.json",
        "permissions": ["quality.assess", "backlog.read", "requirements.read", "architecture.read",
                        "governance.read", "evidence.read", "filesystem.read", "approval.read"],
        "execution_type": "deterministic",
        "side_effects": [],
        "recovery": "none",
        "scope_resolver": "quality_assess",
    },
    "git.merge": {
        "version": "1.0.0",
        "entrypoint": "tools.git.merge:run",
        "module": "tools.git.merge",
        "source_file": "tools/git/merge.py",
        "function": "run",
        "execution_type": "external",
        "input_schema_id": "https://automation-rig.local/contracts/git-merge-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/git-merge-output.v1.schema.json",
        "permissions": ["git.merge", "git.read", "process.execute", "approval.read", "evidence.read", "filesystem.read"],
        "side_effects": [{"resource_kind": "git_merge", "reversibility": "manual_reconciliation"}],
        "recovery": "manual_reconciliation",
        "scope_resolver": "git_merge",
    },
    "release.build_manifest": {
        "version": "1.0.0",
        "entrypoint": "tools.release.build_manifest:run",
        "module": "tools.release.build_manifest",
        "source_file": "tools/release/build_manifest.py",
        "function": "run",
        "execution_type": "deterministic",
        "input_schema_id": "https://automation-rig.local/contracts/release-build_manifest-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/release-build_manifest-output.v1.schema.json",
        "permissions": ["release.prepare", "filesystem.read", "filesystem.write", "evidence.read", "evidence.write", "approval.read"],
        "side_effects": [{"resource_kind": "candidate_release_manifest", "reversibility": "reversible"}],
        "recovery": "reversible",
        "scope_resolver": "release_manifest",
    },
    'ai.interpret': {'version': '1.0.0', 'entrypoint': 'tools.ai.structured:interpret', 'module': 'tools.ai.structured', 'source_file': 'tools/ai/structured.py', 'function': 'interpret', 'input_schema_id': 'https://automation-rig.local/contracts/tool-ai-interpret-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-ai-interpret-output.v1.schema.json', 'permissions': ['ai.invoke', 'network.external', 'process.execute', 'telemetry.publish', 'approval.read'], 'side_effects': [{'resource_kind': 'provider_invocation', 'reversibility': 'manual_reconciliation'}, {'resource_kind': 'provider_network', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'execution_type': 'ai_assisted', 'scope_resolver': 'structured_ai'},
    'ai.generate_structured': {'version': '1.0.0', 'entrypoint': 'tools.ai.structured:generate', 'module': 'tools.ai.structured', 'source_file': 'tools/ai/structured.py', 'function': 'generate', 'input_schema_id': 'https://automation-rig.local/contracts/tool-ai-generate_structured-input.v1.schema.json', 'output_schema_id': 'https://automation-rig.local/contracts/tool-ai-generate_structured-output.v1.schema.json', 'permissions': ['ai.invoke', 'network.external', 'process.execute', 'telemetry.publish', 'approval.read'], 'side_effects': [{'resource_kind': 'provider_invocation', 'reversibility': 'manual_reconciliation'}, {'resource_kind': 'provider_network', 'reversibility': 'manual_reconciliation'}], 'recovery': 'manual_reconciliation', 'execution_type': 'ai_assisted', 'scope_resolver': 'structured_ai'},
    "ai.execute_coding_task": {
        "version": "1.0.0",
        "entrypoint": "tools.ai.execute_coding_task:run",
        "module": "tools.ai.execute_coding_task",
        "source_file": "tools/ai/execute_coding_task.py",
        "function": "run",
        "execution_type": "ai_assisted",
        "input_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-input.v1.schema.json",
        "output_schema_id": "https://automation-rig.local/contracts/ai-execute_coding_task-output.v1.schema.json",
        "permissions": ["ai.execute_coding", "ai.invoke", "filesystem.read", "filesystem.write",
                        "filesystem.create", "network.external", "process.execute",
                        "telemetry.publish", "approval.read"],
        "side_effects": [
            {"resource_kind": "source_tree", "reversibility": "manual_reconciliation"},
            {"resource_kind": "provider_invocation", "reversibility": "manual_reconciliation"},
            {"resource_kind": "provider_network", "reversibility": "manual_reconciliation"},
        ],
        "recovery": "manual_reconciliation",
        "scope_resolver": "ai_coding_task",
    },
}

PermissionCheck = Callable[[Mapping[str, Any]], PermissionDecision]


def _git_worktree_permission_scopes(payload: Mapping[str, Any]) -> dict[str, dict[str, str]] | None:
    """Resolve finite Git resource scopes from a validated worktree request."""
    try:
        workspace_root = Path(payload["workspace_root"]).resolve(strict=True)
        repository = Path(payload["repository_path"]).resolve(strict=True)
        worktree_root_input = Path(payload["worktree_root"])
        worktree_root = worktree_root_input.resolve(strict=True)
        target_input = Path(payload["target_path"])
        git_value = shutil.which("git")
        if git_value is None:
            return None
        git_executable = Path(git_value).resolve(strict=True)
        if (
            not workspace_root.is_dir()
            or not repository.is_dir()
            or not worktree_root.is_dir()
            or not repository.is_relative_to(workspace_root)
            or not worktree_root.is_relative_to(workspace_root)
            or not target_input.is_absolute()
            or ".." in target_input.parts
            or not git_executable.is_file()
            or not os.access(git_executable, os.X_OK)
        ):
            return None
        target_parent = target_input.parent.resolve(strict=True)
        target = target_parent / target_input.name
        if not target_parent.is_relative_to(worktree_root):
            return None
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.resolve(strict=True).is_relative_to(worktree_root):
                return None
            target = target.resolve(strict=True)
        workspace_id = payload["workspace_id"]
        workspace_type = payload["workspace_type"]
        backlog_id = payload["backlog_id"]
        slug = lambda value: re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-") or "item"
        branch = f"rig/{slug(workspace_id)}/{slug(workspace_type)}/{slug(backlog_id)}"
        return {
            "git.worktree": {
                "resource": "git_worktree", "workspace_id": workspace_id,
                "repository_id": str(repository), "root": str(worktree_root),
                "path": str(target), "operation": "create_or_reuse",
            },
            "git.read": {
                "resource": "git_repository", "workspace_id": workspace_id,
                "repository_id": str(repository), "path": str(repository),
            },
            "git.branch": {
                "resource": "git_branch", "workspace_id": workspace_id,
                "repository_id": str(repository), "ref": f"refs/heads/{branch}",
            },
            "process.execute": {
                "resource": "process", "executable": str(git_executable),
                "cwd": str(repository), "worktree": str(target),
                "argv_profile": "git.worktree.v1",
            },
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _testing_run_permission_scopes(payload: Mapping[str, Any]) -> dict[str, dict[str, str]] | None:
    """Resolve the exact pytest, source-read and evidence-output grant scopes."""
    try:
        if payload.get("workspace_id") != "rig-build":
            return None
        task_id = payload["task_id"]
        if not isinstance(task_id, str) or re.fullmatch(r"RIG-[0-9]{4}\.[0-9]+", task_id) is None:
            return None
        supplied_root = Path(payload["workspace_root"])
        if supplied_root.is_symlink():
            return None
        root = supplied_root.resolve(strict=True)
        if not root.is_dir():
            return None
        interpreter = resolve_interpreter(root)
        if interpreter.source != "workspace_venv" or not interpreter.path.is_relative_to(root):
            return None
        targets = payload["test_targets"]
        if (
            not isinstance(targets, list) or not targets
            or any(not isinstance(value, str) or not value.startswith("tests/") or ".." in Path(value).parts for value in targets)
            or len(set(targets)) != len(targets)
        ):
            return None
        canonical_targets = []
        for value in targets:
            supplied = root / value
            current = root
            for part in Path(value).parts:
                current = current / part
                if current.is_symlink():
                    return None
            candidate = supplied.resolve(strict=True)
            if not candidate.is_file() or not candidate.is_relative_to(root / "tests") or candidate.suffix != ".py":
                return None
            canonical_targets.append(value)
        canonical_targets.sort()
        parent_task = task_id.split(".", 1)[0]
        label = payload.get("evidence_label")
        if label is not None and re.fullmatch(r"[a-f0-9]{24}", label) is None:
            return None
        suffix = f"-{label}" if label is not None else ""
        junit_relative = f"rig-build/builds/{parent_task}/evidence/noah-test-run-{task_id}{suffix}.xml"
        junit_path = root / junit_relative
        invocation = str(interpreter.path)
        argv = ["-m", "pytest", "-q", *canonical_targets, f"--junitxml={junit_relative}"]
        encoded_targets = json.dumps(canonical_targets, separators=(",", ":"), ensure_ascii=False)
        process_scope = {
            "resource": "process", "workspace_id": "rig-build",
            "executable": str(interpreter.canonical_path), "invocation": invocation,
            "cwd": str(root), "argv": json.dumps(argv, separators=(",", ":"), ensure_ascii=False),
        }
        scopes = {
            "testing.execute": {
                "resource": "test_execution", "workspace_id": "rig-build",
                "task_id": task_id, "profile": "pytest.task_scoped.v1", "targets": encoded_targets,
            },
            "process.execute": process_scope,
            "filesystem.read": {
                "resource": "filesystem", "workspace_id": "rig-build", "path": str(root),
            },
            "evidence.write": {
                "resource": "test_evidence", "workspace_id": "rig-build", "path": str(junit_path),
            },
        }
        from engine.test_network import scope as network_scope
        network = network_scope(task_id, root, canonical_targets)
        if network is not None: scopes["network.local"] = network
        return scopes
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _git_stage_permission_scopes(payload: Mapping[str, Any]) -> dict[str, dict[str, str]] | None:
    """Resolve only the exact candidate index operations; no commit or shell."""
    from engine.git_lifecycle import valid_git_ref
    try:
        workspace, repository, common = (Path(payload[k]) for k in
            ("workspace_root", "repository_path", "expected_repository_id"))
        if any(not p.is_absolute() or p.resolve(strict=True) != p or not p.is_dir()
               for p in (workspace, repository, common)):
            return None
        if (payload.get("workspace_id") != "rig-build" or not repository.is_relative_to(workspace)
                or not common.is_relative_to(workspace) or not valid_git_ref(payload["expected_branch"])):
            return None
        paths = payload["allowed_paths"]
        if not isinstance(paths, list) or not paths or len(set(paths)) != len(paths):
            return None
        for value in paths:
            path = Path(value)
            if path.is_absolute() or ".." in path.parts or path.as_posix() in {"", "."}:
                return None
            target = repository / path
            if target.resolve(strict=False) != target or target.parent.resolve(strict=True) != target.parent:
                return None
            if target.exists() and not target.is_file():
                return None
        paths = sorted(paths)
        encoded = json.dumps(paths, separators=(",", ":"))
        git = Path(shutil.which("git") or "").resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return None
        branch = payload["expected_branch"]
        if branch.casefold() in {"main", "master", "stable", "production"} or branch.casefold().startswith(("stable/", "release/", "production/")):
            return None
        prefix = ["-C", str(repository)]
        rules = [[*prefix, *args] for args in (
            ["rev-parse", "--path-format=absolute", "--git-common-dir"],
            ["symbolic-ref", "--short", "HEAD"], ["diff", "--cached", "--name-only", "-z"],
            ["add", "-A", "--", *paths], ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
            ["write-tree"],
        )]
        return {
            "git.stage": {"resource":"git_index", "workspace_id":"rig-build", "repository_id":str(common),
                          "path":str(repository), "branch":branch, "paths":encoded},
            "git.read": {"resource":"git_repository", "workspace_id":"rig-build", "repository_id":str(common),
                         "path":str(repository), "branch":branch},
            "process.execute": {"resource":"process", "workspace_id":"rig-build", "executable":str(git),
                                "cwd":str(repository), "repository_id":str(common), "branch":branch,
                                "argv_profile":"git.stage.v1", "paths":encoded,
                                "argv_rules":json.dumps(rules,separators=(",", ":"))},
        }
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        return None


def _git_commit_permission_scopes(payload: Mapping[str, Any]) -> dict[str, dict[str, str]] | None:
    """Resolve exact repository, branch, changeset and process scopes."""
    try:
        workspace_id = payload["workspace_id"]
        workspace_input = Path(payload["workspace_root"])
        repository_input = Path(payload["repository_path"])
        expected_repository_input = Path(payload["expected_repository_id"])
        if workspace_input.is_symlink() or repository_input.is_symlink() or expected_repository_input.is_symlink():
            return None
        workspace = workspace_input.resolve(strict=True)
        repository = repository_input.resolve(strict=True)
        expected_repository = expected_repository_input.resolve(strict=True)
        if (not workspace.is_dir() or not repository.is_dir() or not expected_repository.is_dir()
                or not repository.is_relative_to(workspace)
                or not expected_repository.is_relative_to(workspace)
                or not isinstance(workspace_id, str) or not workspace_id):
            return None
        branch = payload["expected_branch"]
        if (not isinstance(branch, str) or branch.startswith("-") or ".." in branch
                or "\\" in branch or any(ord(ch) < 32 or ch in " ~^:?*[" for ch in branch)
                or not branch or branch.startswith("/") or branch.endswith("/")):
            return None
        backlog_id = payload["backlog_id"]
        if not isinstance(backlog_id, str) or re.fullmatch(r"RIG-[0-9]+(?:\.[0-9]+)*", backlog_id) is None:
            return None
        staged_tree = payload["expected_staged_tree"]
        if not isinstance(staged_tree, str) or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", staged_tree) is None:
            return None
        paths = payload["allowed_paths"]
        if not isinstance(paths, list) or not paths or len(set(paths)) != len(paths):
            return None
        canonical_paths = []
        for relative_value in paths:
            if (not isinstance(relative_value, str) or not relative_value or Path(relative_value).is_absolute()
                    or ".." in Path(relative_value).parts or "\x00" in relative_value):
                return None
            relative = Path(relative_value)
            current = repository
            for part in relative.parts[:-1]:
                current = current / part
                if current.is_symlink():
                    return None
            parent = (repository / relative.parent).resolve(strict=True)
            parent.relative_to(repository)
            target = parent / relative.name
            if target.is_symlink() or (target.exists() and not target.is_file()):
                return None
            canonical_paths.append(target.relative_to(repository).as_posix())
        canonical_paths.sort()
        references = payload["evidence_refs"]
        if not isinstance(references, list) or not references:
            return None
        if any(not isinstance(ref, str) or not ref.startswith("rig-build/") or ".." in Path(ref).parts
               or re.fullmatch(r"[A-Za-z0-9._/-]+", ref) is None for ref in references):
            return None
        author_name = payload["author_name"]
        author_email = payload["author_email"]
        if (not isinstance(author_name, str) or not author_name.strip()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in author_name)
                or not isinstance(author_email, str) or re.fullmatch(r"[^\s@]+@[^\s@]+", author_email) is None):
            return None
        git_value = shutil.which("git")
        if git_value is None:
            return None
        git = Path(git_value).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return None
        refs = sorted(set(references))
        message = f"{backlog_id}: implementation update\n\nEvidence: " + ", ".join(refs)
        prefix = ["-C", str(repository)]
        argv_rules = [
            [*prefix, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            [*prefix, "symbolic-ref", "--short", "HEAD"],
            [*prefix, "diff", "--cached", "--name-only", "-z"],
            [*prefix, "write-tree"],
            [*prefix, "config", "--local", "--get", "core.hooksPath"],
            [*prefix, "config", "--local", "--get", "commit.gpgSign"],
            [*prefix, "commit", "-m", message],
            [*prefix, "rev-parse", "HEAD"],
            [*prefix, "rev-parse", "HEAD^{tree}"],
        ]
        encoded_paths = json.dumps(canonical_paths, separators=(",", ":"))
        encoded_refs = json.dumps(refs, separators=(",", ":"))
        return {
            "git.commit": {
                "resource": "git_commit", "workspace_id": workspace_id,
                "repository_id": str(expected_repository), "repository_path": str(repository),
                "branch": branch, "staged_tree": staged_tree, "paths": encoded_paths,
                "backlog_id": backlog_id, "evidence_refs": encoded_refs,
                "author_name": author_name.strip(), "author_email": author_email,
            },
            "git.read": {
                "resource": "git_repository", "workspace_id": workspace_id,
                "repository_id": str(expected_repository), "path": str(repository), "branch": branch,
            },
            "process.execute": {
                "resource": "process", "workspace_id": workspace_id,
                "executable": str(git), "cwd": str(repository), "repository_id": str(expected_repository),
                "branch": branch, "argv_profile": "git.commit.v1", "paths": encoded_paths,
                "staged_tree": staged_tree, "argv_rules": json.dumps(argv_rules, separators=(",", ":")),
            },
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _quality_assess_permission_scopes(
    payload: Mapping[str, Any], root: Path,
) -> dict[str, dict[str, str]] | None:
    """Bind quality and artifact reads to the exact assessed task and evidence."""
    try:
        request = payload["request"]
        trusted_root = root.resolve(strict=True)
        if "source_root" in request:
            source = Path(request["source_root"])
            if not source.is_absolute() or source.resolve(strict=True) != source or not source.is_dir():
                return None
            root = source
        task_id = request["task_id"]
        source_fingerprint = request["current_source_fingerprint"]
        checks = request["checks"]
        if (not isinstance(task_id, str) or re.fullmatch(r"RIG-[0-9]+(?:\.[0-9]+)*", task_id) is None
                or not isinstance(source_fingerprint, str)
                or re.fullmatch(r"[0-9a-f]{64}", source_fingerprint) is None
                or not isinstance(checks, list) or not checks):
            return None
        references = []
        for check in checks:
            if not isinstance(check, Mapping) or not isinstance(check.get("evidence_ref"), str):
                return None
            reference = check["evidence_ref"]
            relative = Path(reference)
            if (relative.is_absolute() or ".." in relative.parts or "\\" in reference
                    or len(relative.parts) < 5
                    or relative.parts[:2] != ("rig-build", "builds")
                    or relative.parts[3] != "evidence" or relative.suffix != ".json"):
                return None
            supplied = root
            for part in relative.parts:
                supplied = supplied / part
                if supplied.is_symlink():
                    return None
            canonical = supplied.resolve(strict=True)
            canonical.relative_to(root.resolve(strict=True))
            if not canonical.is_file():
                return None
            references.append(reference)
        references = sorted(set(references))
        contract = (trusted_root / "contracts/quality-gate.v1.schema.json").resolve(strict=True)
        contract.relative_to(trusted_root)
        if not contract.is_file():
            return None
        from engine.runtime_paths import shared_state_root
        approval_path = shared_state_root(trusted_root) / "state/approvals.db"
        return {
            "quality.assess": {
                "resource": "quality_assessment", "workspace_id": "rig-build",
                "task_id": task_id, "source_fingerprint": source_fingerprint,
                **({"source_root": str(root)} if "source_root" in request else {}),
            },
            "backlog.read": {
                "resource": "backlog", "workspace_id": "rig-build", "task_id": task_id,
            },
            "requirements.read": {
                "resource": "requirements", "workspace_id": "rig-build", "task_id": task_id,
            },
            "architecture.read": {
                "resource": "architecture", "workspace_id": "rig-build", "task_id": task_id,
            },
            "governance.read": {
                "resource": "governance", "workspace_id": "rig-build", "task_id": task_id,
            },
            "evidence.read": {
                "resource": "evidence", "workspace_id": "rig-build", "task_id": task_id,
                "evidence_refs": json.dumps(references, separators=(",", ":")),
                **({"source_root": str(root)} if "source_root" in request else {}),
            },
            "filesystem.read": {"resource": "filesystem", "path": str(root.resolve(strict=True))},
            "approval.read": {"resource": "approval_store", "path": str(approval_path),
                              "workspace_id": "rig-build", "action": "quality.assess"},
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _git_merge_permission_scopes(
    payload: Mapping[str, Any], root: Path,
) -> dict[str, dict[str, str]] | None:
    """Resolve exact source, candidate, gate evidence and executable scopes."""
    try:
        workspace_input = Path(payload["workspace_root"])
        if workspace_input.is_symlink():
            return None
        workspace = workspace_input.resolve(strict=True)
        repository_input = Path(payload["repository_path"])
        worktree_input = Path(payload["approved_worktree_root"])
        repository_id_input = Path(payload["expected_repository_id"])
        if any(path.is_symlink() for path in (repository_input, worktree_input, repository_id_input)):
            return None
        repository = repository_input.resolve(strict=True)
        worktree_root = worktree_input.resolve(strict=True)
        repository_id = repository_id_input.resolve(strict=True)
        if (payload.get("workspace_id") != "rig-build" or not workspace.is_dir()
                or not repository.is_dir() or not worktree_root.is_dir() or not repository_id.is_dir()
                or not repository.is_relative_to(workspace) or not worktree_root.is_relative_to(workspace)
                or not repository_id.is_relative_to(workspace)):
            return None
        target_input = Path(payload["target_path"])
        if not target_input.is_absolute() or ".." in target_input.parts:
            return None
        target_parent = target_input.parent.resolve(strict=True)
        if not target_parent.is_relative_to(worktree_root):
            return None
        target = target_parent / target_input.name
        if target.is_symlink() or not target.is_dir():
            return None
        target = target.resolve(strict=True)
        target.relative_to(worktree_root)
        branch = payload["expected_target_branch"]
        sha_pattern = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"
        if (not isinstance(branch, str) or re.fullmatch(r"[A-Za-z0-9._/-]+", branch) is None
                or ".." in branch or branch.startswith("/") or branch.endswith("/")
                or branch.casefold() in {"main", "master", "stable", "production"}
                or branch.casefold().startswith(("stable/", "release/", "production/"))
                or re.fullmatch(sha_pattern, payload["source_sha"]) is None
                or re.fullmatch(sha_pattern, payload["expected_target_sha"]) is None):
            return None
        gate = payload["gate_evidence"]
        if (not isinstance(gate, Mapping) or gate.get("status") != "passed"
                or gate.get("source_sha") != payload["source_sha"]
                or gate.get("target_sha") != payload["expected_target_sha"]
                or not isinstance(gate.get("task_id"), str)
                or re.fullmatch(r"RIG-[0-9]+(?:\.[0-9]+)*", gate["task_id"]) is None):
            return None
        gate_reference = gate["evidence_ref"]
        relative = Path(gate_reference)
        if (relative.is_absolute() or ".." in relative.parts or "\\" in gate_reference
                or len(relative.parts) < 5 or relative.parts[:2] != ("rig-build", "builds")
                or relative.parts[3] != "evidence" or relative.suffix != ".json"):
            return None
        evidence_path = workspace
        for part in relative.parts:
            evidence_path = evidence_path / part
            if evidence_path.is_symlink():
                return None
        evidence_path = evidence_path.resolve(strict=True)
        evidence_path.relative_to(workspace)
        if not evidence_path.is_file():
            return None
        git_value = shutil.which("git")
        if git_value is None:
            return None
        git = Path(git_value).resolve(strict=True)
        if not git.is_file() or not os.access(git, os.X_OK):
            return None
        report = json.loads(evidence_path.read_bytes())
        refs = [gate_reference]
        source_scope = {}
        if isinstance(report, Mapping) and isinstance(report.get("quality_request"), Mapping):
            quality_request = report["quality_request"]
            if "source_root" in quality_request:
                source = Path(quality_request["source_root"])
                if (source.resolve(strict=True) != source or not source.is_dir() or source == target
                        or not source.is_relative_to(worktree_root)):
                    return None
                source_scope = {"source_root": str(source)}
            quality_scopes = _quality_assess_permission_scopes({"request": quality_request}, root if source_scope else workspace)
            if quality_scopes is None:
                return None
            refs += json.loads(quality_scopes["evidence.read"]["evidence_refs"])
        if "source_root" in gate or "test_evidence_ref" in gate:
            if (not gate.get("source_root") or not gate.get("test_evidence_ref")
                    or source_scope.get("source_root") != gate["source_root"]
                    or gate["test_evidence_ref"] not in refs):
                return None
        from engine.runtime_paths import shared_state_root
        return {
            "evidence.read": {"resource": "evidence", "workspace_id": "rig-build", "task_id": gate["task_id"], "evidence_refs": json.dumps(sorted(set(refs)), separators=(",", ":")), **source_scope},
            "filesystem.read": {"resource": "filesystem", "path": str(workspace), **source_scope},
            "approval.read": {"resource": "approval_store", "path": str(shared_state_root(root) / "state/approvals.db"), "workspace_id": "rig-build", "action": "quality.assess"},
            "git.merge": {
                "resource": "git_merge", "workspace_id": "rig-build",
                "repository_id": str(repository_id), "target_path": str(target),
                "branch": branch, "target_sha": payload["expected_target_sha"],
                "source_sha": payload["source_sha"], "evidence_ref": gate_reference,
            },
            "git.read": {
                "resource": "git_repository", "workspace_id": "rig-build",
                "repository_id": str(repository_id), "path": str(repository), "branch": branch,
                "gate_evidence_ref": gate_reference,
                "source_sha": payload["source_sha"], "target_sha": payload["expected_target_sha"],
            },
            "process.execute": {
                "resource": "process", "workspace_id": "rig-build",
                "executable": str(git), "repository_id": str(repository_id),
                "target_path": str(target), "branch": branch,
                "source_sha": payload["source_sha"], "target_sha": payload["expected_target_sha"],
                "argv_profile": "git.merge.v1", **source_scope,
            },
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _release_manifest_permission_scopes(
    payload: Mapping[str, Any], root: Path,
) -> dict[str, dict[str, str]] | None:
    """Resolve candidate manifest I/O to exact scoped evidence and paths."""
    try:
        workspace_input = Path(payload["workspace_root"])
        if workspace_input.is_symlink():
            return None
        workspace = workspace_input.resolve(strict=True)
        trusted_root = root.resolve(strict=True)
        release_id = payload["release_id"]
        if (payload.get("workspace_id") != "rig-build"
                or workspace_input != workspace or not workspace.is_dir() or not isinstance(release_id, str)
                or (workspace != trusted_root and (payload.get("candidate_mode") is not True
                    or (workspace / ".git").is_symlink() or not (workspace / ".git").is_file()))
                or re.fullmatch(r"REL-[A-Za-z0-9._-]+", release_id) is None
                or not re.fullmatch(r"[0-9a-f]{64}", payload["source_fingerprint"])
                or not re.fullmatch(r"[0-9a-f]{64}", payload["stable_baseline_fingerprint"])):
            return None
        test_refs = payload["test_evidence_refs"]
        migration_refs = payload["migration_refs"]
        gate_ref = payload["gate_evidence_ref"]
        if (not isinstance(test_refs, list) or not test_refs or len(set(test_refs)) != len(test_refs)
                or not isinstance(migration_refs, list) or len(set(migration_refs)) != len(migration_refs)):
            return None

        def canonical_ref(reference: object, *, evidence: bool) -> Path | None:
            if not isinstance(reference, str) or "\\" in reference:
                return None
            relative = Path(reference)
            if relative.is_absolute() or ".." in relative.parts or "." in relative.parts:
                return None
            if relative.parts[:2] != ("rig-build", "builds") or len(relative.parts) < 5:
                return None
            if evidence:
                if relative.parts[3] != "evidence" or relative.suffix != ".json":
                    return None
            elif (relative.parts[2] != release_id or relative.parts[3] != "migrations"):
                return None
            supplied = workspace
            for part in relative.parts:
                supplied = supplied / part
                if supplied.is_symlink():
                    return None
            try:
                canonical = supplied.resolve(strict=False)
                canonical.relative_to(workspace)
                if canonical.exists() and (canonical.is_symlink() or not canonical.is_file()):
                    return None
                return canonical
            except (OSError, RuntimeError, ValueError):
                return None

        evidence_refs = sorted(set([*test_refs, gate_ref]))
        if (not all(canonical_ref(reference, evidence=True) for reference in evidence_refs)
                or not all(canonical_ref(reference, evidence=False) for reference in migration_refs)):
            return None
        output_ref = f"rig-build/builds/{release_id}/evidence/candidate-manifest.json"
        if payload.get("output_path") != output_ref:
            return None
        output_path = workspace / output_ref
        current = workspace
        for part in Path(output_ref).parts:
            current = current / part
            if current.is_symlink():
                return None
        # No arbitrary existing file can be overwritten by candidate prep.
        if output_path.exists() and (output_path.is_symlink() or not output_path.is_file()):
            return None
        read_paths = json.dumps(sorted(set([*evidence_refs, *migration_refs])), separators=(",", ":"))
        evidence_paths = json.dumps(evidence_refs, separators=(",", ":"))
        root_scope = {"workspace_root": str(workspace)} if workspace != trusted_root else {}
        from engine.runtime_paths import shared_state_root
        return {
            "approval.read": {"resource": "approval_store", "path": str(shared_state_root(root) / "state/approvals.db"), "workspace_id": "rig-build", "action": "testing.execute"},
            "release.prepare": {
                "resource": "candidate_release_manifest", "workspace_id": "rig-build",
                "release_id": release_id, "source_fingerprint": payload["source_fingerprint"],
                "stable_baseline_fingerprint": payload["stable_baseline_fingerprint"],
                "output_path": output_ref, **root_scope,
            },
            "filesystem.read": {"resource": "filesystem", "workspace_id": "rig-build", "paths": read_paths, **root_scope},
            "filesystem.write": {"resource": "filesystem", "workspace_id": "rig-build", "path": output_ref, **root_scope},
            "evidence.read": {"resource": "evidence", "workspace_id": "rig-build", "evidence_refs": evidence_paths, **root_scope},
            "evidence.write": {"resource": "evidence", "workspace_id": "rig-build", "evidence_ref": output_ref, **root_scope},
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


def _git_dir_for_worktree(path: Path) -> Path | None:
    marker = path / ".git"
    if marker.is_symlink():
        return None
    if marker.is_dir():
        return marker.resolve(strict=True)
    if not marker.is_file():
        return None
    value = marker.read_text().strip()
    if not value.startswith("gitdir: "):
        return None
    supplied = Path(value[8:])
    if not supplied.is_absolute():
        supplied = path / supplied
    if supplied.is_symlink():
        return None
    return supplied.resolve(strict=True)


def _shared_git_dir(git_dir: Path) -> Path | None:
    commondir = git_dir / "commondir"
    if not commondir.exists():
        return git_dir.resolve(strict=True)
    value = commondir.read_text().strip()
    supplied = Path(value)
    if not supplied.is_absolute():
        supplied = git_dir / supplied
    return supplied.resolve(strict=True)


def _ai_coding_permission_scopes(payload: Mapping[str, Any]) -> dict[str, dict[str, str]] | None:
    """Bind AI, file, network and telemetry grants to one candidate worktree."""
    try:
        config = json.loads((ROOT / "config/providers.json").read_text())
        workspace = Path(payload["workspace_root"])
        repository_input = Path(payload["repository_path"])
        worktree_input = Path(payload["worktree_path"])
        if any(path.is_symlink() for path in (workspace, repository_input, worktree_input)):
            return None
        workspace = workspace.resolve(strict=True)
        repository = repository_input.resolve(strict=True)
        worktree = worktree_input.resolve(strict=True)
        wid = payload.get("workspace_id")
        if wid != "rig-build":
            from engine.project_pilot_authority import coding_authorised
            if not coding_authorised(payload) or repository != ROOT / "projects" / wid:
                return None
        if (not workspace.is_dir()
                or not repository.is_dir() or not worktree.is_dir() or repository == worktree
                or not repository.is_relative_to(workspace) or not worktree.is_relative_to(workspace)):
            return None
        transport_mode = payload.get("transport_mode", config.get("execution_mode", "auto"))
        if transport_mode not in {"auto", "api_only", "cli_only"}:
            return None
        branch = payload["branch"]
        if (not isinstance(branch, str) or not branch.startswith("rig/" )
                or ".." in branch or "\\" in branch or branch.casefold() in {"main", "master", "stable"}):
            return None
        worktree_git = _git_dir_for_worktree(worktree)
        repository_git = _git_dir_for_worktree(repository)
        if worktree_git is None or repository_git is None:
            return None
        if _shared_git_dir(worktree_git) != _shared_git_dir(repository_git):
            return None
        head = (worktree_git / "HEAD").read_text().strip()
        if head != f"ref: refs/heads/{branch}":
            return None
        paths: list[str] = []
        write_paths: list[str] = []
        create_paths: list[str] = []
        for relative_value in payload["edit_scope"]:
            if (not isinstance(relative_value, str) or not relative_value or Path(relative_value).is_absolute()
                    or ".." in Path(relative_value).parts or "\\" in relative_value):
                return None
            relative = Path(relative_value)
            current = worktree
            for part in relative.parts:
                current = current / part
                if current.is_symlink():
                    return None
            # New files may need new parent directories. Resolve the exact
            # target without creating anything; reject existing non-directory
            # ancestors and all symlinks before granting a file scope. The
            # coding tool creates parents descriptor-relatively after checks.
            if any(ancestor.exists() and not ancestor.is_dir()
                   for ancestor in current.parents
                   if ancestor != worktree and ancestor.is_relative_to(worktree)):
                return None
            parent = current.parent.resolve(strict=False)
            if parent != current.parent:
                return None
            parent.relative_to(worktree)
            target = parent / current.name
            paths.append(str(target))
            if target.exists():
                if not target.is_file():
                    return None
                write_paths.append(str(target))
            else:
                create_paths.append(str(target))
        if not paths or len(set(paths)) != len(paths):
            return None
        from engine.runtime_paths import shared_state_database, shared_state_root
        state_root = shared_state_root(ROOT)
        if state_root.is_relative_to(workspace):
            return None
        database = shared_state_database(ROOT)
        if payload.get("deterministic_edit") is not None:
            # Exact deterministic replacement consumes only the declared file grants.
            # The same candidate Git/path checks above apply to both routes.
            from engine.external_change import is_external
            external = is_external(payload["deterministic_edit"])
            if not external and (len(paths) != 1 or not write_paths):
                return None
            return {
                "filesystem.read": {"resource": "filesystem", "workspace_id": wid, "paths": json.dumps(sorted(paths), separators=(",", ":"))},
                "filesystem.write": {"resource": "filesystem", "workspace_id": wid, "paths": json.dumps(sorted(write_paths), separators=(",", ":"))},
                "filesystem.create": {"resource": "filesystem", "workspace_id": wid, "paths": json.dumps(sorted(create_paths), separators=(",", ":")) if external else "[]"},
            }
        provider = payload["provider"]
        model = payload["model"]
        provider_config = config["providers"].get(provider)
        if (provider != "openai" or not isinstance(provider_config, Mapping)
                or model not in provider_config.get("models", {})):
            return None
        if provider_config["models"][model].get("requires_separate_authorization"):
            return None
        if transport_mode == "cli_only":
            if provider_config.get("transports", {}).get("cli", {}).get("enabled") is not True:
                return None
            if provider_config["models"][model].get("transport_only") != "cli":
                return None
            destinations = json.dumps(
                [f"{host}:{port}" for host, port in CODEX_PROVIDER_DESTINATIONS],
                separators=(",", ":"),
            )
            network_scope = {
                "resource": "provider_endpoint", "provider": provider,
                "transport": "cli", "destinations": destinations,
            }
        else:
            network_scope = {"resource": "provider_endpoint", "provider": provider,
                "origin": provider_config["origin"],
                "paths": json.dumps(["/v1/responses/input_tokens", "/v1/responses"], separators=(",", ":"))}
        edit_scope = json.dumps(sorted(payload["edit_scope"]), separators=(",", ":"))
        return {
            "ai.execute_coding": {"resource": "coding_task", "workspace_id": wid,
                "task_id": payload["task_id"], "workflow_id": payload["workflow_id"], "transport": "cli" if transport_mode == "cli_only" else "api",
                "worktree": str(worktree), "branch": branch, "edit_scope": edit_scope},
            "ai.invoke": {"resource": "ai_invocation", "workspace_id": wid,
                "task_id": payload["task_id"], "workflow_id": payload["workflow_id"],
                "provider": provider, "model": model, "edit_scope": edit_scope, "transport": "cli" if transport_mode == "cli_only" else "api",
                "max_input_tokens": str(payload["budget"]["max_input_tokens"]),
                "max_output_tokens": str(payload["budget"]["max_output_tokens"]),
                "max_invocations": str(payload["budget"]["max_invocations"]),
                "timeout_seconds": str(payload["budget"]["timeout_seconds"])},
            "filesystem.read": {"resource": "filesystem", "workspace_id": wid,
                "paths": json.dumps(sorted(paths), separators=(",", ":"))},
            "filesystem.write": {"resource": "filesystem", "workspace_id": wid,
                "paths": json.dumps(sorted(write_paths), separators=(",", ":"))},
            "filesystem.create": {"resource": "filesystem", "workspace_id": wid,
                "paths": json.dumps(sorted(create_paths), separators=(",", ":"))},
            "network.external": network_scope,
            **({"process.execute": {
                "resource": "process", "workspace_id": wid,
                "task_id": payload["task_id"], "transport": "cli",
            }} if transport_mode == "cli_only" else {}),
            "telemetry.publish": {"resource": "operational_state", "path": str(database),
                "visibility": "central", "workspace_id": wid},
            "approval.read": {"resource": "approval_store", "path": str(state_root / "state/approvals.db"),
                "workspace_id": wid, "action": "ai.execute_coding"},
        }
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _load_schemas(root: Path) -> tuple[dict[str, dict[str, Any]], Registry[Any]]:
    trusted_root = root.resolve(strict=True)
    contracts_dir = (trusted_root / "contracts").resolve(strict=True)
    if not contracts_dir.is_relative_to(trusted_root):
        raise ValueError("contract catalogue escapes the trusted root")
    schemas: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Resource[Any]]] = []
    for path in sorted(contracts_dir.glob("*.json")):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(contracts_dir):
            continue
        schema = json.loads(resolved.read_text())
        if not isinstance(schema, dict):
            raise ValueError("contract schema is not an object")
        Draft202012Validator.check_schema(schema)
        schema_id = schema.get("$id")
        if not isinstance(schema_id, str) or not schema_id:
            schema_id = f"urn:automation-rig:contracts:{path.name}"
        if schema_id in schemas:
            raise ValueError("duplicate contract schema ID")
        schemas[schema_id] = schema
        resources.append((schema_id, Resource.from_contents(schema)))

    registry: Registry[Any] = Registry()
    for schema_id, resource in resources:
        registry = registry.with_resource(schema_id, resource)
    return schemas, registry


def _issue_path(error: Any) -> str:
    parts = [str(part) for part in error.absolute_path]
    return ".".join(parts) if parts else "$"


def _import_trusted_binding(binding: Mapping[str, Any], root: Path) -> Callable[..., Any]:
    trusted_root = root.resolve(strict=True)
    source_path = (trusted_root / binding["source_file"]).resolve(strict=True)
    if not source_path.is_relative_to(trusted_root):
        raise ImportError("trusted binding source escapes the registry root")
    spec = importlib.util.spec_from_file_location(
        "_automation_rig_schema_validate_1_0_0",
        source_path,
    )
    if spec is None or spec.loader is None:
        raise ImportError("trusted binding loader is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function = getattr(module, binding["function"], None)
    if not callable(function):
        raise ImportError("trusted binding is not callable")
    return function


def _outcome(
    *,
    status: str,
    tool_id: str | None,
    result: Any = None,
    error_code: str | None = None,
    error_message: str | None = None,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "tool_id": tool_id,
        "result": result,
        "error": None if error_code is None else {"code": error_code, "message": error_message or error_code},
        "evidence": evidence or {
            "tool_version": None,
            "binding": None,
            "input_schema_id": None,
            "output_schema_id": None,
            "permission_decisions": [],
            "output_sha256": None,
        },
    }


def _manifest_for_tool(root: Path, tool_id: str) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []
    for path in sorted((root / "tools").rglob("*.json")):
        if path.parent.name != "manifests":
            continue
        manifest = json.loads(path.read_text())
        if isinstance(manifest, dict) and manifest.get("id") == tool_id:
            matches.append(manifest)
    return matches[0] if len(matches) == 1 else None


def _permission_scope(binding: Mapping[str, Any], permission: str, root: Path) -> dict[str, str] | None:
    scopes = binding.get("permission_scopes")
    if scopes is None:
        return {"resource": "filesystem", "path": str((root / "contracts").resolve())}
    if not isinstance(scopes, Mapping) or set(scopes) != set(binding.get("permissions", [])):
        return None
    scope = scopes.get(permission)
    if (
        not isinstance(scope, Mapping)
        or not scope
        or any(not isinstance(key, str) or not key or not isinstance(value, str) or not value for key, value in scope.items())
        or not isinstance(scope.get("resource"), str)
    ):
        return None
    if scope.get("resource") == "filesystem":
        if set(scope) != {"resource", "path"} or not isinstance(scope.get("path"), str):
            return None
        try:
            trusted_root = root.resolve(strict=True)
            supplied_path = Path(scope["path"])
            candidate = supplied_path if supplied_path.is_absolute() else trusted_root / supplied_path
            canonical = candidate.resolve(strict=True)
            canonical.relative_to(trusted_root)
        except (OSError, RuntimeError, ValueError):
            return None
        if not canonical.is_file() and not canonical.is_dir():
            return None
        return {"resource": "filesystem", "path": str(canonical)}
    return dict(scope)



def _interpreter_provision_scopes(payload):
    import sys
    try:
        candidate=Path(payload['candidate_root']); source=Path(payload['approved_interpreter'])
        if not candidate.is_absolute() or candidate.is_symlink() or candidate.resolve()!=candidate or not candidate.is_dir():return None
        if not source.is_absolute() or source!=Path(sys.executable).absolute() or source.resolve()!=Path(sys.executable).resolve() or not source.is_file():return None
        if candidate==ROOT.resolve() or candidate.name.casefold() in {'main','master','stable','rig-stable'} or (candidate/'.venv').is_symlink():return None
        if not (source.parent.parent/'pyvenv.cfg').is_file():return None
        args=['-m','venv','--without-pip','--symlinks',str(candidate/'.venv')]
        return {'filesystem.read':{'resource':'interpreter_environment','workspace_id':'rig-build','path':str(source.parent.parent)},
                'filesystem.create':{'resource':'interpreter_environment','workspace_id':'rig-build','path':str(candidate/'.venv')},
                'process.execute':{'resource':'process','workspace_id':'rig-build','executable':str(source.resolve()),'invocation':str(source),
                                   'cwd':str(candidate),'argv':json.dumps(args,separators=(',',':'))}}
    except (OSError,ValueError,KeyError,TypeError):return None

def _delivery_plan_permission_scopes(payload: object) -> dict[str, dict[str, str]] | None:
    """Bind planning authority to the requested milestone, never the payload alone."""
    if not isinstance(payload, Mapping):
        return None
    workspace_id = payload.get("workspace_id")
    milestone_id = payload.get("milestone_id")
    if (
        workspace_id != "rig-build"
        or not isinstance(milestone_id, str)
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", milestone_id)
    ):
        return None
    scopes = {
        "backlog.read": {
            "resource": "backlog", "workspace_id": workspace_id,
        },
        "delivery.plan": {
            "resource": "delivery", "workspace_id": workspace_id,
            "milestone_id": milestone_id,
        },
    }

    if "source_root" in payload:
        supplied = Path(payload["source_root"])
        if not supplied.is_absolute() or supplied.is_symlink() or str(supplied.resolve()) != str(supplied):
            return None
        for scope in scopes.values():
            scope["source_root"] = str(supplied)
    return scopes


def dispatch_tool(
    invocation: object,
    *,
    permission_check: PermissionCheck | None,
    cli_authenticated: bool = False,
    authorization_only: bool = False,
) -> dict[str, Any]:
    """Invoke a pinned registered tool through one fail-closed boundary.

    The permission callback is supplied by the trusted host and must evaluate
    the provided registration, declared permission, and canonical resource
    scope against the host's grant store. Grant data is never accepted in the
    invocation payload.
    """
    root = ROOT.resolve()
    from engine.operation_authority import operation_context
    bound_operation=operation_context.get()
    if bound_operation is not None and callable(permission_check):
        original_permission_check=permission_check
        def bound_permission_check(request):
            token=operation_context.set(bound_operation)
            try:return original_permission_check(request)
            finally:operation_context.reset(token)
        permission_check=bound_permission_check
    supplied_id = invocation.get("tool_id") if isinstance(invocation, Mapping) else None
    tool_id = supplied_id if isinstance(supplied_id, str) else None
    try:
        schemas, schema_registry = _load_schemas(root)
        invocation_schema = schemas[INVOCATION_SCHEMA_ID]
        outcome_schema = invocation_schema["$defs"]["outcome"]
        request_validator = Draft202012Validator(invocation_schema, registry=schema_registry, format_checker=FormatChecker())
        outcome_validator = Draft202012Validator(outcome_schema, registry=schema_registry, format_checker=FormatChecker())
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, SchemaError, ValueError, TypeError):
        return _outcome(status="failed", tool_id=tool_id, error_code="schema_registry_unavailable", error_message="Registered invocation schemas are unavailable")

    if list(request_validator.iter_errors(invocation)):
        result = _outcome(status="failed", tool_id=tool_id, error_code="invalid_invocation", error_message="Invocation does not match the registered request contract")
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    if validate_registry(root):
        result = _outcome(status="failed", tool_id=tool_id, error_code="registry_invalid", error_message="Tool registry validation failed")
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    manifest = _manifest_for_tool(root, tool_id)
    if manifest is None:
        result = _outcome(status="denied", tool_id=tool_id, error_code="tool_not_registered", error_message="Tool is not uniquely registered")
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    trusted = _TRUSTED_BINDINGS.get(tool_id)
    if trusted is None:
        result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Tool has no trusted binding")
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    evidence = {
        "tool_version": trusted["version"],
        "binding": trusted["entrypoint"],
        "input_schema_id": trusted["input_schema_id"],
        "output_schema_id": trusted["output_schema_id"],
        "permission_decisions": [],
        "output_sha256": None,
    }
    if (
        manifest.get("version") != trusted["version"]
        or manifest.get("entrypoint") != trusted["entrypoint"]
        or manifest.get("execution_type") != trusted.get("execution_type", "deterministic")
        or manifest.get("permissions") != trusted["permissions"]
        or manifest.get("side_effects") != trusted["side_effects"]
        or manifest.get("recovery") != trusted["recovery"]
    ):
        result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Manifest does not match the trusted binding declaration", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    if trusted.get("permission_scopes") is not None and any(
        _permission_scope(trusted, permission, root) is None for permission in trusted["permissions"]
    ):
        result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Trusted permission scopes are invalid", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    if manifest.get("status") != "active":
        result = _outcome(status="denied", tool_id=tool_id, error_code="tool_not_active", error_message="Planned or deprecated tools cannot be invoked", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    input_schema = schemas.get(trusted["input_schema_id"])
    output_schema = schemas.get(trusted["output_schema_id"])
    if input_schema is None or output_schema is None:
        result = _outcome(status="failed", tool_id=tool_id, error_code="schema_registry_unavailable", error_message="Tool input or output schema is not registered", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    input_validator = Draft202012Validator(input_schema, registry=schema_registry, format_checker=FormatChecker())
    if list(input_validator.iter_errors(invocation["payload"])):
        result = _outcome(status="failed", tool_id=tool_id, error_code="invalid_input", error_message="Tool payload does not match its registered input schema", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    dynamic_scopes = None
    scope_resolver = trusted.get("scope_resolver")
    supported_scope_resolvers = {
        "git_worktree", "testing_run", "git_stage", "git_commit", "quality_assess", "quality_prepare_review",
        "git_merge", "release_manifest", "ai_coding_task", "delivery_plan", "workspace_provision", "delivery_ready", "delivery_reconcile", "delivery_activate", "interpreter_provision", "common_filesystem", "common_context", "common_knowledge", "structured_ai", "workspace_discovery", "workspace_target", "mary_requirements", "aharon_architecture", "aharon_delivery", "david_project_planning", "commissioned_input",
    }
    if scope_resolver is not None and scope_resolver not in supported_scope_resolvers:
        result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Trusted dynamic scope resolver is unsupported", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    if scope_resolver == "commissioned_input":
        from engine.commissioned_inputs import exact_scope
        dynamic_scopes = exact_scope(invocation["payload"], tool_id, trusted["permissions"])
    elif scope_resolver == "structured_ai":
        from tools.ai.structured import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], trusted["permissions"])
    elif scope_resolver == "common_context":
        from tools.code.context import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], trusted["permissions"])
    elif scope_resolver == "common_knowledge":
        from tools.knowledge.retrieval import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], trusted["permissions"])
    elif scope_resolver == "common_filesystem":
        from tools.filesystem.common import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], trusted["permissions"])
    elif scope_resolver == "interpreter_provision":
        dynamic_scopes = _interpreter_provision_scopes(invocation["payload"])
    elif scope_resolver == "git_worktree":
        dynamic_scopes = _git_worktree_permission_scopes(invocation["payload"])
    elif scope_resolver == "testing_run":
        dynamic_scopes = _testing_run_permission_scopes(invocation["payload"])
    elif scope_resolver == "git_stage":
        dynamic_scopes = _git_stage_permission_scopes(invocation["payload"])
    elif scope_resolver == "git_commit":
        dynamic_scopes = _git_commit_permission_scopes(invocation["payload"])
    elif scope_resolver == "quality_prepare_review":
        dynamic_scopes = _quality_assess_permission_scopes(invocation["payload"], root)
        if dynamic_scopes is not None:
            request = invocation["payload"]["request"]
            dynamic_scopes["git.read"] = {"resource":"git_repository","workspace_id":"rig-build","path":request.get("source_root",str(root))}
    elif scope_resolver == "quality_assess":
        dynamic_scopes = _quality_assess_permission_scopes(invocation["payload"], root)
    elif scope_resolver == "git_merge":
        dynamic_scopes = _git_merge_permission_scopes(invocation["payload"], root)
    elif scope_resolver == "release_manifest":
        dynamic_scopes = _release_manifest_permission_scopes(invocation["payload"], root)
    elif scope_resolver == "ai_coding_task":
        dynamic_scopes = _ai_coding_permission_scopes(invocation["payload"])
    elif scope_resolver == "aharon_architecture":
        from tools.architecture.commission import scope_for
        dynamic_scopes = scope_for(invocation["payload"], root, tool_id.split(".")[1])
    elif scope_resolver == "david_project_planning":
        from tools.delivery.project_planning import scope_for
        dynamic_scopes = scope_for(invocation["payload"], root, tool_id.split(".")[1])
    elif scope_resolver == "aharon_delivery":
        from tools.delivery.architecture_handoff import scope_for
        dynamic_scopes = scope_for(invocation["payload"], root)
    elif scope_resolver == "mary_requirements":
        from tools.requirements.commission import scope_for
        dynamic_scopes = scope_for(invocation["payload"], root, tool_id.split(".")[1])
    elif scope_resolver in {"workspace_discovery", "workspace_target"}:
        from tools.workspace.discover import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], root, resolve=scope_resolver == "workspace_target")
    elif scope_resolver == "workspace_provision":
        from tools.workspace.provision import permission_scopes
        dynamic_scopes = permission_scopes(invocation["payload"], root)
    elif scope_resolver == "delivery_plan":
        dynamic_scopes = _delivery_plan_permission_scopes(invocation["payload"])
    elif scope_resolver == "delivery_reconcile":
        task_id = invocation["payload"].get("task_id")
        source = invocation["payload"].get("source_root")
        if isinstance(task_id, str) and isinstance(source, str):
            supplied = Path(source)
            if supplied.is_absolute() and not supplied.is_symlink() and str(supplied.resolve()) == source:
                dynamic_scopes = {p: {"resource": resource, "workspace_id": "rig-build", "task_id": task_id, "path": source}
                    for p, resource in [("backlog.transition", "backlog_task"), ("evidence.write", "task_acceptance"), ("evidence.read", "test_evidence")]}
                from engine.runtime_paths import shared_state_root
                dynamic_scopes["approval.read"] = {"resource": "approval_store", "workspace_id": "rig-build", "path": str(shared_state_root(root) / "state/approvals.db"), "action": "quality.assess"}
                dynamic_scopes["git.read"] = {"resource": "git_repository", "workspace_id": "rig-build", "task_id": task_id, "path": source}
    elif scope_resolver == "delivery_activate":
        payload = invocation["payload"]
        source = Path(payload["source_root"])
        if source.is_absolute() and not source.is_symlink() and source.resolve() == source:
            dynamic_scopes = {p: {"resource": "backlog_task", "workspace_id": "rig-build", "task_id": payload["task_id"], "path": str(source)} for p in trusted["permissions"]}
            dynamic_scopes["git.read"]["resource"] = "git_repository"
    elif scope_resolver == "delivery_ready":
        task_id = invocation["payload"].get("task_id")
        if isinstance(task_id, str) and re.fullmatch(r"RIG-[0-9]{4}\.[0-9]+", task_id):
            scope = {"resource": "backlog_task", "workspace_id": "rig-build", "task_id": task_id}
            dynamic_scopes = {p: dict(scope) for p in trusted["permissions"]}
    if scope_resolver in {"structured_ai", "common_context", "common_knowledge", "common_filesystem", "interpreter_provision", "delivery_activate", "delivery_reconcile", "delivery_ready", "git_worktree", "testing_run", "git_stage", "git_commit", "quality_assess", "quality_prepare_review", "git_merge", "release_manifest", "ai_coding_task", "delivery_plan", "workspace_provision", "workspace_discovery", "workspace_target", "mary_requirements", "aharon_architecture", "aharon_delivery", "david_project_planning", "commissioned_input"}:
        if dynamic_scopes is None:
            result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Trusted dynamic resource scope is invalid", evidence=evidence)
            return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    registration = {key: manifest[key] for key in ("id", "status", "permissions")}
    denied = False
    for permission in manifest["permissions"]:
        if tool_id == "testing.run" and permission == "network.local" and dynamic_scopes is not None and permission not in dynamic_scopes:
            continue
        if (tool_id == "ai.execute_coding_task" and invocation["payload"].get("deterministic_edit") is not None
                and permission in {"ai.execute_coding", "ai.invoke", "network.external", "process.execute", "telemetry.publish", "approval.read"}):
            continue
        if (tool_id in {"ai.execute_coding_task", "ai.interpret", "ai.generate_structured"} and permission == "process.execute"
                and dynamic_scopes is not None and permission not in dynamic_scopes):
            # The declared process capability is consumed only by the CLI
            # transport, whose exact command is checked again immediately
            # before launch. API transport does not spawn a process.
            continue
        scope = dynamic_scopes.get(permission) if dynamic_scopes is not None else _permission_scope(trusted, permission, root)
        if scope is None:
            result = _outcome(status="denied", tool_id=tool_id, error_code="binding_not_allowed", error_message="Trusted permission scopes are invalid", evidence=evidence)
            return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
        if not callable(permission_check):
            result = _outcome(status="denied", tool_id=tool_id, error_code="permission_unavailable", error_message="Trusted permission evaluator is unavailable", evidence=evidence)
            return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
        request = {"tool_registration": registration, "permission": permission, "scope": scope}
        try:
            decision = permission_check(request)
        except Exception:
            decision = None
        if isinstance(decision, PermissionDecision):
            record = decision.to_record()
        else:
            record = {"decision": "deny", "reason_code": "policy_unavailable"}
        evidence["permission_decisions"].append({"permission": permission, **record})
        if record["decision"] != "allow" or record["reason_code"] != "allowed":
            denied = True
            if authorization_only:
                continue
            result = _outcome(status="denied", tool_id=tool_id, error_code="permission_denied", error_message="Permission policy denied tool invocation", evidence=evidence)
            return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    # Host-only permission preview: never import or run a tool. This is not
    # a successful tool invocation, and never enters the execution ledger.
    if authorization_only:
        return {"status": "denied" if denied else "authorized", "evidence": evidence}
    try:
        function = _import_trusted_binding(trusted, root)
    except Exception:
        result = _outcome(status="failed", tool_id=tool_id, error_code="binding_import_failed", error_message="Trusted tool binding could not be imported", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    tool_context = dict(invocation.get("context", {}))
    if tool_id == "ai.execute_coding_task":
        # Host-only signal; invocation context is schema-closed and cannot supply it.
        tool_context["_trusted_cli_authenticated"] = cli_authenticated is True
    if dynamic_scopes is not None:
        tool_context["_trusted_permission_scopes"] = dynamic_scopes
        registration_for_callback = registration

        def trusted_permission_check(permission: str, scope: Mapping[str, str]) -> PermissionDecision:
            if not callable(permission_check):
                return PermissionDecision(False, "policy_unavailable")
            if scope_resolver in {"delivery_plan", "common_filesystem", "common_context", "common_knowledge", "structured_ai", "workspace_discovery", "workspace_target", "workspace_provision", "mary_requirements", "aharon_architecture", "aharon_delivery", "david_project_planning", "commissioned_input"} and permission not in registration_for_callback["permissions"]:
                return PermissionDecision(False, "permission_not_declared")
            try:
                decision = permission_check({
                    "tool_registration": registration_for_callback,
                    "permission": permission,
                    "scope": dict(scope),
                })
            except Exception:
                return PermissionDecision(False, "policy_unavailable")
            return decision if isinstance(decision, PermissionDecision) else PermissionDecision(False, "policy_unavailable")

        tool_context["_trusted_permission_check"] = trusted_permission_check
    try:
        tool_result = function(invocation["payload"], tool_context)
    except Exception:
        result = _outcome(status="failed", tool_id=tool_id, error_code="binding_call_failed", error_message="Trusted tool binding failed", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    output_validator = Draft202012Validator(output_schema, registry=schema_registry, format_checker=FormatChecker())
    if list(output_validator.iter_errors(tool_result)):
        result = _outcome(status="failed", tool_id=tool_id, error_code="invalid_output", error_message="Tool result does not match its registered output schema", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
    try:
        canonical_result = json.dumps(tool_result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        result = _outcome(status="failed", tool_id=tool_id, error_code="invalid_output", error_message="Tool result is not canonical JSON", evidence=evidence)
        return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")

    evidence["output_sha256"] = hashlib.sha256(canonical_result.encode("utf-8")).hexdigest()
    result = _outcome(status="success", tool_id=tool_id, result=tool_result, evidence=evidence)
    return result if outcome_validator.is_valid(result) else _outcome(status="failed", tool_id=None, error_code="schema_registry_unavailable")
