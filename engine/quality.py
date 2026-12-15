"""Deterministic independent evaluation of mandatory quality evidence."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
QUALITY_SCHEMA = json.loads((ROOT / "contracts/quality-gate.v1.schema.json").read_text())
Draft202012Validator.check_schema(QUALITY_SCHEMA)
_VALIDATOR = Draft202012Validator(QUALITY_SCHEMA, format_checker=FormatChecker())

REQUIRED_CATEGORIES = frozenset({
    "tests", "contracts", "traceability", "security", "permission", "architecture",
})
NON_WAIVABLE_CATEGORIES = frozenset({"constitutional", "security", "permission", "evidence_integrity"})


def _result(status: str, reason: str, request: Mapping[str, Any] | None = None,
            mandatory: list[dict[str, Any]] | None = None,
            advisories: list[dict[str, Any]] | None = None,
            accepted: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason_code": reason,
        "task_id": request.get("task_id") if request else None,
        "source_fingerprint": request.get("source_fingerprint") if request else None,
        "mandatory_results": mandatory or [],
        "advisories": advisories or [],
        "accepted_exceptions": accepted or [],
    }


def _valid_accepted_exception(
    exception: Mapping[str, Any], check: Mapping[str, Any], request: Mapping[str, Any],
    approval_store: Any, instant: datetime,
) -> bool:
    """Match a human risk acceptance to exactly one current failed check."""
    if check["category"] in NON_WAIVABLE_CATEGORIES or check["status"] == "passed":
        return False
    if not callable(getattr(approval_store, "lookup", None)):
        return False
    try:
        approval = approval_store.lookup(exception["approval_ref"])
        expiry = datetime.fromisoformat(exception["expires_at"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    if not isinstance(approval, Mapping) or expiry.tzinfo is None or instant.tzinfo is None or instant >= expiry:
        return False
    expected_resource = {
        "resource": "quality_exception",
        "task_id": request["task_id"],
        "check_id": check["check_id"],
        "source_fingerprint": request["source_fingerprint"],
    }
    return (
        approval.get("approval_ref") == exception["approval_ref"]
        and approval.get("approval_kind") == "risk_acceptance"
        and approval.get("action") == "quality.accept_exception"
        and approval.get("principal") == request["implementer"]
        and approval.get("resource") == expected_resource
        and approval.get("fingerprint") == request["source_fingerprint"]
        and approval.get("source_fingerprint") == request["source_fingerprint"]
        and approval.get("target_fingerprint") == request["source_fingerprint"]
        and approval.get("approved_by") == exception["approved_by"]
        and approval.get("approved_by") not in {request["implementer"], request["evaluator"]}
        and approval.get("expires_at") == exception["expires_at"]
    )


def evaluate_quality_gate(
    request: object,
    *,
    approval_store: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate a supplied evidence set without running checks or changing state.

    Check evidence is accepted only when every mandatory check names the same
    current source fingerprint. This evaluator never grants permissions,
    changes backlog status, or invokes tools.
    """
    if not isinstance(request, Mapping) or list(_VALIDATOR.iter_errors(dict(request))):
        return _result("rejected", "quality_request_invalid")
    value = dict(request)
    if value["implementer"] == value["evaluator"]:
        return _result("denied", "independent_evaluator_required", value)

    checks = value["checks"]
    by_id = {item["check_id"]: item for item in checks}
    if len(by_id) != len(checks):
        return _result("rejected", "duplicate_check_id", value)
    required = REQUIRED_CATEGORIES | ({"coverage"} if value["coverage_applicable"] else set())
    supplied = {item["category"] for item in checks if item["mandatory"]}
    if not required.issubset(supplied):
        return _result("blocked", "mandatory_check_missing", value)

    mandatory = [dict(item) for item in checks if item["mandatory"]]
    stale = [item for item in mandatory if item["source_fingerprint"] != value["current_source_fingerprint"]]
    if value["source_fingerprint"] != value["current_source_fingerprint"] or stale:
        return _result("blocked", "stale_evidence", value, mandatory)
    if any(item["status"] != "passed" and item["category"] in NON_WAIVABLE_CATEGORIES
           for item in mandatory):
        return _result("failed", "nonwaivable_check_failed", value, mandatory)

    exceptions = value["exceptions"]
    if any(item["check_id"] not in by_id for item in exceptions):
        return _result("rejected", "exception_check_missing", value, mandatory)
    advisories = [dict(item) for item in exceptions if item["kind"] == "advisory"]
    accepted: list[dict[str, Any]] = []
    instant = now or datetime.now(timezone.utc)
    for exception in (item for item in exceptions if item["kind"] == "accepted"):
        check = by_id[exception["check_id"]]
        if not _valid_accepted_exception(exception, check, value, approval_store, instant):
            return _result("denied", "accepted_exception_not_authorized", value, mandatory, advisories)
        accepted.append(dict(exception))

    failed = [item for item in mandatory if item["status"] != "passed"]
    if failed:
        if accepted and all(item["check_id"] in {x["check_id"] for x in accepted} for item in failed):
            return _result("accepted_exception", "mandatory_failure_accepted_with_restoration", value,
                           mandatory, advisories, accepted)
        return _result("failed", "mandatory_check_failed", value, mandatory, advisories, accepted)
    return _result("passed", "all_mandatory_checks_passed", value, mandatory, advisories, accepted)
