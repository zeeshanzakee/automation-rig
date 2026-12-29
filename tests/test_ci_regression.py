import tempfile
from pathlib import Path
import unittest
from engine.ci_regression import compatible,report

class TestCIRegression(unittest.TestCase):
    def test_strict_report_and_duplicate_rejection(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"report.xml"
            p.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="A" name="x"/></testsuite>')
            self.assertEqual(report(p,1)["count"],1)
            with self.assertRaises(ValueError):report(p,2)
            p.write_text('<testsuite tests="2"><testcase classname="A" name="x"/><testcase classname="A" name="x"/></testsuite>')
            with self.assertRaises(ValueError):report(p,1)

    def test_subtest_count_drift_and_skips_still_block(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"report.xml"
            for counts in ('tests="15" skipped="0"', 'tests="1" skipped="1"'):
                path.write_text(f'<testsuite {counts}><testcase classname="A" name="x"/></testsuite>')
                with self.assertRaisesRegex(ValueError,"nonpassing or incomplete suite"):
                    report(path,1)

    def test_exact_tree_environment_and_merge_parent_reuse(self):
        current={"event":"push","source_sha":"merge","tree_sha":"same","parents":["base","head"],"environment":"env","lane":"macos-latest","repository":"owner/repo"}
        old={**current,"source_sha":"synthetic","event":"pull_request","mode":"full","run_id":1,"run_attempt":2}
        run={"id":1,"run_attempt":2,"head_sha":"head"}
        pr={"head":{"sha":"head"},"merge_commit_sha":"merge"}
        remote={"sha":"synthetic","tree":{"sha":"same"},"parents":[{"sha":"base"},{"sha":"head"}]}
        self.assertTrue(compatible(old,current,run,pr,remote))
        for key in ("tree_sha","environment","lane","repository","parents","source_sha"):
            self.assertFalse(compatible(old,{**current,key:"changed"},run,pr,remote),key)
        self.assertFalse(compatible(old,current,{**run,"run_attempt":3},pr,remote))
        self.assertFalse(compatible(old,current,run,pr,{**remote,"sha":"other"}))
        from unittest.mock import patch
        from engine import ci_regression as ci
        # Self-hosted or unknown runners never qualify for report reuse,
        # including when a stale hosted image variable is present.
        for runner in ("self-hosted", ""):
            with patch.dict("os.environ", {"RUNNER_ENVIRONMENT":runner,"ImageOS":"macos","ImageVersion":"1"}, clear=True):
                self.assertIsNone(ci.environment())
        with patch.object(ci.platform,"system",return_value="Linux"):
            with self.assertRaisesRegex(ValueError,"runner_os_mismatch"):
                ci.identity("macos-latest")
        with patch.object(ci.platform,"system",return_value="Darwin"), patch.dict("os.environ",{},clear=True):
            with self.assertRaisesRegex(ValueError,"runner_environment_unknown"):
                ci.identity("macos-latest")


    def test_commit_parents_preserved_in_shallow_checkout(self):
        import subprocess
        import os
        from engine import ci_regression as ci
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/"source";clone=Path(d)/"clone";source.mkdir()
            def run(cwd,*args):
                return subprocess.check_output(["git","-C",str(cwd),*args],text=True,stderr=subprocess.DEVNULL).strip()
            run(source,"init","-b","main")
            run(source,"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","--allow-empty","-m","first")
            first=run(source,"rev-parse","HEAD")
            run(source,"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","--allow-empty","-m","second")
            run(Path(d),"clone","--depth","1",source.as_uri(),str(clone))
            cwd=Path.cwd()
            try:
                os.chdir(clone)
                self.assertEqual(ci.commit_parents(),[first])
            finally:os.chdir(cwd)
