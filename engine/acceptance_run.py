"""Capture and recheck one private local regression. Evidence carries no release authority."""
from pathlib import Path
import importlib.metadata
import json
import os
import platform
import subprocess
import sys

from engine.ci_parallel import make_plan, report_nodes
from engine.ci_regression import MIN_FULL, sha
from engine.commissioning_review import trace
from engine.commissioned_inputs import digest
from engine.metrics import from_junit
from engine.registry import ROOT
from engine.retained_continuation import git, require
from engine.regression_inventory import inventory


def source(root):
    require(not git(root, "diff", "--name-only") and not git(root, "ls-files", "--others", "--exclude-standard"),
            "dirty_source")
    packages = sorted((d.metadata["Name"].lower(), d.version) for d in importlib.metadata.distributions())
    return dict(head=git(root, "rev-parse", "HEAD"), tree=git(root, "write-tree"),
                system=platform.system(), machine=platform.machine(), python=sys.version, packages=digest(packages))


def save(path, value):
    with path.open("x", encoding="utf-8") as out:
        json.dump(value, out, indent=2, sort_keys=True)


def read(path):
    require(not path.is_symlink() and path.is_file(), "missing_or_unsafe_evidence")
    return json.loads(path.read_bytes())


def approved_inventory(root):
    # A reviewed list of test identities, independent of source/evidence standing.
    path = root / "config/regression-inventory.json"
    require(path.resolve(strict=True) == path, "inventory_path_invalid")
    manifest = read(path)
    from engine.regression_inventory import OTHER
    require(manifest.get("version") == 1 and OTHER in manifest.get("nodes", []), "invalid_inventory")
    expected = inventory(manifest["nodes"], "linux")
    supplied = os.environ.get("RIG_APPROVED_INVENTORY")
    require(supplied is None or supplied == expected, "wrong_inventory")
    return expected


def evaluate(root, base, execution):
    path = base / "nodes.json"
    xml = base / "junit.xml"
    # A nonzero pytest exit is sufficient. Do not diagnose drift on a failed run.
    require(execution["exit_code"] == 0, "regression_failed")
    require(execution["source"] == execution["after"], "run_inputs_changed_during_regression")
    require(execution["after"] == source(root), "checkout_or_environment_differs_from_tested_run")
    nodes = read(path)
    require(len(nodes) >= MIN_FULL and not xml.is_symlink() and xml.is_file(), "incomplete_report")
    pin = inventory(nodes)
    require(bool(execution.get("pin")) and pin == execution["pin"]
            and pin == approved_inventory(root), "wrong_inventory")
    report = report_nodes(xml, make_plan(nodes, 1)[0]["expected"])
    records = trace(root, path, xml)
    require(records["junit"] == report, "report_changed")
    rows = from_junit(xml.read_bytes(), lane=execution["source"]["system"], revision=execution["source"]["tree"],
                      observed_at=execution["ended_utc"])
    require(rows[0]["report_sha256"] == report["sha256"] and all(r["outcome"] == "passed" for r in rows),
            "nonpassing_observations")
    from engine.regression_impact import for_run
    records["impact"] = for_run(root, nodes, execution, rows, records)
    check = dict(status="python_regression_checked", inventory=pin, nodes_sha256=sha(path), junit=report,
                 execution=digest(execution), engineering=digest(records), observations=digest(rows),
                 acceptance="pending_solomon", release_authorised=False)
    return check, records, rows


def capture(root, base, *, retain_stories=False):
    from datetime import datetime, timezone
    require(not any(base.iterdir()), "evidence_directory_not_empty")
    require(not any(os.environ.get(k) for k in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONOPTIMIZE",
            "RIG_CI_COLLECTION", "RIG_CI_PROGRESS")) and __debug__, "test_environment_override")
    # A process-local plugin avoids forwarding collection file paths to child pytest invocations.
    program = """
import json, sys, pytest
from pathlib import Path
class Collector:
    def pytest_collection_finish(self, session):
        with Path(sys.argv[1]).open("x") as out:
            json.dump([i.nodeid for i in session.items], out)
raise SystemExit(pytest.main(["-q", "--junitxml="+sys.argv[2]], plugins=[Collector()]))
"""
    approved = approved_inventory(root)
    before = source(root)
    run = subprocess.run([sys.executable, "-B", "-c", program, str(base/"nodes.json"), str(base/"junit.xml")],
                         cwd=root, check=False)
    execution = dict(source=before, after=source(root), actor="local-uid-" + str(os.getuid()), exit_code=run.returncode, ended_utc=datetime.now(timezone.utc).isoformat(),
                     pin=approved)
    save(base / "execution.json", execution)
    summary, records, rows = evaluate(root, base, execution)
    save(base / "engineering.json", records)
    save(base / "observations.json", rows)
    save(base / "run.json", summary)
    if retain_stories:
        from engine.existing_evidence import retain
        nodes = read(base / "nodes.json")
        require(sha(base / "nodes.json") == summary["nodes_sha256"], "changed_collection")
        key = retain(root, summary, nodes)
        save(base / "story-run.json", {"run": key})
        print("Private story run", key)
    return summary


def inspect(root, base):
    check, records, rows = evaluate(root, base, read(base / "execution.json"))
    require(check == read(base / "run.json") and records == read(base / "engineering.json")
            and rows == read(base / "observations.json"), "changed_evidence")
    return check


def main():
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("run", "inspect"))
    p.add_argument("folder", type=Path)
    p.add_argument("--retain-stories", action="store_true", help="keep 13 scoped packets in private operator state")
    args = p.parse_args()
    if args.action != "run" and args.retain_stories:
        p.error("retention requires a directly executed regression")
    base = args.folder.resolve(strict=True)
    require(not args.folder.is_symlink() and base.is_dir() and ROOT not in (base, *base.parents)
            and base.stat().st_uid == os.getuid() and not base.stat().st_mode & 0o077, "private_directory_required")
    result = capture(ROOT, base, retain_stories=args.retain_stories) if args.action == "run" else inspect(ROOT, base)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
