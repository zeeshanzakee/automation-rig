from copy import deepcopy
from datetime import datetime, timezone

import pytest

from engine import benchmark_review as b
from engine.engineering_review import scorecard
from engine.observability import _aggregate, _METRICS


def test_measures_are_defined_source_bound_and_replay_is_class_specific():
    measures = scorecard([])
    assert all(m["source"].startswith("backlog.json#") and m["definition"] and m["principle"] for m in measures)
    assert all(m["ratio"] is None and m["status"] == "unknown" for m in measures)
    ident = dict.fromkeys(b.IDENTITY, "a"*64) | {"kind": "pure"}
    assert b.reusable(ident, ident)
    assert not b.reusable(ident, ident | {"dependencies": "c"*64})
    for kind in ("effect", "observation", "reasoning", "stateful", "unrecognised"):
        row = ident | {"kind": kind}
        assert not b.reusable(row, row)
    stateful = ident | {"kind": "stateful", "state": "a"*64}
    record = {"identity": stateful, "output": {"passed": True}}
    assert b.reuse_result(record, stateful, approved_digest=b.digest(record)) == record["output"]
    with pytest.raises(ValueError):
        b.reuse_result(record, stateful | {"state": "b"*64}, approved_digest=b.digest(record))
    with pytest.raises(ValueError):
        b.reuse_result(record, stateful, approved_digest="b"*64)


def test_static_workflow_analysis_uses_dependency_closure_and_declared_capacity():
    def step(key, depends):
        return dict(id=key, dependencies=depends, expects={d: "v1" for d in depends},
                    produces="v1", files_to_modify=["src/"+key])
    tasks = [step("a", []), step("b", ["a"]), step("c", [])]
    result = b.analyse(tasks, ["b"], 1)
    assert result["unreachable"] == ["c"] and result["status"] == "blocked"
    assert result["waves"] == [["a"], ["b"], ["c"]]
    assert b.analyse(tasks[::-1], ["b"], 1) == result
    tasks[1]["expects"]["a"] = "v2"
    assert b.analyse(tasks, ["b", "c"], 2)["incompatible"] == ["b"]
    tasks[0] = step("a", ["b"])
    with pytest.raises(ValueError, match="dependency_cycle"):
        b.analyse(tasks, ["b"], 1)


def test_versioned_data_unknowns_drift_and_ranking():
    before = dict(version=b.VERSION, scoring=b.SCORING, thresholds=b.THRESHOLDS,
                  environment="mac-v1", dataset="checks-v1", provider="host-a",
                  observed_at=50, revision="a"*40, samples=[
                      dict(case=f"case-{i}", latency_ms=i+1, tokens=3, failed=False, cost_unknown=False,
                           recurrence=False, reused=True, evidence=b.digest(i)) for i in range(3)])
    after = deepcopy(before)
    after.update(provider="host-b", revision="b"*40, observed_at=52)
    assert b.compare(before, after, now=52)["status"] == "unchanged"
    after["samples"][1].update(latency_ms=10, tokens=9, failed=True, cost_unknown=True, recurrence=True, reused=False)
    result = b.compare(before, after, now=52)
    assert result["status"] == "regressed" and not result["authorised"] and result["semantic_review"] == "separate"
    assert [p["measure"] for p in result["proposals"]] == list(b.PRIORITY)
    assert b.compare(before, after, now=53) == result
    for change in (dict(environment="mac-v2"), dict(version="v2"), dict(scoring="v2"),
                   dict(thresholds="v2"), dict(samples=[after["samples"][0]]*3), dict(observed_at=49)):
        assert b.compare(before, after | change, now=52)["status"] == "unknown"
    assert b.compare(before, after, now=31*86400)["status"] == "unknown"
    after["samples"][0]["tokens"] = None
    assert b.compare(before, after, now=52)["status"] == "unknown"
    with pytest.raises(ValueError, match="duplicate_key"):
        b._unique([("a", 0), ("a", 1)])


def test_daily_agent_and_central_totals_keep_missing_distinct_from_zero():
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    start = dict.fromkeys(_METRICS) | dict(status="started", billing_type="subscription", agent_id="solomon",
                                           cost_amount=None, cost_currency=None)
    terminal = start | dict(status="succeeded", input_tokens=0)
    overall, daily, conflicts = _aggregate({
        "a": {"started": (now, start), "succeeded": (now, terminal)},
        "b": {"started": (now, start | dict(agent_id="david"))},
    }, now.date(), now.date())
    assert not conflicts and daily[0]["overall"] == overall
    assert overall["unknown_cost_attempts"] == 2 and overall["incomplete"] == 1
    assert daily[0]["agents"]["solomon"]["metrics"]["input_tokens"]["known_total"] == 0
    assert daily[0]["agents"]["david"]["metrics"]["input_tokens"]["known_total"] is None
