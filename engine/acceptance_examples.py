"""Noah's deterministic comparison of supplied CLI examples. No child execution."""
import json
from decimal import Decimal
from engine.commissioned_inputs import digest, unique


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_json_key")
    return result


def _invalid(value):
    raise ValueError("invalid_json_constant")


def _typed(value):
    # Avoid Python's implicit equality of True and 1. Preserve decimal precision.
    if isinstance(value, list):
        return tuple(map(_typed, value))
    if isinstance(value, dict):
        return {k: _typed(v) for k, v in value.items()}
    return type(value), value


def _parse(text):
    return _typed(json.loads(text, parse_int=Decimal, parse_float=Decimal,
                             object_pairs_hook=_object, parse_constant=_invalid))


def compare(cases, evidence):
    """Run both sets of supplied observations through one immutable test plan."""
    criteria = unique(evidence["criteria"])
    plan = {}
    for identifier, case in sorted(cases.items()):
        criterion = case["when"]
        if not identifier.strip() or criterion not in criteria:
            raise ValueError("unmapped_criterion")
        spec = json.loads(case["then"], object_pairs_hook=_object, parse_constant=_invalid,
                          parse_int=Decimal, parse_float=Decimal)
        if not isinstance(spec, dict):
            raise ValueError("invalid_assertion")
        if set(spec) == {"json"}:
            expected = _typed(spec["json"])
        elif (set(spec) == {"error_contains"} and isinstance(spec["error_contains"], list)
              and spec["error_contains"] and all(isinstance(s, str) and s.strip() for s in spec["error_contains"])):
            expected = spec["error_contains"]
        else:
            raise ValueError("invalid_assertion")
        plan[identifier] = (criterion, digest(case["given"]), expected)
    if not plan or {row[0] for row in plan.values()} != set(criteria):
        raise ValueError("incomplete_criteria")
    signature = digest({"criteria": criteria, "cases": cases})
    results = []
    executions = set()
    for phase in ("candidate", "integration"):
        stage = evidence[phase]
        if stage["source_sha256"] != evidence["source_sha256"] or stage["execution_id"] in executions:
            raise ValueError("source_or_execution_mismatch")
        executions.add(stage["execution_id"])
        rows = unique(stage["observations"])
        if rows.keys() != plan.keys():
            raise ValueError("observation_set_mismatch")
        for identifier, (criterion, fixture, expected) in plan.items():
            row = rows[identifier]
            if digest(row["before"]) != fixture:
                raise ValueError("fixture_mismatch")
            if row["after"] != row["before"]:
                outcome = "input_changed"
            elif isinstance(expected, list):
                outcome = "matched" if (row["exit_code"] > 0 and not row["stdout"]
                    and all(s.casefold() in row["stderr"].casefold() for s in expected)) else "rejection_mismatch"
            else:
                try:
                    ok = row["exit_code"] == 0 and not row["stderr"] and _parse(row["stdout"]) == expected
                except (ValueError, ArithmeticError, RecursionError):
                    ok = False
                outcome = "matched" if ok else "output_mismatch"
            results.append({"id":identifier, "criterion":criterion, "phase":phase,
                            "outcome":outcome, "observation_sha256":digest(row)})
    return {"suite_sha256":signature, "source_sha256":evidence["source_sha256"],
            "checks":results, "matched":all(row["outcome"]=="matched" for row in results),
            "provenance":"supplied_only", "promotion_authorised":False}
