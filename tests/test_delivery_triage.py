import unittest
from engine.delivery_triage import route
from engine import project_correction as c, project_pilot as p
from tests.test_project_pilot import observation

class Routing(unittest.TestCase):
    def test_mixed(self):
        items={k:dict(status="finding") for k in ("architecture","contracts")}
        items["coverage"]=dict(status="insufficient_evidence")
        self.assertTrue(c.repairable(items))
        self.assertEqual(route(items,remaining=3)["owners"],["aharon","idris","noah","solomon"])
        self.assertIn("stop",route(items,remaining=2))
        self.assertIn("stop",route(items,remaining=3,previous=True))
        for category in ("security","permission","unknown"):
            self.assertFalse(c.repairable({**items,category:dict(status="finding")}))
    def test_no_code_for_evidence_only(self):
        self.assertEqual(route({"coverage":dict(status="insufficient_evidence")},remaining=2)["owners"],["noah","solomon"])
    def test_boundary(self):
        rows=[observation(case) for case in p.BOUNDARY]
        self.assertEqual(len(rows),24)
        self.assertTrue(p.assess_suite(rows,extended="boundary")["behavioral_checks_passed"])
        rows[-5]["stderr"]="Row 2: wrong width"
        self.assertFalse(p.assess_suite(rows,extended="boundary")["behavioral_checks_passed"])
        compile(p.CORE_PROBE,"probe","exec")
    def test_historical(self):
        self.assertEqual(len(p.test_plan()),14)
        self.assertEqual(len(p.test_plan(extended=True)),19)
    def test_multifailure_bound_to_exact_test_receipt(self):
        from types import SimpleNamespace
        from engine.delivery_triage import resolve_failure
        from engine.commissioned_inputs import digest
        payload={"phase":"integration_test","source":"A"}
        ids=[case.id for case in p.BOUNDARY]
        failed=ids[:8]
        proof={"input_sha256":digest(payload),"suite_ids":ids,"failed":failed}
        outcome={"status":"blocked","reason_code":"project_behavioral_tests_failed:"+",".join(failed)}
        last={"status":"denied","evidence":{"binding":"tools.project.native:test","output_sha256":digest(outcome)},
              "error":{"business_status":"blocked"}}
        rec=SimpleNamespace(status="reconciliation_required",task={"runtime_skill_owner":"testing","input":payload},
                            steps=[{"checkpoint":{"last_outcome":last}}])
        self.assertEqual(resolve_failure(rec,payload,p.BOUNDARY,receipt=proof),tuple(failed))
        for variant in (None,{**proof,"failed":failed[::-1]},{**proof,"failed":ids},{**proof,"input_sha256":"wrong"}):
            self.assertFalse(resolve_failure(rec,payload,p.BOUNDARY,receipt=variant))
        rec.task["runtime_skill_owner"]="development"
        self.assertFalse(resolve_failure(rec,payload,p.BOUNDARY,receipt=proof))
    def test_multiple_errors_require_specific_amount_reason(self):
        case=next(c for c in p.BOUNDARY if c.id=="combined")
        for message,expected in [
            ("Row 2: too many columns.\nRow 2 amount: non-numeric",True),
            ("Line 2, column amount: expected a decimal number",True),
            ("Row 2: invalid width\nRow 3 amount: invalid",False),
            ("Row 2 amount",False)]:
            result=p.assess_case(**{**observation(case),"stderr":message},extended="boundary")
            self.assertEqual(result=="passed",expected)
    def test_unrelated_story_does_not_inherit_cycle(self):
        from engine.delivery_triage import readiness
        rows=[dict(id=k,status='proposed',dependencies=d) for k,d in (('a',['b']),('b',['a']),('c',['a']),('d',[]))]
        result=readiness(rows,[],workspace='another',complete=False)
        self.assertEqual([i['id'] for i in result if 'dependency_cycle_or_downstream' in i['reasons']],['a','b','c'])
        self.assertIn("native_project_adapter_unconfirmed",result[-1]["reasons"])
        self.assertIn("Noah",result[-1]["reviewers"])
