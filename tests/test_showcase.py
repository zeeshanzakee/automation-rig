import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine.ci_resources import choose_workers,GIB
from engine.ci_parallel import make_plan,progress_snapshot
from engine.showcase import SCENARIOS,selection
from engine.commissioning_status import project
from engine.ci_insights import inspect,history,record
from engine.registry import ROOT

class TestPatch3Portable(unittest.TestCase):
    def test_resource_aware_worker_caps(self):
        for cpu,memory,cap,expected in [(8,16*GIB,5,5),(4,8*GIB,5,4),(8,4*GIB,5,2),(2,16*GIB,5,2),(8,None,5,1),(8,16*GIB,3,3)]:
            self.assertEqual(choose_workers({"logical_cpu_capacity":cpu,"memory_available_bytes":memory},cap),expected)
        with self.assertRaises(ValueError):choose_workers({},6)

    def test_five_worker_plan_exact_collected_modules(self):
        nodes=[f"tests/test_{i}.py::test_case" for i in range(10)]
        plan=make_plan(nodes,5)
        self.assertEqual(len(plan),5)
        self.assertEqual(sum(len(s["expected"]) for s in plan),10)
        self.assertEqual(len({n for s in plan for n in s["expected"]}),10)
        with self.assertRaises(ValueError):make_plan(nodes,6)

    def test_progress_unknown_or_measured_not_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=make_plan(["tests/test_a.py::test_one"],1)
            self.assertIsNone(progress_snapshot(root,plan)[0]["finished"])
            a=root/"shard-0"/"attempt-a";a.mkdir(parents=True)
            p=a/"progress.json";p.write_text(json.dumps({"collected":1,"finished":1,"failed_cases":1}))
            self.assertEqual(progress_snapshot(root,plan)[0]["failed_cases"],1)
            p.write_text(json.dumps({"collected":1,"finished":2,"failed_cases":0}))
            self.assertIsNone(progress_snapshot(root,plan)[0]["finished"])

    def test_six_demo_allowlist_and_portable_subset(self):
        self.assertEqual(set(SCENARIOS),set("ABCDEF"))
        portable=selection(list(SCENARIOS),True)
        self.assertEqual(len(portable),len(set(portable)))
        self.assertTrue(all("Native" not in n for n in portable))
        for ids in ([],["A","A"],["../private"],["all","A"]):
            with self.assertRaises(ValueError):selection(ids,True)
        with patch("engine.showcase.platform.system",return_value="Windows"):
            with self.assertRaises(ValueError):selection(["D"],False)

    def test_registry_and_native_acceptance_distinct(self):
        r=project(ROOT)
        self.assertEqual(r["status"],"available")
        self.assertEqual(len(r["roles"]),10)
        self.assertTrue(all(x["runtime_authorisation"]=="not evaluated" for x in r["roles"]))
        self.assertTrue(all(x["native_acceptance"]!="canonical verified" for x in r["roles"]))
        self.assertIn("RIG-0020.6",{x["id"] for x in r["obligations"]})

    def test_retained_ci_reused_report_not_fresh_performance(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp).resolve()
            xml='<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.test_a" name="test_one" time="2.5"/></testsuite>'
            for n in ("regression.xml","smoke.xml"):(folder/n).write_text(xml)
            sha=hashlib.sha256(xml.encode()).hexdigest()
            report={"sha256":sha,"count":1}
            proof={"mode":"reused","lane":"ubuntu-latest","event":"push","run_id":10,"run_attempt":1,"source_sha":"a"*40,"tree_sha":"b"*40,"environment":"c"*64,"repository":"fixture","parents":["d"*40,"e"*40],"report":report,"smoke":report}
            proof["inherited_from"]={k:proof[k] for k in ("tree_sha","environment","lane","repository","parents","report")}
            (folder/"ci-evidence.json").write_text(json.dumps(proof))
            row=inspect(folder)
            self.assertIsNone(row["performance"])
            self.assertEqual(row["slow_tests"][0]["seconds"],2.5)
            # Exercise the real shared-state resolver. Mac tempfile paths can
            # contain /var -> /private/var; mocking a noncanonical state root
            # violates the resolver contract and causes the history read to
            # correctly fail closed once the observation directory exists.
            state=folder/"private"
            if os.name!="nt":
                actual=folder/"actual";actual.mkdir()
                alias=folder/"alias";alias.symlink_to(actual,target_is_directory=True)
                state=alias/"private"
            with patch.dict(os.environ,{"AUTOMATION_RIG_STATE_DIR":str(state)}):
                from engine.runtime_paths import shared_state_root
                self.assertEqual(shared_state_root(ROOT),state.resolve())
                self.assertEqual(history(ROOT)["status"],"not_imported")
                record(ROOT,folder)
                current=history(ROOT)
                self.assertEqual(current["status"],"available",current)
                self.assertEqual(current["runs"][0]["id"],row["id"])
                self.assertEqual(record(ROOT,folder)["id"],row["id"])
                if os.name!="nt":
                    # A link beneath the canonical root is NOT equivalent
                    # to an OS-level alias on the configured state root.
                    observed=shared_state_root(ROOT)/"ci-observations"
                    saved=observed.with_name("retained-observations")
                    observed.rename(saved)
                    observed.symlink_to(saved,target_is_directory=True)
                    self.assertEqual(history(ROOT)["status"],"unavailable")
                    with self.assertRaises(ValueError):record(ROOT,folder)
            (folder/"regression.xml").write_text(xml+" ")
            with self.assertRaises(ValueError):inspect(folder)

    def test_central_only_commissioning_and_ci(self):
        from engine.delivery_intelligence import project as di
        c=di(ROOT,None)
        self.assertIn("ci_observations",c);self.assertIn("commissioning",c)
        w=di(ROOT,"rig-build")
        self.assertNotIn("ci_observations",w);self.assertNotIn("commissioning",w)

    def test_showcase_rejects_existing_or_internal_workdir(self):
        from engine.showcase import run
        with self.assertRaises(ValueError):run(ROOT,["A"],ROOT/"demo-output",portable=True)

    def test_demo_live_input_is_preview_only(self):
        from engine.adam_intake import preview_adam_request
        value=json.loads((ROOT/"templates/showcase/csv-new-project.json").read_text())
        with patch("engine.adam_intake.native_effects_supported",return_value=True):
            r=preview_adam_request(value,repo_root=ROOT)
            self.assertEqual(r["status"],"preview")
