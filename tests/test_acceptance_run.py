import json

import pytest
from engine import acceptance_run as run
from engine.regression_inventory import inventory, MAC, OTHER

NODE = "tests/test_sample.py::test_ready"
XML = b'<testsuite tests="1"><testcase classname="tests.test_sample" name="test_ready"/></testsuite>'


def test_only_the_platform_network_case_can_change():
    assert inventory([NODE, MAC], "darwin") == inventory([OTHER, NODE], "linux")
    assert inventory([NODE + "2", OTHER], "linux") != inventory([NODE, OTHER], "linux")
    for items in ([NODE], [NODE, MAC, OTHER], [NODE, MAC], [OTHER, NODE, NODE]):
        with pytest.raises(ValueError):
            inventory(items, "linux")


def test_private_recheck_detects_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "source", lambda root: {"tree": "f"*40, "system": "Linux"})
    monkeypatch.setattr(run, "MIN_FULL", 1)
    monkeypatch.setattr(run, "approved_inventory", lambda root: "approved")
    monkeypatch.setattr(run, "inventory", lambda nodes: "approved")
    monkeypatch.setattr(run, "trace", lambda root, p, xml: {"junit": run.report_nodes(xml, ["tests.test_sample::test_ready"])})
    monkeypatch.setattr("engine.regression_impact.for_run", lambda *args: {})
    execution = dict(exit_code=0, after=run.source(None), source=run.source(None), ended_utc="2026-12-31T06:00:00Z", pin="approved")
    run.save(tmp_path/"execution.json", execution)
    run.save(tmp_path/"nodes.json", [NODE])
    xml = tmp_path/"junit.xml"
    xml.write_bytes(XML)
    summary, records, rows = run.evaluate(None, tmp_path, execution)
    for name, obj in zip(("run", "engineering", "observations"), (summary, records, rows)):
        run.save(tmp_path/(name+".json"), obj)
    assert not run.inspect(None, tmp_path)["release_authorised"]
    with monkeypatch.context() as local:
        def forbidden(_):
            raise AssertionError("no checkout comparison for failed or internally inconsistent executions")
        local.setattr(run, "source", forbidden)
        with pytest.raises(ValueError, match="^regression_failed$"):
            run.evaluate(None, tmp_path, {**execution, "exit_code": 1})
        with pytest.raises(ValueError, match="^run_inputs_changed_during_regression$"):
            run.evaluate(None, tmp_path, {**execution, "after": {}})
        local.setattr(run, "source", lambda _: {**execution["after"], "head": "different"})
        with pytest.raises(ValueError, match="^checkout_or_environment_differs_from_tested_run$"):
            run.inspect(None, tmp_path)
    assert run.inspect(None, tmp_path) == summary
    for key, value in (("exit_code", 1), ("source", {}), ("pin", "other"), ("pin", None), ("pin", "")):
        with pytest.raises(ValueError):
            run.evaluate(None, tmp_path, {**execution, key: value})
    for invalid in (XML.replace(b'"1"', b'"16"'), XML.replace(b"ready", b"other"),
                    XML.replace(b'/>', b'><failure/></testcase>'), XML.replace(b'/>', b'><skipped/></testcase>'),
                    XML.replace(b'/>', b'><disabled/></testcase>'), XML.replace(b"tests=", b'errors="1" tests=')):
        xml.write_bytes(invalid)
        with pytest.raises(ValueError):
            run.inspect(None, tmp_path)
    xml.write_bytes(XML)
    (tmp_path/"engineering.json").write_text(json.dumps({"approved": True}))
    with pytest.raises(ValueError, match="changed_evidence"):
        run.inspect(None, tmp_path)


def test_changed_contract_requires_unit_and_integration():
    from engine.regression_impact import impact
    stories = [{"id": "story", "contracts": ["contracts/a.json"]}, {"id": "other"}]
    cases = {"story": [{"pytest_node_id": NODE}, {"pytest_node_id": NODE + "_integration"}]}
    run = dict(before="current", after="current", actor="operator", exit_code=0, report_sha256="f"*64,
               results=[dict(test=NODE, outcome="passed"), dict(test=NODE+"_integration", outcome="passed")])

    def review(**updates):
        report = impact(["contracts/a.json", "unknown"], stories, cases, source="current", execution=run | updates)
        assert report["unmapped_paths"] == ["unknown"] and report["full_suite_required"]
        story, = report["stories"]
        assert len(story["required"]) == 2
        return story["state"]
    assert review() == "observed"
    for change in (dict(before="old"), dict(after="old"), dict(exit_code=1), dict(results=run["results"][:1]),
                   dict(results=run["results"]*2), dict(results=[dict(t, outcome="skipped") for t in run["results"]])):
        assert review(**change) == "review_required"


def test_refresh_preserves_history_and_missing_results_stay_unverified():
    from engine.regression_impact import impact
    prior = {"s": {"source": "old", "history": ["failed"]}}
    for status in ("passed", "failed", "unknown", "blocked", None):
        execution = dict(before="tree", after="tree", actor="operator", report_sha256="f"*64, exit_code=0,
                         results=[dict(test=NODE, outcome=status)] if status else [])
        row, = impact(["src/main"], [dict(id="s", files_to_modify=["src/"])], {"s": [{"pytest_node_id": NODE}]},
                      source="tree", execution=execution, previous=prior)["stories"]
        assert row["previous_record_digest"] == run.digest(prior["s"])
        assert row["source"] == "tree" and prior["s"]["history"] == ["failed"]
        assert (row["state"] == "observed") == (status == "passed")
