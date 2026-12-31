"""Patch 30 projects. Integration effects and approvals stay inside a disposable fixture."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from engine.approvals import ApprovalStore
from engine.obligation_graph import gate_graph, plan_waves, review_refinement, stage_refinement, structural_issue
from engine.project_brief import plan_brief, recover_brief, stage_request
from engine.runtime_paths import shared_state_root
from tests import test_adam_commission as adam
from tools.architecture import commission as architecture
from tools.delivery import project_planning as planning

ROOT = Path(__file__).resolve().parents[1]


def example():
    return json.loads((ROOT / "docs/project-brief-example.json").read_text())


class TestProjectNative(unittest.TestCase):
    plan = adam.TestAdamNative.plan
    install = adam.TestAdamNative.install
    submit = adam.TestAdamNative.submit

    def setUp(self):
        adam.TestAdamNative.setUp(self)
        for module in ("architecture.commission", "requirements.commission",
                       "delivery.project_planning", "delivery.architecture_handoff"):
            patch("tools." + module + ".ROOT", self.root).start()
        self.doc = example()
        self.wid = self.doc["workspace_id"]
        self.workspace = self.root / "projects" / self.wid

    def fixture_approval(self, ref, action, principal, resource, choice):
        store = ApprovalStore(shared_state_root(self.root) / "state/approvals.db")
        fp = architecture.digest(choice)
        now = datetime.now(timezone.utc)
        record = store.record({"approval_ref": ref, "principal": principal, "action": action,
            "approval_kind": "workflow_continuation", "resource": {"resource": resource, **choice},
            "fingerprint": fp, "source_fingerprint": choice["expected_revision"], "target_fingerprint": fp,
            "approved_by": "human-fixture", "rationale": "disposable test",
            "created_at": (now - timedelta(seconds=5)).isoformat(),
            "expires_at": (now + timedelta(minutes=10)).isoformat()})
        self.assertEqual(record.status, "stored")

    def stage(self, name, expected, **kwargs):
        request = stage_request(self.doc, name, **kwargs)
        self.install(self.plan(request))
        result = self.submit(request)
        if expected is not None:
            self.assertEqual(result["status"], expected, (name, str(result)[:650]))
        return result

    def test_registered_lifecycle(self):
        self.stage("provision", "provisioned")
        self.stage("requirements", "needs_confirmation")
        reqs = self.workspace / "requirements/functional.json"
        for outcome in self.doc["outcomes"]:
            revision = architecture.sha(reqs.read_bytes())
            rid = outcome["id"]
            current = next(i for i in json.loads(reqs.read_bytes())["items"] if i["id"] == rid)
            choice = {"workspace_id": self.wid, "requirement_id": rid, "target_status": "approved",
                      "expected_revision": revision, "requirement_sha256": architecture.digest(current)}
            ref = "fixture-" + rid
            self.fixture_approval(ref, "requirements.transition", "requirements", "requirement_transition", choice)
            self.stage("approve-requirement", "requirements_updated", requirements=revision,
                       requirement=rid, approval=ref)
        revision = architecture.sha(reqs.read_bytes())
        review = self.stage("architecture", "needs_confirmation", requirements=revision)
        proposal = review["architecture"]["proposal"]
        spec = {"requirements": revision, "inventory": proposal["inventory_revision"]}
        draft = self.stage("propose", "architecture_updated", **spec)["architecture"]["revision"]
        choice = architecture.approval_choice(self.wid, "ADR-001", proposal, draft)
        self.fixture_approval("fixture-adr", "architecture.approve_decision", "architecture",
                              "architecture_decision", choice)
        decision = self.stage("approve-decision", "architecture_updated", **spec,
                              approval="fixture-adr", decision=draft)["architecture"]["revision"]
        handoff = self.stage("handoff", "architecture_handed_off", requirements=revision, decision=decision)
        backlog = handoff["architecture"]["delivery"]["backlog_revision"]
        data = self.stage("decompose", "delivery_planned", decision=decision, backlog=backlog)["delivery"]["data"]
        package = data["package"]
        self.assertEqual(len(package["subtasks"]), 3)
        for row in package["subtasks"]:
            planned = next(s for s in plan_brief(self.doc)["stories"] if s["id"] == row["id"])
            for key, value in planned.items():
                self.assertEqual(row[key], value)
        payload = {"workspace_id": self.wid, "expected_revision": backlog,
                   "decision_id": "ADR-001", "decision_revision": decision}
        path = self.workspace / "backlog.json"
        fields = dict(backlog=backlog, decision=decision, package=data["package_sha256"])
        denied = self.stage("record", None, approval="missing-record", **fields)
        self.assertNotEqual(denied["status"], "delivery_updated")
        self.assertEqual(architecture.sha(path.read_bytes()), backlog)
        self.fixture_approval("fixture-package", "delivery.create_items", "delivery",
                              "project_backlog_reconciliation", planning.approval_choice(payload, package))
        result = self.stage("record", "delivery_updated", approval="fixture-package", **fields)
        self.assertEqual(json.loads(path.read_bytes())["items"][0]["subtasks"], package["subtasks"])
        self.stage("schedule", "delivery_planned", backlog=result["delivery"]["revision"])


class TestBriefPortable(unittest.TestCase):
    def test_transformation_is_reversible_and_traceable(self):
        doc = example()
        result = plan_brief(doc)
        self.assertEqual(result, plan_brief(doc))
        self.assertEqual(doc, recover_brief(result))
        self.assertEqual(result["waves"], [["PRJ-001.1", "PRJ-001.2"], ["PRJ-001.3"]])
        self.assertFalse(result["dispatch_authorised"])
        self.assertEqual(result["provider_invocations"], 0)
        for row, src in zip(result["stories"], doc["outcomes"]):
            self.assertEqual(row["requirement_refs"], [src["id"]])
            self.assertEqual(row["files_to_modify"], src["files"])
            for case, original in zip(row["acceptance_trace"], src["checks"]):
                self.assertEqual(case["criterion"], original["criterion"])
                self.assertEqual(case["test"], original["test"])
                self.assertEqual(case["evidence"], "pending")
        result["stories"][0]["acceptance_trace"][0]["evidence"] = "passed"
        with self.assertRaisesRegex(ValueError, "edited_projection"):
            recover_brief(result)

    def test_clarification_before_mutation(self):
        for field, value in (("description", "Implement as needed"), ("depends_on", ["unknown"]),
                             ("depends_on", ["report"]), ("title", "Classify release evidence")):
            with self.subTest(field=field):
                doc = example()
                doc["outcomes"][0][field] = value
                self.assertEqual(plan_brief(doc)["status"], "needs_clarification")
                with self.assertRaisesRegex(ValueError, "clarification_required"):
                    stage_request(doc, "provision")
        doc = example()
        case = doc["outcomes"][0]["checks"][0]
        case.update(mode="manual", test="Observe the local launch", level="milestone")
        self.assertEqual(plan_brief(doc)["issues"][0]["code"], "separate_essential_and_system_outcomes")
        case["level"] = "story"
        self.assertEqual(plan_brief(doc)["stories"][0]["acceptance_trace"][0]["mode"], "manual")
        case["polarity"] = "negative"
        self.assertEqual(plan_brief(doc)["issues"][0]["code"], "review_missing_positive_or_negative_case")

    def test_bad_scope_duplicate_and_invalid_approvals_block(self):
        for field, value in (("files", ["../escape"]), ("files", ["a", "A"]), ("files", [".git/config"]),
                             ("files", ["src/test.py"]), ("id", "REQ-002"), ("checks", [])):
            with self.subTest(field=field):
                doc = example()
                doc["outcomes"][0][field] = value
                with self.assertRaises(ValueError):
                    stage_request(doc, "provision")
        with self.assertRaisesRegex(ValueError, "exact_revision_required"):
            stage_request(example(), "record", backlog="latest")
        with self.assertRaisesRegex(ValueError, "explicit_approval_reference_required"):
            stage_request(example(), "approve-requirement", requirement="REQ-001", requirements="a" * 64, approval="*")

    def test_conflict_waves_capacity_priority_and_cycles(self):
        for key, first, second, expected in (
            ("files_to_modify", ["src/item"], ["src/item/file.py"], "files"),
            ("resources", ["db"], ["DB"], "resources"),
            ("interfaces", ["api"], ["api"], "interfaces"),
            ("worktree", ["alpha"], ["alpha/build"], "worktree")
        ):
            rows = plan_brief(example())["stories"]
            rows[0][key], rows[1][key], rows[0]["priority"] = first, second, "P0"
            waves, conflicts = plan_waves(rows, 2)
            self.assertEqual(waves, [["PRJ-001.2"], ["PRJ-001.1"], ["PRJ-001.3"]])
            self.assertEqual(conflicts[0]["reason"], expected)
        with self.assertRaisesRegex(ValueError, "invalid_planning_capacity"):
            plan_waves(rows, True)
        rows[0]["dependencies"] = [rows[2]["id"]]
        with self.assertRaisesRegex(ValueError, "dependency_cycle"):
            plan_waves(rows, 2)

    def test_readiness_rejects_transitive_self_gate(self):
        from engine.backlog import flatten_items
        from engine.planning import evaluate_definition_of_ready, load_planning_baseline
        baseline = load_planning_baseline(ROOT)
        tid = baseline.milestones["items"][0]["backlog_refs"][0]
        task = next(t for t in flatten_items(baseline.backlog) if t["id"] == tid)
        task["acceptance_graph_v1"] = {"requires": ["evidence:quality"],
            "producers": {"evidence:quality": ["activation:tool"], "activation:tool": ["approval:release"],
                          "approval:release": ["milestone:" + baseline.milestones["items"][0]["id"]]}}
        result = evaluate_definition_of_ready(baseline, tid)
        self.assertFalse(result.dor_passed)
        self.assertIn("activation:tool", next(i.message for i in result.issues if i.code == "acceptance_gate_cycle"))
        task["acceptance_graph_v1"]["producers"] = {}
        self.assertIn("missing_gate_producer", [i.code for i in evaluate_definition_of_ready(baseline, tid).issues])
        self.assertIsNone(structural_issue(gate_graph({"A": {}, "B": {"dependencies": ["C"]}}), "A"))

    def test_refinement_preserves_criteria_and_reports_drift(self):
        from engine.commissioned_inputs import digest
        task = {"id": "TASK-1", "title": "Split work", "status": "proposed",
                "acceptance_criteria": ["one", "two"], "test_refs": ["TEST-001"]}
        doc = {"items": [task, {"id": "TASK-2", "title": "Review", "status": "blocked",
                                "dependencies": [task["id"]]}]}
        allocations = [{"title": "Build", "level": "story", "ordinals": [1], "after": []},
                       {"title": "Review", "level": "integration", "ordinals": [2], "after": [1]}]
        proposal = stage_refinement(task, allocations, digest(task))
        child = proposal["proposed_children"][1]
        self.assertEqual(child["dependencies"], ["TASK-1.1"])
        self.assertEqual(child["inherited_test_obligations"], task["test_refs"])
        self.assertEqual(review_refinement(doc, proposal, digest(doc))["downstream_review"], ["TASK-2"])
        with self.assertRaisesRegex(ValueError, "unallocated_obligations"):
            stage_refinement(task, allocations[:1], digest(task))
        with self.assertRaisesRegex(ValueError, "invalid_or_duplicate_obligation"):
            stage_refinement(task, allocations[:1] * 2, digest(task))
        with self.assertRaisesRegex(ValueError, "backlog_changed"):
            review_refinement(doc, proposal, digest({}))
        with self.assertRaisesRegex(ValueError, "refinement_changed"):
            child["acceptance_criteria"] = []
            review_refinement(doc, proposal, digest(doc))
        allocations[0]["after"] = [2]
        with self.assertRaisesRegex(ValueError, "refinement_dependency_cycle"):
            stage_refinement(task, allocations, digest(task))

    def test_registered_previews_match_approval_choices_without_effects(self):
        from engine.adam_intake import preview_adam_request
        from engine.project_brief import approval_request
        doc = example()
        fields = dict.fromkeys(("requirements", "inventory", "backlog", "package", "decision"), "f" * 64)
        fields.update(approval="review-only", requirement="REQ-001")
        for name in ("approve-requirement", "approve-decision", "record", "progress", "dependencies"):
            with self.subTest(stage=name):
                request = stage_request(doc, name, **fields)
                preview = preview_adam_request(request, repo_root=ROOT)
                self.assertEqual(preview["status"], "preview")
                self.assertTrue(preview["downstream_grants_separate"])
                value = approval_request(doc, request)
                if name in ("progress", "dependencies"):
                    self.assertIsNone(value)
                    continue
                choice = {k: v for k, v in value["resource"].items() if k != "resource"}
                self.assertEqual(value["target_fingerprint"], architecture.digest(choice))
                self.assertEqual(value["source_fingerprint"], fields["requirements"])
                self.assertNotIn("approved_by", value)

    def test_approved_mapping_must_match_the_canonical_requirement(self):
        doc = example()
        req = stage_request(doc, "provision")
        proposal = stage_request(doc, "propose", requirements="2" * 64, inventory="1" * 64)
        decision = {"id": "ADR-001", "proposal": proposal["constraints"]["architecture_request"]["proposal"]}
        for r in req["initial_requirements"]["items"]:
            r.update(status="approved", approval_ref="fixture-decided")
        args = (req["initial_backlog"], decision, req["initial_requirements"])
        package = planning.decomposition(*args)
        self.assertEqual(len(package["subtasks"]), 3)
        req["initial_requirements"]["items"][0]["acceptance_criteria"][0] = "Discard all inventory."
        with self.assertRaisesRegex(ValueError, "delivery_trace_changed"):
            planning.decomposition(*args)

    def test_cli_rejects_stale_preview_and_duplicate_keys(self):
        from contextlib import redirect_stdout
        from io import BytesIO, StringIO, TextIOWrapper
        from engine.project_brief import main

        def invoke(data, *args):
            stream = StringIO()
            with patch("sys.stdin", TextIOWrapper(BytesIO(data))), redirect_stdout(stream):
                rc = main(list(args))
            return rc, json.loads(stream.getvalue())

        data = json.dumps(example()).encode("utf-8")
        self.assertEqual(invoke(b'{"a":1,"a":2}', "plan")[0], 2)
        with patch("engine.adam_intake.submit_adam_request") as run:
            self.assertEqual(invoke(data, "requirements", "--submit", "0" * 64)[0], 2)
            run.assert_not_called()
            digest = invoke(data, "requirements")[1]["preview_sha256"]
            run.return_value = {"status": "needs_confirmation"}
            self.assertEqual(invoke(data, "requirements", "--submit", digest)[0], 0)
            run.assert_called_once_with(stage_request(example(), "requirements"))

    def test_triage_routes_holds_and_continues_other_candidates(self):
        from engine.obligation_graph import triage
        rows = plan_brief(example())["stories"]
        for r in rows:
            r.pop("parent_id")
        ids = [r["id"] for r in rows]
        doc = {"items": rows}
        result = triage(doc, ids)
        self.assertEqual(result["pending"][ids[2]], ids[:2])
        first = result["next_review"]
        self.assertEqual(first["candidate"], ids[1])
        changed = triage(doc, ids, previous=first)
        self.assertEqual(changed["next_review"]["candidate"], ids[0])
        self.assertEqual(changed["referrals"][-1]["reasons"][0]["owner"], "Mary")
        rows[0]["status"] = "blocked"
        rows[1]["files_to_modify"] = ["rig-build/"]
        result = triage(doc, ids, previous=first)
        self.assertTrue(result["all_work_blocked"])
        self.assertFalse(result["dispatch_authorised"])
        self.assertEqual(result["referrals"][0]["reasons"][0]["code"], "retain_manual_or_unknown_hold")
        self.assertEqual(rows[0]["status"], "blocked")
        self.assertNotEqual(result["next_review"]["source_sha256"], first["source_sha256"])

    def test_split_holds_and_cross_milestone_cycles_survive_projection(self):
        from engine.commissioned_inputs import digest
        task = {"id": "READY-1", "title": "Hold", "status": "blocked",
                "acceptance_criteria": ["feature", "approval"], "required_gates": ["manual approval"],
                "readiness_hold": {"reason": "manual"}}
        milestones = [{"id": "M1", "backlog_refs": [], "dependency_closure_refs": ["READY-1"]}]
        doc = {"items": [task]}
        allocations = [{"title": "Build", "level": "story", "ordinals": [1], "after": []},
                       {"title": "Review", "level": "milestone", "ordinals": [2], "after": [1]}]
        proposal = stage_refinement(task, allocations, digest(task))
        decision = review_refinement(doc, proposal, digest(doc), milestones)
        self.assertEqual(decision["coverage"], {"1": "READY-1.1", "2": "READY-1.2"})
        self.assertEqual(decision["milestones_for_review"], ["M1"])
        for child in proposal["proposed_children"]:
            self.assertEqual(child["inherited_hold"], task["readiness_hold"])
            self.assertEqual(child["inherited_mandatory_gates"], task["required_gates"])
        task["acceptance_graph_v1"] = {"requires": ["milestone:M1"], "producers": {}}
        proposal = stage_refinement(task, allocations, digest(task))
        with self.assertRaisesRegex(ValueError, "acceptance_gate_cycle"):
            review_refinement(doc, proposal, digest(doc), milestones)

    def test_trace_preserves_unresolved_mappings_and_external_gates(self):
        from engine.project_brief import trace_results
        doc = example()
        doc["outcomes"][1]["checks"][0].update(mode="external", test="Review the signed receipt")
        plan = plan_brief(doc)
        source = "e" * 64
        report = {"workspace_id": doc["workspace_id"], "brief_sha256": plan["brief_sha256"],
                  "source_fingerprint": {"digest": source}, "executed_tests": [
                      {"id": "tests.test_inventory::test_unique", "outcome": "passed"},
                      {"id": "tests.test_inventory::test_duplicate", "outcome": "failed"},
                      {"id": "tests/other/test_evidence.py::test_missing", "outcome": "passed"},
                      {"id": "tests/test_report.py::test_order", "outcome": "passed"},
                      {"id": "tests.test_report::test_order", "outcome": "passed"},
                      {"id": "tests.test_report::test_unknown", "outcome": "skipped"}]}
        result = trace_results(doc, source, report)
        self.assertEqual(len(result["observed"]), 1)
        self.assertEqual(result["observed"][0]["exact_node"], "tests.test_inventory::test_unique")
        self.assertEqual(result["mandatory_gates"][0]["mode"], "external")
        self.assertEqual([i["reason"] for i in result["unresolved"]],
                         ["failed", "missing", "ambiguous_mapping", "skipped"])
        self.assertEqual(result["status"], "review_required")
        with self.assertRaisesRegex(ValueError, "trace_source_mismatch"):
            trace_results(doc, "0" * 64, report)
