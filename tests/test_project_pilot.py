"""Portable oracle and planning checks; deliberately no native acceptance."""
import unittest
from copy import deepcopy
import json
from engine import project_pilot as p


def package():
    def child(i, c, deps):
        return {'id':f'PRJ-001.{i}', 'parent_id':'PRJ-001', 'status':'proposed',
                'dispatchable':False, 'dependencies':deps, 'requirement_refs':['REQ-001','REQ-002'],
                'architecture_refs':['ADR-CSV-001',c]}
    return {'id':'PRJ-001', 'status':'proposed','dispatchable':False,
            'subtasks':[child(1,'CMP-CLI',['PRJ-001.2']), child(2,'CMP-CORE',[])]}


def observation(case):
    data = case.csv.encode()
    return {'case_id':case.id, 'input_before':data, 'input_after':data,
            'exit_code':0 if case.expected is not None else 2,
            'stdout':json.dumps([{'category':n,'amount':a,'currency':'AUD'} for n,a in case.expected]) if case.expected is not None else '',
            'stderr':'' if case.expected is not None else ' '.join('row '+x if x.isdecimal() else x for x in case.diagnostic)}


class ProjectPilotTests(unittest.TestCase):
    def test_preview_deterministic_no_authority(self):
        source=package(); before=deepcopy(source)
        result=p.preview(source,*['a'*64]*3)
        self.assertEqual(source,before)
        self.assertEqual(result,p.preview(source,*['a'*64]*3))
        self.assertEqual(result['max_duration_seconds'],172800)
        self.assertFalse(result['dispatch_authorised'])
        self.assertFalse(result['production_promotion'])
        self.assertEqual([r['principal'] for r in result['stages']],
                         ['delivery','development','testing','quality','release','testing','quality','release'])
        self.assertNotEqual(result['proposal_sha256'],p.preview(source,'b'*64,'a'*64,'a'*64)['proposal_sha256'])

    def _reject_preview(self, field, value):
        source=package()
        source['subtasks'][0][field]=value
        with self.assertRaises(ValueError):
            p.preview(source,*['a'*64]*3)

    def test_preview_rejects_wrong_dependency_and_state(self):
        self._reject_preview('dependencies', [])

    def test_preview_rejects_dispatchable(self):
        self._reject_preview('dispatchable', True)

    def test_preview_rejects_status(self):
        self._reject_preview('status', 'active')

    def test_preview_rejects_requirement_refs(self):
        self._reject_preview('requirement_refs', ['REQ-001'])

    def test_oracle_complete_but_not_authoritative(self):
        result=p.assess_suite([observation(c) for c in p.CASES])
        self.assertTrue(result['behavioral_checks_passed'])
        self.assertFalse(result['isolation_verified'])
        self.assertFalse(result['integration_authorised'])
        self.assertEqual(result['native_acceptance'],'pending')

    def test_missing_duplicate_and_unknown_cases(self):
        rows=[observation(c) for c in p.CASES]
        for candidate in (rows[:-1],rows[:-1]+rows[:1],rows[:-1]+[{**rows[-1],'case_id':'ignored'}]):
            with self.assertRaises(ValueError):p.assess_suite(candidate)

    def test_wrong_amount_type_currency_order_and_duplicate_keys(self):
        row=observation(p.CASES[0]); correct=json.loads(row['stdout'])
        for bad in ([dict(correct[0],amount=20),correct[1]], [dict(correct[0],currency='USD'),correct[1]], list(reversed(correct))):
            self.assertEqual(p.assess_case(**{**row,'stdout':json.dumps(bad)}),'incorrect_report')
        self.assertEqual(p.assess_case(**{**row,'stdout':row['stdout'].replace('"category": "books"','"category": "bad", "category": "books"')}),'invalid_report')

    def test_rejects_partial_output_missing_diagnostics_and_crash(self):
        row=observation(next(c for c in p.CASES if c.id=='invalid_amount'))
        self.assertEqual(p.assess_case(**{**row,'stdout':'[]'}),'invalid_input_not_rejected_atomically')
        self.assertEqual(p.assess_case(**{**row,'stderr':'invalid'}),'missing_diagnostic')
        self.assertEqual(p.assess_case(**{**row,'exit_code':-9}),'invalid_input_not_rejected_atomically')

    def test_specific_decimal_reason_is_not_a_false_negative(self):
        row=observation(next(c for c in p.CASES if c.id=="invalid_amount"))
        self.assertEqual(p.assess_case(**{**row,"stderr":"Error: Row 3, column amount: expected a decimal number"}),"passed")
        for diagnostic in ("Row 3 column amount: error", "Row 2 column amount: expected a decimal number",
                           "Row 3 column category: expected a decimal number"):
            self.assertEqual(p.assess_case(**{**row,"stderr":diagnostic}),"missing_diagnostic")
        self.assertNotEqual(p.digest(p.test_plan()),p.digest(p.test_plan(legacy=True)))
        legacy=p.preview(package(),*["a"*64]*3,legacy=True)
        self.assertEqual(legacy["test_plan_sha256"],p.digest(p.test_plan(legacy=True)))

    def test_input_integrity(self):
        row=observation(p.CASES[0]);self.assertEqual(p.assess_case(**{**row,'input_after':b'changed'}),'input_changed_or_mismatched')
        self.assertEqual(p.assess_case(**{**row,'input_before':b'x','input_after':b'x'}),'input_changed_or_mismatched')
