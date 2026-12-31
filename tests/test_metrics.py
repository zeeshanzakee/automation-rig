import pytest
from engine.metrics import from_junit, observations

PROVENANCE = dict(lane="mac", revision="a"*40, observed_at="2026-12-31T10:00:00+11:00")
REPORT = b'''<testsuite tests="3" failures="1" skipped="1">
<testcase classname="t" name="a[1]" time="1.2"/>
<testcase classname="t" name="b"><failure>private</failure></testcase>
<testcase classname="t" name="c"><skipped/></testcase></testsuite>'''


def test_preserve_evidence_without_failure_body():
    rows = from_junit(REPORT, **PROVENANCE)
    assert observations(rows + rows) == rows and "private" not in str(rows)
    assert [(r["outcome"], r["seconds"]) for r in rows] == [("passed", 1.2), ("failed", None), ("unknown", None)]
    assert rows[0]["observed_at"] == "2026-12-30T23:00:00+00:00"
    with pytest.raises(ValueError):
        observations(rows + [dict(rows[0], outcome="failed")])


def test_reject_bad_observations():
    for invalid in (b"nan", b"-1", b"inf"):
        with pytest.raises(ValueError):
            from_junit(REPORT.replace(b"1.2", invalid), **PROVENANCE)
    for field in (b'tests="3"', b'failures="1"', b'name="b"'):
        with pytest.raises(ValueError):
            from_junit(REPORT.replace(field, b""), **PROVENANCE)
