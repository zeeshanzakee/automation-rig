"""Deterministic validation for explicit Adam intake requests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator


_SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "contracts/request.v1.schema.json").read_text())
Draft202012Validator.check_schema(_SCHEMA)
_REQUEST = Draft202012Validator(_SCHEMA["$defs"]["request"])
_RESPONSE = Draft202012Validator(_SCHEMA["$defs"]["response"])
_INTENTS = frozenset(_SCHEMA["$defs"]["request"]["properties"]["intent"]["enum"])


def _response(request: Mapping[str, Any] | None, status: str, issues: list[dict[str, str]]) -> dict[str, Any]:
    source = request if isinstance(request, Mapping) else {}
    result: dict[str, Any] = {
        "request_id": source.get("request_id") if isinstance(source.get("request_id"), str) else None,
        "status": status,
        "intent": source.get("intent") if isinstance(source.get("intent"), str) else None,
        "workspace_id": source.get("workspace_id") if isinstance(source.get("workspace_id"), str) else None,
        "issues": issues,
    }
    if isinstance(source.get("backlog_id"), str):
        result["backlog_id"] = source["backlog_id"]
    if list(_RESPONSE.iter_errors(result)):
        raise RuntimeError("intake response violates its schema")
    return result


def classify_request(request: object) -> dict[str, Any]:
    """Accept valid structured requests; clarify raw text without interpreting it."""
    if isinstance(request, str):
        return _response(None, "needs_clarification", [{"code": "structured_request_required", "path": "$"}])
    if not isinstance(request, Mapping):
        return _response(None, "rejected", [{"code": "invalid_request_type", "path": "$"}])

    intent = request.get("intent")
    if isinstance(intent, str) and intent not in _INTENTS:
        return _response(request, "rejected", [{"code": "unknown_intent", "path": "intent"}])
    errors = sorted(_REQUEST.iter_errors(request), key=lambda error: (tuple(map(str, error.absolute_path)), error.message))
    if errors:
        first = errors[0]
        path = ".".join(str(part) for part in first.absolute_path) or "$"
        if first.validator == "required" and "workspace_id" in first.message:
            code = "missing_workspace"
            path = "workspace_id"
        elif first.validator == "additionalProperties":
            code = "unknown_property"
        elif first.validator == "required":
            code = "missing_required_field"
        else:
            code = "invalid_request"
        return _response(request, "rejected", [{"code": code, "path": path}])
    return _response(request, "accepted", [])


_ROUTES = {
    "new_project": "new_project",
    "enhancement": "workspace_enhancement",
    "defect": "defect_workflow",
    "rig_build": "rig_build",
    "rig_defect": "rig_defect",
    "requirements_update": "requirements_update",
    "backlog_update": "backlog_update",
    "assessment": "assessment",
    "maintenance": "maintenance",
}


def resolve_request_target(request: object, workspace_records: object) -> dict[str, Any]:
    """Resolve an accepted request against validated discovery records, without routing execution."""
    classified = classify_request(request)
    if classified["status"] != "accepted":
        return {
            "status": classified["status"], "request_id": classified["request_id"],
            "workspace_id": classified["workspace_id"], "route": None,
            "issues": classified["issues"],
        }
    assert isinstance(request, Mapping)
    intent = request["intent"]
    if intent == "new_project":
        return {
            "status": "resolved", "request_id": request["request_id"],
            "workspace_id": request["workspace_id"], "route": _ROUTES[intent],
            "issues": [],
        }
    if not isinstance(workspace_records, list):
        return {"status": "rejected", "request_id": request["request_id"], "workspace_id": request["workspace_id"], "route": None, "issues": [{"code": "invalid_workspace_discovery", "path": "workspace_records"}]}
    records: list[Mapping[str, Any]] = []
    seen_ids: set[str] = set()
    for index, record in enumerate(workspace_records):
        if not isinstance(record, Mapping) or any(not isinstance(record.get(key), str) or not record[key].strip() for key in ("id", "name", "type")):
            return {"status": "rejected", "request_id": request["request_id"], "workspace_id": request["workspace_id"], "route": None, "issues": [{"code": "invalid_workspace_discovery", "path": f"workspace_records.{index}"}]}
        if record["id"] in seen_ids:
            return {"status": "rejected", "request_id": request["request_id"], "workspace_id": request["workspace_id"], "route": None, "issues": [{"code": "duplicate_workspace_id", "path": f"workspace_records.{index}.id"}]}
        seen_ids.add(record["id"])
        records.append(record)

    target = request["workspace_id"]
    exact_id_matches = [record for record in records if record["id"] == target]
    matches = exact_id_matches or [record for record in records if record["name"] == target]
    if len(matches) > 1:
        return {"status": "ambiguous", "request_id": request["request_id"], "workspace_id": target, "route": None, "issues": [{"code": "ambiguous_workspace", "path": "workspace_id"}]}
    if not matches:
        return {"status": "not_found", "request_id": request["request_id"], "workspace_id": target, "route": None, "issues": [{"code": "workspace_not_found", "path": "workspace_id"}]}
    workspace = matches[0]
    return {
        "status": "resolved", "request_id": request["request_id"],
        "workspace_id": workspace["id"], "route": _ROUTES[intent],
        "backlog_id": request.get("backlog_id"), "issues": [],
    }
