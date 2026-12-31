"""Read-only, source-bound review of changed paths. Never omits the full regression."""
from pathlib import PurePosixPath
from engine.commissioned_inputs import digest
from engine.regression import canonical_test_node


def impact(changed, stories, cases, *, source, execution, previous=None):
    paths = sorted(set(changed))
    if any(not p or "\\" in p or PurePosixPath(p).is_absolute() or str(PurePosixPath(p)) != p
           or ".." in PurePosixPath(p).parts for p in paths):
        raise ValueError("invalid_source_path")
    previous = previous or {}
    current = (execution.get("before") == source == execution.get("after") and bool(source)
               and execution.get("exit_code") == 0 and execution.get("actor")
               and execution.get("report_sha256"))
    outcomes = {}
    for test in execution["results"]:
        name = canonical_test_node(test["test"])
        outcomes[name] = "ambiguous" if name in outcomes else test["outcome"]
    mapped = set()
    selected = []
    for story in sorted(stories, key=lambda item: item["id"]):
        sid = story["id"]
        files = [*story.get("files_to_read", []), *story.get("files_to_modify", []), *story.get("contracts", [])]
        matched = [p for p in paths if any(p == f or (f.endswith("/") and p.startswith(f)) for f in files)]
        if not matched:
            continue
        mapped.update(matched)
        tests = cases.get(sid, [])
        blockers = []
        required = []
        if not tests:
            blockers.append("no_cases")
        for case in tests:
            mode = case.get("verification_mode", "automated")
            if mode != "automated" or not case.get("pytest_node_id"):
                blockers.append(mode if mode != "automated" else "missing_link")
                continue
            name = canonical_test_node(case["pytest_node_id"])
            required.append(name)
            if outcomes.get(name) != "passed":
                blockers.append(name + ":" + outcomes.get(name, "missing"))
        if not current:
            blockers.append("execution_not_current")
        selected.append(dict(story=sid, paths=matched, required=sorted(set(required)), blockers=sorted(set(blockers)),
                             state="review_required" if blockers else "observed", source=source,
                             previous_record_digest=digest(previous[sid]) if sid in previous else None,
                             report_sha256=execution.get("report_sha256")))
    return dict(stories=selected, unmapped_paths=sorted(set(paths) - mapped), full_suite_required=True,
                release_authorised=False, previous_history_preserved=True)


def for_run(root, nodes, execution, rows, records):
    import json
    from engine.backlog import flatten_items
    from engine.retained_continuation import git
    changed = git(root, "diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD").strip("\0").split("\0")
    stories = flatten_items(json.loads((root / "rig-build/backlog.json").read_bytes()))
    specs = {s["id"]: s for s in json.loads((root / "rig-build/requirements/test_specifications.json").read_bytes())["items"]}
    cases = {}
    for record in records["records"]:
        if record["issues"]:
            continue
        sid = record["story"]
        cases[sid] = [specs[c["specification"]]["cases"][c["ordinal"]-1] for c in record["cases"]]
    result = impact([p for p in changed if p], [s for s in stories if s.get("commissioning_reconciliation")],
                    cases, source=execution["source"],
                    execution=dict(before=execution["source"], after=execution["after"], actor=execution["actor"],
                                   exit_code=execution["exit_code"], results=rows, report_sha256=rows[0]["report_sha256"]))
    result["collected_count"] = len(nodes)
    return result
