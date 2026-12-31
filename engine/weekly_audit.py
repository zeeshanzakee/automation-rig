"""Independent periodic planning checks. No lifecycle writes or provider calls."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import plistlib
import sys
from zoneinfo import ZoneInfo

from engine.backlog import flatten_items
from engine.engineering_review import weekly
from engine.registry import ROOT
from engine.regression import canonical_test_node


def audit(root, document):
    """Check the declaration graph separately from actual execution or human review."""
    def read(relative):
        p = root / relative
        if p.resolve(strict=True) != p or not p.is_file() or p.stat().st_size > 8_000_000:
            raise ValueError("invalid_audit_path")
        return json.loads(p.read_bytes())

    def index(name):
        buckets = defaultdict(list)
        for row in read("rig-build/requirements/" + name + ".json")["items"]:
            buckets[row["id"]].append(row)
        return buckets

    links = Counter((r.get("backlog_ref"), r.get("test_ref"), r.get("acceptance_criteria_ref"),
                     r.get("requirement_ref")) for r in read("rig-build/requirements/traceability.json")["items"])
    requirements = index("functional")
    for key, values in index("non-functional").items():
        requirements[key].extend(values)
    specs = index("test_specifications")
    criteria = index("acceptance_criteria")
    from engine.regression_inventory import MAC, OTHER, inventory
    nodes = read("config/regression-inventory.json")["nodes"]
    inventory(nodes, "linux")
    known = {canonical_test_node(n) for n in nodes} | {canonical_test_node(MAC)}
    findings = defaultdict(set)
    cases = Counter()
    count = 0
    for row in flatten_items(document):
        if row.get("subtasks") or row["status"] == "cancelled":
            continue
        count += 1
        sid = row["id"]
        def problem(code):
            findings[code].add(sid)
        if not row.get("acceptance_criteria"):
            problem("missing_criteria")
        if not row.get("test_refs"):
            problem("planning_without_specification" if row.get("type") == "planning" else "missing_specification")
        for ref, multiplicity in Counter(row.get("test_refs", [])).items():
            if multiplicity != 1 or len(specs[ref]) != 1 or specs[ref][0].get("backlog_ref") != sid:
                problem("ambiguous_or_missing_specification")
                continue
            spec = specs[ref][0]
            aid, rid = spec.get("acceptance_criteria_ref"), spec.get("requirement_ref")
            if (links[sid, ref, aid, rid] != 1 or len(criteria[aid]) != 1 or
                    criteria[aid][0].get("backlog_ref") != sid or criteria[aid][0].get("requirement_ref") != rid
                    or len(requirements[rid]) != 1 or sid not in requirements[rid][0].get("backlog_refs", [])
                    or aid not in row.get("acceptance_criteria_refs", []) or rid not in row.get("requirement_refs", [])):
                problem("administrative_link_review")
            seen = set()
            if not spec.get("cases"):
                problem("missing_cases")
            for case in spec.get("cases", []):
                key = case.get("id")
                if not key or key in seen:
                    problem("ambiguous_case_identity")
                seen.add(key)
                if case.get("verification_mode", "automated") != "automated":
                    status = "manual_or_external"
                elif not case.get("pytest_node_id"):
                    status = "automation_mapping_required"
                else:
                    try:
                        status = "declared_in_inventory" if canonical_test_node(case["pytest_node_id"]) in known else "missing_test"
                    except (ValueError, TypeError, AttributeError):
                        status = "missing_test"
                cases[status] += 1
                if status != "declared_in_inventory":
                    problem(status)
        if row.get("classification") == "defect" and row.get("defect_record", {}).get("disposition") == "deferred":
            problem("deferred_defect")
        if row.get("restoration_mandatory") and row["status"] != "verified":
            problem("restoration_open")
    return dict(version=1, active_leaves=count, cases=dict(cases),
                review={k: sorted(v) for k, v in sorted(findings.items())},
                effectiveness="independent_assertion_review_required", tests_executed=False,
                authority="none")


def launch_spec(root, python, zone):
    """launchd wakes at login and hourly. The SQLite calendar key owns deduplication."""
    ZoneInfo(zone)
    if not root.is_absolute() or not python.is_absolute() or root.resolve() != root:
        raise ValueError("absolute_paths_required")
    return {"Label": "local.automation-rig.weekly", "RunAtLoad": True, "StartInterval": 3600,
            "WorkingDirectory": str(root), "ProcessType": "Background",
            "ProgramArguments": [str(python), "-E", "-B", "-m", "engine.weekly_audit", "tick", "--zone", zone]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("tick", "plist", "audit"))
    parser.add_argument("--zone", default="Australia/Melbourne")
    args = parser.parse_args()
    if args.action == "plist":
        sys.stdout.buffer.write(plistlib.dumps(launch_spec(ROOT, Path(sys.executable), args.zone)))
        return
    if args.action == "tick":
        result = weekly(ROOT, "rig-build", zone=args.zone, now=datetime.now(timezone.utc))
    else:
        from engine.planning import load_planning_baseline
        result = audit(ROOT, load_planning_baseline(ROOT).backlog)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
