"""Offline comparison of versioned owner observations. Never schedules work or authorises changes."""
from __future__ import annotations

from copy import deepcopy
import json
import re
import statistics
import sys
import time

from engine.engineering_review import V1, REPLAY, benchmark, digest
from engine.obligation_graph import plan_waves

VERSION = "engineering-samples-v1"
SCORING = "median-rates-v1"
THRESHOLDS = "no-regression-v1"
RATES = {"failure_rate": "failed", "recurrence_rate": "recurrence",
         "unknown_cost_rate": "cost_unknown", "knowledge_reuse_rate": "reused"}
PRIORITY = ("failure_rate", "unknown_cost_rate", "recurrence_rate", "latency_ms", "knowledge_reuse_rate", "tokens")
IDENTITY = {"implementation", "input", "dependencies", "policy", "scope"}
_HASH = re.compile("[0-9a-f]{64}")
_NAME = re.compile("[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")


def reusable(previous, current):
    """Both fingerprints must be constructed from trusted runtime observations."""
    if type(current) is not dict or type(previous) is not dict:
        return False
    kind = current.get("kind")
    if kind not in ("pure", "stateful") or kind not in REPLAY or previous != current:
        return False
    required = IDENTITY | ({"state"} if kind == "stateful" else set())
    return set(current) == required | {"kind"} and all(
        type(current[k]) is str and _HASH.fullmatch(current[k]) for k in required)


def reuse_result(record, current, *, approved_digest):
    """Read a private, previously reviewed result only at its exact attested identity."""
    if (type(record) is not dict or set(record) != {"identity", "output"}
            or not reusable(record["identity"], current) or digest(record) != approved_digest):
        raise ValueError("replay_rejected")
    return deepcopy(record["output"])


def analyse(tasks, outputs, capacity):
    """Static analysis of typed dependencies and requested outputs for plan_waves."""
    waves, conflicts = plan_waves(tasks, capacity)
    nodes = {t["id"]: t for t in tasks}
    if not outputs or set(outputs) - nodes.keys():
        raise ValueError("output_target")
    seen, pending = set(), list(outputs)
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(nodes[node]["dependencies"])
    bad = []
    for key, task in sorted(nodes.items()):
        if (type(task.get("expects")) is not dict or set(task["expects"]) != set(task["dependencies"])
                or type(task.get("produces")) is not str or not task["produces"]
                or any(nodes[d].get("produces") != task["expects"][d] for d in task["dependencies"])):
            bad.append(key)
    return dict(status="blocked" if bad or seen != nodes.keys() else "analysed",
                incompatible=bad, unreachable=sorted(nodes.keys() - seen), waves=waves, conflicts=conflicts)


def _summary(report, now):
    if (type(report) is not dict or set(report) != {
            "version", "dataset", "environment", "provider", "scoring", "revision",
            "observed_at", "samples", "thresholds"}
            or report["version"] != VERSION or report["scoring"] != SCORING
            or report["thresholds"] != THRESHOLDS
            or any(not _NAME.fullmatch(report[k]) for k in ("dataset", "environment", "provider"))
            or not re.fullmatch("[a-f0-9]{40}", report["revision"])
            or type(report["observed_at"]) is not int or not 0 <= now - report["observed_at"] <= 30 * 86400):
        raise ValueError("benchmark_contract")
    rows = report["samples"]
    if type(rows) is not list or not 3 <= len(rows) <= 5000:
        raise ValueError("benchmark_size")
    cases = set()
    evidence = set()
    for row in rows:
        if (type(row) is not dict or set(row) != {"case", "evidence", "latency_ms", "tokens", *RATES.values()}
                or not _NAME.fullmatch(row["case"]) or row["case"] in cases
                or not _HASH.fullmatch(row["evidence"]) or row["evidence"] in evidence
                or any(type(row[k]) is not bool for k in RATES.values())
                or any(type(row[k]) is not int or not 0 <= row[k] <= 10**10 for k in ("latency_ms", "tokens"))):
            raise ValueError("benchmark_sample")
        cases.add(row["case"])
        evidence.add(row["evidence"])
    return cases, dict(version=V1, dataset=report["dataset"], environment=report["environment"],
                       scoring=SCORING, samples=len(rows), tokens=sum(r["tokens"] for r in rows),
                       latency_ms=statistics.median(r["latency_ms"] for r in rows),
                       **{name: sum(row[field] for row in rows)/len(rows) for name, field in RATES.items()})


def compare(before, after, *, now=None):
    """No missing denominator, older sample, or mixed environment can count as improvement."""
    now = int(time.time()) if now is None else now
    unknown = dict(version=VERSION, status="unknown", reason="insufficient_or_incomparable_evidence",
                   proposals=[], authorised=False, semantic_review="separate")
    try:
        old_cases, old = _summary(before, now)
        new_cases, new = _summary(after, now)
        result = benchmark(old, new)
        if (old_cases != new_cases or after["observed_at"] < before["observed_at"]
                or result["status"] == "unknown"):
            return unknown
        sources = [dict(revision=r["revision"], provider=r["provider"], report_sha256=digest(r))
                   for r in (before, after)]
    except (ValueError, KeyError, TypeError):
        return unknown
    proposals = [dict(measure=metric, before=old[metric], after=new[metric], decision="proposed",
                      evidence=digest([sources, metric]), rank=rank)
                 for rank, metric in enumerate((k for k in PRIORITY if k in result["regressions"]), start=1)]
    return dict(result, version=VERSION, thresholds=THRESHOLDS, sources=sources, proposals=proposals,
                before=old, after=new)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate_key")
    return dict(pairs)


def main():
    try:
        raw = sys.stdin.buffer.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError("too_large")
        reports = json.loads(raw, object_pairs_hook=_unique)
        if type(reports) is not list or len(reports) != 2:
            raise ValueError("expected_pair")
        result = compare(*reports)
    except (ValueError, RecursionError):
        raise SystemExit("Supply a JSON array containing two complete benchmark reports.") from None
    print(json.dumps(result, sort_keys=True, indent=2))
    return 2 if result["status"] == "unknown" else 1 if result["status"] == "regressed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
