"""Wave 4 coverage through the existing state, workflow and grant mechanisms."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from engine import workflow as runner
from engine.approvals import ApprovalStore
from engine.evidence import source_fingerprint
from engine.grants import (GrantStoreError, LazyGrantStore, envelope_fingerprint,
                           provision_operating_envelope, release_operating_envelope,
                           revoke_operating_envelope)
from engine.permissions import PermissionDecision
from engine.registry import ROOT
from engine.state import CoordinationError, ExecutionStateStore, WorkflowAdmission

SCHEMA = "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"
DATA = {"resource_kind": "filesystem", "reversibility": "reversible"}
OK = {"status": "success", "result": {"valid": True, "issues": [], "error": None}}


def step(name, deps=(), **extra):
    return {"id": name, "depends_on": list(deps), "tool": {"id": "schema.validate", "version": "1.0.0"},
            "input_mapping": {"schema_id": {"literal": SCHEMA}, "data": {"literal": DATA}},
            "output_mapping": {}, **extra}


def flow(*steps, **extra):
    return {"id": "coordination_fixture", "version": "1.0.0", "steps": list(steps), **extra}


class TestCommonWorkflow(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = ExecutionStateStore(self.root / "state.db")

    def run_flow(self, key, workflow, **kwargs):
        return runner.execute_workflow(workflow, permission_check=lambda req: PermissionDecision(True, "allowed"),
            state_store=self.state, idempotency_key=key, max_attempts=2, time_limit_seconds=60, **kwargs)

    def test_duplicate_execution_writer_and_step_contention(self):
        entered, done = Event(), Event()
        seen, results = [], []
        f = flow(step("first"))
        def dispatch(*args, **kwargs):
            seen.append(args)
            entered.set()
            if not done.wait(30):
                raise RuntimeError("fixture timeout")
            return OK
        with patch.object(runner, "dispatch_tool", side_effect=dispatch):
            worker = Thread(target=lambda: results.append(self.run_flow("same", f)))
            worker.start()
            try:
                self.assertTrue(entered.wait(30))
                self.assertEqual(self.run_flow("same", f)["error"]["code"], "runtime_writer_active")
                record = self.state.get_execution_by_key("same")
                with self.assertRaisesRegex(ValueError, "running_step_must_be_interrupted"):
                    self.state.start_step(record.execution_id, "other", idempotent=True)
            finally:
                done.set()
                worker.join(30)
        self.assertEqual(len(seen), 1)
        self.assertEqual(results[0]["status"], "success")

    def test_disjoint_workspace_budget_and_default_exclusive(self):
        a, b, c = (self.root / x for x in ("a", "b", "c"))
        for p in (a, b, c, a / "nested"):
            p.mkdir()
        entered, done = Event(), Event()
        error = []
        def holder():
            try:
                with self.state.execution_writer("a"), self.state.workflow_admission(
                        "a", WorkflowAdmission(str(a), 2), request_fingerprint="a"*64):
                    entered.set()
                    done.wait(30)
            except Exception as exc:
                error.append(exc)
                entered.set()
        worker = Thread(target=holder)
        worker.start()
        try:
            self.assertTrue(entered.wait(30))
            with patch.object(runner, "dispatch_tool", return_value=OK) as dispatch:
                for name, policy in [("overlap", WorkflowAdmission(str(a), 2)),
                                     ("nested", WorkflowAdmission(str(a / "nested"), 2)),
                                     ("default", None)]:
                    self.assertEqual(self.run_flow(name, flow(step("first")), admission=policy)["error"]["code"],
                                     "workspace_writer_active")
                dispatch.assert_not_called()
                # A second disjoint reservation is allowed; each participating limit binds.
                with self.state.execution_writer("b"), self.state.workflow_admission(
                        "b", WorkflowAdmission(str(b), 3), request_fingerprint="b"*64):
                    # Same-thread nesting is reserved for registered substeps, so use a distinct controller.
                    results = []
                    t = Thread(target=lambda: results.append(self.run_flow("c", flow(step("first")),
                        admission=WorkflowAdmission(str(c), 8))))
                    t.start()
                    t.join(30)
                    self.assertEqual(results[0]["error"]["code"], "workflow_concurrency_budget_exhausted")
                self.assertEqual(self.run_flow("b-run", flow(step("first")),
                    admission=WorkflowAdmission(str(b), 2))["status"], "success")
        finally:
            done.set()
            worker.join(30)
        self.assertEqual(error, [])
        self.assertFalse(worker.is_alive())
        # The overlapping request that was denied during the first writer
        # can now dispatch once. A replay must use the stored result.
        with patch.object(runner, "dispatch_tool", return_value=OK) as dispatch:
            for _ in range(2):
                retry = self.run_flow("overlap", flow(step("first")), admission=WorkflowAdmission(str(a), 2))
                self.assertEqual(retry["status"], "success")
            dispatch.assert_called_once()

    def test_crash_reservation_and_non_idempotent_reconciliation(self):
        p = self.root / "scope"
        p.mkdir()
        script = """
import os,sys
from engine.state import ExecutionStateStore,WorkflowAdmission
s=ExecutionStateStore(sys.argv[1])
with s.execution_writer('crashed'), s.workflow_admission('crashed',WorkflowAdmission(sys.argv[2],2),request_fingerprint='a'*64):
    os._exit(17)
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.state.database), str(p)],
                                cwd=ROOT, timeout=30, check=False)
        self.assertEqual(result.returncode, 17)
        with self.state.execution_writer("other"):
            with self.assertRaisesRegex(CoordinationError, "workspace_writer_active"):
                with self.state.workflow_admission("other", WorkflowAdmission(str(p), 2), request_fingerprint="b"*64):
                    self.fail("stale reservation stolen")
        with self.state.execution_writer("crashed"):
            with self.assertRaisesRegex(CoordinationError, "admission_identity_changed"):
                with self.state.workflow_admission("crashed", WorkflowAdmission(str(p), 2), request_fingerprint="b"*64):
                    self.fail("changed identity")
            with self.state.workflow_admission("crashed", WorkflowAdmission(str(p), 2), request_fingerprint="a"*64):
                pass
        f = flow(step("effect", tool={"id": "filesystem.atomic_write", "version": "1.0.0"}))
        pins = runner._registry_pins(runner.validate_workflow(f), ROOT)
        record = self.state.begin_execution("effect", {"workflow": f}, pins)
        self.state.start_step(record.execution_id, "effect", idempotent=False)
        with patch.object(runner, "dispatch_tool") as dispatch:
            self.assertEqual(self.run_flow("effect", f)["error"]["code"], "reconciliation_required")
            dispatch.assert_not_called()
        self.assertEqual(self.state.get_execution(record.execution_id).status, "reconciliation_required")

    def test_typed_predicates_and_transitive_skip(self):
        f = flow(step("first", output_mapping={"valid": ["valid"]}),
                 step("conditional", ["first"], predicate={"from_step": "first", "path": ["valid"], "equals": 1},
                      on_predicate_false="skip"), step("child", ["conditional"]),
                 step("not_equal", ["first"], predicate={"from_step": "first", "path": ["valid"], "not_equals": False}))
        ambiguous = deepcopy(f)
        ambiguous["steps"][1]["predicate"]["not_equals"] = 0
        self.assertEqual(runner.validate_workflow(ambiguous).status, "rejected")
        unknown = deepcopy(f)
        unknown["steps"][1]["predicate"]["path"] = ["missing"]
        self.assertEqual(runner.validate_workflow(unknown).error["code"], "invalid_predicate_mapping")
        with patch.object(runner, "dispatch_tool", return_value=OK) as dispatch:
            result = self.run_flow("conditional", f)
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["outputs"]["conditional"]["reason"], "predicate_not_met")
            self.assertEqual(result["outputs"]["child"]["reason"], "dependency_skipped")
            self.assertEqual(dispatch.call_count, 2)
            self.assertEqual(self.run_flow("conditional", f)["outputs"], result["outputs"])
            self.assertEqual(dispatch.call_count, 2)

    def test_independent_pure_branch_does_not_accept_failed_work(self):
        f = flow(step("bad"), step("dependent", ["bad"]), step("good"),
                 failure_policy="continue_independent")
        failed = {"status": "success", "result": {"valid": False}}
        with patch.object(runner, "dispatch_tool", side_effect=[failed, OK]) as dispatch:
            result = self.run_flow("independent", f)
            self.assertEqual(result["error"]["code"], "independent_work_incomplete")
            self.assertEqual(result["outputs"]["dependent"]["reason"], "dependency_failed")
            self.assertEqual(result["error"]["failed_steps"], {"bad": "failed"})
            self.assertIn("good", result["completed_steps"])
            self.assertEqual(self.run_flow("independent", f)["status"], "blocked")
            self.assertEqual(dispatch.call_count, 2)
        f.pop("failure_policy")
        with patch.object(runner, "dispatch_tool", return_value=failed) as dispatch:
            self.assertEqual(self.run_flow("fail-fast", f)["status"], "failed")
            self.assertEqual(dispatch.call_count, 1)
        f = flow(step("effect", tool={"id": "filesystem.atomic_write", "version": "1.0.0"}),
                 step("other"), failure_policy="continue_independent")
        with patch.object(runner, "dispatch_tool", return_value={"status": "failed", "error": {"code": "fixture"}}) as dispatch:
            self.assertNotEqual(self.run_flow("effect-fail", f)["status"], "success")
            self.assertEqual(dispatch.call_count, 1)

    def test_registered_common_skill_owner_pins_and_nested_admission(self):
        common = step("validate", skill={"id": "common.validate_contract", "version": "1.0.0"}, agent_id="intake")
        common.pop("tool")
        f = flow(common)
        self.assertEqual(runner.validate_workflow(f).status, "ready")
        missing = deepcopy(f)
        missing["steps"][0].pop("agent_id")
        self.assertEqual(runner.validate_workflow(missing).status, "blocked")
        workspace = self.root / "workspace"
        workspace.mkdir()
        policy = WorkflowAdmission(str(workspace), 2)
        result = self.run_flow("nested-skill", f, admission=policy)
        self.assertEqual(result["status"], "success", result)
        child = self.state.get_execution_by_key("nested-skill:skill:validate")
        self.assertEqual(child.task["runtime_skill_owner"], "intake")
        self.assertIn("runtime_skill_sha256", child.task)
        self.assertEqual(child.task["runtime_concurrency"]["workspace_root"], str(workspace))
        self.assertEqual(self.run_flow("nested-skill", f, admission=policy)["status"], "success")
        actor = json.loads((ROOT / "agents/intake.json").read_text())
        actor["name"] = "Impersonation"
        denied = runner.execute_registered_skill(actor, "common.validate_contract", {"schema_id": SCHEMA, "data": DATA},
            workflow_id="fixture", permission_check=None, state_store=self.state, idempotency_key="fake",
            max_attempts=1, time_limit_seconds=30)
        self.assertEqual(denied["error"]["code"], "registered_agent_or_skill_changed")
        actor = json.loads((ROOT / "agents/intake.json").read_text())
        def wrong(req): return PermissionDecision(True, "allowed")
        wrong._rig_principal = "delivery"
        denied = runner.execute_registered_skill(actor, "common.validate_contract", {"schema_id": SCHEMA, "data": DATA},
            workflow_id="fixture", permission_check=wrong, state_store=self.state, idempotency_key="wrong",
            max_attempts=1, time_limit_seconds=30)
        self.assertEqual(denied["error"]["code"], "skill_principal_mismatch")

    def grant_fixture(self):
        path = self.root / "protected/permissions/runtime-grants.json"
        path.parent.mkdir(parents=True)
        mocked = patch("engine.grants.runtime_grant_path", return_value=path)
        mocked.start()
        self.addCleanup(mocked.stop)
        store = ApprovalStore(self.root / "protected/approvals.db")
        scope = {"resource":"filesystem", "path":str(ROOT / "contracts")}
        env = {"session_id":"fixture", "workspace_id":"rig-build", "approval_mode":"envelope",
               "source_fingerprint":source_fingerprint(ROOT)["digest"], "target_fingerprint":"b"*64,
               "expires_at":"2099-01-01T00:00:00Z", "workspace_root":str(self.root),
               "worktree_root":str(self.root / "candidates"), "task_allowlist":["RIG-0005.28"],
               "milestone_allowlist":["MS-0.2"], "limits":{"max_stories":1,"max_duration_seconds":60,
                   "max_provider_invocations":0,"max_input_tokens":0,"max_output_tokens":0,
                   "paid_api_fallback":False,"max_retries":0}, "capabilities":[
                   {"principal":"delivery","workflow":"fixture","permission":"filesystem.read",
                    "scope":scope,"effect":"allow","approval_ref":"owner"},
                   {"principal":"delivery","workflow":"fixture","permission":"filesystem.write",
                    "scope":scope,"effect":"deny","approval_ref":"owner"}], "stop_conditions":["expiry"]}
        def approve(e, ref, revoke=False):
            fp = envelope_fingerprint(e)
            resource = ({"resource":"runtime_grant_revocation","envelope_digest":fp,"path":str(path)} if revoke else
                        {"resource":"runtime_grants","session_id":e["session_id"],"path":str(path)})
            self.assertEqual(store.record({"approval_kind":"permission_grant","approval_ref":ref,"fingerprint":fp,
                "source_fingerprint":e["source_fingerprint"],"target_fingerprint":e["target_fingerprint"],
                "principal":"operator_runtime","action":"filesystem.write","resource":resource,"approved_by":"fixture-owner",
                "rationale":"Exact envelope fixture", "created_at":"2020-01-01T00:00:00Z",
                "expires_at":"2099-02-01T00:00:00Z"}).status, "stored")
        def matches(lazy, permission):
            return lazy.grant_sets_for(principal="delivery",workflow="fixture",workspace="rig-build",
                permission=permission,scope=scope)["agent"]
        return path, store, env, approve, matches

    def test_permanent_revocation_prevents_cached_authority_resurrection(self):
        path, store, env, approve, matches = self.grant_fixture()
        approve(env, "install")
        receipt = provision_operating_envelope(env, approval_ref="install", approval_store=store)
        lazy = LazyGrantStore(ROOT)
        self.assertEqual(len(matches(lazy, "filesystem.read")), 1)
        original = path.read_bytes()
        # Ordinary session cleanup is intentionally resumable.
        release_operating_envelope(receipt["envelope_fingerprint"], receipt["grant_ids"])
        self.assertEqual(matches(lazy, "filesystem.read"), [])
        provision_operating_envelope(env, approval_ref="install", approval_store=store)
        self.assertEqual(len(matches(lazy, "filesystem.read")), 1)
        with self.assertRaises(GrantStoreError):
            revoke_operating_envelope(receipt["envelope_fingerprint"], approval_ref="install", approval_store=store)
        approve(env, "revoke", revoke=True)
        self.assertEqual(revoke_operating_envelope(receipt["envelope_fingerprint"],
            approval_ref="revoke", approval_store=store)["status"], "revoked")
        self.assertEqual(matches(lazy, "filesystem.read"), [])
        self.assertEqual(matches(lazy, "filesystem.write")[0]["effect"], "deny")
        path.write_bytes(original)
        self.assertEqual(matches(lazy, "filesystem.read"), [])
        with self.assertRaisesRegex(GrantStoreError, "operating_envelope_revoked"):
            provision_operating_envelope(env, approval_ref="install", approval_store=store)

    def test_renewal_requires_fresh_exact_approval_without_scope_expansion(self):
        path, store, env, approve, matches = self.grant_fixture()
        approve(env, "install")
        provision_operating_envelope(env, approval_ref="install", approval_store=store)
        approve(env, "duplicate")
        with self.assertRaisesRegex(GrantStoreError, "operating_envelope_receipt_conflict"):
            provision_operating_envelope(env, approval_ref="duplicate", approval_store=store)
        extended = deepcopy(env)
        extended["expires_at"] = "2099-01-02T00:00:00Z"
        with self.assertRaises(GrantStoreError):
            provision_operating_envelope(extended, approval_ref="install", approval_store=store)
        changed = deepcopy(extended)
        changed["capabilities"][0]["scope"]["path"] = str(self.root)
        approve(extended, "renewed")
        with self.assertRaises(GrantStoreError):
            provision_operating_envelope(changed, approval_ref="renewed", approval_store=store)
        approve(env, "revoke", revoke=True)
        revoke_operating_envelope(envelope_fingerprint(env), approval_ref="revoke", approval_store=store)
        provision_operating_envelope(extended, approval_ref="renewed", approval_store=store)
        matches_now = matches(LazyGrantStore(ROOT), "filesystem.read")
        self.assertEqual(len(matches_now), 1)
        self.assertIn(envelope_fingerprint(extended), matches_now[0]["grant_id"])
