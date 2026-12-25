"""Offline recovery checks. No real provider, remote service or live grant."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from engine import retained_proposal_recovery as recovery
from engine.external_change import compile_change


@unittest.skipUnless(os.name=='posix','Native POSIX authority fixture')
class ProposalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.git('init','-q')
        self.file=self.root/'mod.py'
        self.file.write_text('def old():\n    return 1\n')
        self.file.chmod(0o644)
        self.git('add','mod.py')
        self.git('-c','user.name=Fixture','-c','user.email=f@invalid','commit','-qm','baseline')
        self.base=self.git('rev-parse','HEAD')
        self.original=self.file.read_text()
        self.before=recovery.sha(self.original.encode())
        self.files=[{'path':'mod.py','previous_sha256':self.before,'exists':True,'operation':'anchored_edits'}]
        self.entries={'mod.py':{'path':'mod.py','kind':'full','content':self.original,'sha256':self.before}}
        self.change={'path':'mod.py','previous_sha256':self.before,
                     'edits':[{'before':'return 1','after':'return 2'}]}
        self.proposal={'summary':'fixture','changes':[self.change]}

    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.root),*args],
                                       text=True,stderr=subprocess.PIPE).strip()

    def test_exact_reconstruction_and_detached_commit_keeps_candidate_clean(self):
        changes=recovery.reconstruct(self.root,self.proposal,self.files,self.entries)
        self.assertEqual(changes[0]['content'],self.original.replace('return 1','return 2'))
        commit=recovery.materialise(self.root,self.base,changes,{'proposal_sha256':'a'*64},('Fixture','f@invalid'))
        self.assertEqual(compile_change(self.root,self.base,commit,['mod.py'])['changes'],changes)
        self.assertEqual(self.git('rev-parse','HEAD'),self.base)
        self.assertEqual(self.git('status','--porcelain'),'')
        self.assertEqual(self.file.read_text(),self.original)

    def test_scope_hash_anchor_and_syntax_fail_closed(self):
        for change in ({**self.change,'path':'other.py'},
                       {**self.change,'previous_sha256':'0'*64},
                       {**self.change,'edits':[{'before':'missing','after':'2'}]},
                       {**self.change,'edits':[{'before':'return 1','after':'return ('}]}):
            with self.assertRaises(ValueError):
                recovery.reconstruct(self.root,{'summary':'fixture','changes':[change]},self.files,self.entries)
        with self.assertRaises(ValueError):
            recovery.reconstruct(self.root,{'summary':'fixture','changes':[self.change,self.change]},self.files,self.entries)
        with self.assertRaises(ValueError):
            recovery.reconstruct(self.root,{'summary':'fixture','changes':[]},self.files,self.entries)
        self.file.write_text(self.original+'# human edit\n')
        with self.assertRaisesRegex(ValueError,'proposal_candidate_preimage'):
            recovery.reconstruct(self.root,self.proposal,self.files,self.entries)

    def test_prepare_rejects_unreviewed_digest_before_git_or_remote_effect(self):
        with patch.object(recovery,'derive',return_value=({'proof':'fixture'},[],{}, {},{})), \
             patch.object(recovery,'materialise',side_effect=AssertionError('no write')):
            with self.assertRaisesRegex(ValueError,'proposal_review_digest_mismatch'):
                recovery.prepare(self.root,'old',self.root,self.root,self.root,Path('irrelevant'),
                    review_digest='bad',author_name='Fixture',author_email='f@invalid')

    def test_handover_rejects_wrong_new_digest_before_claim_effect(self):
        with patch.object(recovery,'approval_records',return_value=('reviewed',[])), \
             patch.object(recovery,'new_lock',side_effect=AssertionError('no lock')):
            with self.assertRaisesRegex(ValueError,'proposal_new_goal_digest_mismatch'):
                recovery.handover(self.root,'old',self.root/'preview.json','Fixture','wrong')

    def test_private_proposal_review_digest_changes_with_content(self):
        a={'changes':[{'postimage_sha256':'a'*64}]}
        b={'changes':[{'postimage_sha256':'b'*64}]}
        self.assertNotEqual(recovery.digest(a),recovery.digest(b))


if __name__=='__main__':unittest.main()
