"""Offline external Git adoption, exact scope and zero-provider checks."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator
from engine.external_change import compile_change,ZERO_BUDGET
from engine.operation_authority import task_authority_context
from engine.permissions import PermissionDecision
from engine.dispatch import _ai_coding_permission_scopes
from tools.ai import execute_coding_task as tool

ROOT=Path(__file__).resolve().parents[1]


class ExternalChangeTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.temp=Path(temp.name).resolve()
        self.workspace=self.temp/'workspace';self.workspace.mkdir()
        self.repo=self.workspace/'repo';self.repo.mkdir()
        self.git(self.repo,'init','-q')
        (self.repo/'mod.py').write_text('value = 1\n')
        self.git(self.repo,'add','.')
        self.base=self.commit(self.repo,'base')
        self.origin=self.workspace/'origin'
        self.git(self.repo,'worktree','add','-b','contribution',str(self.origin))
        (self.origin/'mod.py').write_text('value = 2\n')
        (self.origin/'tests').mkdir()
        (self.origin/'tests/test_mod.py').write_text('def test_value():\n    assert 2 == 2\n')
        self.git(self.origin,'add','.')
        self.contribution=self.commit(self.origin,'contribution')
        self.scope=['mod.py','tests/test_mod.py']
        self.candidate=self.workspace/'candidate'
        self.git(self.repo,'worktree','add','-b','rig/fixture',str(self.candidate),self.base)
        self.change=compile_change(self.repo,self.base,self.contribution,self.scope)

    def git(self,path,*args):
        return subprocess.check_output(['git','-C',str(path),*args],stderr=subprocess.PIPE,text=True).strip()

    def commit(self,path,message):
        self.git(path,'-c','user.name=Fixture','-c','user.email=f@invalid','commit','-qm',message)
        return self.git(path,'rev-parse','HEAD')

    def test_scope_and_unsupported_change_rejected(self):
        with self.assertRaisesRegex(ValueError,'external_change_outside_scope'):
            compile_change(self.repo,self.base,self.contribution,['mod.py'])
        with self.assertRaisesRegex(ValueError,'exact_external_commit_required'):
            compile_change(self.repo,self.base,'contribution',self.scope)
        with self.assertRaises(ValueError):
            compile_change(self.repo,self.contribution,self.base,self.scope)
        self.git(self.origin,'rm','mod.py')
        deleted=self.commit(self.origin,'delete')
        with self.assertRaisesRegex(ValueError,'external_change_type_unsupported'):
            compile_change(self.repo,self.base,deleted,self.scope)
        self.assertEqual((self.repo/'mod.py').read_text(),'value = 1\n')

    def payload(self):
        return {'execution_id':'external-fixture','workspace_id':'rig-build','task_id':'RIG-0002.6',
                'workflow_id':'improve_rig','workspace_root':str(self.workspace),'repository_path':str(self.repo),
                'worktree_path':str(self.candidate),'branch':'rig/fixture','provider':'external','model':'git',
                'task_prompt':'External committed input','reason':'Fixture','approval_id':'external',
                'cancellation_token':'fixture','edit_scope':self.scope,'budget':dict(ZERO_BUDGET),
                'transport_mode':'cli_only','deterministic_edit':self.change}

    def invoke(self,payload,authorized=True):
        with patch.dict(os.environ,{'AUTOMATION_RIG_STATE_DIR':str(self.temp/'state')}):
            scopes=_ai_coding_permission_scopes(payload)
        self.assertEqual(set(scopes),{'filesystem.read','filesystem.write','filesystem.create'})
        tid=payload['task_id']
        frame={'task_id':tid,'parent':{'session_id':'fixture','execution_plans':{tid:{}},'limits':{'max_provider_invocations':0}},
               'task':{'limits':{'max_provider_invocations':0,'max_input_tokens':0,'max_output_tokens':0}},
               'state_store':SimpleNamespace(get_execution_by_key=lambda _:SimpleNamespace(steps=[{'checkpoint':{
                   'active':{'task_id':tid,'resolved_input':{'coding':{'deterministic_edit':self.change},'max_ai_invocations':0}}}}]))}
        token=task_authority_context.set(frame if authorized else None)
        try:
            with patch.object(tool,'_build_gateway',side_effect=AssertionError('provider forbidden')):
                return tool.run(payload,{'_trusted_permission_scopes':scopes,
                                         '_trusted_permission_check':lambda *_:PermissionDecision(True,'allowed')})
        finally:task_authority_context.reset(token)

    def test_external_publish_zero_provider_and_native_authority(self):
        payload=self.payload()
        schema=json.loads((ROOT/'contracts/ai-execute_coding_task-input.v1.schema.json').read_text())
        self.assertTrue(Draft202012Validator(schema).is_valid(payload))
        self.assertFalse(Draft202012Validator(schema).is_valid({**payload,'deterministic_edit':None}))
        rejected=self.invoke(payload,authorized=False)
        self.assertEqual(rejected['error_code'],'external_native_authority_required')
        result=self.invoke(payload)
        self.assertEqual(result['status'],'succeeded',result)
        self.assertEqual(result['ai_invocations'],0)
        self.assertIsNone(result['usage'])
        for path in self.scope:self.assertEqual((self.candidate/path).read_bytes(),(self.origin/path).read_bytes())
        self.assertEqual((self.repo/'mod.py').read_text(),'value = 1\n')

    def test_stale_preimage_blocks_all_file_publication(self):
        (self.candidate/'mod.py').write_text('value = 3\n')
        result=self.invoke(self.payload())
        self.assertEqual(result['error_code'],'source_changed_during_invocation')
        self.assertEqual((self.candidate/'mod.py').read_text(),'value = 3\n')
        self.assertFalse((self.candidate/'tests/test_mod.py').exists())


if __name__=='__main__':unittest.main()
