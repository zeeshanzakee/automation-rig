"""Portable focused proof of the corrective handoff safety boundaries."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from engine import quality_rework as qr
from engine.retained_continuation import digest

TASK='RIG-0020.11'
SCOPE=['engine/operational_commission.py','tests/test_operational_commission.py']
SID='rework-example'
ROOT=Path(__file__).resolve().parents[1]


class TestQualityRework(unittest.TestCase):
    def setUp(self):
        self.value={'proof':{'old_session':'old','old_claim_commit':'a'*40},
                    'task_id':TASK,'edit_scope':SCOPE,'feedback':'Return the actual dependency blocker.',
                    'rejected_diff':'diff --git a/engine/operational_commission.py b/engine/operational_commission.py\n-old\n+new'}
        self.parent={'session_id':SID,'coordination':{'remote':'origin','machine_id':'machine'},'task_allowlist':[TASK]}
        self.coding={'rework':self.value,'edit_scope':SCOPE}
        self.worktree={'backlog_id':TASK,'workspace_type':'implementation-'+SID}
        self.store=SimpleNamespace(database=Path('/unused'))
        self.receipt={'kind':'independent_quality_rejection','successor_session':SID,
                      'review_digest':digest(self.value),'successor_goal_digest':'goal'}
        self.claim={'session_id':SID,'machine_id':'machine','feature_branch':'rig/rig-build/implementation-rework-example/rig-0020-11','commit':'b'*40}

    def test_feedback_contains_prior_diff_and_requires_exact_scope(self):
        output=qr.prompt_feedback(self.value,TASK,SCOPE)
        self.assertEqual(output['feedback'],self.value['feedback'])
        self.assertEqual(output['rejected_diff'],self.value['rejected_diff'])
        self.assertIn('complete scoped postimages',output['instruction'])
        for task,scope in [('different',SCOPE),(TASK,SCOPE[:1])]:
            with self.assertRaisesRegex(ValueError,'rework_context_identity_invalid'):
                qr.prompt_feedback(self.value,task,scope)

    def test_empty_and_oversized_feedback_rejected(self):
        for bad in ('','x'*2049,'a\0b'):
            with self.assertRaisesRegex(ValueError,'rework_context_sensitive_or_oversized'):
                qr.prompt_feedback({**self.value,'feedback':bad},TASK,SCOPE)

    def test_runtime_requires_native_context(self):
        with self.assertRaisesRegex(ValueError,'rework_native_authority_required'):
            qr.runtime_check(ROOT,self.store,self.coding,self.worktree)

    def test_transfer_requires_retirement_exact_digest_and_claim(self):
        with patch('engine.session_retirement.retirement',return_value=self.receipt) as retirement, \
             patch('engine.grants.envelope_fingerprint',return_value='goal'), \
             patch('engine.task_claims.inspect_claim',return_value=self.claim) as inspect, \
             patch('engine.quality_rework.git',return_value='a'*40) as git:
            result=qr.transferred(ROOT,self.store,self.parent,self.coding,self.worktree)
            self.assertEqual(result['status'],'acquired')
            for invalid in (None,{**self.receipt,'successor_session':'other'},
                            {**self.receipt,'review_digest':'x'},
                            {**self.receipt,'successor_goal_digest':'changed'}):
                retirement.return_value=invalid
                with self.assertRaisesRegex(ValueError,'rework_retirement_not_proven'):
                    qr.transferred(ROOT,self.store,self.parent,self.coding,self.worktree)
            retirement.return_value=self.receipt
            for invalid in (None,{**self.claim,'session_id':'old'},{**self.claim,'feature_branch':'main'}):
                inspect.return_value=invalid
                with self.assertRaisesRegex(ValueError,'rework_transferred_claim_not_proven'):
                    qr.transferred(ROOT,self.store,self.parent,self.coding,self.worktree)
            inspect.return_value=self.claim
            git.return_value='f'*40
            with self.assertRaisesRegex(ValueError,'rework_transferred_claim_not_proven'):
                qr.transferred(ROOT,self.store,self.parent,self.coding,self.worktree)

    def test_modified_feedback_is_not_authorised(self):
        self.value['feedback']='a changed decision'
        with patch('engine.session_retirement.retirement',return_value=self.receipt), \
             patch('engine.grants.envelope_fingerprint',return_value='goal'), \
             patch('engine.task_claims.inspect_claim') as inspect:
            with self.assertRaisesRegex(ValueError,'rework_retirement_not_proven'):
                qr.transferred(ROOT,self.store,self.parent,self.coding,self.worktree)
            inspect.assert_not_called()

    def test_reviewed_preview_preserves_provider_budget_and_scope(self):
        budget={'max_invocations':1,'max_retries':0}
        prior={'coding':{'edit_scope':SCOPE,'budget':budget,'provider':'openai','model':'subscription-default'}}
        old={'coordination':self.parent['coordination'],'workspace_root':'/w','worktree_root':'/w/trees'}
        parent={**self.parent,**old,'initial_baseline_sha':'a','controller_commit':'a',
                'limits':{'max_provider_invocations':1,'max_retries':0}}
        payload={'coding':{**prior['coding'],'rework':self.value},'max_ai_invocations':1,
                 'worktree':self.worktree,'integration':{'workspace_type':'integration-'+SID,'backlog_id':TASK}}
        with patch('engine.quality_rework.review',return_value=(self.value,old,prior,self.claim)):
            self.assertEqual(qr.validate_preview(ROOT,parent,payload),(old,self.claim))
            for bad in ({**payload,'coding':{**payload['coding'],'budget':{'max_invocations':2}}},
                        {**payload,'coding':{**payload['coding'],'edit_scope':['other']}},
                        {**payload,'integration':{'workspace_type':'integration','backlog_id':TASK}}):
                with self.assertRaisesRegex(ValueError,'rework_preview_identity_changed'):
                    qr.validate_preview(ROOT,parent,bad)

    def test_real_git_claim_transfer_preserves_parent_and_moves_feature_branch(self):
        import tempfile
        from engine.task_claims import acquire,transfer_claim,read_claim
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);remote=base/'remote';local=base/'local'
            remote.mkdir();local.mkdir()
            qr.git(remote,'init','--bare');qr.git(local,'init')
            (local/'file').write_text('initial')
            qr.git(local,'add','file')
            qr.git(local,'-c','user.name=Fixture','-c','user.email=fixture@invalid','commit','-m','seed')
            qr.git(local,'remote','add','origin',str(remote))
            old=acquire(local,'origin',TASK,'machine','old','rig/old')
            self.assertEqual(old['status'],'acquired')
            new=transfer_claim(local,'origin',TASK,expected_commit=old['commit'],machine_id='machine',
                               old_session_id='old',new_session_id=SID,feature_branch='rig/old',
                               new_feature_branch='rig/rework')
            self.assertEqual(new['status'],'transferred')
            self.assertEqual(new['feature_branch'],'rig/rework')
            self.assertEqual(qr.git(local,'rev-parse',new['commit']+'^'),old['commit'])
            self.assertEqual(read_claim(local,'origin',TASK),new['commit'])
            stale=transfer_claim(local,'origin',TASK,expected_commit=old['commit'],machine_id='machine',
                               old_session_id='old',new_session_id='other',feature_branch='rig/old',
                               new_feature_branch='rig/other')
            self.assertNotEqual(stale['status'],'transferred')
            self.assertEqual(read_claim(local,'origin',TASK),new['commit'])
