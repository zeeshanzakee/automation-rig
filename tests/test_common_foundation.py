"""Wave 1 focused acceptance tests: compatible with unittest and pytest."""
import json
import os
from pathlib import Path
import tempfile
import shutil
from unittest.mock import patch
import unittest

from engine.dispatch import dispatch_tool
from engine.permissions import PermissionDecision
from engine.registry import ROOT, validate_registry
from engine.workflow import resolve_agent_skill_subset, execute_registered_skill
from engine.state import ExecutionStateStore
from tools.filesystem import common as fs


def call(tool, payload, check=None):
    return dispatch_tool({"tool_id": tool, "version": "1.0.0", "payload": payload},
                         permission_check=check)


def allow(request):
    return PermissionDecision(True, "allowed")


class TestCommonFoundation(unittest.TestCase):
    def test_core_primitives(self):
        a = call("core.hash", {"value": {"b": 2, "a": 1}})
        b = call("core.hash", {"value": {"a": 1, "b": 2}})
        self.assertEqual(a["result"], b["result"])
        self.assertEqual(a["status"], "success")
        for tool, payload, expected in [
            ("core.compare", {"left": True, "right": 1}, {"equal": False}),
            ("core.deduplicate", {"values": [True, 1, True, {"x": 2}, {"x": 2}]}, {"removed": 2}),
            ("core.generate_id", {"namespace": "fixture", "value": {"a": 1}}, {}),
            ("core.timestamp", {"value": "2026-01-01T10:00:00+10:00"}, {"timestamp": "2026-01-01T00:00:00Z"}),
            ("core.merge", {"left": {"a": 1}, "right": {"b": 2}}, {"value": {"a": 1, "b": 2}}),
            ("core.evaluate_rules", {"data": {"a": 1}, "rules": [{"id": "a", "path": ["a"], "operator": "equals", "value": 1}]}, {"valid": True}),
        ]:
            # Keep one pytest/JUnit testcase per collected test method.
            result = call(tool, payload)
            self.assertEqual(result["status"], "success", result)
            self.assertEqual(result["result"]["status"], "ok")
            for key, value in expected.items():
                self.assertEqual(result["result"][key], value)
            self.assertEqual(call(tool, payload)["result"], result["result"])
        self.assertEqual(call("core.merge", {"left": {"a": 1}, "right": {"a": 2}})["result"]["reason"], "merge_conflict")
        invalid = call("core.evaluate_rules", {"data": {}, "rules": [{"id": "x", "path": ["x"], "operator": "exec"}]})
        self.assertEqual(invalid["error"]["code"], "invalid_input")
        self.assertEqual(call("core.timestamp", {"value": "2026-01-01T12:00:00"})["result"]["reason"], "timezone_required")

    def test_exact_reference_resolution(self):
        payload = {"references": ["b", "a", "missing", "b"], "catalogue": [
            {"id": "a", "value": {"ref": "exact"}}, {"id": "b", "value": 1}, {"id": "b", "value": 2}]}
        for tool in ("core.resolve_references", "schema.validate_references"):
            result = call(tool, payload)["result"]
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["resolved"], [{"id": "a", "value": {"ref": "exact"}}])
            self.assertEqual(result["missing"], ["missing"])
            self.assertEqual(result["ambiguous"], ["b"])
        valid = call("schema.validate_references", {"references": ["a"], "catalogue": payload["catalogue"][:1]})
        self.assertTrue(valid["result"]["valid"])

    def test_trusted_schema_lookup(self):
        target = "https://automation-rig.local/contracts/tool-manifest.v1.schema.json"
        self.assertEqual(call("schema.load", {"schema_id": target})["error"]["code"], "permission_unavailable")
        result = call("schema.load", {"schema_id": target}, allow)
        self.assertEqual(result["result"]["schema_id"], target)
        self.assertEqual(call("schema.load", {"schema_id": "file:///etc/passwd"}, allow)["result"]["reason"], "unknown_schema")

    def test_scoped_filesystem_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "artefacts").mkdir()
            path = root / "artefacts/data.json"
            spec = {"workspace_root": str(root), "path": "artefacts/data.json"}
            create = {**spec, "data": {"value": 7}, "expected_sha256": None}
            checks = []
            def permission(request):
                checks.append((request["permission"], request["scope"]["path"]))
                return allow(request)
            self.assertEqual(call("filesystem.atomic_write", create)["status"], "denied")
            self.assertFalse(path.exists())
            written = call("filesystem.atomic_write", create, permission)["result"]
            self.assertEqual(written["status"], "ok", written)
            self.assertEqual(set(checks), {(p, str(path)) for p in ("filesystem.read", "filesystem.write", "filesystem.create")})
            read = call("filesystem.read", spec, allow)["result"]
            self.assertEqual(read["sha256"], written["sha256"])
            self.assertEqual(json.loads(read["text"]), {"value": 7})
            self.assertEqual(call("filesystem.metadata", spec, allow)["result"]["bytes"], len(path.read_bytes()))
            listing = call("filesystem.discover", {**spec, "path": "artefacts"}, allow)["result"]
            self.assertEqual(listing["entries"], [{"name": "data.json", "kind": "file"}])
            conflict = call("filesystem.atomic_write", {**create, "data": {"value": 8}}, allow)
            self.assertEqual(conflict["result"]["reason"], "preimage_conflict")
            unchanged = call("filesystem.atomic_write", {**create, "expected_sha256": written["sha256"]}, allow)
            self.assertFalse(unchanged["result"]["changed"])
            updated = call("filesystem.atomic_write", {**create, "data": {"value": 9}, "expected_sha256": written["sha256"]}, allow)
            self.assertTrue(updated["result"]["changed"])
            self.assertEqual(json.loads(path.read_bytes()), {"value": 9})
            self.assertFalse(list((root / "artefacts").glob(".*")))

    def test_filesystem_denials_and_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "artefacts").mkdir()
            secret = root / "artefacts/.env"
            secret.write_text("test-private", encoding="utf-8")
            path = root / "artefacts/data.json"
            spec = {"workspace_root": str(root), "path": "artefacts/data.json"}
            for name in ("../outside", "/etc/passwd", "artefacts/.env", "artefacts/../backlog.json", "artefacts/" + chr(92) + "x"):
                result = call("filesystem.read", {**spec, "path": name}, allow)
                self.assertEqual(result["status"], "denied", name)
            if hasattr(os, "symlink"):
                try:
                    path.symlink_to(secret)
                except OSError:
                    pass
                else:
                    self.assertEqual(call("filesystem.read", spec, allow)["status"], "denied")
                    path.unlink()
            for name in ("backlog.json", "governance/constitution.md", "artefacts/.rig-write-lock.rig-write-lock"):
                result = call("filesystem.atomic_write", {**spec, "path": name, "data": {}, "expected_sha256": None}, allow)
                self.assertEqual(result["status"], "denied", name)
            self.assertEqual(fs.read(spec, {})["status"], "rejected")
            count = 0
            def revoked(request):
                nonlocal count
                count += 1
                return allow(request) if count <= 6 else PermissionDecision(False, "grant_expired")
            result = call("filesystem.atomic_write", {**spec, "data": {"a": 1}, "expected_sha256": None}, revoked)
            self.assertEqual(result["result"]["status"], "rejected")
            self.assertFalse(path.exists())
            self.assertEqual([p.name for p in (root/"artefacts").iterdir()], [".env"])

    def test_shared_skills_registered_without_grant_expansion(self):
        self.assertEqual(validate_registry(ROOT), [])
        shared = {"common.read_artefact", "common.compare_artefacts", "common.persist_artefact", "common.validate_contract"}
        for path in (ROOT / "agents").glob("*.json"):
            agent = json.loads(path.read_text())
            self.assertTrue(shared <= set(agent["skills"]))
            self.assertNotIn("common.persist_artefact", agent.get("active_skills", []))
            if agent["status"] == "active":
                self.assertEqual(resolve_agent_skill_subset(agent).status, "resolved")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            agent = json.loads((ROOT / "agents/delivery.json").read_text())
            result = execute_registered_skill(agent, "common.compare_artefacts",
                {"left": {"x": 1}, "right": {"x": 1}}, workflow_id="wave1-fixture",
                permission_check=None, state_store=ExecutionStateStore(root/"state.sqlite"),
                idempotency_key="compare-wave1-fixture", max_attempts=1, time_limit_seconds=15)
            self.assertEqual(result["status"], "success", result)
            self.assertEqual(result["trace"]["ai_invocations"], 0)

    def test_validated_persist_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/"artefacts").mkdir()
            # Exercise a registered write skill in a separate trusted fixture
            # registry, not an impersonated role or a production activation.
            trusted = root / "fixture-source"
            for name in ("contracts", "tools", "config", "agents", "skills", "workflows", "rig-build", "governance", "engine"):
                shutil.copytree(ROOT/name, trusted/name, ignore=shutil.ignore_patterns("__pycache__", ".rig"))
            agent_path = trusted / "agents/development.json"
            agent = json.loads(agent_path.read_text())
            agent["active_skills"].append("common.persist_artefact")
            agent_path.write_text(json.dumps(agent))
            spec={"workspace_root":str(root),"path":"artefacts/test.json","expected_sha256":None,
                  "schema_id":"https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"}
            def execute(value, key):
                with patch("engine.workflow.ROOT", trusted), patch("engine.dispatch.ROOT", trusted):
                    return execute_registered_skill(agent, "common.persist_artefact", {**spec,"data":value},
                        workflow_id="wave1-persist-fixture", permission_check=allow,
                        state_store=ExecutionStateStore(root/"state.sqlite"), idempotency_key=key,
                        max_attempts=1,time_limit_seconds=30, repo_root=trusted)
            invalid=execute({"unexpected":True},"invalid")
            self.assertNotEqual(invalid["status"],"success",invalid)
            self.assertFalse((root/"artefacts/test.json").exists())
            valid=execute({"resource_kind":"filesystem","reversibility":"reversible"},"valid")
            self.assertEqual(valid["status"],"success",valid)
            self.assertTrue((root/"artefacts/test.json").exists())


if __name__ == "__main__":
    unittest.main()
