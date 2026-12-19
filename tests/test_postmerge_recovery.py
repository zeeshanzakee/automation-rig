"""Focused fail-closed recovery controls; no provider, network or real claim."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine import postmerge_recovery as recovery
from engine.operation_authority import task_authority_context
from engine.state import ExecutionStateStore
from engine.registry import ROOT

class PostmergeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source=Path(self.temp.name).resolve(strict=True)/'next'
        self.source.mkdir()
        self.payload={'integration':{'target_path':str(self.source),'baseline_sha':'a'*40},
                      'interpreter_provision':{'approved_interpreter':'/fixture/python'},
                      'postmerge_origin':{'successor_commit':recovery.SUCCESSOR}}
        self.record={'actor':'Noah','task_id':recovery.TASK,'result':{'passed_count':35}}
        self.ref='rig-build/builds/RIG-0002/evidence/noah.json'
        artifact=self.source/self.ref
        artifact.parent.mkdir(parents=True)
        artifact.write_text(json.dumps(self.record))
        self.calls=[]

    def invoke(self,agent,skill,data,suffix):
        self.calls.append((agent,skill,data,suffix))
        if suffix=='integration-worktree':
            return {'status':'success','output':{'worktree_path':str(self.source),'baseline_sha':recovery.SUCCESSOR}}
        if suffix=='integration-interpreter':
            return {'status':'success'}
        if suffix=='postcheck':
            return {'status':'success','output':{'status':'passed','record_ref':self.ref,'evidence_record':self.record}}
        raise AssertionError('unexpected registered operation')

    def prepared(self,*,admission=lambda:None,targets=None,fp=None):
        token=task_authority_context.set({'admission':admission})
        try:
            with patch.object(recovery,'verify_checkout',return_value=True), \
                 patch.object(recovery,'source_fingerprint',return_value={'digest':fp or recovery.SUCCESSOR_FP}), \
                 patch.object(recovery,'validate_candidate_test_run',return_value={'status':'eligible'}), \
                 patch('engine.preflight.resolve_interpreter',return_value=SimpleNamespace(source='workspace_venv')):
                return recovery.preparation(ROOT,None,self.payload,'new:native',self.invoke,targets or ['tests/test_knowledge.py'])
        finally:
            task_authority_context.reset(token)

    def test_registered_steps_recovery_no_provider_no_merge(self):
        result=self.prepared()
        self.assertEqual([x[3] for x in self.calls],['integration-worktree','integration-interpreter','postcheck'])
        self.assertEqual(self.calls[0][2]['baseline_sha'],recovery.SUCCESSOR)
        self.assertEqual(self.calls[2][2]['test_targets'],['tests/test_knowledge.py'])
        self.assertEqual(result['source_fingerprint'],recovery.SUCCESSOR_FP)
        self.assertEqual(result['merge_sha'],recovery.MERGE)
        self.assertIs(result['merge_replayed'],False)
        self.assertEqual(result['ai_invocations'],0)

    def test_expired_authority_prevents_effect(self):
        with self.assertRaisesRegex(ValueError,'native_authority_required'):
            self.prepared(admission=lambda:'expired')
        self.assertEqual(self.calls,[])

    def test_target_expansion_denied(self):
        with self.assertRaisesRegex(ValueError,'test_targets_changed'):
            self.prepared(targets=['tests/test_anything_else.py'])
        self.assertEqual(self.calls,[])

    def test_wrong_source_blocks_before_noah(self):
        with self.assertRaisesRegex(ValueError,'worktree_identity_invalid'):
            self.prepared(fp='0'*64)
        self.assertEqual([x[3] for x in self.calls],['integration-worktree'])

    def test_wrong_noah_count_blocks_acceptance(self):
        self.record['result']['passed_count']=34
        (self.source/self.ref).write_text(json.dumps(self.record))
        with self.assertRaisesRegex(ValueError,'noah_evidence_invalid'):
            self.prepared()

    def test_native_authority_cannot_be_omitted(self):
        with self.assertRaisesRegex(ValueError,'native_authority_required'):
            recovery.authorised(ROOT,None,{},'new:native')

    def test_frozen_plan_and_direct_claim_ancestry(self):
        limits=dict(max_provider_invocations=0,max_input_tokens=0,max_output_tokens=0,
                    max_cost_microusd=0,paid_api_fallback=False)
        root=str(self.source.parent)
        base={'workspace_root':root,'worktree_root':root,'initial_baseline_sha':'a'*40,
              'target_fingerprint':'b'*64,'coordination':{'remote':'origin'}}
        old={**base,'session_id':'old'}
        parent={**base,'session_id':'new','limits':limits,'capabilities':[]}
        child={'session_id':'new-0','limits':limits,'capabilities':[]}
        original={'request':{},'coding':{},'interpreter_provision':{},'milestone_id':'MS',
                  'worktree':{'repository_path':'/old','target_path':'/candidate'},
                  'integration':{'repository_path':'/old','target_path':'/old-integration','workspace_type':'integration'}}
        previous_claim={'commit':'d'*40,'feature_branch':'rig/feature','machine_id':'machine'}
        proof={'old_session':'old','successor_path':'/fixture','old_claim_commit':previous_claim['commit']}
        incoming={**original,'source_root':'/fresh','max_ai_invocations':0,'postmerge_origin':proof,
                  'worktree':{**original['worktree'],'repository_path':'/fresh'},
                  'integration':{**original['integration'],'repository_path':'/fresh',
                                 'target_path':str(Path(root)/'new-integration'),'workspace_type':'reconciliation-new'}}
        current_claim={**previous_claim,'commit':'e'*40,'session_id':'new','task_id':recovery.TASK}
        active={'resolved_input':incoming,'remote_claim':current_claim,
                'plan':{'task_envelope':child,'next_source_root':incoming['integration']['target_path']}}
        store=SimpleNamespace(get_execution_by_key=lambda _:SimpleNamespace(steps=[{'checkpoint':{'active':active}}]))
        token=task_authority_context.set({'state_store':store,'effect':'new','source_root':'/fresh',
            'task_id':recovery.TASK,'parent':parent,'task':child,'admission':lambda:None})
        try:
            with patch.object(recovery,'derive',return_value=(proof,old,original,{}, {},previous_claim,['tests/test_knowledge.py'])), \
                 patch.object(recovery,'git',return_value=previous_claim['commit']) as git_check:
                self.assertEqual(recovery.authorised(ROOT,store,incoming,'new:native'),['tests/test_knowledge.py'])
                git_check.return_value='0'*40
                with self.assertRaisesRegex(ValueError,'plan_or_claim_transfer_invalid'):
                    recovery.authorised(ROOT,store,incoming,'new:native')
                git_check.return_value=previous_claim['commit']
                with self.assertRaisesRegex(ValueError,'frozen_zero_provider_authority_required'):
                    recovery.authorised(ROOT,store,{**incoming,'max_ai_invocations':1},'new:native')
        finally:
            task_authority_context.reset(token)

    def test_native_host_does_not_enter_bounded_engineering(self):
        from engine.self_build import execute_engineering_story
        store=ExecutionStateStore(Path(self.temp.name)/'state.db')
        # Existing ordinary host input fields; the recovery helper is mocked
        # solely to exercise orchestration and the pending independent gate.
        payload={**self.payload,'request':{},'worktree':{},'coding':{},'author_name':'fixture',
                 'author_email':'fixture@invalid','source_root':str(self.source),'milestone_id':'MS',
                 'max_ai_invocations':0,'decisions_ref':'rig-build/builds/RIG-0002/evidence/missing.json'}
        result={'task_id':recovery.TASK,'candidate_path':str(self.source),'integration_path':str(self.source),
                'postmerge_origin':payload['postmerge_origin'],'merge_replayed':False,'postcheck_evidence_ref':self.ref}
        checkpoint={}
        with patch.object(recovery,'authorised',return_value=['tests/test_knowledge.py']), \
             patch.object(recovery,'preparation',return_value=result) as prep, \
             patch('engine.evidence.source_fingerprint',return_value={'digest':recovery.SUCCESSOR_FP}), \
             patch('engine.self_build.run_bounded_self_candidate',side_effect=AssertionError('must not replay')):
            outcome=execute_engineering_story(payload,state_store=store,idempotency_key='new:native',
                    checkpoint=checkpoint,save_checkpoint=lambda:None,approval_fingerprint='fixture',
                    time_limit_seconds=30,repo_root=ROOT)
            self.assertEqual(outcome['reason_code'],'independent_whole_task_acceptance_required')
            self.assertEqual(checkpoint['phase'],'reconciliation')
            prep.assert_called_once()
            outcome=execute_engineering_story(payload,state_store=store,idempotency_key='new:native',
                    checkpoint=checkpoint,save_checkpoint=lambda:None,approval_fingerprint='fixture',
                    time_limit_seconds=30,repo_root=ROOT)
            self.assertEqual(outcome['reason_code'],'independent_whole_task_acceptance_required')
            prep.assert_called_once()

if __name__=='__main__':
    unittest.main()
