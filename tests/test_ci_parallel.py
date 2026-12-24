import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from engine.ci_parallel import make_plan,merge_reports,junit_identity,clean_env,run,report_nodes,verify_retained,identity

NODES=["tests/test_a.py::TestA::test_x[a::b/c]","tests/test_a.py::TestA::test_y",
       "tests/test_b.py::test_one","tests/test_c.py::test_two"]

def xml(path,ids,failed=False):
    suite=ET.Element("testsuite",tests=str(len(ids)),failures="1" if failed else "0",errors="0",skipped="0")
    for identifier in ids:
        cls,name=identifier.split("::",1)
        node=ET.SubElement(suite,"testcase",classname=cls,name=name,time="0.01")
        if failed:ET.SubElement(node,"failure")
    ET.ElementTree(suite).write(path,encoding="utf-8")

class TestParallelPortable(unittest.TestCase):
    def test_partition_exact_module_grouping_and_durations(self):
        plan=make_plan(NODES,2,{"tests/test_a.py":20})
        self.assertEqual(plan,make_plan(list(reversed(NODES)),2,{"tests/test_a.py":20}))
        self.assertEqual(sorted(n for b in plan for n in b["expected"]),sorted(junit_identity(n) for n in NODES))
        self.assertEqual(sum("tests/test_a.py" in b["files"] for b in plan),1)
        self.assertEqual(junit_identity(NODES[0]),"tests.test_a.TestA::test_x[a::b/c]")
    def test_bad_collection_rejected(self):
        for nodes,workers in [(NODES+[NODES[0]],2),(["../test_a.py::test"],1),(NODES,4),([],2)]:
            with self.assertRaises(ValueError):make_plan(nodes,workers)
    def test_exact_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);plan=make_plan(NODES,2);reports=[]
            for row in plan:
                path=folder/f'{row["index"]}.xml';xml(path,row["expected"]);reports.append(path)
            out=folder/"full.xml";self.assertEqual(merge_reports(plan,reports,out,4)["count"],4)
            self.assertEqual(report_nodes(out,[junit_identity(n) for n in NODES])["count"],4)
    def test_missing_duplicate_and_nonpassing_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);plan=make_plan(NODES,2);a,b=folder/"a.xml",folder/"b.xml";out=folder/"full.xml"
            xml(a,plan[0]["expected"]);xml(b,plan[1]["expected"][:-1])
            with self.assertRaises(ValueError):merge_reports(plan,[a,b],out,4)
            xml(b,plan[0]["expected"])
            with self.assertRaises(ValueError):merge_reports(plan,[a,b],out,4)
            xml(b,plan[1]["expected"],True)
            with self.assertRaises(ValueError):merge_reports(plan,[a,b],out,4)
            with self.assertRaises(ValueError):merge_reports(plan,[a],out,4)
            self.assertFalse(out.exists())
    def test_private_worker_environment(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{"OPENAI_API_KEY":"synthetic-secret","GH_TOKEN":"synthetic-token","PYTEST_ADDOPTS":"-k skipall","AUTOMATION_RIG_STATE_DIR":"/operator/state"}):
            p=Path(d);a=p/"one";b=p/"two";a.mkdir();b.mkdir()
            one=clean_env(a,a/"source");two=clean_env(b,b/"source")
            for key in ("HOME","TMPDIR","AUTOMATION_RIG_STATE_DIR","XDG_CONFIG_HOME"):
                self.assertNotEqual(one[key],two[key])
                self.assertTrue(Path(one[key]).is_relative_to(a))
            self.assertFalse({"OPENAI_API_KEY","GH_TOKEN","PYTEST_ADDOPTS"}&set(one))

class TestParallelNative(unittest.TestCase):
    def test_real_pytest_isolated_workers_and_retained_retry(self):
        from engine.registry import ROOT
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve();root=p/"fixture";root.mkdir()
            (root/"tests").mkdir();(root/"engine").mkdir()
            (root/"engine/__init__.py").write_text("")
            (root/"engine/ci_collection.py").write_bytes((ROOT/"engine/ci_collection.py").read_bytes())
            body="""import os
from pathlib import Path
def test_isolated():
    assert 'RIG_TEST_PROVIDER_SECRET' not in os.environ
    marker=Path(os.environ['AUTOMATION_RIG_STATE_DIR'])/'marker'
    assert not marker.exists()
    marker.write_text('fixture')
"""
            for name in ("a","b"):(root/f"tests/test_{name}.py").write_text(body)
            (root/".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
            def git(*args):subprocess.run(["git","-C",str(root),*args],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            git("init","-b","main");git("add",".");git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-m","fixture")
            with patch.dict(os.environ,{"RIG_TEST_PROVIDER_SECRET":"fixture-only"}):
                self.assertEqual(run(root,p/"evidence",p/"all.xml",2,minimum=2)["count"],2)
                source=identity(root)
                proof=verify_retained(p/"evidence",p/"all.xml",commit=source["commit"],tree=source["tree"],minimum=2)
                self.assertEqual(proof["expected_count"],2)
                self.assertEqual(run(root,p/"evidence",p/"resumed.xml",2,minimum=2,resume=True)["count"],2)
            receipt=p/"evidence/shard-0/passed.json"
            data=json.loads(receipt.read_text());data["plan_sha256"]="0"*64;receipt.write_text(json.dumps(data))
            with self.assertRaises(ValueError):run(root,p/"evidence",p/"rejected.xml",2,minimum=2,resume=True)
            self.assertFalse((p/"rejected.xml").exists())
            with self.assertRaises(ValueError):verify_retained(p/"evidence",p/"all.xml",commit=source["commit"],tree=source["tree"],minimum=2)
