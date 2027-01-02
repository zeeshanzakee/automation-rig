"""RIG-0001.50 and the retained duties of each original family."""
import copy
import json

import pytest
from engine import commissioning_review as review, commissioning_trust as trust, dispatch

pytestmark = pytest.mark.unit
ROOT = review.ROOT


def read(path):
    return json.loads((ROOT / path).read_bytes())


def items():
    return {t["id"]: t for t in review.flatten_items(read("rig-build/backlog.json"))}


@pytest.fixture(scope="module")
def families():
    result = review.catalogue_review()
    assert result["status"] == "checked", result["violations"]
    assert not result["automatic_activation"] and not result["operational_acceptance"]
    return {f["story"]: f for f in result["families"]}


def planned(families):
    return [r for f in families.values() for r in f["tools"] if r["status"] == "planned"]


def test_family_design_contracts(families):
    tasks = items()
    assert len(families) == 11
    for sid, family in families.items():
        designs = tasks[sid]["commissioning_reconciliation"]["catalogue_review"]
        assert not family["missing"] and set(designs) == {t["id"] for t in family["tools"]}
        for row in family["tools"]:
            name = row["id"]
            assert not row["violations"] and all(row["checks"].values())
            if row["status"] == "active":
                design = trust.HOST if row["route"] == "host" else dispatch._TRUSTED_BINDINGS[name]
                assert row["side_effects"] == design["side_effects"]
                assert row["recovery"] == design["recovery"]
            else:
                assert row["historical_permissions"] == designs[name]["permissions"]
                assert isinstance(designs[name]["effects"], list)
                assert designs[name]["recovery"] in ("none", "manual_reconciliation")


def test_planned_fields(families):
    tasks = items()
    rows = planned(families)
    assert len(rows) == 38 and sorted(r["path"] for r in rows) == tasks["RIG-0001.50"]["scope"]
    assert sum(bool(r["side_effects"]) for r in rows) == 15
    for r in rows:
        m = read(r["path"])
        assert m["permissions"] == r["historical_permissions"]
        assert m["side_effects"] == r["side_effects"]
        assert m["recovery"] == ("manual_reconciliation" if m["side_effects"] else "none")
        assert all(e == {"resource_kind": m["id"].split(".")[0], "reversibility": m["recovery"]}
                   for e in m["side_effects"])


def test_permission_drift(families):
    vocabulary = set(read("rig-build/architecture/permission-vocabulary.json")["permissions"])
    for row in planned(families):
        m = read(row["path"])
        pin = dict(permissions=m["permissions"], effects=m["side_effects"], recovery=m["recovery"])
        for bad in (None, ["unknown.write"], ["git.read", "git.read"], ["*"], [True]):
            changed = dict(m, permissions=bad)
            forged = dict(row, permissions=bad, historical_permissions=bad)
            assert not review.declaration_checks(forged, changed, dict(pin, permissions=bad), vocabulary)[0]
        del m["permissions"]
        assert not review.declaration_checks(row, m, pin, vocabulary)[0]


def test_effects_drift(families):
    vocabulary = set(read("rig-build/architecture/permission-vocabulary.json")["permissions"])
    for row in planned(families):
        m = read(row["path"])
        pin = dict(permissions=m["permissions"], effects=m["side_effects"], recovery=m["recovery"])
        for key in ("recovery", "side_effects"):
            changed = copy.deepcopy(m)
            del changed[key]
            assert not review.declaration_checks(row, changed, pin, vocabulary)[1]
        bad = [] if m["side_effects"] else [{"resource_kind": "other", "reversibility": "manual_reconciliation"}]
        assert not review.declaration_checks(dict(row, side_effects=bad), dict(m, side_effects=bad),
                                              dict(pin, effects=bad), vocabulary)[1]
        assert not review.declaration_checks(dict(row, recovery="idempotent"), dict(m, recovery="idempotent"),
                                              dict(pin, recovery="idempotent"), vocabulary)[1]


def test_inactive_tools(families, monkeypatch):
    monkeypatch.setattr(dispatch, "_import_trusted_binding", lambda *a: pytest.fail("inactive dispatch"))
    for r in planned(families):
        m = read(r["path"])
        assert m["entrypoint"] is None and m["status"] == "planned"
        assert not r["skills"] and not r["enabled_roles"] and r["id"] not in dispatch._TRUSTED_BINDINGS
        for action in [*m["permissions"], "commissioning.undeclared"]:
            decision = trust._denial(dict(tool_registration=m, permission=action, scope={"resource": "fixture"}))
            assert decision.allowed is False and decision.reason_code == "tool_not_active"


def test_split_trace(families):
    tasks = items()
    follow = tasks["RIG-0001.50"]
    source = follow["criterion_sources"]
    assert len(source) == 7
    assert {s["story"] for s in source} == {"RIG-0001." + str(n) for n in (23, 26, 27, 28, 30, 31, 39)}
    names = []
    for s in source:
        task = tasks[s["story"]]
        history, = task["criterion_history"]
        assert history["previous"] == s["original"] == "Every reviewed tool => explicit effects/recovery consistent with intended behaviour"
        assert history["ordinal"] == s["ordinal"] == 3 and history["moved_to"] == follow["id"]
        assert history["tools"] == s["planned_tools"]
        assert set(history["tools"]) == {r["id"] for r in planned({task["id"]: families[task["id"]]})}
        names.extend(history["tools"])
    assert len(names) == len(set(names)) == 38
    for sid in [follow["id"], *(s["story"] for s in source)]:
        def linked(name):
            row, = [t for t in read("rig-build/requirements/" + name + ".json")["items"] if t.get("backlog_ref") == sid]
            return row
        link = linked("traceability")
        ac = linked("acceptance_criteria")
        tests = linked("test_specifications")
        assert ac["criteria"] == tasks[sid]["acceptance_criteria"]
        assert link["acceptance_criteria_ref"] == ac["id"] == tests["acceptance_criteria_ref"]
        assert link["test_ref"] == tests["id"]
        assert all(c["pytest_node_id"] for c in tests["cases"])


def test_workflow_boundaries(tmp_path):
    """RIG-0005.4. An optional branch cannot skip a required sibling."""
    from engine.permissions import PermissionDecision
    from engine.state import ExecutionStateStore
    from engine.workflow import execute_workflow, validate_workflow

    def flow(*steps):
        return dict(id="workflow_boundary", version="1.0.0", steps=list(steps))

    def step(tool):
        return dict(id="first", depends_on=[], tool=dict(id=tool, version="1.0.0"),
                    input_mapping={"left": {"literal": 7}, "right": {"literal": 7}},
                    output_mapping={"equal": ["equal"]})

    for tool, status, error in [("core.does_not_exist", "rejected", "unregistered_tool"),
                                ("vector.search", "blocked", "inactive_tool")]:
        result = validate_workflow(flow(step(tool)))
        assert result.status == status and result.error["code"] == error
    first = step("core.compare")
    branch = dict(first, id="conditional", depends_on=["first"],
                  predicate=dict(from_step="first", path=["equal"], equals=False))
    required = dict(id="required", depends_on=["first"], tool=dict(id="schema.validate", version="1.0.0"),
                    input_mapping={"schema_id": {"literal": "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"},
                                   "data": {"literal": {"resource_kind": "filesystem", "reversibility": "reversible"}}},
                    output_mapping={})
    store = ExecutionStateStore(tmp_path / "boundary.db")
    seen = []

    def deny(request):
        seen.append(request["permission"])
        return PermissionDecision(False, "explicit_deny")

    def run(key, *steps):
        return execute_workflow(flow(first, *steps), permission_check=deny, state_store=store,
                                idempotency_key=key, max_attempts=1, time_limit_seconds=30)

    assert run("default", branch)["error"]["code"] == "predicate_not_met"
    optional = dict(branch, on_predicate_false="skip")
    assert run("optional", optional)["status"] == "success"
    for condition in (False, True):
        seen.clear()
        choice = dict(optional, predicate=dict(optional["predicate"], equals=condition))
        result = run("sibling" + str(condition), choice, required)
        assert result["status"] == "blocked" and result["error"]["step_id"] == "required"
        assert "filesystem.read" in seen
    first = store.begin_execution("repeat", {"task": "probe"}, {})
    assert store.begin_execution("repeat", {"task": "probe"}, {}).execution_id == first.execution_id
