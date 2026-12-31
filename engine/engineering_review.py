"""Deterministic, project-scoped measures and scheduled weekly catch-up.

Only counts and fixed reason codes enter retained observations. The backlog,
permissions, grants, executable policy and vector collections are never changed.
"""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
from contextlib import closing
from zoneinfo import ZoneInfo

from engine.backlog import flatten_items, validate_backlog
from engine.foundation import ROOT, discover
from engine.runtime_paths import shared_state_root

# Each replay decision is conservative. An external effect needs reconciliation.
REPLAY = {
    "pure": "same inputs and implementation",
    "stateful": "same inputs, implementation and state",
    "observation": "refresh",
    "effect": "reconcile before retry",
    "reasoning": "reuse reviewed output only",
}
MEASURES = {
    "verified": ("Verified leaves / all leaves", "PRN-028", "status"),
    "dependency_wait": ("Open leaves with unverified predecessors / open leaves", "PRN-010", "dependencies"),
    "evidence_links": ("Verified leaves referencing evidence / verified leaves", "PRN-027", "evidence_ref"),
    "recurrence": ("Repeat defect signatures after first occurrence / recorded signatures", "PRN-047", "defect_record.signature"),
    "requirements": ("Leaves with requirement references / all leaves", "PRN-027", "requirement_refs"),
    "tests": ("Leaves with test references / all leaves", "PRN-025", "test_refs"),
}
V1 = "engineering-review-v1"


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def scorecard(items):
    leaves = [i for i in items if not i.get("subtasks") and i.get("status") != "cancelled"]
    if len({i["id"] for i in items}) != len(items):
        raise ValueError("duplicate_story")
    verified = [i for i in leaves if i.get("status") == "verified"]
    pending = [i for i in leaves if i.get("status") != "verified"]
    done = {i["id"] for i in verified}
    waits = [i for i in pending if set(i.get("dependencies", [])) - done]
    signatures = [i["defect_record"]["signature"] for i in leaves if i.get("defect_record", {}).get("signature")]
    counts = {
        "verified": (len(verified), len(leaves)),
        "dependency_wait": (len(waits), len(pending)),
        "evidence_links": (sum(bool(i.get("evidence_ref") or i.get("implementation_evidence_ref")) for i in verified), len(verified)),
        "recurrence": (len(signatures) - len(set(signatures)), len(signatures)),
        "requirements": (sum(bool(i.get("requirement_refs")) for i in leaves), len(leaves)),
        "tests": (sum(bool(i.get("test_refs") or i.get("required_tests")) for i in leaves), len(leaves)),
    }
    return [dict(id=key, definition=label, principle=principle, source="backlog.json#" + field,
                 numerator=a, denominator=b, ratio=round(a/b, 5) if b else None,
                 status="declared" if b else "unknown") for key, (label, principle, field) in MEASURES.items()
            for a, b in [counts[key]]]


def benchmark(before, after):
    """Compare owner-supplied observations only under the same benchmark contract."""
    guards = {"latency_ms": 1, "failure_rate": 1, "unknown_cost_rate": 1,
              "recurrence_rate": 1, "knowledge_reuse_rate": -1, "tokens": 1}
    for data in (before, after):
        if (data.get("version") != V1 or type(data.get("samples")) is not int or data["samples"] < 3
                or any(not isinstance(data.get(k), str) or not data[k] or data[k] != before.get(k)
                       for k in ("dataset", "environment", "scoring"))
                or any(type(data.get(k)) not in (int, float) or not 0 <= data[k] <= (1 if k.endswith("_rate") else 10**15)
                       for k in guards)):
            return {"status": "unknown", "reason": "insufficient_or_incomparable_evidence"}
    worse = [k for k, sign in guards.items() if sign*(after[k]-before[k]) > 0]
    better = [k for k, sign in guards.items() if sign*(after[k]-before[k]) < 0]
    return dict(status="regressed" if worse else "improved" if better else "unchanged",
                regressions=worse, improvements=better, semantic_review="separate", authorised=False)


def recommendations(items, workspace):
    """Only stable categories and counts leave this scope. Never copy a title, signature or prompt."""
    complete = {i["id"] for i in items if i["status"] == "verified"}
    problems = Counter()
    for item in items:
        if item.get("subtasks") or item.get("status") == "cancelled":
            continue
        if item["id"] not in complete:
            if set(item.get("dependencies", [])) - complete:
                problems["dependency_wait"] += 1
            if not item.get("acceptance_criteria"):
                problems["missing_criteria"] += 1
            if not (item.get("required_tests") or item.get("test_refs")):
                problems["unmapped_tests"] += 1
            if item["status"] == "blocked":
                problems["operator_review"] += 1
        if item.get("defect_record", {}).get("disposition") == "deferred":
            problems["deferred_defect"] += 1
    return [dict(id=digest([V1, workspace, code]), reason=code, affected=count,
                 benefit=None, decision="proposed")
            for code, count in sorted(problems.items(), key=lambda pair: (-pair[1], pair[0]))]


def monday(instant, zone):
    if instant.tzinfo is None:
        raise ValueError("timezone_required")
    day = instant.astimezone(ZoneInfo(zone)).date()
    return day - timedelta(days=day.weekday())


def _private_store(root):
    folder = shared_state_root(root) / "engineering-reviews"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve(strict=True) != folder or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise ValueError("private_review_directory_required")
    file = folder / "reports.sqlite3"
    try:
        os.close(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        pass
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError("private_review_file_required")
    return file


def weekly(root, workspace, *, zone, now, since=None):
    """Scheduled or owner run. Backfill missed weeks with an explicit missing observation."""
    paths = [p for p, manifest in discover(root) if manifest["id"] == workspace]
    if len(paths) != 1:
        raise ValueError("unknown_workspace")
    path = paths[0] / "backlog.json"
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 8_000_000:
        raise ValueError("invalid_backlog_path")
    raw = path.read_bytes()
    doc = json.loads(raw)
    if validate_backlog(doc):
        raise ValueError("invalid_backlog")
    items = flatten_items(doc)
    current = monday(now, zone)
    key = digest([str(root.resolve()), workspace, zone, V1])
    created = []
    with closing(sqlite3.connect(_private_store(root), timeout=10)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS review(scope TEXT, week TEXT, body TEXT, PRIMARY KEY(scope,week))")
        most_recent = db.execute("SELECT MAX(week) FROM review WHERE scope=?", (key,)).fetchone()[0]
        first = since or (date.fromisoformat(most_recent) if most_recent else current)
        if first.weekday() or not 0 <= (current-first).days <= 364:
            raise ValueError("choose_monday_within_52_weeks")
        checkpoint = None
        for days in range(0, (current-first).days+1, 7):
            period = first + timedelta(days=days)
            if db.execute("SELECT 1 FROM review WHERE scope=? AND week=?",
                          (key, period.isoformat())).fetchone():
                continue
            if checkpoint is None and workspace == "rig-build" and root == ROOT:
                from engine.weekly_audit import audit
                checkpoint = audit(root, doc)
                if path.read_bytes() != raw:
                    raise ValueError("audit_backlog_changed")
            output = dict(checkpoint=checkpoint, version=V1, week=period.isoformat(), zone=zone, workspace=workspace,
                          observed_at=now.isoformat(), source_sha256=hashlib.sha256(raw).hexdigest(),
                          basis="current_snapshot" if period == current else "catch_up_current_snapshot",
                          historical_snapshot_available=False, measures=scorecard(items),
                          proposals=recommendations(items, workspace), provider_invocations=0)
            saved = db.execute("INSERT OR IGNORE INTO review VALUES(?,?,?)",
                               (key, output["week"], json.dumps(output, sort_keys=True))).rowcount
            if saved:
                created.append(output["week"])
        latest = json.loads(db.execute("SELECT body FROM review WHERE scope=? AND week=?",
                                       (key, current.isoformat())).fetchone()[0])
        db.commit()
    return dict(created_weeks=created, current=latest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="rig-build")
    parser.add_argument("--zone", default="Australia/Melbourne")
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--compare", action="store_true", help="Read a pair of benchmark observations on stdin")
    args = parser.parse_args()
    if args.compare:
        import sys
        before, after = json.load(sys.stdin)
        print(json.dumps(benchmark(before, after), indent=2))
        return
    print(json.dumps(weekly(ROOT, args.workspace, zone=args.zone, now=datetime.now(timezone.utc),
                            since=args.since), indent=2))


if __name__ == "__main__":
    main()
