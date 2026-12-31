"""Validate and run deterministic workflows through the trusted tool dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Mapping

from functools import lru_cache
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from engine.dispatch import PermissionCheck, dispatch_tool
from engine.registry import ROOT, validate_registry
from engine.state import ExecutionStateStore, WorkflowAdmission, CoordinationError


_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts/workflow.v1.schema.json"
_SCHEMA = json.loads(_SCHEMA_PATH.read_text())
Draft202012Validator.check_schema(_SCHEMA)
_VALIDATOR = Draft202012Validator(_SCHEMA, format_checker=FormatChecker())
_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SKILL_RESULT_SCHEMA_ID = "https://automation-rig.local/contracts/skill-execution-output.v1.schema.json"

# Business success belongs to the pinned tool contract, not its dispatch envelope.
# A new binding needs an explicit policy before it can advance a workflow.
_SUCCESS_STATUSES = {
    'design.assess': {"ok"},
    'design.retrieve_patterns': {"ok"},
    'design.define_experience': {"ok"},
    'design.define_language': {"ok"},
    'design.compose': {"ok"},
    'design.prototype': {"ok"},
    'design.manage_assets': {"ok"},
    'design.validate': {"ok"},
    'code.preview_dependencies': {"ok"},
    'code.preview_scaffold': {"ok"},
    'code.preview_fix': {"ok"},
    'code.preview_refactor': {"ok"},
    'code.preview_dependency_plan': {"ok"},
    'testing.preview_cases': {"ok"},
    'testing.preview_case_matrix': {"ok"},
    'testing.assess_junit': {"ok"},
    'testing.assess_acceptance_coverage': {"ok"},
    'testing.preview_report': {"ok"},
    'testing.compare_visual': {"ok"},
    'quality.assess_supplied_code': {"ok"},
    'quality.assess_security_findings': {"ok"},
    'quality.assess_supplied_policies': {"ok"},
    'quality.assess_acceptance_trace': {"ok"},
    'quality.assess_change_scope': {"ok"},
    'release.preview_candidate': {"ok"},
    'release.package_supplied_files': {"ok"},
    'release.verify_supplied_package': {"ok"},
    'release.preview_rollback': {"ok"},
    'knowledge.preview_lessons': {"ok"},
    'knowledge.review_duplicates': {"ok"},
    'knowledge.aggregate_supplied_metrics': {"ok"},
    'knowledge.detect_supplied_patterns': {"ok"},
    'knowledge.preview_recommendations': {"ok"},
    'knowledge.compare_supplied_baselines': {"ok"},
    'knowledge.preview_synchronisation': {"ok"},

    'architecture.inventory': {'ok'},
    'architecture.match_template': {'ok'},
    'architecture.render': {'ok'},
    'architecture.generate_interface': {'ok'},
    'architecture.check_constraints': {'ok'},
    'architecture.check_dependencies': {'ok'},
    'architecture.update_decision': {'ok'},
    'delivery.match_work_patterns': {'ok'},
    'delivery.create_items': {'ok'},
    'delivery.calculate_schedule': {'ok'},
    'delivery.build_dependency_graph': {'ok'},
    'delivery.calculate_progress': {'ok'},
    'delivery.load_backlog': {'ok'},

    'requirements.parse': {"ok"},
    'requirements.load': {"ok"},
    'requirements.check_gaps': {"ok"},
    'requirements.match_criteria': {"ok"},
    'requirements.diff': {"ok"},
    'requirements.apply_change': {"ok"},

    'code.analyse_ast': {"ok"},
    'knowledge.get': {"ok"},
    'knowledge.search': {"ok"},
    'core.hash': {"ok"},
    'core.generate_id': {"ok"},
    'core.timestamp': {"ok"},
    'core.compare': {"ok"},
    'core.deduplicate': {"ok"},
    'core.merge': {"ok"},
    'core.resolve_references': {"ok"},
    'core.evaluate_rules': {"ok"},
    'schema.load': {"ok"},
    'schema.validate_references': {"ok"},
    'filesystem.read': {"ok"},
    'filesystem.metadata': {"ok"},
    'filesystem.discover': {"ok"},
    'filesystem.atomic_write': {"ok"},

    "delivery.transition_ready": {"ready"},
    "delivery.activate_story": {"active"},
    "delivery.refine_source": {"ready"},
    "environment.provision_interpreter": {"created", "reused"},
    "delivery.reconcile_story": {"verified"},
    "delivery.select_next": {"selected", "no_work"},
    "delivery.select_next_self": {"selected", "no_work"},
    "request.match_rules": {"matched", "unmatched"},
    "request.parse": {"parsed"},
    "request.classify": {"routed"},
    "request.check_completeness": {"complete"},
    "workspace.discover": {"discovered"},
    "workspace.resolve": {"resolved"},
    "workspace.provision": {"provisioned"},
    "git.worktree": {"created", "reused"},
    "testing.run": {"passed"},
    "git.stage": {"staged"},
    "git.commit": {"committed"},
    "quality.evaluate_rules": {"passed", "accepted_exception"},
    "quality.prepare_review": {"prepared"},
    "git.merge": set(),  # pending_postcheck is not integration acceptance.
    "release.build_manifest": {"prepared"},
    'git.project_prepare': {"ok"},
    'testing.project_run': {"ok"},
    'git.project_commit': {"ok"},
    'release.project_gate': {"ok"},
    "git.merge_local": {"ok"},
    "testing.check_local": {"ok"},
    "quality.assess_local": {"ok"},
    "release.promote_local": {"ok"},
    "release.login_local": {"ok"},
    "release.rollback_local": {"ok"},
    'git.project_integrate': {"ok"},
    "ai.execute_coding_task": {"succeeded"},
    "ai.interpret": {"succeeded"},
    "ai.generate_structured": {"succeeded"},
}


def _business_failure(binding: Mapping, result: object) -> str | None:
    if not isinstance(result, Mapping) or binding.get("version") != "1.0.0":
        return "unknown"
    status = result.get("status")
    if "outcome" in result and result["outcome"] != status:
        return "uncertain"
    issues = result.get("issues")
    if status == "incomplete" or (status == "rejected" and isinstance(issues, list) and any(
        isinstance(issue, Mapping) and issue.get("code") == "invalid_json"
        for issue in issues
    )):
        return "needs_clarification"
    if binding.get("id") == "schema.validate":
        if status is not None:
            return status if isinstance(status, str) and status else "unknown"
        return None if result.get("valid") is True else "failed"
    allowed = _SUCCESS_STATUSES.get(binding.get("id"), set())
    if isinstance(status, str) and status in allowed:
        if "valid" in result and result["valid"] is not True:
            return "uncertain"
        return None
    return status if isinstance(status, str) and status else "unknown"


@dataclass(frozen=True)
class WorkflowPlan:
    status: str
    ordered_steps: tuple[dict[str, Any], ...] = ()
    error: dict[str, str] | None = None


@dataclass(frozen=True)
class AgentSkillResolution:
    status: str
    skills: tuple[dict[str, Any], ...] = ()
    error: dict[str, str] | None = None


def _path_value(value: Any, path: list[str]) -> Any:
    current = value
    for part in path:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise KeyError("mapping_path_missing")
    return current


def _tool_manifest(root: Path, tool_id: str) -> dict[str, Any] | None:
    namespace, _, name = tool_id.partition(".")
    matches: list[dict[str, Any]] = []
    for path in (root / "tools" / namespace / "manifests").glob(f"{name}.json"):
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            manifest = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(manifest, dict) and manifest.get("id") == tool_id:
            matches.append(manifest)
    return matches[0] if len(matches) == 1 else None


def _skill_manifest(root: Path, skill_id: str) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []
    for path in (root / "skills").rglob("*.json"):
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            manifest = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(manifest, dict) and manifest.get("id") == skill_id:
            matches.append(manifest)
    return matches[0] if len(matches) == 1 else None


@lru_cache(maxsize=384)
def _check_contract_text(text: str) -> None:
    """Memoise successful meta-schema checks only. Never share parsed objects."""
    Draft202012Validator.check_schema(json.loads(text))


def _contract_schemas(root: Path) -> dict[str, dict[str, Any]]:
    schemas: dict[str, dict[str, Any]] = {}
    for path in sorted((root / "contracts").glob("*.json")):
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            text = path.read_text()
            value = json.loads(text)
            if isinstance(value, dict) and isinstance(value.get("$id"), str):
                if len(text) <= 65536:
                    _check_contract_text(text)
                else:
                    Draft202012Validator.check_schema(value)
                schemas[value["$id"]] = value
        except Exception:
            continue
    return schemas


def _contract_registry(schemas: Mapping[str, dict[str, Any]]) -> Registry[Any]:
    registry: Registry[Any] = Registry()
    for schema_id, schema in schemas.items():
        registry = registry.with_resource(schema_id, Resource.from_contents(schema))
    return registry


def _schema_for_id(schema_id: object, schemas: Mapping[str, dict[str, Any]]) -> Mapping[str, Any] | None:
    if not isinstance(schema_id, str):
        return None
    base, separator, fragment = schema_id.partition("#")
    schema = schemas.get(base)
    if schema is None:
        return None
    if not separator or not fragment:
        return schema
    if not fragment.startswith("/"):
        return None
    current: Any = schema
    for raw_part in fragment[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current if isinstance(current, Mapping) else None


def _schema_path(schema: Mapping[str, Any], path: list[str]) -> Mapping[str, Any] | None:
    current: Mapping[str, Any] = schema
    for part in path:
        properties = current.get("properties", {})
        if isinstance(properties, Mapping) and part in properties and isinstance(properties[part], Mapping):
            current = properties[part]
        elif part.isdigit() and isinstance(current.get("items"), Mapping):
            current = current["items"]
        else:
            return None
    return current


def _schema_types_compatible(source: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    """Accept a mapping only when the declared source types fit the target."""
    source_type = source.get("type")
    target_type = target.get("type")
    if target_type is None:
        return True
    if source_type is None:
        branches = source.get("oneOf", source.get("anyOf", []))
        return isinstance(branches, list) and any(
            isinstance(branch, Mapping) and _schema_types_compatible(branch, target)
            for branch in branches
        )
    source_types = set(source_type if isinstance(source_type, list) else [source_type])
    target_types = set(target_type if isinstance(target_type, list) else [target_type])
    return bool(source_types & target_types)


def _field_mappings_valid(
    bindings: list[dict[str, Any]], ordered: tuple[dict[str, Any], ...],
    schemas: Mapping[str, dict[str, Any]], input_schema: Mapping[str, Any] | None = None,
) -> bool:
    by_id = {binding["id"]: binding for binding in bindings}
    for binding in ordered:
        step_input_schema = schemas.get(binding["input_schema_id"])
        output_schema = schemas.get(binding["output_schema_id"])
        if step_input_schema is None or output_schema is None:
            return False
        input_properties = step_input_schema.get("properties", {})
        if not isinstance(input_properties, Mapping):
            return False
        for target, source in binding["input_mapping"].items():
            target_schema = input_properties.get(target)
            if not isinstance(target_schema, Mapping):
                return False
            if "literal" in source:
                if not Draft202012Validator(target_schema).is_valid(source["literal"]):
                    return False
            elif "from_input" in source:
                if source.get("from_input") is not True or input_schema is None:
                    return False
                source_schema = _schema_path(input_schema, source["path"])
                if source_schema is None or not _schema_types_compatible(source_schema, target_schema):
                    return False
            else:
                source_binding = by_id.get(source["from_step"])
                source_schema = schemas.get(source_binding["output_schema_id"]) if source_binding else None
                source_field = _schema_path(source_schema, source["path"]) if source_schema is not None else None
                if source_field is None or not _schema_types_compatible(source_field, target_schema):
                    return False
        for path in binding["output_mapping"].values():
            if _schema_path(output_schema, path) is None:
                return False
        predicate = binding.get("predicate")
        if predicate is not None:
            source_binding = by_id.get(predicate["from_step"])
            source_schema = schemas.get(source_binding["output_schema_id"]) if source_binding else None
            if source_schema is None or _schema_path(source_schema, predicate["path"]) is None:
                return False
    return True


def resolve_agent_skill_subset(agent: object, repo_root: str | Path = ROOT) -> AgentSkillResolution:
    """Resolve only an agent's declared active skill subset; never invoke AI or tools."""
    root = Path(repo_root).resolve()
    try:
        agent_schema = json.loads((root / "contracts/agent-manifest.v1.schema.json").read_text())
        skill_schema = json.loads((root / "contracts/skill-manifest.v1.schema.json").read_text())
        Draft202012Validator.check_schema(agent_schema)
        Draft202012Validator.check_schema(skill_schema)
    except Exception:
        return AgentSkillResolution("blocked", error={"code": "manifest_schema_unavailable"})
    if not isinstance(agent, Mapping) or not Draft202012Validator(agent_schema, format_checker=FormatChecker()).is_valid(agent):
        return AgentSkillResolution("rejected", error={"code": "invalid_agent_manifest"})
    if agent.get("status") != "active":
        return AgentSkillResolution("blocked", error={"code": "inactive_agent"})
    schemas = _contract_schemas(root)
    resolved: list[dict[str, Any]] = []
    for skill_id in agent["active_skills"]:
        if skill_id not in agent["skills"]:
            return AgentSkillResolution("blocked", error={"code": "skill_outside_agent_subset", "skill_id": skill_id})
        skill = _skill_manifest(root, skill_id)
        if skill is None:
            return AgentSkillResolution("blocked", error={"code": "unregistered_skill", "skill_id": skill_id})
        if not Draft202012Validator(skill_schema, format_checker=FormatChecker()).is_valid(skill):
            return AgentSkillResolution("rejected", error={"code": "invalid_skill_manifest", "skill_id": skill_id})
        if skill.get("status") != "active":
            return AgentSkillResolution("blocked", error={"code": "inactive_skill", "skill_id": skill_id})
        idris_hybrid = (agent.get("id") == "development" and skill_id == "development.implement"
                        and skill.get("execution_type") == "hybrid")
        adam_hybrid = (agent.get("id") == "intake" and skill_id == "intake.interpret"
                       and skill.get("execution_type") == "hybrid"
                       and skill.get("proposed_tool_sequence") == ["ai.interpret"])
        mary_hybrid = (agent.get("id") == "requirements" and skill_id == "requirements.interpret"
                       and skill.get("execution_type") == "hybrid" and skill.get("proposed_tool_sequence") == ["ai.interpret"])
        aharon_hybrid = (agent.get("id") == "architecture" and skill_id == "architecture.propose_semantic"
                         and skill.get("execution_type") == "hybrid" and skill.get("proposed_tool_sequence") == ["ai.generate_structured"])
        solomon_hybrid = (agent.get("id") == "quality" and skill_id == "quality.interpret_review"
                          and skill.get("execution_type") == "hybrid"
                          and skill.get("proposed_tool_sequence") == ["ai.interpret"])
        consult = (skill_id == "common.consult" and skill.get("execution_type") == "hybrid"
                   and skill.get("proposed_tool_sequence") == ["ai.interpret"]
                   and len(skill.get("bindings", [])) == 1 and skill["bindings"][0]["tool_id"] == "ai.interpret")
        if skill.get("execution_type") != "non_generative" and not (consult or idris_hybrid or adam_hybrid or mary_hybrid or aharon_hybrid or solomon_hybrid):
            return AgentSkillResolution("blocked", error={"code": "non_deterministic_skill", "skill_id": skill_id})
        bindings = skill["bindings"]
        skill_input_schema_id = skill.get("input_schema_id") or bindings[0]["input_schema_id"]
        input_schema = _schema_for_id(skill_input_schema_id, schemas)
        if input_schema is None:
            return AgentSkillResolution("rejected", error={"code": "skill_input_contract_unavailable", "skill_id": skill_id})
        output_schema_id = skill.get("output_schema_id")
        if output_schema_id is not None and _schema_for_id(output_schema_id, schemas) is None:
            return AgentSkillResolution("rejected", error={"code": "skill_output_contract_unavailable", "skill_id": skill_id})
        steps = [
            {
                "id": binding["id"],
                "depends_on": binding["depends_on"],
                "tool": {"id": binding["tool_id"], "version": binding["tool_version"]},
                "input_mapping": binding["input_mapping"],
                "output_mapping": binding["output_mapping"],
                **({"predicate": binding["predicate"]} if "predicate" in binding else {}),
                **({"on_predicate_false": binding["on_predicate_false"]} if "on_predicate_false" in binding else {}),
            }
            for binding in bindings
        ]
        ordered = _ordered_steps(steps)
        if ordered is None or [step["tool"]["id"] for step in ordered] != skill["proposed_tool_sequence"]:
            return AgentSkillResolution("rejected", error={"code": "invalid_skill_binding_order", "skill_id": skill_id})
        ordered_bindings = tuple(next(binding for binding in bindings if binding["id"] == step["id"]) for step in ordered)
        if not _field_mappings_valid(bindings, ordered_bindings, schemas, input_schema):
            return AgentSkillResolution("rejected", error={"code": "invalid_skill_field_mapping", "skill_id": skill_id})
        # Fixed external adapters are deterministic orchestration operations, not
        # generative capabilities. Permit only their declared role-specific bindings.
        fixed_external = {
            ("delivery", "delivery.prepare_interpreter", "environment.provision_interpreter"),
            ("delivery", "delivery.prepare_worktree", "git.worktree"),
            ("testing", "testing.execute", "testing.run"),
            ("testing", "testing.execute_retained", "testing.run"),
            ("development", "development.prepare_changeset", "git.stage"),
            ("development", "development.commit_changeset", "git.commit"),
            ("development", "development.integrate_candidate", "git.merge"),
            ("development", "development.prepare_csv", "git.project_prepare"),
            ("development", "development.commit_csv", "git.project_commit"),
            ("development", "development.integrate_csv", "git.project_integrate"),
            ("development", "development.merge_local", "git.merge_local"),
            ("testing", "testing.check_local", "testing.check_local"),
            ("release", "release.promote_local", "release.promote_local"),
            ("release", "release.login_local", "release.login_local"),
            ("release", "release.rollback_local", "release.rollback_local"),
            ("testing", "testing.test_csv", "testing.project_run"),
        }
        for binding in ordered:
            tool = _tool_manifest(root, binding["tool"]["id"])
            if tool is None:
                return AgentSkillResolution("blocked", error={"code": "unregistered_tool", "skill_id": skill_id, "tool_id": binding["tool"]["id"]})
            if tool.get("version") != binding["tool"]["version"]:
                return AgentSkillResolution("blocked", error={"code": "tool_version_mismatch", "skill_id": skill_id, "tool_id": binding["tool"]["id"]})
            if tool.get("status") != "active":
                return AgentSkillResolution("blocked", error={"code": "inactive_tool", "skill_id": skill_id, "tool_id": binding["tool"]["id"]})
            if tool.get("execution_type") != "deterministic" and not (
                idris_hybrid and tool.get("id") == "ai.execute_coding_task"
                and tool.get("execution_type") == "ai_assisted"
            ) and not (
                ((consult or adam_hybrid or mary_hybrid or solomon_hybrid) and tool.get("id") == "ai.interpret" or aharon_hybrid and tool.get("id") == "ai.generate_structured") and tool.get("execution_type") == "ai_assisted"
            ) and not (
                tool.get("execution_type") == "external"
                and (agent.get("id"), skill_id, tool.get("id")) in fixed_external
            ):
                return AgentSkillResolution("blocked", error={"code": "non_deterministic_tool", "skill_id": skill_id, "tool_id": binding["tool"]["id"]})
        resolved.append({"id": skill_id, "version": skill["version"], "bindings": list(ordered)})
    return AgentSkillResolution("resolved", tuple(resolved))


def _ordered_steps(steps: list[dict[str, Any]]) -> tuple[dict[str, Any], ...] | None:
    by_id = {step["id"]: step for step in steps}
    if len(by_id) != len(steps):
        return None
    positions = {step["id"]: index for index, step in enumerate(steps)}
    for step in steps:
        dependencies = step["depends_on"]
        if any(dependency not in by_id or dependency == step["id"] for dependency in dependencies):
            return None
        for source_id in _mapping_sources(step):
            if source_id not in dependencies:
                return None

    remaining = {step["id"]: set(step["depends_on"]) for step in steps}
    result: list[dict[str, Any]] = []
    while remaining:
        ready = sorted((step_id for step_id, deps in remaining.items() if not deps), key=positions.__getitem__)
        if not ready:
            return None
        for step_id in ready:
            result.append(by_id[step_id])
            del remaining[step_id]
        for deps in remaining.values():
            deps.difference_update(ready)
    return tuple(result)


def _mapping_leaves(source):
    if "object" in source:
        for item in source["object"].values():
            yield from _mapping_leaves(item)
    elif "array" in source:
        for item in source["array"]:
            yield from _mapping_leaves(item)
    else:
        yield source


def _mapping_sources(step: Mapping[str, Any]) -> set[str]:
    sources = set()
    predicate = step.get("predicate")
    if isinstance(predicate, Mapping) and "from_step" in predicate:
        sources.add(predicate["from_step"])
    for source in step.get("input_mapping", {}).values():
        for leaf in _mapping_leaves(source):
            if "from_step" in leaf:
                sources.add(leaf["from_step"])
    for path in step.get("output_mapping", {}).values():
        if not isinstance(path, list):
            continue
    return sources


def _skill_owner(step: Mapping[str, Any], root: Path) -> tuple[str, dict[str, Any]]:
    namespace = step["skill"]["id"].split(".")[0]
    owner = step.get("agent_id", namespace)
    if not isinstance(owner, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", owner):
        raise ValueError("skill_owner_invalid")
    if (namespace == "common" and "agent_id" not in step) or (namespace != "common" and owner != namespace):
        raise ValueError("skill_owner_invalid")
    path = root / "agents" / (owner + ".json")
    if path.is_symlink():
        raise ValueError("skill_owner_invalid")
    agent = json.loads(path.read_text())
    if agent.get("id") != owner:
        raise ValueError("skill_owner_invalid")
    return owner, agent


def _predicate_matches(predicate: Mapping[str, Any], actual: Any) -> bool:
    """Finite typed JSON comparison; booleans never equal integers."""
    op = "equals" if "equals" in predicate else "not_equals"
    equal = json.dumps(actual, sort_keys=True, separators=(",", ":"), allow_nan=False) == json.dumps(
        predicate[op], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return equal if op == "equals" else not equal


def validate_workflow(workflow: object, repo_root: str | Path = ROOT) -> WorkflowPlan:
    """Check shape, dependency graph and exact live registered bindings."""
    errors = sorted(_VALIDATOR.iter_errors(workflow), key=lambda error: (tuple(map(str, error.absolute_path)), error.message))
    if errors:
        first = errors[0]
        path = ".".join(str(part) for part in first.absolute_path) or "$"
        return WorkflowPlan("rejected", error={"code": "invalid_workflow", "path": path})
    assert isinstance(workflow, Mapping)
    if workflow.get("status", "active") != "active":
        return WorkflowPlan("blocked", error={"code": "inactive_workflow", "path": "status"})
    if workflow.get('executor') is not None:
        return WorkflowPlan('blocked', error={'code':'host_executor_required','path':'executor'})
    steps = workflow["steps"]
    ordered = _ordered_steps(steps)
    if ordered is None:
        return WorkflowPlan("rejected", error={"code": "invalid_dependency_graph", "path": "steps"})

    root = Path(repo_root).resolve()
    schemas = _contract_schemas(root)
    input_schema_id = workflow.get("input_schema_id")
    input_schema = _schema_for_id(input_schema_id, schemas)
    if input_schema_id is not None and input_schema is None:
        return WorkflowPlan("rejected", error={"code": "workflow_input_contract_unavailable", "path": "input_schema_id"})
    output_schema_id = workflow.get("output_schema_id")
    if output_schema_id is not None and _schema_for_id(output_schema_id, schemas) is None:
        return WorkflowPlan("rejected", error={"code": "workflow_output_contract_unavailable", "path": "output_schema_id"})
    registry_errors = validate_registry(root)
    if registry_errors:
        return WorkflowPlan("blocked", error={"code": "tool_registry_invalid", "path": "tools"})
    by_id = {s["id"]: s for s in ordered}
    for step in ordered:
        predicate = step.get("predicate")
        if predicate and "from_input" in predicate:
            if input_schema is None or _schema_path(input_schema, predicate["path"]) is None:
                return WorkflowPlan("rejected", error={"code":"invalid_predicate_mapping","path":f"steps.{step['id']}.predicate"})
        if predicate and "from_step" in predicate and predicate["path"]:
            mapped = by_id[predicate["from_step"]]["output_mapping"]
            if mapped and predicate["path"][0] not in mapped:
                return WorkflowPlan("rejected", error={"code": "invalid_predicate_mapping", "path": f"steps.{step['id']}.predicate"})
        binding_kind = "tool" if "tool" in step else "skill"
        binding = step[binding_kind]
        manifest = _tool_manifest(root, binding["id"]) if binding_kind == "tool" else _skill_manifest(root, binding["id"])
        if manifest is None:
            return WorkflowPlan("rejected", error={"code": f"unregistered_{binding_kind}", "path": f"steps.{step['id']}.{binding_kind}"})
        if manifest.get("version") != binding["version"]:
            return WorkflowPlan("rejected", error={"code": f"{binding_kind}_version_mismatch", "path": f"steps.{step['id']}.{binding_kind}.version"})
        if manifest.get("status") != "active":
            return WorkflowPlan("blocked", error={"code": f"inactive_{binding_kind}", "path": f"steps.{step['id']}.{binding_kind}"})
        if binding_kind == "skill":
            try:
                _, agent = _skill_owner(step, root)
                resolved = resolve_agent_skill_subset(agent, root)
                if resolved.status != 'resolved' or binding['id'] not in {s['id'] for s in resolved.skills}:
                    return WorkflowPlan('blocked', error={'code':'skill_not_active_in_agent','path':f"steps.{step['id']}.skill"})
            except (OSError, ValueError, KeyError):
                return WorkflowPlan('blocked', error={'code':'skill_owner_unavailable','path':f"steps.{step['id']}.skill"})
        for target, mapping in step["input_mapping"].items():
            for source in _mapping_leaves(mapping):
                if "from_input" not in source:
                    continue
                if source.get("from_input") is not True or input_schema is None:
                    return WorkflowPlan("rejected", error={"code": "workflow_input_contract_required", "path": f"steps.{step['id']}.input_mapping.{target}"})
                if _schema_path(input_schema, source["path"]) is None:
                    return WorkflowPlan("rejected", error={"code": "invalid_input_mapping", "path": f"steps.{step['id']}.input_mapping.{target}"})
    return WorkflowPlan("ready", ordered)


def _input_payload(
    step: Mapping[str, Any], outputs: Mapping[str, Any], input_payload: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    def value(source):
        if "object" in source:
            return {key:value(item) for key,item in source["object"].items()}
        if "array" in source:
            return [value(item) for item in source["array"]]
        if "literal" in source:
            return source["literal"]
        if source.get("from_input") is True and input_payload is not None:
            return _path_value(input_payload, source["path"])
        return _path_value(outputs[source["from_step"]], source["path"])
    return {target:value(source) for target,source in step["input_mapping"].items()}


def _registry_pins(plan: WorkflowPlan, root: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for step in plan.ordered_steps:
        if "tool" not in step:
            skill_id = step['skill']['id']
            namespace, name = skill_id.split('.')
            skill_file = root / 'skills' / namespace / (name + '.json')
            owner, _ = _skill_owner(step, root)
            agent_file = root / 'agents' / (owner + '.json')
            pins['skill:' + skill_id] = hashlib.sha256(skill_file.read_bytes()).hexdigest()
            pins['agent:' + owner] = hashlib.sha256(agent_file.read_bytes()).hexdigest()
            skill = json.loads(skill_file.read_text())
            nested = WorkflowPlan('ready', tuple({'tool': b.get('tool') or {'id':b['tool_id'],'version':b['tool_version']}} for b in skill['bindings']))
            pins.update(_registry_pins(nested, root))
            continue
        tool_id = step["tool"]["id"]
        namespace, _, name = tool_id.partition(".")
        matches = list((root / "tools" / namespace / "manifests").glob(f"{name}.json"))
        if len(matches) != 1:
            raise ValueError("tool_manifest_changed")
        manifest_path = matches[0]
        manifest = json.loads(manifest_path.read_text())
        pins[f"tool:{tool_id}"] = str(manifest["version"])
        pins[f"manifest:{tool_id}"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    return pins


def _result(record: Any, outputs: dict[str, Any], completed: list[str], status: str, error: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"status": status, "execution_id": record.execution_id, "completed_steps": completed, "outputs": outputs, "error": error}


def execute_workflow(
    workflow: object,
    *,
    permission_check: PermissionCheck | None,
    state_store: ExecutionStateStore,
    idempotency_key: str,
    max_attempts: int,
    time_limit_seconds: float,
    repo_root: str | Path = ROOT,
    input_payload: object | None = None,
    cli_authenticated: bool = False,
    runtime_metadata: Mapping[str, Any] | None = None,
    admission: WorkflowAdmission | None = None,
) -> dict[str, Any]:
    """Trusted host workflow entrypoint; no concurrent replay of one identity."""
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "state_store_required"}}
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "invalid_idempotency_key"}}
    try:
        with state_store.execution_writer(idempotency_key):
            return _execute_claimed_workflow(workflow, permission_check=permission_check, state_store=state_store,
                idempotency_key=idempotency_key, max_attempts=max_attempts, time_limit_seconds=time_limit_seconds,
                repo_root=repo_root, input_payload=input_payload, cli_authenticated=cli_authenticated,
                runtime_metadata=runtime_metadata, admission=admission)
    except CoordinationError as error:
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": str(error)}}


def _execute_claimed_workflow(
    workflow: object,
    *,
    permission_check: PermissionCheck | None,
    state_store: ExecutionStateStore,
    idempotency_key: str,
    max_attempts: int,
    time_limit_seconds: float,
    repo_root: str | Path = ROOT,
    input_payload: object | None = None,
    cli_authenticated: bool = False,
    runtime_metadata: Mapping[str, Any] | None = None,
    admission: WorkflowAdmission | None = None,
) -> dict[str, Any]:
    """Run or resume a pinned workflow with caller-bounded retries and elapsed time."""
    if Path(repo_root).resolve() != ROOT.resolve():
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": "dispatch_root_mismatch"}}
    if not isinstance(state_store, ExecutionStateStore):
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "state_store_required"}}
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "invalid_max_attempts"}}
    if not isinstance(time_limit_seconds, (int, float)) or isinstance(time_limit_seconds, bool) or not math.isfinite(time_limit_seconds) or time_limit_seconds <= 0:
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "invalid_time_limit"}}
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "invalid_idempotency_key"}}
    if not state_store.writer_owned(idempotency_key):
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": "runtime_writer_required"}}
    plan = validate_workflow(workflow, repo_root)
    if plan.status != "ready":
        return {"status": plan.status, "completed_steps": [], "outputs": {}, "error": plan.error}
    assert isinstance(workflow, Mapping)
    if workflow.get("input_schema_id") is not None:
        schemas = _contract_schemas(Path(repo_root).resolve())
        input_schema = _schema_for_id(workflow["input_schema_id"], schemas)
        if input_payload is None or input_schema is None or not Draft202012Validator(
            input_schema, registry=_contract_registry(schemas), format_checker=FormatChecker()
        ).is_valid(input_payload):
            return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "invalid_workflow_input"}}
    elif input_payload is not None:
        return {"status": "rejected", "completed_steps": [], "outputs": {}, "error": {"code": "workflow_input_contract_required"}}
    try:
        pins = _registry_pins(plan, Path(repo_root).resolve())
        task_record = {"workflow": dict(workflow)}
        if input_payload is not None:
            task_record["input"] = input_payload
        if runtime_metadata is not None:
            if any(not isinstance(k, str) or not k.startswith("runtime_") for k in runtime_metadata):
                raise ValueError("invalid_runtime_metadata")
            task_record.update(runtime_metadata)
        if "runtime_concurrency" in task_record:
            raise ValueError("invalid_runtime_metadata")
        fingerprint = hashlib.sha256(json.dumps({"task": task_record, "pins": pins}, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError, OSError) as error:
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": "workflow_identity_invalid"}}
    try:
        with state_store.workflow_admission(idempotency_key, admission, request_fingerprint=fingerprint) as effective:
            if effective[0] is not None:
                task_record["runtime_concurrency"] = {"workspace_root": effective[0], "max_parallel": effective[1]}
            return _execute_admitted_workflow(workflow, plan, task_record, pins, permission_check=permission_check,
                state_store=state_store, idempotency_key=idempotency_key, max_attempts=max_attempts,
                time_limit_seconds=time_limit_seconds, repo_root=repo_root, input_payload=input_payload,
                cli_authenticated=cli_authenticated)
    except CoordinationError as error:
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": str(error)}}


def _execute_admitted_workflow(workflow, plan, task_record, pins, *, permission_check, state_store,
                               idempotency_key, max_attempts, time_limit_seconds, repo_root,
                               input_payload, cli_authenticated):
    try:
        record = state_store.begin_execution(idempotency_key, task_record, pins)
    except ValueError as error:
        existing = state_store.get_execution_by_key(idempotency_key)
        if existing is not None and existing.registry_versions != pins:
            return _result(existing, {}, [], "blocked", {"code": "registry_changed"})
        return {"status": "blocked", "completed_steps": [], "outputs": {}, "error": {"code": str(error)}}
    # The commissioned cross-role path rechecks every completed child's
    # actual scoped inputs before restoring any outputs or resuming.
    from engine.project_integration import ProjectRoleChecks
    role_checks = permission_check if isinstance(permission_check, ProjectRoleChecks) else None
    if workflow.get("id") == "enhance_project" and role_checks is None:
        return _result(record, {}, [], "blocked", {"code":"project_role_authority_required"})
    if role_checks is not None:
        if not role_checks.reauthorize(workflow, record, state_store, repo_root):
            return _result(record, {}, [], "blocked", {"code":"project_handoff_authority_or_revision_changed"})
    if record.status == "completed":
        restored = {step["step_id"]: step.get("checkpoint", {}).get("output") for step in record.steps if step["status"] == "completed" and isinstance(step.get("checkpoint"), dict)}
        return _result(record, restored, list(restored), "success")
    if record.status == "reconciliation_required":
        return _result(record, {}, [], "blocked", {"code": "reconciliation_required"})

    outputs: dict[str, Any] = {}
    completed: list[str] = []
    no_work_steps: set[str] = set()
    skipped_steps: set[str] = set()
    failed_steps: dict[str, str] = {}
    continue_independent = workflow.get("failure_policy") == "continue_independent"
    for saved in record.steps:
        if continue_independent and saved["status"] == "interrupted":
            saved_checkpoint = saved.get("checkpoint")
            if isinstance(saved_checkpoint, Mapping) and isinstance(saved_checkpoint.get("independent_failure"), str):
                failed_steps[saved["step_id"]] = saved_checkpoint["independent_failure"]
        if saved["status"] == "completed":
            checkpoint = saved.get("checkpoint")
            if not isinstance(checkpoint, dict) or "output" not in checkpoint:
                return _result(record, outputs, completed, "blocked", {"code": "state_incomplete", "step_id": saved["step_id"]})
            outputs[saved["step_id"]] = checkpoint["output"]
            completed.append(saved["step_id"])
            if checkpoint.get("business_status") == "no_work":
                no_work_steps.add(saved["step_id"])
            if checkpoint.get("business_status") in {"predicate_skipped", "dependency_skipped", "dependency_failed"} or (
                    isinstance(checkpoint["output"], Mapping) and checkpoint["output"].get("reason") == "predicate_not_met"):
                skipped_steps.add(saved["step_id"])
    if record.current_step is not None:
        next_step = next((s["id"] for s in plan.ordered_steps
                          if s["id"] not in completed and s["id"] not in failed_steps), None)
        if next_step != record.current_step:
            return _result(record, outputs, completed, "blocked", {"code": "checkpoint_order_conflict"})
        record = state_store.interrupt_step(record.execution_id)
        if record.status == "reconciliation_required":
            return _result(record, outputs, completed, "blocked", {"code": "reconciliation_required", "step_id": next_step})
    started = time.monotonic()
    dispatch = dispatch_tool
    from engine.process import execution_stop_requested
    for step in plan.ordered_steps:
        if execution_stop_requested():
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "interrupted", {"code": "execution_bound_reached"})
        latest = state_store.get_execution(record.execution_id)
        if latest is not None and latest.task.get("cancel_requested") is True:
            if latest.current_step is not None:
                return _result(latest, outputs, completed, "interrupted", {"code": "cancellation_requested"})
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "interrupted", {"code": "cancellation_requested"})
        if latest is not None and latest.task.get("pause_requested") is True:
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "interrupted", {"code": "pause_requested"})
        if step["id"] in completed or step["id"] in failed_steps:
            continue
        if time.monotonic() - started >= time_limit_seconds:
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "interrupted", {"code": "time_limit_reached"})
        if any(d in failed_steps or d in skipped_steps for d in step["depends_on"]):
            reason = "dependency_failed" if any(d in failed_steps for d in step["depends_on"]) else "dependency_skipped"
            checkpoint = {"output": {"status": "skipped", "reason": reason}, "business_status": reason}
            record = state_store.start_step(record.execution_id, step["id"], idempotent=True, checkpoint=checkpoint)
            record = state_store.complete_step(record.execution_id, step["id"], checkpoint)
            outputs[step["id"]] = checkpoint["output"]
            completed.append(step["id"])
            skipped_steps.add(step["id"])
            continue
        if any(dependency not in completed for dependency in step["depends_on"]):
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "blocked", {"code": "dependency_not_successful", "step_id": step["id"]})
        if any(dependency in no_work_steps for dependency in step["depends_on"]):
            checkpoint = {"output": {"status": "skipped", "reason": "dependency_no_work"},
                          "business_status": "no_work"}
            record = state_store.start_step(record.execution_id, step["id"], idempotent=True, checkpoint=checkpoint)
            record = state_store.complete_step(record.execution_id, step["id"], checkpoint)
            outputs[step["id"]] = checkpoint["output"]
            completed.append(step["id"])
            no_work_steps.add(step["id"])
            continue
        predicate = step.get("predicate")
        if predicate is not None:
            try:
                actual = _path_value(input_payload if predicate.get("from_input") else outputs[predicate["from_step"]], predicate["path"])
                matched = _predicate_matches(predicate, actual)
            except (KeyError, IndexError, TypeError, ValueError):
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "failed", {"code": "predicate_source_missing", "step_id": step["id"]})
            if not matched:
                if step.get("on_predicate_false") == "skip":
                    checkpoint = {"output": {"status": "skipped", "reason": "predicate_not_met"}, "business_status": "predicate_skipped"}
                    record = state_store.start_step(record.execution_id, step["id"], idempotent=True, checkpoint=checkpoint)
                    record = state_store.complete_step(record.execution_id, step["id"], checkpoint)
                    outputs[step["id"]] = checkpoint["output"]
                    completed.append(step["id"])
                    skipped_steps.add(step["id"])
                    continue
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "blocked", {"code": "predicate_not_met", "step_id": step["id"]})
        if role_checks is not None and not role_checks.reauthorize(workflow,record,state_store,repo_root,selected=set(step["depends_on"])|{"requirements","architecture","traceability"}):
            record=state_store.stop_execution(record.execution_id)
            return _result(record, {}, completed, "blocked", {"code":"project_handoff_authority_or_revision_changed"})
        try:
            payload = _input_payload(step, outputs, input_payload if isinstance(input_payload, Mapping) else None)
        except (KeyError, IndexError, TypeError):
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "failed", {"code": "input_mapping_source_missing", "step_id": step["id"]})
        if 'skill' in step:
            # The parent's step is replay-safe because the registered child owns
            # its tool checkpoints and ambiguous-effect reconciliation boundary.
            skill_id = step['skill']['id']
            owner, actor = _skill_owner(step, Path(repo_root))
            child_check = permission_check
            if role_checks is not None:
                child_check = role_checks.for_role(owner)
                if not role_checks.authorize_step(step, payload, repo_root):
                    record = state_store.stop_execution(record.execution_id)
                    return _result(record, outputs, completed, "blocked", {"code":"project_handoff_permission_required","step_id":step["id"]})
            prior = next((s for s in record.steps if s['step_id'] == step['id']), None)
            if prior and prior['status'] == 'running':
                record = state_store.interrupt_step(record.execution_id)
            record = state_store.start_step(record.execution_id,step['id'],idempotent=True,checkpoint={'input':payload})
            child = execute_registered_skill(actor,skill_id,payload,workflow_id=workflow['id'],permission_check=child_check,
                state_store=state_store,idempotency_key=f"{idempotency_key}:skill:{step['id']}",max_attempts=max_attempts,
                time_limit_seconds=max(0.001,time_limit_seconds-(time.monotonic()-started)),repo_root=repo_root,
                cli_authenticated=cli_authenticated)
            if child.get('status') != 'success':
                state_store.save_checkpoint(record.execution_id,{'input':payload,'child_result':child})
                record = state_store.interrupt_step(record.execution_id)
                return _result(record,outputs,completed,'blocked',{'code':'registered_child_stopped','step_id':step['id'],'child_error':child.get('error')})
            try:
                output = {k:_path_value(child['output'],p) for k,p in step['output_mapping'].items()} if step['output_mapping'] else child['output']
            except (KeyError,TypeError,IndexError):
                state_store.save_checkpoint(record.execution_id,{'input':payload,'child_result':child})
                record = state_store.interrupt_step(record.execution_id)
                return _result(record,outputs,completed,'blocked',{'code':'output_mapping_source_missing','step_id':step['id']})
            checkpoint={'input':payload,'output':output,'child_result':child,
                        'business_status':output.get('status') if isinstance(output,Mapping) else None}
            record=state_store.complete_step(record.execution_id,step['id'],checkpoint)
            outputs[step['id']]=output;completed.append(step['id'])
            if isinstance(output,Mapping) and output.get('status')=='no_work':no_work_steps.add(step['id'])
            continue
        binding = step["tool"]
        manifest = _tool_manifest(Path(repo_root).resolve(), binding["id"])
        if manifest is None:
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "blocked", {"code": "registry_changed"})
        idempotent = not manifest.get("side_effects") or manifest.get("recovery") == "idempotent"
        previous = next((item for item in record.steps if item["step_id"] == step["id"]), None)
        checkpoint = previous.get("checkpoint", {}) if previous else {}
        checkpoint = dict(checkpoint) if isinstance(checkpoint, dict) else {}
        attempts = checkpoint.get("attempts", 0)
        if not isinstance(attempts, int) or attempts < 0:
            return _result(record, outputs, completed, "blocked", {"code": "state_incomplete", "step_id": step["id"]})
        if previous and previous["status"] == "running":
            record = state_store.interrupt_step(record.execution_id)
            previous = next(item for item in record.steps if item["step_id"] == step["id"])
            checkpoint = previous.get("checkpoint", {}) if isinstance(previous.get("checkpoint"), dict) else {}
            if previous["status"] == "reconciliation_required":
                return _result(record, outputs, completed, "blocked", {"code": "reconciliation_required", "step_id": step["id"]})
        while attempts < max_attempts:
            if execution_stop_requested() or time.monotonic() - started >= time_limit_seconds:
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "interrupted", {"code": "time_limit_reached"})
            attempts += 1
            checkpoint.update(attempts=attempts, input=payload)
            try:
                record = state_store.start_step(record.execution_id, step["id"], idempotent=idempotent, checkpoint=checkpoint)
            except ValueError as error:
                return _result(record, outputs, completed, "blocked", {"code": str(error), "step_id": step["id"]})
            from engine.operation_authority import operation_context
            operation_token=operation_context.set({'tool_id':binding['id'],'execution_id':record.execution_id,
                'step_id':step['id'],'idempotency_key':idempotency_key})
            try:
                kwargs = {"permission_check": permission_check}
                if binding["id"] == "ai.execute_coding_task" and cli_authenticated is True:
                    kwargs["cli_authenticated"] = cli_authenticated is True
                outcome = dispatch({"tool_id": binding["id"], "version": binding["version"], "payload": payload, "context": {}}, **kwargs)
            except Exception:
                outcome = {"status": "failed", "error": {"code": "dispatch_failed"}, "evidence": None}
            finally:
                operation_context.reset(operation_token)
            terminal_business_status: str | None = None
            if isinstance(outcome, Mapping) and outcome.get("status") == "success":
                result = outcome.get("result")
                terminal_business_status = _business_failure(binding, result)
                # The registered integration skill records the effect, not acceptance.
                # Its caller must run a separate postcheck; generic flows still stop.
                if (workflow.get("id") == "skill-development-integrate_candidate"
                        and binding.get("id") == "git.merge"
                        and terminal_business_status == "pending_postcheck"
                        and isinstance(result.get("result"), Mapping)
                        and isinstance(result["result"].get("merge_sha"), str)):
                    terminal_business_status = None
                if terminal_business_status is not None:
                    denied = terminal_business_status in {
                        "blocked", "denied", "cancelled", "canceled", "uncertain", "incomplete",
                        "needs_clarification", "interrupted", "stale", "unknown",
                        "missing_authorization", "blocked_environment", "not_verified", "proposed",
                        "pending_postcheck",
                    }
                    outcome = {
                        "status": "denied" if denied else "failed",
                        "result": result,
                        "error": {
                            "code": result.get("error_code") if isinstance(result, Mapping) and result.get("error_code") else "tool_business_outcome_unsuccessful",
                            "business_status": terminal_business_status,
                            **({'readiness':{k:result[k] for k in ['reason_code','blockers','routes','planning_issues'] if k in result}}
                               if binding.get('id') in {'delivery.refine_source','delivery.transition_ready'} else {}),
                        },
                        "evidence": outcome.get("evidence"),
                    }
            if isinstance(outcome, Mapping) and outcome.get("status") == "success":
                result = outcome.get("result")
                try:
                    output = {target: _path_value(result, path) for target, path in step["output_mapping"].items()} if step["output_mapping"] else result
                except (KeyError, IndexError, TypeError):
                    outcome = {"status": "failed", "error": {"code": "output_mapping_source_missing"}, "evidence": outcome.get("evidence")}
                else:
                    checkpoint.update(output=output, dispatch_evidence=outcome.get("evidence"),
                                      business_status=result.get("status") if isinstance(result, Mapping) else None)
                    if checkpoint["business_status"] == "no_work":
                        no_work_steps.add(step["id"])
                    record = state_store.complete_step(record.execution_id, step["id"], checkpoint)
                    outputs[step["id"]] = output
                    completed.append(step["id"])
                    break
            checkpoint["last_outcome"] = {"status": outcome.get("status"), "error": outcome.get("error"), "evidence": outcome.get("evidence")} if isinstance(outcome, Mapping) else {"status": "invalid"}
            independent_failure = (continue_independent and idempotent and manifest.get("execution_type") == "deterministic"
                and manifest.get("side_effects") == [] and (terminal_business_status is not None
                    or (isinstance(outcome, Mapping) and outcome.get("status") == "denied") or attempts >= max_attempts))
            if independent_failure:
                checkpoint["independent_failure"] = (terminal_business_status or
                    ("denied" if isinstance(outcome, Mapping) and outcome.get("status") == "denied" else "failed"))
            record = state_store.save_checkpoint(record.execution_id, checkpoint)
            record = state_store.interrupt_step(record.execution_id)
            if independent_failure:
                failed_steps[step["id"]] = checkpoint["independent_failure"]
                break
            if terminal_business_status is not None:
                if isinstance(outcome, Mapping) and isinstance(outcome.get("result"), Mapping):
                    outputs[step["id"]] = dict(outcome["result"])
                if terminal_business_status == "needs_clarification":
                    terminal_status = "needs_clarification"
                elif terminal_business_status in {"rejected", "unsupported_milestone"}:
                    terminal_status = "rejected"
                elif terminal_business_status == "failed":
                    terminal_status = "failed"
                else:
                    terminal_status = "blocked"
                return _result(
                    record, outputs, completed, terminal_status,
                    {"code": "tool_business_outcome_unsuccessful", "step_id": step["id"],
                     "business_status": terminal_business_status},
                )
            state = "blocked" if isinstance(outcome, Mapping) and outcome.get("status") == "denied" else "failed"
            if state == "blocked" or not idempotent:
                return _result(record, outputs, completed, "blocked" if record.status == "reconciliation_required" or state == "blocked" else "failed", {"code": "step_dispatch_unsuccessful", "step_id": step["id"], "detail": checkpoint["last_outcome"].get("error")})
            latest = state_store.get_execution(record.execution_id)
            if latest is not None and latest.task.get("cancel_requested") is True:
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "interrupted", {"code": "cancellation_requested"})
            if attempts >= max_attempts:
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "failed", {"code": "retry_limit_reached", "step_id": step["id"]})
        else:
            record = state_store.stop_execution(record.execution_id)
            return _result(record, outputs, completed, "failed", {"code": "retry_limit_reached", "step_id": step["id"]})
    latest = state_store.get_execution(record.execution_id)
    if latest is not None and latest.task.get("cancel_requested") is True:
        if latest.current_step is not None:
            return _result(latest, outputs, completed, "interrupted", {"code": "cancellation_requested"})
        record = state_store.stop_execution(record.execution_id)
        return _result(record, outputs, completed, "interrupted", {"code": "cancellation_requested"})
    if failed_steps:
        record = state_store.stop_execution(record.execution_id)
        return _result(record, outputs, completed, "blocked", {"code": "independent_work_incomplete",
            "failed_steps": failed_steps, "route": "prerequisite_repair_or_refinement"})
    try:
        record = state_store.complete_execution(record.execution_id)
    except ValueError as error:
        if str(error) == "cancellation_requested":
            latest = state_store.get_execution(record.execution_id)
            if latest is not None and latest.current_step is None:
                record = state_store.stop_execution(record.execution_id)
                return _result(record, outputs, completed, "interrupted", {"code": "cancellation_requested"})
        raise
    return _result(record, outputs, completed, "success")


def execute_registered_skill(
    agent: object,
    skill_id: str,
    input_payload: object,
    *,
    workflow_id: str,
    permission_check: PermissionCheck | None,
    state_store: ExecutionStateStore,
    idempotency_key: str,
    max_attempts: int,
    time_limit_seconds: float,
    repo_root: str | Path = ROOT,
    cli_authenticated: bool = False,
    admission: WorkflowAdmission | None = None,
) -> dict[str, Any]:
    """Execute one active registered skill through the existing workflow runner."""
    root = Path(repo_root).resolve()
    agent_id = agent.get("id") if isinstance(agent, Mapping) else None
    trace = {
        "agent_id": agent_id if isinstance(agent_id, str) else None,
        "workflow_id": workflow_id if isinstance(workflow_id, str) else None,
        "skill_id": skill_id if isinstance(skill_id, str) else None,
        "ai_invocations": 0,
        "dispatcher": "trusted",
        "evidence_persisted": False,
    }
    schemas = _contract_schemas(root)
    result_schema = schemas.get(_SKILL_RESULT_SCHEMA_ID)

    def response(
        status: str,
        *,
        execution_id: str | None = None,
        completed: list[str] | None = None,
        output: Any = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = {
            "status": status,
            "skill_id": skill_id if isinstance(skill_id, str) else None,
            "execution_id": execution_id,
            "completed_steps": completed or [],
            "output": output,
            "error": error,
            "trace": {**trace, "evidence_persisted": isinstance(execution_id, str)},
        }
        if result_schema is None or not Draft202012Validator(
            result_schema, registry=_contract_registry(schemas), format_checker=FormatChecker()
        ).is_valid(result):
            return {**result, "status": "failed", "error": {"code": "skill_result_contract_invalid"}}
        return result

    if not isinstance(skill_id, str) or not isinstance(workflow_id, str) or not workflow_id:
        return response("rejected", error={"code": "invalid_skill_request"})
    if skill_id == "common.consult":
        from engine.conversation import authorised_consult
        if not authorised_consult(agent_id, workflow_id, input_payload):
            return response("blocked", error={"code":"consultation_scope_required"})
    resolution = resolve_agent_skill_subset(agent, root)
    if resolution.status != "resolved":
        code = (resolution.error or {}).get("code", "skill_resolution_failed")
        rejected = code in {
            "invalid_agent_manifest", "invalid_skill_manifest", "invalid_skill_field_mapping",
            "invalid_skill_binding_order", "skill_input_contract_unavailable",
            "skill_output_contract_unavailable", "unregistered_tool",
        }
        return response("rejected" if rejected else "blocked", error={"code": code})
    selected = next((item for item in resolution.skills if item["id"] == skill_id), None)
    if selected is None:
        return response("blocked", error={"code": "skill_not_active_in_agent"})
    skill = _skill_manifest(root, skill_id)
    if skill is None:
        return response("blocked", error={"code": "unregistered_skill"})
    try:
        agent_file = root / "agents" / (agent_id + ".json")
        namespace, name = skill_id.split(".")
        skill_file = root / "skills" / namespace / (name + ".json")
        if (agent_file.is_symlink() or skill_file.is_symlink() or json.loads(agent_file.read_text()) != agent
                or json.loads(skill_file.read_text()) != skill):
            return response("blocked", error={"code": "registered_agent_or_skill_changed"})
        callback_principal = getattr(permission_check, "_rig_principal", None)
        if callback_principal is not None and callback_principal != agent_id:
            return response("blocked", error={"code": "skill_principal_mismatch"})
        skill_identity = {"runtime_skill_owner": agent_id, "runtime_parent_workflow_id": workflow_id,
                          "runtime_agent_sha256": hashlib.sha256(agent_file.read_bytes()).hexdigest(),
                          "runtime_skill_sha256": hashlib.sha256(skill_file.read_bytes()).hexdigest()}
    except (OSError, ValueError, TypeError, KeyError):
        return response("blocked", error={"code": "registered_agent_or_skill_changed"})
    bindings = skill["bindings"]
    input_schema_id = skill.get("input_schema_id") or bindings[0]["input_schema_id"]
    input_schema = _schema_for_id(input_schema_id, schemas)
    if input_schema is None or not Draft202012Validator(
        input_schema, registry=_contract_registry(schemas), format_checker=FormatChecker()
    ).is_valid(input_payload):
        return response("rejected", error={"code": "invalid_skill_input"})

    steps = [
        {
            "id": binding["id"],
            "depends_on": binding["depends_on"],
            "tool": binding["tool"],
            "input_mapping": binding["input_mapping"],
            "output_mapping": binding["output_mapping"],
            **({"predicate": binding["predicate"]} if "predicate" in binding else {}),
                **({"on_predicate_false": binding["on_predicate_false"]} if "on_predicate_false" in binding else {}),
        }
        for binding in selected["bindings"]
    ]
    workflow = {
        "id": "skill-" + skill_id.replace(".", "-"),
        "version": skill["version"],
        "input_schema_id": input_schema_id,
        "steps": steps,
    }
    outcome = execute_workflow(
        workflow,
        permission_check=permission_check,
        state_store=state_store,
        idempotency_key=idempotency_key,
        max_attempts=max_attempts,
        time_limit_seconds=time_limit_seconds,
        repo_root=root,
        input_payload=input_payload,
        cli_authenticated=cli_authenticated,
        runtime_metadata=skill_identity,
        admission=admission,
    )
    execution_id = outcome.get("execution_id") if isinstance(outcome.get("execution_id"), str) else None
    completed = outcome.get("completed_steps", []) if isinstance(outcome.get("completed_steps"), list) else []
    outputs = outcome.get("outputs", {}) if isinstance(outcome.get("outputs"), Mapping) else {}
    if skill_id in {"development.implement", "intake.interpret", "requirements.interpret", "architecture.propose_semantic", "quality.interpret_review", "common.consult"}:
        count_field = "invocation_count" if skill_id in {"intake.interpret", "requirements.interpret", "architecture.propose_semantic", "quality.interpret_review", "common.consult"} else "ai_invocations"
        counts = [output.get(count_field) for output in outputs.values() if isinstance(output, Mapping)]
        # A failed or interrupted dispatch may have an unknown provider outcome.
        trace["ai_invocations"] = sum(counts) if counts and all(type(n) is int and n >= 0 for n in counts) else None
        detail = (outcome.get("error") or {}).get("detail") or {}
        if not counts and detail.get("code") in {"permission_denied", "permission_unavailable", "invalid_input", "binding_not_allowed", "tool_not_active"}:
            trace["ai_invocations"] = 0
    for output in outputs.values():
        if isinstance(output, Mapping) and output.get("status") == "needs_clarification":
            return response("needs_clarification", execution_id=execution_id, completed=completed, output=dict(output), error={"code": "clarification_required"})
        if isinstance(output, Mapping) and output.get("status") == "incomplete":
            return response("needs_clarification", execution_id=execution_id, completed=completed, output=dict(output), error={"code": "clarification_required"})
        if isinstance(output, Mapping) and output.get("status") == "rejected":
            issues = output.get("issues", [])
            if any(isinstance(issue, Mapping) and issue.get("code") == "invalid_json" for issue in issues):
                return response("needs_clarification", execution_id=execution_id, completed=completed, output=dict(output), error={"code": "clarification_required"})
            return response("rejected", execution_id=execution_id, completed=completed, output=dict(output), error={"code": "tool_rejected"})
    if outcome.get("status") != "success":
        status = outcome.get("status")
        status = status if status in {"rejected", "blocked", "failed", "needs_clarification"} else "blocked"
        return response(status, execution_id=execution_id, completed=completed, output=outputs or None, error=outcome.get("error"))
    final_step = completed[-1] if completed else None
    output = outputs.get(final_step) if final_step is not None else None
    output_schema_id = skill.get("output_schema_id")
    if output_schema_id is not None:
        output_schema = _schema_for_id(output_schema_id, schemas)
        if output_schema is None or not Draft202012Validator(
            output_schema, registry=_contract_registry(schemas), format_checker=FormatChecker()
        ).is_valid(output):
            return response("failed", execution_id=execution_id, completed=completed, output=output, error={"code": "invalid_skill_output"})
    return response("success", execution_id=execution_id, completed=completed, output=output)
