"""Normalize private regression evidence. No test output or failure bodies are exported."""
from datetime import datetime, timezone
import hashlib
import math
import re
import xml.etree.ElementTree as ET


def observations(rows):
    result = {}
    for index, row in enumerate(rows):
        try:
            when = datetime.fromisoformat(row["observed_at"])
            duration = row.get("seconds")
            if (index >= 10000 or when.tzinfo is None
                    or row["outcome"] not in {"passed", "failed", "unknown"}
                    or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", row["lane"])
                    or not re.fullmatch(r"[a-f0-9]{64}", row["report_sha256"])
                    or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", row["revision"])
                    or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,512}", row["test"])
                    or (duration is not None and (type(duration) not in (int, float)
                        or not math.isfinite(duration) or duration < 0))):
                raise ValueError
            key = row["lane"], row["report_sha256"], row["test"]
            observation = {k: row[k] for k in ("lane", "test", "outcome", "report_sha256", "revision")}
            observation.update(seconds=duration, observed_at=when.astimezone(timezone.utc).isoformat())
            if key in result and result[key] != observation:
                raise ValueError
            result[key] = observation
        except (TypeError, KeyError, ValueError, OverflowError, AttributeError):
            raise ValueError("invalid or conflicting regression observation") from None
    return sorted(result.values(), key=lambda r: (r["observed_at"], r["lane"], r["test"], r["report_sha256"]))


def from_junit(report, *, lane, revision, observed_at):
    """Read one pytest JUnit suite. A skipped or disabled case always has unknown outcome."""
    if (not isinstance(report, bytes) or len(report) > 50_000_000 or b"<!" in report or b"\0" in report):
        raise ValueError("invalid report")
    try:
        suite = ET.fromstring(report)
    except ET.ParseError:
        raise ValueError("invalid XML") from None
    if suite.tag == "testsuites" and len(suite) == 1:
        suite = suite[0]
    rows = []
    digest = hashlib.sha256(report).hexdigest()
    cases = suite.findall("testcase")
    if (suite.tag != "testsuite" or not 0 < len(cases) <= 10000 or suite.findall("testsuite")
            or len(cases) != int(suite.get("tests", "-1"))):
        raise ValueError("incomplete report")
    categories = {"failure": "failures", "error": "errors", "skipped": "skipped", "disabled": "disabled"}
    for tag, count in categories.items():
        if sum(len(c.findall(tag)) for c in cases) != int(suite.get(count, "0")):
            raise ValueError("inconsistent result counts")
    for case in cases:
        states = [c.tag for c in case if c.tag not in ("properties", "system-out", "system-err")]
        if (len(states) > 1 or set(states) - categories.keys() or not case.get("classname")
                or not case.get("name") or "status" in case.attrib):
            raise ValueError("ambiguous case")
        outcome = "passed" if not states else "failed" if states[0] in ("failure", "error") else "unknown"
        rows.append(dict(lane=lane, revision=revision, observed_at=observed_at, report_sha256=digest,
                         test=case.get("classname") + "::" + case.get("name"), outcome=outcome,
                         seconds=float(case.get("time")) if "time" in case.attrib else None))
    normalized = observations(rows)
    if len(normalized) != len(rows):
        raise ValueError("duplicate test")
    return normalized
