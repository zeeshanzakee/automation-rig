"""Read-only catalogue and commissioning coverage. This module issues no grants."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from engine import commissioning_trust as trust
from engine.backlog import flatten_items, validate_backlog
from engine.permissions import GRANT_LAYERS, evaluate_permission
from engine.registry import ROOT


def fingerprint(criteria):
    return hashlib.sha256(json.dumps(criteria, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def probe(manifest, action):
    """Exercise exact scope, resource substitution, expiry and deny precedence in memory."""
    scope = {"resource": "synthetic-review", "tool": manifest["id"]}
    identity = dict(principal="commissioning", workflow="trust_probe", workspace="fixture-desk",
                    permission=action, scope=scope)
    allow = dict(identity, effect="allow", validity={"expires_at": "2001-01-02T00:00:00Z"})
    grants = {layer: [allow] for layer in GRANT_LAYERS}

    def test(expected, day=1, layers=grants, **override):
        result = evaluate_permission(**{**identity, **override}, grant_sets=layers,
                                     tool_registration=manifest, now=datetime(2001, 1, day, tzinfo=timezone.utc))
        return result.reason_code == expected and result.allowed == (expected == "allowed")

    if manifest["status"] != "active":
        return test("tool_not_active")
    return (test("allowed") and test("grant_missing", scope={**scope, "tool": "other"})
            and test("grant_expired", day=2) and all(
                test("explicit_deny", layers={**grants, layer: [allow, dict(allow, effect="deny")]})
                and test("grant_missing", layers={**grants, layer: []}) for layer in GRANT_LAYERS))


def declaration_checks(row, manifest, pin, vocabulary):
    """Require the actual declaration, including an intentional empty permission list."""
    intended = row["permissions"]
    active = row["status"] == "active"
    known = (isinstance(intended, list) and intended == pin.get("permissions") == manifest.get("permissions")
             and all(isinstance(action, str) and action in vocabulary for action in intended)
             and len(set(intended)) == len(intended)
             and (active or intended == row["historical_permissions"]))
    effects, recovery = pin.get("effects"), pin.get("recovery")
    consistent = (isinstance(effects, list) and recovery in ("none", "idempotent", "reversible", "manual_reconciliation")
                  and effects == row["side_effects"] == manifest.get("side_effects")
                  and recovery == row["recovery"] == manifest.get("recovery"))
    if not active:
        writes = known and any(p.endswith((".create", ".write", ".delete")) for p in intended)
        required = ([dict(resource_kind=row["id"].split(".")[0], reversibility="manual_reconciliation")]
                    if writes else [])
        consistent = consistent and effects == required and recovery == ("manual_reconciliation" if writes else "none")
    return known, consistent


def catalogue_review(root=ROOT):
    root = root.resolve(strict=True)
    snapshot = trust._audit(root)
    policy = json.loads((root / "rig-build/architecture/permission-vocabulary.json").read_bytes())
    if policy.get("design_status") != "approved" or policy.get("decision_ref") != "SD-029":
        raise ValueError("permission_policy_unavailable")
    vocabulary = set(policy["permissions"])
    agents = defaultdict(list)
    skills = defaultdict(list)
    for file in sorted((root / "agents").glob("*.json")):
        agent = json.loads(file.read_bytes())
        if agent.get("status") == "active":
            for name in agent.get("active_skills", []):
                agents[name].append(agent["id"])
    for file in sorted((root / "skills").glob("*/*.json")):
        skill = json.loads(file.read_bytes())
        if skill.get("status") == "active":
            for binding in skill.get("bindings", []):
                skills[binding["tool_id"]].append(skill["id"])
    issues = list(snapshot["violations"])
    items = {}
    for item in flatten_items(json.loads((root / "rig-build/backlog.json").read_bytes())):
        items[item["id"]] = item
    for family in snapshot["families"]:
        pins = items[family["story"]].get("commissioning_reconciliation", {}).get("catalogue_review", {})
        if set(pins) != {row["id"] for row in family["tools"]} or family["missing"]:
            issues.append(family["story"] + ":inventory_drift")
        for row in family["tools"]:
            name = row["id"]
            pin = pins.get(name, {})
            manifest = json.loads((root / row["path"]).read_bytes())
            active = row["status"] == "active"
            intended = row["permissions"]
            known, consistent = declaration_checks(row, manifest, pin, vocabulary)
            checks = {
                "manifest_matches": row["sha256"] == pin.get("sha256") == hashlib.sha256(
                    (root / row["path"]).read_bytes()).hexdigest(),
                "status_preserved": row["status"] == pin.get("status"),
                "mapping_known": known,
                "effects_recorded": consistent,
                "inactive_preserved": active or (row["status"] == manifest["status"] == "planned"
                    and "entrypoint" in manifest and manifest["entrypoint"] is None and not skills[name]
                    and row["route"] == "inactive" and row["active_skill_bindings"] == 0),
                "policy_probes": known and all(probe(manifest, action) for action in intended)
            }
            row.update(checks=checks, skills=skills[name],
                       enabled_roles=sorted({a for s in skills[name] for a in agents[s]}),
                       disposition=pin.get("disposition", "investigate") if known else "unresolved_permission",
                       runtime_authority="unevaluated")
            issues.extend(name + ":" + k for k, v in checks.items() if not v)
    snapshot.update(status="blocked" if issues else "checked", violations=sorted(set(issues)),
                    automatic_activation=False, operational_acceptance=False)
    return snapshot


def matrix(document):
    """One entry per original criterion, retaining exact wording and origin."""
    if validate_backlog(document):
        raise ValueError("invalid_backlog")
    items = {i["id"]: i for i in flatten_items(document)}
    records = []
    for story, item in items.items():
        review = item.get("commissioning_reconciliation")
        if review is None:
            continue
        criteria = item["acceptance_criteria"]
        if review["criterion_review"]["criteria_sha256"] != fingerprint(criteria):
            raise ValueError("criterion_drift:" + story)
        assess = review["patch30"]
        if len(assess) != len(criteria):
            raise ValueError("criterion_count:" + story)
        for n, (criterion, result) in enumerate(zip(criteria, assess), 1):
            refs = result["tests"]
            if (not isinstance(refs, list) or not all(
                    isinstance(t, str) and re.fullmatch(r"tests/test_[A-Za-z0-9_]+\.py(?:::[A-Za-z0-9_]+)*", t)
                    for t in refs) or bool(refs) != (result["coverage"] in {"direct","partial"})):
                raise ValueError("invalid_test_mapping:" + story)
            if result["ordinal"] != n or result["coverage"] not in {
                "direct", "partial", "unproven", "external"
            } or not result["remaining"] or (result["coverage"] in {"direct", "partial"} and not result["tests"]):
                raise ValueError("criterion_coverage_invalid:" + story)
            records.append(dict(story=story, title=item["title"], criterion=criterion, **result,
                                priority=item["priority"], lifecycle=item["status"],
                                dependencies_pending=[x for x in item["dependencies"] if items[x]["status"] != "verified"]))
    scope = sorted({r["story"] for r in records})
    if hashlib.sha256("\n".join(scope).encode()).hexdigest() != (
            "759002adfd6f0c84aa07c32509d1e9c6f7bf4a384f7bd81e2e52d650ff36c8dd"):
        raise ValueError("commissioning_scope_changed")
    return dict(stories=len(scope), criteria=len(records), records=records,
                coverage=dict(Counter(r["coverage"] for r in records)),
                source="rig-build/backlog.json", independent_verdict=False)


def trace(root, collection, junit=None):
    """Cross-check the original grouped records. A green suite alone proves no story."""
    from engine.regression import canonical_test_node, _passing_nodes
    from engine.ci_parallel import make_plan, report_nodes
    from engine.delivery_intelligence import safe_json
    doc = safe_json(root / "rig-build/backlog.json", root)
    scope = {r["story"] for r in matrix(doc)["records"]}
    all_items = {i["id"]:i for i in flatten_items(doc)}
    def index(name):
        rows = safe_json(root / ("rig-build/requirements/" + name + ".json"), root)["items"]
        bucket = defaultdict(list)
        for row in rows:
            bucket[row["id"]].append(row)
        return bucket
    specs = index("test_specifications")
    ac = index("acceptance_criteria")
    req = index("functional")
    for k, values in index("non-functional").items():
        req[k].extend(values)
    links = index("traceability")
    nodes = json.loads(collection.read_bytes())
    expected = make_plan(nodes, 1)[0]["expected"]
    result = report_nodes(junit, expected) if junit else None
    if result:
        passed = _passing_nodes(junit.read_bytes())
        if passed != set(expected):
            raise ValueError("collection_disagrees_with_junit")
    known = set(expected)
    if known != {canonical_test_node(n) for n in nodes}:
        raise ValueError("ambiguous_collection")
    report = []
    for sid in sorted(scope):
        task = all_items[sid]
        problems = set()
        cases = []
        raw_cases = []
        refs = task.get("test_refs", [])
        if not refs:
            problems.add("no_specification_reference")
        if len(refs) != len(set(refs)):
            problems.add("duplicate_specification_reference")
        for ref in sorted(set(refs)):
            if len(specs[ref]) != 1 or specs[ref][0].get("backlog_ref") != sid:
                problems.add("ambiguous_or_missing_specification")
                continue
            spec = specs[ref][0]
            rid, aid = spec.get("requirement_ref"), spec.get("acceptance_criteria_ref")
            if (len(ac[aid]) != 1 or ac[aid][0].get("backlog_ref") != sid
                    or aid not in task.get("acceptance_criteria_refs", [])
                    or ac[aid][0].get("requirement_ref") != rid):
                problems.add("criterion_link_unresolved")
            if (len(req[rid]) != 1 or sid not in req[rid][0].get("backlog_refs", [])
                    or rid not in task.get("requirement_refs", [])):
                problems.add("requirement_link_unresolved")
            if sum(t.get("backlog_ref")==sid and t.get("test_ref")==ref and t.get("requirement_ref")==rid
                   and t.get("acceptance_criteria_ref")==aid for group in links.values() for t in group) != 1:
                problems.add("trace_link_unresolved")
            if not spec.get("cases"):
                problems.add("no_cases")
            seen = set()
            for ordinal, case in enumerate(spec.get("cases", []), 1):
                raw_cases.append(case)
                case_id = case.get("id")
                if not isinstance(case_id, str) or not case_id or case_id in seen:
                    problems.add("missing_or_duplicate_case_id")
                else:
                    seen.add(case_id)
                raw = case.get("pytest_node_id")
                node = canonical_test_node(raw) if isinstance(raw, str) and raw else None
                mode = case.get("verification_mode","automated")
                status = ("manual_or_external" if mode != "automated" else
                          "no_node" if not node else "not_collected" if node not in known else
                          "matched_passing_report" if result else "collected_only")
                support = [canonical_test_node(x) for x in case.get("review_support", [])]
                supporting = {x: "not_collected" if x not in known else "observed" if result else "collected_only"
                              for x in support}
                cases.append(dict(specification=ref, id=case_id, ordinal=ordinal, node=node, state=status,
                                  supporting=supporting))
        binding = task["commissioning_reconciliation"].get("patch31")
        if not binding or binding["criteria_sha256"] != fingerprint(task["acceptance_criteria"]):
            raise ValueError("review_criteria_changed:" + sid)
        if binding["grouped_cases_sha256"] != fingerprint(raw_cases):
            problems.add("case_inventory_changed")
        report.append(dict(story=sid,issues=sorted(problems),cases=cases))
    return dict(stories=len(report),collection_size=len(known),junit=result,
                stories_with_unmapped_cases=sum(any(c["state"] in {"no_node","not_collected"}
                                                    for c in r["cases"]) for r in report),
                supporting_counts=dict(Counter(v for row in report for c in row["cases"] for v in c["supporting"].values())),
                case_counts=dict(Counter(c["state"] for row in report for c in row["cases"])),
                unresolved_stories=sum(bool(r["issues"]) for r in report),records=report,
                authority="none",source_binding="caller must independently verify source and evidence")


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("catalogue", "coverage", "trace"))
    parser.add_argument("--story", help="Restrict the criterion listing to one canonical story")
    parser.add_argument("--collection",type=Path)
    parser.add_argument("--junit",type=Path)
    args = parser.parse_args()
    if args.action == "trace":
        if args.collection is None:
            parser.error("trace requires --collection")
        result=trace(ROOT,args.collection,args.junit)
    elif args.action == "catalogue":
        result = catalogue_review()
    else:
        result = matrix(json.loads((ROOT / "rig-build/backlog.json").read_bytes()))
        if args.story:
            result = [r for r in result["records"] if r["story"] == args.story]
            if not result:
                parser.error("Story is outside this commissioning review")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(isinstance(result, dict) and result.get("status") == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
