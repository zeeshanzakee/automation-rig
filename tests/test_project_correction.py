import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from contextlib import ExitStack
from engine import project_correction as c
from engine import project_native as n,project_pilot as p
from tests.test_project_pilot import observation


class CorrectionTests(unittest.TestCase):
    def test_suite(self):
        self.assertEqual(len(p.EXTENDED),19)
        self.assertEqual(n.digest(p.test_plan()),"cefe1b4f85391e1f796c989c0c819d3f00561fcb9c784e3fc05fd27691d45ad0")
        rows=[observation(case) for case in p.EXTENDED]
        self.assertTrue(p.assess_suite(rows,extended=True)["behavioral_checks_passed"])
        rows[-4]["stderr"]="Row 4"
        rows[-5]["exit_code"]=0
        rows[-3]["stdout"]="[]"
        result=p.assess_suite(rows,extended=True)
        self.assertEqual([k for k,v in result["checks"].items() if v!="passed"],
                         ["bare_quote","broken_multiline","escaped_quote"])

    def test_review_evidence(self):
        src={"fingerprint":"a"*64,"files":[]}
        suite=n.digest(p.test_plan(extended=True))
        plan={"proposal":{"revisions":{}},"requirements":{"items":[]},"suite":suite}
        rows=[]
        for case in p.EXTENDED:
            row=observation(case)
            for k in ("stdout","stderr"):row[k+"_sha256"]=n.sha(row[k].encode())
            row["input_sha256"]=row["input_after_sha256"]=n.sha(case.csv.encode())
            rows.append(row)
        receipt={"execution_id":"noah","output":{"data":{"source":src,"passed":True,"total":19,
            "sandbox":"macos_candidate_isolation","no_egress_probe":"passed","test_plan_sha256":suite,
            "checks":{x.id:"passed" for x in p.EXTENDED},"observations":rows}}}
        for row in rows:
            del row["input_before"],row["input_after"]
        report=c.evidence_report(plan,src,receipt)
        self.assertEqual(len(report["observations"]),19)
        self.assertEqual(report["interface"],p.INTERFACE)
        rows[-1]["input_after_sha256"]="changed"
        with self.assertRaises(ValueError):c.evidence_report(plan,src,receipt)

    def test_multiple_categories(self):
        review={"summary":"independent review","categories":{k:{"status":"supported",
            "rationale":"evidence","evidence":["fixture"]} for k in c.OWNERS}}
        for k in ("contracts","coverage","traceability"):
            review["categories"][k]["status"]="finding" if k=="contracts" else "insufficient_evidence"
        items=c.issues(review)
        self.assertEqual({v["owner"] for v in items.values()},{"idris","noah","david"})
        self.assertTrue(c.repairable(items))
        review["categories"]["security"]["status"]="finding"
        self.assertFalse(c.repairable(c.issues(review)))

    def test_two_round_integration(self):
        self.exercise(False)

    def test_failure_exhausts_rounds_without_merge(self):
        self.exercise(True)

    def test_postintegration_review_reopens_fresh_candidate(self):
        self.exercise(False,post=True)

    def exercise(self,exhaust,post=False):
        events=[]
        def source(num):
            return {"baseline":"base","fingerprint":str(num),"files":[{"path":"src/csv_core.py","sha256":str(num)}]}
        sources={"/old":source(0)}
        plan={"session_id":"csv-"+"a"*16,"coding_budget":n.CODING,
              "origin":{"path":"/old","source":source(0),"issues":{"contracts":{"rationale":"fix"}}}}
        state=Mock();state.get_execution_by_key.return_value=None
        if post:
            plan.update(suite_version="boundary",limits={"max_provider_invocations":7})
        budget=Mock();budget.session_snapshot.return_value={"accounting_state":"settled","invocations":5}
        if post:budget.session_snapshot.return_value["invocations"]=3
        branches={}
        def stage(root,a,state,phase,data,active):
            events.append(phase)
            if phase=="prepare":
                sources[a["candidate"]]=a["seed"]["source"]
                branches[a["candidate"]]=a["branch"]
            if phase=="integrate":sources[a["integration"]]=data["source"]
            return {"output":{"data":{"baseline":"base","candidate":a["candidate"],"commit":"commit"}}}
        def code(root,a,*args):
            events.append("implement")
            src=source(events.count("implement"))
            sources[a["candidate"]]=src
            return {"output":{"status":"succeeded","ai_invocations":1,"changed_files":src["files"],"usage":{}}}
        def review(root,a,state,phase,*args):
            events.append(phase)
            if exhaust or (a["round_prefix"]=="r1-" and (not post or phase=="acceptance")):
                raise c.Finding({"contracts":{"status":"finding","rationale":"fix"}})
            return {}
        with ExitStack() as stack:
            for name,fn in dict(run_stage=stage,code=code,review=review,
                verify_provider_receipt=lambda *args:None,scope_source=lambda a,path,base:sources[str(path)],
                git_text=lambda path,op,*args:branches[str(path)] if op=="branch" else "base").items():
                stack.enter_context(patch.object(n,name,side_effect=fn))
            args=(Path("/workspace/rig"),plan,state,lambda:True,budget)
            if exhaust:
                with self.assertRaises(c.Finding):c.execute(*args)
                self.assertNotIn("commit",events)
            else:
                self.assertFalse(c.execute(*args)["production_promoted"])
                self.assertEqual(events[-6:],["commit","merge_gate","integrate","integration_test","acceptance","release_candidate"])
            if post:
                self.assertEqual(events.count("integration_test"),2)
                self.assertEqual(events.count("release_candidate"),1)
            self.assertEqual(events.count("implement"),2)
            self.assertEqual(sources["/old"],source(0))
