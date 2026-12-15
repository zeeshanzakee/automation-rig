"""Parse and validate a structured request without interpreting free text."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from engine.intake import classify_request


def run(payload: object, context: object) -> dict[str, Any]:
    """Parse one request object or JSON string; never evaluates string contents."""
    del context
    if not isinstance(payload, Mapping) or set(payload) != {"request"}:
        return {"status": "rejected", "request": None, "issues": [{"code": "invalid_input", "path": "$"}], "error": None}
    supplied = payload["request"]
    if isinstance(supplied, str):
        try:
            request = json.loads(supplied)
        except (json.JSONDecodeError, UnicodeError):
            return {"status": "rejected", "request": None, "issues": [{"code": "invalid_json", "path": "request"}], "error": None}
    else:
        request = supplied
    if not isinstance(request, Mapping):
        return {"status": "rejected", "request": None, "issues": [{"code": "invalid_request_type", "path": "request"}], "error": None}
    classified = classify_request(request)
    if classified["status"] == "accepted":
        return {"status": "parsed", "request": dict(request), "issues": [], "error": None}
    return {
        "status": classified["status"],
        "request": None,
        "issues": classified["issues"],
        "error": None,
    }
