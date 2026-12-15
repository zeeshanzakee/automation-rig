"""Pure, deterministic validation against schemas in the local contract catalogue."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS_ROOT = ROOT / "contracts"
INPUT_SCHEMA_PATH = CONTRACTS_ROOT / "tool-schema-validate-input.v1.schema.json"

_INPUT_SCHEMA = json.loads(INPUT_SCHEMA_PATH.read_text())
Draft202012Validator.check_schema(_INPUT_SCHEMA)


def _error(code: str, message: str) -> dict[str, Any]:
    return {"valid": False, "issues": [], "error": {"code": code, "message": message}}


def _contract_catalogue() -> tuple[dict[str, dict[str, Any]], Registry]:
    """Load only schemas stored in the trusted contracts directory."""
    contracts_root = CONTRACTS_ROOT.resolve()
    schemas: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Resource[Any]]] = []

    for path in sorted(CONTRACTS_ROOT.glob("*.json")):
        resolved_path = path.resolve()
        if not resolved_path.is_relative_to(contracts_root):
            continue
        try:
            schema = json.loads(resolved_path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("contract catalogue contains an unreadable schema") from exc
        if not isinstance(schema, dict):
            raise ValueError("contract catalogue contains a non-object schema")

        schema_id = schema.get("$id")
        if not isinstance(schema_id, str) or not schema_id:
            schema_id = f"urn:automation-rig:contracts:{path.name}"
        if schema_id in schemas:
            raise ValueError("contract catalogue contains duplicate schema IDs")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError("contract catalogue contains an invalid schema") from exc
        schemas[schema_id] = schema
        resources.append((schema_id, Resource.from_contents(schema)))

    registry: Registry[Any] = Registry()
    for schema_id, resource in resources:
        registry = registry.with_resource(schema_id, resource)
    return schemas, registry


def _issue_path(error: Any) -> str:
    parts = [str(part) for part in error.absolute_path]
    return ".".join(parts) if parts else "$"


def run(payload: object, context: object) -> dict[str, Any]:
    """Validate ``data`` against a trusted schema selected by its registered ID.

    ``context`` is accepted to conform to the registered tool calling convention.
    Schema selection is deliberately independent of caller context and filesystem
    paths: callers can choose only a schema already present in ``contracts/``.
    """
    del context
    input_errors = list(Draft202012Validator(_INPUT_SCHEMA).iter_errors(payload))
    if input_errors:
        return _error("invalid_input", "Input must contain only schema_id and data")

    assert isinstance(payload, Mapping)  # established by the input schema above
    schema_id = payload["schema_id"]
    try:
        schemas, registry = _contract_catalogue()
    except ValueError:
        return _error("schema_catalogue_error", "The trusted contract catalogue is invalid")

    schema = schemas.get(schema_id)
    if schema is None:
        return _error("unknown_schema", "Schema ID is not registered")

    try:
        validator = Draft202012Validator(schema, format_checker=FormatChecker(), registry=registry)
        errors = [
            {"path": _issue_path(error), "keyword": str(error.validator), "message": error.message}
            for error in validator.iter_errors(payload["data"])
        ]
    except (SchemaError, Unresolvable, ValueError, TypeError):
        return _error("invalid_schema", "The registered schema or its references are invalid")

    errors.sort(key=lambda issue: (issue["path"], issue["keyword"], issue["message"]))
    return {"valid": not errors, "issues": errors, "error": None}
