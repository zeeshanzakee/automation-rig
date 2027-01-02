"""Bounded facts for Solomon, captured inside a successful private regression.

No caller-supplied worksheets, checkout freshness rules or prior story decisions.
The owner-only state directory has the same local trust boundary as the host.
"""
from __future__ import annotations

import json
import os
import re
import stat

from engine import commissioning_review as catalogue, structured_host as host
from engine.backlog import flatten_items, validate_backlog
from engine.commissioning_trust import FAMILIES
from engine.regression import canonical_test_node
from engine.retained_continuation import require
from engine.runtime_paths import shared_state_root

WORKFLOW = "RIG-0005.4"
FOLLOW = "RIG-0001.50"
FAMILY = {f"RIG-0001.{n}": f for n, f in FAMILIES.items()}
STORIES = (WORKFLOW, *FAMILY, FOLLOW)
NEW_TEST = "tests.test_patch33::test_"
REGISTRY = "tests.test_registry::test_registry_contracts_and_references_are_valid"
BOUNDARY = NEW_TEST + "workflow_boundaries"
DESIGN = NEW_TEST + "family_design_contracts"


def read(root, name):
    path = root / "rig-build" / (name + ".json")
    require(path.resolve(strict=True) == path, "linked_review_input")
    return json.loads(path.read_bytes(), object_pairs_hook=host._unique_keys)


def tasks(document):
    require(not validate_backlog(document), "invalid_backlog")
    return {t["id"]: t for t in flatten_items(document)}


def subject(item):
    require(item["id"] in STORIES and not item.get("subtasks") and item["type"] == "implementation",
            "outside_existing_work_scope")
    return {k: item[k] for k in ("id", "title", "acceptance_criteria", "requirement_refs",
                                 "architecture_refs", "acceptance_criteria_refs", "test_refs")}


def _cases(item, spec, passed):
    sid = item["id"]
    cases = spec["cases"]
    require(spec["id"] in item["test_refs"] and spec["acceptance_criteria_ref"] in item["acceptance_criteria_refs"]
            and spec["requirement_ref"] in item["requirement_refs"] and spec["backlog_ref"] == sid
            and len(cases) == 5 and len({c["id"] for c in cases}) == 5, "review_links_missing")
    linked = []
    for case in cases:
        node = canonical_test_node(case["pytest_node_id"])
        require(case.get("verification_mode", "automated") == "automated" and node in passed, "case_not_passed")
        linked.append(node)
    if sid == WORKFLOW:
        groups = [[linked[0], BOUNDARY], [linked[1], BOUNDARY], [linked[2], linked[4], BOUNDARY],
                  [linked[3], BOUNDARY, "tests.test_state::test_ledger_rechecks_disappearing_sidecar",
                   "tests.test_state::test_ledger_rejects_unstable_or_unsafe_paths"]]
    else:
        groups = [[n, DESIGN, REGISTRY] for n in linked]
        if sid != FOLLOW:
            groups[3].append(NEW_TEST + "inactive_tools")
            groups[4].append(NEW_TEST + "permission_drift")
    require(len(groups) == len(item["acceptance_criteria"]) and all(set(g) <= passed for g in groups),
            "story_tests_missing")
    return [list(dict.fromkeys(g)) for g in groups]


def _facts(sid, families):
    if sid == WORKFLOW:
        return {
            "test_observations": [
                "core.does_not_exist rejected as unregistered_tool. Invalid skill bindings also tested.",
                "vector.search blocked as inactive_tool. A skill cannot activate a planned tool.",
                "Missing mandatory owner blocks. Default false predicate blocks. Only explicit skip succeeds. "
                "In both predicate branches a denied filesystem.read blocks required schema validation.",
                "Ledger preflight rejects wildcard, delete, administration, redirected database and linked WAL. "
                "Repeated begin_execution with one operation key returned the same execution. "
                "A disappearing journal requires revalidation. Unsafe replacements block."
            ],
            "boundary": "Temporary state and denied test permissions. No production work or credentials.",
        }
    selected = [families[sid]] if sid in FAMILY else list(families.values())
    rows = []
    for family in selected:
        group = family["story"]
        for r in family["tools"]:
            if sid == FOLLOW and r["status"] != "planned":
                continue
            require(not r["violations"] and all(r["checks"].values()), "declaration_findings")
            # No live execution, proposed permissions are data only.
            rows.append([group, r["id"], r["status"], r["route"], r["permissions"],
                         r["side_effects"], r["recovery"], r["review"]])
    facts = dict(columns=["source_story", "id", "status", "route", "permissions", "effects", "recovery",
                          "historical_differences"], rows=rows,
                 checks="Exact approved SD-029 vocabulary and reviewed design checked. Active declarations match "
                        "trusted dispatch or host bindings. Inactive tools have null entrypoints, no active skills "
                        "and denied probes. Unknown and duplicate mappings block. No grants or activation.",
                 original_count=sum(f["original_count"] for f in selected),
                 missing=[x for f in selected for x in f["missing"]])
    if sid == FOLLOW:
        require(len(rows) == 38 and len({r[0] for r in rows}) == 7, "planned_tool_count")
        facts["trace"] = "All seven original AC3 texts retained with reciprocal story and tool links."
    return facts


def packets(root, summary, nodes):
    """Only called on the already validated exact passing JUnit collection."""
    require(summary["status"] == "python_regression_checked" and summary["junit"]["count"] == len(nodes)
            and summary["release_authorised"] is False and summary["acceptance"] == "pending_solomon",
            "checked_regression_required")
    passed = {canonical_test_node(n) for n in nodes}
    require(len(passed) == len(nodes), "ambiguous_nodes")
    by_id = tasks(read(root, "backlog"))
    snapshot = catalogue.catalogue_review(root)
    require(snapshot["status"] == "checked", "catalogue_not_checked")
    families = {f["story"]: f for f in snapshot["families"]}
    specs = read(root, "requirements/test_specifications")["items"]
    criteria = read(root, "requirements/acceptance_criteria")["items"]
    result = {}
    for sid in STORIES:
        task = by_id[sid]
        spec, = [s for s in specs if s.get("backlog_ref") == sid]
        ac, = [s for s in criteria if s.get("backlog_ref") == sid]
        require(ac["criteria"] == task["acceptance_criteria"] and ac["id"] == spec["acceptance_criteria_ref"],
                "criterion_trace_mismatch")
        result[sid] = dict(subject(task), changed_files=[], passed_tests_by_criterion=_cases(task, spec, passed),
                           facts=_facts(sid, families), test_evidence_sha256=summary["junit"]["sha256"],
                           test_result={"passed_python_cases": len(nodes), "type": "local checked regression"},
                           limitations="Existing work only. No independent native, visual, integration or release verdict.")
    return result


def _directory(root, *, create=False):
    base = shared_state_root(root)
    folder = base / "story-runs"
    if create:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "private_story_directory_required")
    return folder


def retain(root, summary, nodes):
    """Retain the actual reviewed inputs. Never read a user-edited plan as a result."""
    book = dict(version=1, regression=summary, packets=packets(root, summary, nodes))
    key = host.digest(book)
    target = _directory(root, create=True) / (key + ".json")
    with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as out:
        json.dump(book, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    return key


def load(root, key):
    require(isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key), "invalid_story_run")
    book = host.private_json(_directory(root) / (key + ".json"))
    require(host.digest(book) == key and book["version"] == 1 and set(book["packets"]) == set(STORIES),
            "changed_story_run")
    return book


def report(book, item):
    wanted = subject(item)
    packet = book["packets"][item["id"]]
    require(packet["id"] == wanted["id"] and packet["acceptance_criteria"] == wanted["acceptance_criteria"],
            "story_or_criterion_changed")
    require(packet["test_evidence_sha256"] == book["regression"]["junit"]["sha256"],
            "story_report_mismatch")
    return packet
