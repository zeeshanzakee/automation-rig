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
