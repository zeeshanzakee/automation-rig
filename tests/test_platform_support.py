from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import platform
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import venv

from fastapi.testclient import TestClient

from engine import platform_support as ps
from engine.monitor import create_app
from engine.preflight import resolve_interpreter
from engine.runtime_paths import candidate_state_root, candidate_state_database, shared_state_database, shared_state_root
from engine.state import ExecutionStateStore, CoordinationError
from engine.registry import validate_registry


class TestPlatformSupport(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "repo"
        self.root.mkdir()
        self.state = self.root.parent / "state"
        self.env = patch.dict(os.environ, {"AUTOMATION_RIG_STATE_DIR": str(self.state)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_state_root_and_candidate_namespace(self):
        self.assertEqual(shared_state_root(self.root), self.state)
        self.assertTrue(candidate_state_database(self.root, "RIG-A").is_relative_to(self.state / "candidates"))
        with patch.dict(os.environ, {"AUTOMATION_RIG_STATE_DIR": "", "XDG_STATE_HOME": "",
                                     "LOCALAPPDATA": str(self.root.parent / "local")}):
            with patch.object(__import__("engine.runtime_paths", fromlist=["is_windows"]), "is_windows", return_value=True):
                self.assertEqual(shared_state_root(self.root), self.root.parent / "local" / "automation-rig")
                self.assertNotEqual(candidate_state_root(self.root,"Case"), candidate_state_root(self.root,"case"))
        for name in ("CON", "NUL.txt", "LPT1", "bad.", "../outside"):
            with self.assertRaisesRegex(ValueError,"candidate_id_invalid"):
                candidate_state_root(self.root,name)
        with patch.dict(os.environ, {"AUTOMATION_RIG_STATE_DIR": str(self.root/"inside")}):
            with self.assertRaisesRegex(ValueError,"shared_state_must_be_outside_worktree"):
                shared_state_root(self.root)

    def test_existing_interpreter_resolution(self):
        current=resolve_interpreter(self.root)
        self.assertEqual(current.source,"current_interpreter")
        self.assertEqual(current.canonical_path,Path(sys.executable).resolve())
        environment=self.root/".venv"
        venv.EnvBuilder(with_pip=False,symlinks=False).create(environment)
        resolution=resolve_interpreter(self.root)
        expected=environment/("Scripts/python.exe" if os.name=="nt" else "bin/python")
        self.assertEqual(resolution.path,expected)
        self.assertEqual(resolution.source,"workspace_venv")
        self.assertTrue(expected.is_file())

    def test_unsupported_platform_authority_and_effects_fail_closed(self):
        from engine import backlog, events, evidence, foundation, grants, permissions, process
        from engine.git_source_identity import read_owner_plan
        from engine.operator_session import run_session
        from engine.proposal_retention import private_state_database
        from tools.ai.execute_coding_task import run as code
        from tools.testing.run import run as test
        from tools.environment.provision_interpreter import run as provision_interpreter
        db=shared_state_database(self.root)
        state=ExecutionStateStore(db)
        with patch.object(ps,"native_effects_supported",return_value=False), patch("subprocess.Popen") as spawn:
            with self.assertRaisesRegex(CoordinationError,"platform_native_effects_unavailable"):
                with state.execution_writer("test"):self.fail("writer acquired")
            with self.assertRaisesRegex(ps.NativePlatformUnavailable,"platform_native_effects_unavailable"):
                with backlog._backlog_lock(self.root/"lock"):self.fail("lock acquired")
            with self.assertRaisesRegex(evidence.FingerprintError,"platform_native_effects_unavailable"):
                evidence.source_fingerprint(self.root)
            with self.assertRaises(ps.NativePlatformUnavailable):read_owner_plan(self.root/"plan",self.root)
            with self.assertRaises(ps.NativePlatformUnavailable):foundation.provision("demo","Demo",self.root)
            with closing(sqlite3.connect(db)) as connection:
                with self.assertRaises(ps.NativePlatformUnavailable):
                    events.publish_pending(connection,self.root/"new-ledger/events.jsonl")
            with self.assertRaises(grants.GrantStoreError):
                grants.provision_operating_envelope({},approval_ref="",approval_store=None,repo_root=self.root)
            self.assertFalse(permissions.check_filesystem_scope(self.root,workspace_root=self.root,grant_root=self.root,operation="filesystem.read").allowed)
            self.assertEqual(process.run_process({},policy=None).reason_code,"platform_native_effects_unavailable")
            self.assertEqual(code({}, {})["error_code"],"platform_native_effects_unavailable")
            self.assertEqual(test({}, {})["reason_code"],"platform_native_effects_unavailable")
            self.assertEqual(provision_interpreter({}, {})["reason_code"],"platform_native_effects_unavailable")
            self.assertEqual(run_session({},self.root,approval_ref="")["reason_code"],"platform_native_effects_unavailable")
            self.assertFalse(private_state_database(db))
            spawn.assert_not_called()
        self.assertFalse((self.root/"lock").exists())
        self.assertFalse((self.root/"projects").exists())
        self.assertFalse((self.root/"new-ledger").exists())
        self.assertEqual(list(db.parent.glob("*.lock")),[])

    def test_portable_services_and_registry(self):
        repo=Path(__file__).resolve().parents[1]
        self.assertEqual(validate_registry(repo),[])
        db=shared_state_database(self.root)
        state=ExecutionStateStore(db)
        record=state.begin_execution("fixture",{"task_id":"task"},{})
        self.assertEqual(ExecutionStateStore(db).get_execution(record.execution_id).status,"pending")
        client=TestClient(create_app(self.root))
        self.assertEqual(client.get("/api/snapshot").status_code,200)
        self.assertEqual(client.get("/api/observability").json()["execution_counts"]["pending"],1)
        self.assertEqual(TestClient(create_app(self.root,scope="rig-build")).get("/api/observability").status_code,404)

    def test_windows_junction_path_guard(self):
        authority=shared_state_database(self.root)
        authority.parent.mkdir(parents=True)
        authority.write_bytes(b"untouched")
        candidate=candidate_state_database(self.root,"fixture")
        candidate.parent.mkdir(parents=True)
        link=candidate.parent/"linked"
        if os.name=="nt":
            # A real NTFS directory junction (does not require symlink privilege).
            subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(link),str(authority.parent)],
                           check=True,capture_output=True)
        else:
            link.symlink_to(authority.parent,target_is_directory=True)
        try:
            self.assertTrue(ps.is_link_or_reparse(link))
            from engine.runtime_paths import _state_path
            with self.assertRaisesRegex(ValueError,"state_namespace_symlink"):
                _state_path(candidate.parent,"linked","rig.db")
        finally:
            if os.name=="nt":os.rmdir(link)
            else:link.unlink()
        self.assertEqual(authority.read_bytes(),b"untouched")

    def test_platform_capability_report(self):
        view=ps.platform_status()
        self.assertEqual(view["platform"],platform.system())
        self.assertEqual(view["full_windows_regression"],"pending")
        if os.name=="nt":
            self.assertEqual(view["native_effects"],"blocked_unverified_backend")
            self.assertEqual(view["candidate_isolation"],"unverified_backend")
        client=TestClient(create_app(self.root))
        self.assertEqual(client.get("/api/platform").json(),view)
        self.assertEqual(TestClient(create_app(self.root,scope="rig-build")).get("/api/platform").status_code,404)
