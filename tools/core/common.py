"""Pure deterministic primitives; no model, external service, or filesystem access."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

_LIMIT = 1024 * 1024


def canonical(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    if len(raw) > _LIMIT:
        raise ValueError("input_limit")
    return raw


def _result(**fields):
    return {"status": "ok", **fields}


def _failure(code):
    return {"status": "rejected", "reason": code}


def hash_value(payload, context):
    return _result(sha256=hashlib.sha256(canonical(payload["value"])).hexdigest())


def generate_id(payload, context):
    # Content-derived UUID: identical namespace and input yield the same ID.
    identity = canonical([payload["namespace"], payload["value"]])
    return _result(id=str(uuid.uuid5(uuid.NAMESPACE_URL, identity.decode("utf-8"))))


def timestamp(payload, context):
    try:
        value = datetime.fromisoformat(payload["value"].replace("Z", "+00:00"))
        if value.tzinfo is None:
            return _failure("timezone_required")
        return _result(timestamp=value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"))
    except (ValueError, OverflowError):
        return _failure("invalid_timestamp")


def compare(payload, context):
    left, right = payload["left"], payload["right"]
    return _result(equal=canonical(left) == canonical(right),
                   left_sha256=hashlib.sha256(canonical(left)).hexdigest(),
                   right_sha256=hashlib.sha256(canonical(right)).hexdigest())


def deduplicate(payload, context):
    values = payload["values"]
    canonical(values)
    seen, result = set(), []
    for value in values:
        key = canonical(value)
        if key not in seen:
            seen.add(key)
            result.append(value)
    return _result(values=result, removed=len(values) - len(result))


def merge(payload, context):
    left, right = payload["left"], payload["right"]
    canonical([left, right])
    conflicts = sorted(key for key in left.keys() & right.keys()
                       if canonical(left[key]) != canonical(right[key]))
    if conflicts:
        return {"status": "rejected", "reason": "merge_conflict", "conflicts": conflicts}
    return _result(value={**left, **right})


def resolve_references(payload, context):
    # Exact structured identifiers only; no fuzzy matches or invented source.
    references, catalogue = payload["references"], payload["catalogue"]
    canonical([references, catalogue])
    index = {}
    for item in catalogue:
        index.setdefault(item["id"], []).append(item["value"])
    resolved, missing, ambiguous = [], [], []
    for ref in sorted(set(references)):
        matches = index.get(ref, [])
        if len(matches) == 1:
            resolved.append({"id": ref, "value": matches[0]})
        elif matches:
            ambiguous.append(ref)
        else:
            missing.append(ref)
    return {"status": "rejected" if missing or ambiguous else "ok",
            "resolved": resolved, "missing": missing, "ambiguous": ambiguous,
            **({"reason": "unresolved_references"} if missing or ambiguous else {})}


def evaluate_rules(payload, context):
    data, rules = payload["data"], payload["rules"]
    canonical([data, rules])
    outcomes = []
    for rule in rules:
        current = data
        found = True
        for part in rule["path"]:
            if not isinstance(current, dict) or part not in current:
                found = False
                break
            current = current[part]
        operator = rule["operator"]
        if operator == "exists":
            passed = found
        elif operator in {"equals", "not_equals"} and "value" in rule:
            passed = found and ((canonical(current) == canonical(rule["value"])) == (operator == "equals"))
        else:
            return _failure("invalid_rule")
        outcomes.append({"id": rule["id"], "passed": passed})
    if len({x["id"] for x in outcomes}) != len(outcomes):
        return _failure("duplicate_rule_id")
    valid = all(x["passed"] for x in outcomes)
    return {"status": "ok" if valid else "rejected", "valid": valid, "outcomes": outcomes,
            **({} if valid else {"reason": "rules_failed"})}
