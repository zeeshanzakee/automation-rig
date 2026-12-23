"""Bounded commissioning for six agents, using real registered dispatch."""
import json,unittest,tempfile,copy
from pathlib import Path
from engine.registry import ROOT
from engine.permissions import PermissionDecision
from engine.workflow import execute_registered_skill,resolve_agent_skill_subset
from engine.state import ExecutionStateStore
from engine.commissioned_inputs import exact_scope
from engine.dispatch import _TRUSTED_BINDINGS as TRUSTED_BINDINGS
import importlib

FIXTURES=json.loads((ROOT/'tests/fixtures/remaining_commission.json').read_text())
def check(permission,scope):return PermissionDecision(True,"allowed")
class TestRemainingPortable(unittest.TestCase):
    def role(self,role):
        agent=json.loads((ROOT/'agents'/f'{role}.json').read_text())
        self.assertEqual(resolve_agent_skill_subset(agent,ROOT).status,'resolved')
        self.assertNotIn('common.persist_artefact',agent['active_skills'])
        for skill,row in FIXTURES.items():
            if row['role']!=role:continue
            # One JUnit testcase per role; on success every binding is checked.
            self.assertIn(skill,agent['active_skills'],msg=skill)
            tool=row['tool'];reg=TRUSTED_BINDINGS[tool]
            payload={'workspace_id':'demo','input':row['input']}
            scopes=exact_scope(payload,tool,reg['permissions'])
            self.assertTrue(scopes,msg=skill)
            fn=getattr(importlib.import_module(reg['module']),reg['function'])
            ctx={'_trusted_permission_scopes':scopes,'_trusted_permission_check':check}
            actual=fn(payload,ctx)
            self.assertEqual(actual['status'],'ok',(skill,actual))
            self.assertEqual(actual['result'],row['expected'],msg=skill)
            self.assertEqual(fn(payload,{} )['status'],'blocked',msg=skill)
            different=copy.deepcopy(payload);different['workspace_id']='other'
            self.assertEqual(fn(different,ctx)['status'],'blocked',msg=skill)
            self.assertEqual(fn(payload,{**ctx,'_trusted_permission_check':lambda p,s:PermissionDecision(False,'explicit_deny')})['status'],'blocked',msg=skill)
            bad=copy.deepcopy(payload);bad['input']['unexpected']=True
            self.assertEqual(fn(bad,{**ctx,'_trusted_permission_scopes':exact_scope(bad,tool,reg['permissions'])})['status'],'blocked',msg=skill)
            self.assertEqual(reg['side_effects'],[],msg=skill)
    def test_sarratum(self):self.role('design')
    def test_idris(self):self.role('development')
    def test_noah(self):
        self.role('testing')
        # Both existing execution paths must remain available and distinct.
        from jsonschema import Draft202012Validator
        agent=json.loads((ROOT/'agents/testing.json').read_text())
        payload={'workspace_id':'rig-build','workspace_root':'/fixture',
                 'task_id':'RIG-0005.40','test_targets':['tests/test_remaining_commission.py']}
        labelled={**payload,'evidence_label':'a'*24}
        for name,contract,retained in (
            ('execute','testing-run-input.v1.schema.json',False),
            ('execute_retained','testing-retained-input.v1.schema.json',True),
        ):
            skill=json.loads((ROOT/'skills/testing'/f'{name}.json').read_text())
            schema=json.loads((ROOT/'contracts'/contract).read_text())
            self.assertIn(skill['id'],agent['active_skills'])
            self.assertEqual(skill['status'],'active')
            self.assertEqual(skill['input_schema_id'],schema['$id'])
            validator=Draft202012Validator(schema)
            self.assertEqual(validator.is_valid(payload),not retained)
            self.assertTrue(validator.is_valid(labelled))
            self.assertFalse(validator.is_valid({**payload,'evidence_label':'invalid'}))
            binding,=skill['bindings']
            self.assertEqual(binding['tool_id'],'testing.run')
            self.assertEqual(set(binding['input_mapping']),set(labelled if retained else payload))
            for key,source in binding['input_mapping'].items():
                self.assertEqual(source,{'from_input':True,'path':[key]})
            self.assertEqual(set(binding['output_mapping']),
                             {'status','reason_code','evidence','evidence_record','trace'}
                             | ({'record_ref'} if retained else set()))
    def test_solomon(self):self.role('quality')
    def test_moshe(self):self.role('release')
    def test_khwarizmi(self):self.role('knowledge')
    def test_negative_semantics(self):
        from tools.design.commission import compare_visual
        from tools.code.commission import edit
        from tools.testing.commission import junit
        from tools.release.commission import verify
        v=copy.deepcopy(FIXTURES['design.validate']['input']);v['observed'][0]['rect']=[90,90,20,20]
        self.assertFalse(compare_visual(v)['checks_passed'])
        self.assertIn('overflow:header',compare_visual(v)['issues'])
        v=copy.deepcopy(FIXTURES['development.fix']['input']);v['expected_sha256']='b'*64
        with self.assertRaises(ValueError):edit(v)
        with self.assertRaises(ValueError):junit({'xml':'<testsuite tests="2"><testcase classname="a" name="b"/></testsuite>'})
        v=copy.deepcopy(FIXTURES['release.verify']['input']);v['expected_sha256']='b'*64
        with self.assertRaises(ValueError):verify(v)

class TestRemainingNative(unittest.TestCase):
    def role(self,skill):
        row=FIXTURES[skill];role=row['role']
        agent=json.loads((ROOT/'agents'/f'{role}.json').read_text());reg=TRUSTED_BINDINGS[row['tool']]
        payload={'workspace_id':'demo','input':row['input']}
        scopes=exact_scope(payload,row['tool'],reg['permissions'])
        def allow(req):
            return PermissionDecision(req['scope']==scopes.get(req['permission']), 'allowed' if req['scope']==scopes.get(req['permission']) else 'explicit_deny')
        with tempfile.TemporaryDirectory() as tmp:
            store=ExecutionStateStore(Path(tmp)/'state.sqlite')
            result=execute_registered_skill(agent,skill,payload,workflow_id='commission-fixture',permission_check=allow,state_store=store,idempotency_key='allowed',max_attempts=1,time_limit_seconds=30,repo_root=ROOT)
            self.assertEqual(result['status'],'success',result)
            self.assertEqual(result['trace']['ai_invocations'],0)
            result=execute_registered_skill(agent,skill,payload,workflow_id='commission-fixture',permission_check=lambda req:PermissionDecision(False,'explicit_deny'),state_store=store,idempotency_key='denied',max_attempts=1,time_limit_seconds=30,repo_root=ROOT)
            self.assertNotEqual(result['status'],'success')
    def test_sarratum(self):self.role('design.validate')
    def test_idris(self):self.role('development.analyse')
    def test_noah(self):self.role('testing.report')
    def test_solomon(self):self.role('quality.assess_code')
    def test_moshe(self):self.role('release.package')
    def test_khwarizmi(self):self.role('knowledge.capture')
