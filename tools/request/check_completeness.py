"""Check required structured intake fields without interpreting free text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.intake import classify_request


_INTENT_REQUIRED_FIELDS = {
    "defect": ("backlog_id",),
    "rig_defect": ("backlog_id",),
    "backlog_update": ("backlog_id",),
}


def _result(status: str, issues: list[dict[str, str]]) -> dict[str, Any]:
    return {"status": status, "valid": status == "complete", "issues": issues, "error": None}


def run(payload: object, context: object) -> dict[str, Any]:
    """Return ordered missing-field issues or reject malformed request data."""
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"request"}:
        return _result("rejected", [{"code": "invalid_input", "path": "$"}])
    request = payload["request"]
    if not isinstance(request, Mapping):
        return _result("rejected", [{"code": "invalid_request_type", "path": "request"}])

    if "constraints" in request and not isinstance(request["constraints"], Mapping):
        return _result("rejected", [{"code": "invalid_constraints", "path": "constraints"}])

    missing: list[dict[str, str]] = []
    for field in ("request_id", "intent", "workspace_id"):
        if field not in request:
            code = "missing_workspace" if field == "workspace_id" else "missing_required_field"
            missing.append({"code": code, "path": field})
    intent = request.get("intent")
    if isinstance(intent, str):
        for field in _INTENT_REQUIRED_FIELDS.get(intent, ()):
            if field not in request:
                missing.append({"code": "missing_intent_field", "path": field})
    if missing:
        return _result("incomplete", missing)

    classified = classify_request(request)
    if classified["status"] != "accepted":
        return _result("rejected", classified["issues"])
    return _result("complete", [])
