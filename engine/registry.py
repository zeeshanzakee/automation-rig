"""Deterministic validation for declarative registry definitions."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]
TOOL_SCHEMA_PATH = ROOT / "contracts" / "tool-manifest.v1.schema.json"
SKILL_SCHEMA_PATH = ROOT / "contracts" / "skill-manifest.v1.schema.json"
AGENT_SCHEMA_PATH = ROOT / "contracts" / "agent-manifest.v1.schema.json"
PERMISSION_SCHEMA_NAME = "permission-vocabulary.v1.schema.json"
TOOL_SIDE_EFFECTS_SCHEMA_NAME = "tool-side-effects.v1.schema.json"

TOOL_SCHEMA = json.loads(TOOL_SCHEMA_PATH.read_text())
SKILL_SCHEMA = json.loads(SKILL_SCHEMA_PATH.read_text())
AGENT_SCHEMA = json.loads(AGENT_SCHEMA_PATH.read_text())
Draft202012Validator.check_schema(TOOL_SCHEMA)
Draft202012Validator.check_schema(SKILL_SCHEMA)
Draft202012Validator.check_schema(AGENT_SCHEMA)

def _validator(schema: dict, resources: tuple[dict, ...] = ()) -> Draft202012Validator:
    registry = Registry()
    for resource in resources:
        resource_id = resource.get("$id")
        if isinstance(resource_id, str):
            registry = registry.with_resource(resource_id, Resource.from_contents(resource))
    return Draft202012Validator(schema, format_checker=FormatChecker(), registry=registry)


def _json_files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(folder.rglob("*.json"))


def _issues(validator: Draft202012Validator, data: object, path: Path) -> list[str]:
    issues = []
    for error in validator.iter_errors(data):
        field_path = ".".join(str(part) for part in error.absolute_path) or "$"
        issues.append(f"{path}: {field_path}: {error.message}")
    return sorted(issues)


def _load_contract_schema(root: Path, name: str) -> tuple[dict | None, list[str]]:
    path = root / "contracts" / name
    try:
        schema = json.loads(path.read_text())
        Draft202012Validator.check_schema(schema)
    except FileNotFoundError:
        return None, [f"{path}: $: required contract schema is missing"]
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, [f"{path}: $: cannot load contract schema ({exc})"]
    except Exception as exc:
        return None, [f"{path}: $: invalid JSON Schema ({exc})"]
    return schema, []


def _load_permission_vocabulary(
    root: Path, schema: dict | None
) -> tuple[list[str] | None, list[str]]:
    path = root / "rig-build" / "architecture" / "permission-vocabulary.json"
    if schema is None:
        return None, [f"{path}: $: permission vocabulary contract unavailable; permission validation fails closed"]
    try:
        vocabulary = json.loads(path.read_text())
    except FileNotFoundError:
        return None, [f"{path}: $: canonical permission vocabulary is missing; permission validation fails closed"]
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, [f"{path}: $: cannot load canonical permission vocabulary ({exc}); permission validation fails closed"]
    errors = _issues(_validator(schema), vocabulary, path)
    if errors:
        return None, [f"{path}: canonical permission vocabulary is invalid; permission validation fails closed", *errors]
    return vocabulary["permissions"], []


def _tool_schema_with_permissions(
    schema: dict,
    permissions: list[str] | None,
) -> dict:
    resolved = deepcopy(schema)
    resolved["properties"]["permissions"]["items"]["enum"] = permissions or []
    return resolved


def _schema_ids(root: Path) -> set[str]:
    result: set[str] = set()
    for path in sorted((root / "contracts").glob("*.json")):
        try:
            value = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and isinstance(value.get("$id"), str):
            result.add(value["$id"])
    return result


def _binding_errors(skill: dict, tools: dict[str, dict], schema_ids: set[str], path: Path) -> list[str]:
    bindings = skill.get("bindings")
    if not isinstance(bindings, list):
        return []
    errors: list[str] = []
    by_id: dict[str, dict] = {}
    for index, binding in enumerate(bindings):
        if not isinstance(binding, dict):
            continue
        binding_id = binding.get("id")
        if isinstance(binding_id, str):
            if binding_id in by_id:
                errors.append(f"{path}: bindings.{index}.id: duplicate binding id {binding_id!r}")
            else:
                by_id[binding_id] = binding
        for field in ("input_schema_id", "output_schema_id"):
            schema_id = binding.get(field)
            if not isinstance(schema_id, str) or schema_id not in schema_ids:
                errors.append(f"{path}: bindings.{index}.{field}: unknown contract schema ID")
        tool_id = binding.get("tool_id")
        tool = tools.get(tool_id) if isinstance(tool_id, str) else None
        if tool is None:
            errors.append(f"{path}: bindings.{index}.tool_id: unknown tool {tool_id!r}")
        elif tool.get("version") != binding.get("tool_version"):
            errors.append(f"{path}: bindings.{index}.tool_version: does not match registered tool")

    for index, binding in enumerate(bindings):
        if not isinstance(binding, dict):
            continue
        dependencies = binding.get("depends_on", [])
        if not isinstance(dependencies, list):
            continue
        for dependency in dependencies:
            if not isinstance(dependency, str) or dependency not in by_id:
                errors.append(f"{path}: bindings.{index}.depends_on: unknown binding {dependency!r}")
        sources: set[str] = set()
        predicate = binding.get("predicate")
        if isinstance(predicate, dict) and isinstance(predicate.get("from_step"), str):
            sources.add(predicate["from_step"])
        input_mapping = binding.get("input_mapping", {})
        if isinstance(input_mapping, dict):
            for source in input_mapping.values():
                if isinstance(source, dict) and isinstance(source.get("from_step"), str):
                    sources.add(source["from_step"])
        for source in sources:
            if source not in dependencies:
                errors.append(f"{path}: bindings.{index}: mapping or predicate source must be a declared dependency")

    positions = {binding_id: index for index, binding_id in enumerate(by_id)}
    remaining = {}
    for binding_id, binding in by_id.items():
        dependencies = binding.get("depends_on", [])
        remaining[binding_id] = (
            {dependency for dependency in dependencies if isinstance(dependency, str)}
            if isinstance(dependencies, list) else set()
        )
    ordered_ids: list[str] = []
    while remaining:
        ready = sorted((binding_id for binding_id, dependencies in remaining.items() if not dependencies), key=positions.__getitem__)
        if not ready:
            errors.append(f"{path}: bindings: dependency cycle")
            break
        for binding_id in ready:
            ordered_ids.append(binding_id)
            del remaining[binding_id]
        for dependencies in remaining.values():
            dependencies.difference_update(set(ready))
    if skill.get("status") == "active" and ordered_ids:
        ordered_tools = [by_id[binding_id].get("tool_id") for binding_id in ordered_ids]
        if ordered_tools != skill.get("proposed_tool_sequence"):
            errors.append(f"{path}: bindings: ordered tool IDs do not match proposed_tool_sequence")
    return errors


def validate_registry(root: Path = ROOT) -> list[str]:
    """Return deterministic, human-readable registry contract violations.

    This validates declarations only. It never imports or executes an entrypoint,
    and active tools are accepted only when they have an explicit binding.
    """
    root = Path(root)
    errors: list[str] = []
    tools: dict[str, dict] = {}
    skills: dict[str, dict] = {}
    agents: dict[str, dict] = {}
    schema_ids = _schema_ids(root)

    tool_schema, schema_errors = _load_contract_schema(root, "tool-manifest.v1.schema.json")
    errors.extend(schema_errors)
    skill_schema, schema_errors = _load_contract_schema(root, "skill-manifest.v1.schema.json")
    errors.extend(schema_errors)
    agent_schema, schema_errors = _load_contract_schema(root, "agent-manifest.v1.schema.json")
    errors.extend(schema_errors)
    permission_schema, schema_errors = _load_contract_schema(root, PERMISSION_SCHEMA_NAME)
    errors.extend(schema_errors)
    side_effects_schema, schema_errors = _load_contract_schema(root, TOOL_SIDE_EFFECTS_SCHEMA_NAME)
    errors.extend(schema_errors)
    permissions, vocabulary_errors = _load_permission_vocabulary(root, permission_schema)
    errors.extend(vocabulary_errors)
    if tool_schema is None or skill_schema is None or agent_schema is None or side_effects_schema is None:
        return sorted(errors)
    tool_schema = _tool_schema_with_permissions(tool_schema, permissions)
    tool_validator = _validator(tool_schema, (side_effects_schema,))

    for path in _json_files(root / "tools"):
        if path.parent.name != "manifests":
            continue
        try:
            manifest = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: invalid JSON ({exc})")
            continue
        errors.extend(_issues(tool_validator, manifest, path))
        if not isinstance(manifest, dict):
            continue
        tool_id = manifest.get("id")
        if isinstance(tool_id, str):
            if tool_id in tools:
                errors.append(f"{path}: duplicate tool id {tool_id!r}")
            else:
                tools[tool_id] = manifest
            expected_id = f"{path.parent.parent.name}.{path.stem}"
            if tool_id != expected_id:
                errors.append(f"{path}: id must match path ({expected_id!r})")
        if manifest.get("status") == "active" and isinstance(manifest.get("entrypoint"), str):
            errors.extend(_validate_entrypoint(root, path, manifest["entrypoint"]))

    for path in _json_files(root / "skills"):
        try:
            skill = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: invalid JSON ({exc})")
            continue
        errors.extend(_issues(_validator(skill_schema), skill, path))
        if not isinstance(skill, dict):
            continue
        skill_id = skill.get("id")
        if isinstance(skill_id, str):
            if skill_id in skills:
                errors.append(f"{path}: duplicate skill id {skill_id!r}")
            else:
                skills[skill_id] = skill
            expected_id = f"{path.parent.name}.{path.stem}"
            if skill_id != expected_id:
                errors.append(f"{path}: id must match path ({expected_id!r})")
        for tool_id in skill.get("proposed_tool_sequence", []):
            if tool_id not in tools:
                errors.append(f"{path}: references unknown tool {tool_id!r}")
        errors.extend(_binding_errors(skill, tools, schema_ids, path))

    for path in _json_files(root / "agents"):
        try:
            agent = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(f"{path}: invalid JSON ({exc})")
            continue
        errors.extend(_issues(_validator(agent_schema), agent, path))
        if not isinstance(agent, dict):
            continue
        agent_id = agent.get("id")
        if isinstance(agent_id, str):
            if agent_id in agents:
                errors.append(f"{path}: duplicate agent id {agent_id!r}")
            else:
                agents[agent_id] = agent
            if agent_id != path.stem:
                errors.append(f"{path}: id must match filename ({path.stem!r})")
        for skill_id in agent.get("skills", []):
            if skill_id not in skills:
                errors.append(f"{path}: references unknown skill {skill_id!r}")
        for skill_id in agent.get("active_skills", []):
            if skill_id not in agent.get("skills", []):
                errors.append(f"{path}: active_skills contains a skill outside the declared skills list: {skill_id!r}")

    return sorted(errors)


def _validate_entrypoint(root: Path, manifest_path: Path, entrypoint: str) -> list[str]:
    """Check a Python module:function binding exists without importing it."""
    if not isinstance(entrypoint, str) or ":" not in entrypoint:
        return [f"{manifest_path}: active entrypoint must use 'module:function' syntax"]
    module, function = entrypoint.split(":", 1)
    parts = module.split(".")
    if not function.isidentifier() or not parts or any(not part.isidentifier() for part in parts):
        return [f"{manifest_path}: invalid Python entrypoint {entrypoint!r}"]
    module_path = root.joinpath(*parts).with_suffix(".py")
    package_path = root.joinpath(*parts, "__init__.py")
    if not module_path.is_file() and not package_path.is_file():
        return [f"{manifest_path}: entrypoint module {module!r} does not exist"]
    # Binding is declaration-only here; importing modules during registry validation
    # could trigger arbitrary import-time side effects.
    source_path = module_path if module_path.is_file() else package_path
    try:
        source = source_path.read_text()
    except (OSError, UnicodeError) as exc:
        return [f"{manifest_path}: cannot read entrypoint module ({exc})"]
    function_pattern = re.compile(rf"^\s*(?:async\s+)?def\s+{re.escape(function)}\s*\(", re.MULTILINE)
    if not function_pattern.search(source):
        return [f"{manifest_path}: entrypoint function {function!r} is not declared in {source_path}"]
    return []


def validate_tool_manifest(manifest: object, root: Path = ROOT) -> list[str]:
    """Validate one tool manifest against its root-scoped approved vocabulary."""
    root = Path(root)
    schema, errors = _load_contract_schema(root, "tool-manifest.v1.schema.json")
    permission_schema, schema_errors = _load_contract_schema(root, PERMISSION_SCHEMA_NAME)
    errors.extend(schema_errors)
    side_effects_schema, schema_errors = _load_contract_schema(root, TOOL_SIDE_EFFECTS_SCHEMA_NAME)
    errors.extend(schema_errors)
    permissions, vocabulary_errors = _load_permission_vocabulary(root, permission_schema)
    errors.extend(vocabulary_errors)
    if schema is None or side_effects_schema is None:
        return sorted(errors)
    schema = _tool_schema_with_permissions(schema, permissions)
    validator = _validator(schema, (side_effects_schema,))
    errors.extend(_issues(validator, manifest, Path("<manifest>")))
    return sorted(errors)


def validate_trusted_registration(
    manifest: object,
    root: Path = ROOT,
) -> dict[str, Any]:
    """Validate against the dispatcher's fixed trusted allow-list."""
    # Lazy import avoids a module cycle: dispatch imports registry validation,
    # while this operation reads its already-defined source-controlled table.
    from engine.dispatch import _TRUSTED_BINDINGS

    return _registration_evidence(manifest, _TRUSTED_BINDINGS, root)


def _registration_evidence(
    manifest: object,
    trusted_bindings: Mapping[str, Mapping[str, Any]],
    root: Path = ROOT,
) -> dict[str, Any]:
    """Validate a candidate manifest against one explicit trusted binding.

    This is a validation and evidence operation only: it never writes a
    registry, activates the manifest, or makes a tool dispatchable. The
    allow-list parameter is private so callers cannot provide their own trust
    source.
    """
    tool_id = manifest.get("id") if isinstance(manifest, Mapping) else None
    manifest_version = manifest.get("version") if isinstance(manifest, Mapping) else None
    issues = validate_tool_manifest(manifest, root)
    binding_id: str | None = None
    binding_fingerprint: str | None = None

    if not isinstance(manifest, Mapping):
        issues.append("<manifest>: $: manifest must be an object")
    elif not isinstance(tool_id, str):
        issues.append("<manifest>: id: required for trusted registration")
    elif manifest.get("status") != "planned":
        issues.append("<manifest>: status: candidate registration must remain planned")
    elif not isinstance(trusted_bindings, Mapping):
        issues.append("<trusted-bindings>: $: trusted allow-list is invalid")
    else:
        entrypoint = manifest.get("entrypoint")
        candidates: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(entrypoint, str):
            for candidate_id, candidate in trusted_bindings.items():
                if (
                    isinstance(candidate_id, str)
                    and isinstance(candidate, Mapping)
                    and candidate.get("entrypoint") == entrypoint
                ):
                    candidates.append((candidate_id, candidate))
        if len(candidates) > 1:
            issues.append("<trusted-bindings>: entrypoint: binding is ambiguous")
        elif len(candidates) == 0 or candidates[0][0] != tool_id:
            issues.append("<trusted-bindings>: id: no exact trusted binding exists")
        else:
            candidate_id, candidate = candidates[0]
            expected = {
                "version": manifest_version,
                "entrypoint": entrypoint,
                "permissions": manifest.get("permissions", []),
                "side_effects": manifest.get("side_effects", []),
                "recovery": manifest.get("recovery"),
            }
            for field, value in expected.items():
                if candidate.get(field) != value:
                    issues.append(f"<trusted-bindings>: {field}: does not match trusted binding")
            if not issues:
                binding_id = candidate_id
                canonical = json.dumps(dict(candidate), sort_keys=True, separators=(",", ":")).encode()
                binding_fingerprint = hashlib.sha256(canonical).hexdigest()

    issues = sorted(set(issues))
    evidence: dict[str, Any] = {
        "manifest_id": tool_id if isinstance(tool_id, str) else None,
        "manifest_version": manifest_version if isinstance(manifest_version, str) else None,
        "binding_id": binding_id,
        "binding_fingerprint": binding_fingerprint,
        "validation_result": "passed" if not issues else "rejected",
        "active": False,
        "default_denied": True,
        "issues": issues,
    }

    schema, _ = _load_contract_schema(Path(root), "tool-manifest.v1.schema.json")
    if schema is None or not isinstance(schema.get("$defs", {}).get("registrationEvidence"), dict):
        raise ValueError("registration evidence contract is unavailable")
    errors = _issues(_validator(schema["$defs"]["registrationEvidence"]), evidence, Path("<registration-evidence>"))
    if errors:
        raise ValueError("generated registration evidence is invalid: " + "; ".join(errors))
    return evidence
