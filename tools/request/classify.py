"""Classify structured intake requests to fixed, registered workflow IDs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.intake import classify_request


# Only workflows present in the current catalogue are addressable. This tool
# returns an ID; workflow execution remains a separate, explicitly gated step.
_REGISTERED_ROUTES = {
    "new_project": "new_project",
    "enhancement": "enhance_project",
    "defect": "fix_defect",
    "rig_build": "improve_rig",
    "maintenance": "weekly_review",
}


def run(payload: object, context: object) -> dict[str, Any]:
    """Return a fixed workflow ID for a valid supported request, without execution."""
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"request"}:
        return {"status": "rejected", "route_id": None, "issues": [{"code": "invalid_input", "path": "$"}], "error": None}
    request = payload["request"]
    classified = classify_request(request)
    if classified["status"] != "accepted":
        return {"status": "rejected", "route_id": None, "issues": classified["issues"], "error": None}
    route_id = _REGISTERED_ROUTES.get(classified["intent"])
    if route_id is None:
        return {"status": "rejected", "route_id": None, "issues": [{"code": "unsupported_intent", "path": "intent"}], "error": None}
    return {"status": "routed", "route_id": route_id, "issues": [], "error": None}
