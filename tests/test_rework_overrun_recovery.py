"""Offline real Git/ledger fixture for corrective proposal recovery."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from engine import rework_overrun_recovery as rec
from engine import retained_proposal_recovery as rp
from engine.retained_continuation import digest as old_digest
from engine.state import ExecutionStateStore
from engine.budgets import DurableBudgetStore
from engine.usage import UsageLedger
from engine.task_claims import acquire, transfer_claim, inspect_claim
from engine.proposal_retention import retain_proposal
from engine.runtime_paths import shared_state_database, runtime_grant_path
from engine.grants import envelope_fingerprint
from engine.planning import load_planning_baseline
from engine.backlog import flatten_items
from engine.self_build import build_coding_context
from engine.session_retirement import retirement, preview_retirement
from tools.ai.execute_coding_task import proposal_prompt, PROPOSAL_SCHEMA

ROOT=Path(__file__).resolve().parents[1]
git=rp.git_effect
TID='RIG-0020.11'


@unittest.skipUnless(os.name=='posix','POSIX claim fixture')
class CorrectiveOverrunTests(unittest.TestCase):
    def test_early_recovery_preserves_both_candidates_and_accounting(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ):
            top=Path(td).resolve(strict=True);workspace=top/'workspace';workspace.mkdir();root=workspace/'rig'
            git(workspace,'clone','-q','--shared',str(ROOT),str(root))
            # Recreate the historical input only in this disposable clone.
            # A verified story must remain ineligible in the real backlog.
            backlog_path = root / 'rig-build/backlog.json'
            backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
            story, = [item for item in flatten_items(backlog) if item["id"] == TID]
            story.update(status="proposed", evidence_status="not_run", evidence_ref=None)
            backlog_path.write_text(json.dumps(backlog, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
            git(root, "add", "--", "rig-build/backlog.json")
            tree=git(root, "write-tree")
            base=git(root,'commit-tree',tree,'-m','Fixture base',author=('Fixture','f@invalid'))
            git(root,'checkout','--detach',base)
            remote=top/'remote.git';remote.mkdir();git(remote,'init','--bare','-q')
            git(root,'remote','set-url','origin',str(remote));git(root,'push','origin','HEAD:refs/heads/main')
            state=top/'state';state.mkdir(mode=0o700);os.environ['AUTOMATION_RIG_STATE_DIR']=str(state)
            (state/'machine-id').write_text('fixture-machine');(state/'machine-id').chmod(0o600)
            db=shared_state_database(root);db.parent.mkdir(mode=0o700);store=ExecutionStateStore(db);db.chmod(0o600)
            trees=workspace/'trees';trees.mkdir();source=workspace/'source'
            old='rework-fixture';eid=old+'-0';key='continuation:'+old
            prior_branch='rig/rig-build/implementation/rig-0020-11'
            branch='rig/rig-build/implementation-'+old+'/rig-0020-11'
            original=trees/'original';candidate=trees/'corrective'
            git(root,'worktree','add','-b',prior_branch,str(original),base)
            git(root,'worktree','add','-b',branch,str(candidate),base)
            git(root,'worktree','add','-b','old-source',str(source),base)
            first=acquire(original,'origin',TID,'fixture-machine','original',prior_branch)
            claim=transfer_claim(source,'origin',TID,expected_commit=first['commit'],machine_id='fixture-machine',
                      old_session_id='original',new_session_id=old,feature_branch=prior_branch,new_feature_branch=branch)
            assert claim['status']=='transferred'
            # Actual active claim object uses the normal acquired projection.
            claim={**inspect_claim(root,'origin',TID),'status':'acquired'}
            budgets=DurableBudgetStore(db,'fixture')
            limits=dict(max_stories=1,max_duration_seconds=172800,max_provider_invocations=1,
                        max_input_tokens=16384,max_output_tokens=6000,max_cost_microusd=0)
            expiry=datetime.fromtimestamp(time.time()+86400,timezone.utc).timestamp()
            budgets.begin_session(key,limits,expiry)
            budgets.reserve_session_effect(key,'provider:'+eid,invocations=1,input_tokens=16384,output_tokens=6000)
            budget=dict(max_invocations=1,max_input_tokens=16384,max_output_tokens=6000,timeout_seconds=240,max_retries=0,max_local_context_bytes=40000)
            budgets.begin(eid,budget);assert budgets.reserve_generation(eid,16384,budget,6000)
            assert budgets.settle_subscription(eid,input_tokens=17846,output_tokens=2594)
            budgets.settle_session_effect(key,'provider:'+eid,input_tokens=17846,output_tokens=2594,cost_microusd=None,subscription_no_metered_charge=True)
            ledger=UsageLedger(db);event=dict(attempt_id=eid+':1',execution_id=eid,provider='openai',model='subscription-default',transport='cli',billing_type='subscription',task_id=TID,workflow_id='improve_rig',workspace_id='rig-build')
            ledger.record(dict(event,status='started'));ledger.record(dict(event,status='succeeded',input_tokens=17846,output_tokens=2594))
            trusted=load_planning_baseline(candidate);task=next(t for t in flatten_items(trusted.backlog) if t['id']==TID)
            value=dict(proof=dict(old_session='original',old_claim_commit=first['commit']),task_id=TID,
                       edit_scope=task['files_to_modify'],feedback='Fix the review finding.',rejected_diff='-old\n+new')
            coding=dict(execution_id=eid,approval_id=eid+'-provider',transport_mode='cli_only',provider='openai',
                        model='subscription-default',edit_scope=task['files_to_modify'],budget=budget,
                        reason='Owner-reviewed deterministic model route',rework=value,deterministic_edit=None,cancellation_token=eid)
            prompt,_=build_coding_context(task,trusted,coding['edit_scope'],['tests/test_operational_commission.py'],candidate,base,coding)
            entries={x['path']:x for x in json.loads(prompt)['source_context']['files']}
            files=[dict(path=n,previous_sha256=entries[n]['sha256'],exists=True) for n in sorted(coding['edit_scope'])]
            pp=json.loads(proposal_prompt(prompt,files))
            name='engine/operational_commission.py';before=next(line for line in (candidate/name).read_text().splitlines() if line.startswith('from __future__'))
            prop=dict(summary='Fixture only',changes=[dict(path=name,previous_sha256=entries[name]['sha256'],edits=[dict(before=before,after=before+' # corrective fixture')])])
            retain_proposal(db,session_id=key,execution_id=eid,attempt_id=eid+':1',candidate=candidate,task_id=TID,approval_id=eid+'-provider',budget=budget,prompt=pp,output=prop,usage=dict(input_tokens=17846,output_tokens=2594),schema=PROPOSAL_SCHEMA)
            env=dict(session_id=old,task_allowlist=[TID],limits=dict(limits,paid_api_fallback=False),initial_baseline_sha=base,workspace_root=str(workspace),worktree_root=str(trees),
                     coordination=dict(remote='origin',machine_id='fixture-machine',canonical_ref='refs/heads/main'),expires_at=datetime.fromtimestamp(expiry,timezone.utc).isoformat(),capabilities=[{'activation':'session'}])
            child=dict(env,session_id=eid,authority_role='task',capabilities=[{'activation':'task'}])
            venv=top/'venv';subprocess.check_call([sys.executable,'-m','venv','--without-pip',str(venv)])
            payload=dict(coding=coding,worktree=dict(target_path=str(candidate),backlog_id=TID,workspace_type='implementation-'+old),
                         integration=dict(workspace_type='integration-'+old),milestone_id='MS-0.2',source_root=str(source),
                         interpreter_provision={'approved_interpreter':str(venv/'bin/python')},author_name='Fixture',author_email='f@invalid')
            cp=dict(reason_code='session_known_budget_overrun',completed=[],active=dict(task_id=TID,phase='selected',remote_claim=claim,resolved_input=payload,plan=dict(input=payload,task_envelope=child)))
            run=store.begin_execution(key,dict(envelope=env),{})
            rejection=dict(status='retired',kind='independent_quality_rejection',successor_session=old,
                           review_digest=old_digest(value),successor_goal_digest=envelope_fingerprint(env))
            with sqlite3.connect(db) as c:
                c.execute('UPDATE executions SET status=?,steps_json=? WHERE execution_id=?',('interrupted',json.dumps([dict(checkpoint=cp)]),run.execution_id))
                c.execute('CREATE TABLE continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
                c.execute('INSERT INTO continuation_retirements VALUES(?,?)',('original',json.dumps(rejection)))
            inventory=runtime_grant_path(root);history=inventory.parent/'history';history.mkdir(parents=True)
            inventory.write_text(json.dumps({'grants':[]}))
            for e in (env,child):
                fp=envelope_fingerprint(e);(history/('released-'+fp+'.json')).write_text(json.dumps({'envelope_fingerprint':fp,'released_grant_ids':['envelope-'+fp+'-0']}))
            before_usage=budgets.inspect_session(db,key)
            with self.assertRaisesRegex(ValueError,'expired_session_required'):
                preview_retirement(db,old)
            fp=envelope_fingerprint(env)
            inventory.write_text(json.dumps({'grants':[{'grant_id':'envelope-'+fp+'-0'}]}))
            with self.assertRaisesRegex(ValueError,'stage_denial_grants_still_installed'):
                rec.prepare(root,old)
            self.assertIsNone(retirement(db,old))
            inventory.write_text(json.dumps({'grants':[]}))
            # A controller-only commit after the rejected proposal must not
            # change the exact reviewed story/coding context.
            (root/'docs'/'corrective-fixture.md').write_text('Unrelated controller change.\n')
            git(root,'add','docs/corrective-fixture.md')
            git(root,'commit','-qm','Unrelated controller change',author=('Fixture','f@invalid'))
            prepared=rec.prepare(root,old)
            self.assertEqual(prepared['provider_invocations'],0)
            self.assertEqual(prepared['limits']['max_provider_invocations'],0)
            self.assertIsNone(retirement(db,old))
            path=Path(prepared['preview'])
            with self.assertRaisesRegex(ValueError,'corrective_recovery_digest_mismatch'):
                rec.authorise(root,path,'Fixture','wrong')
            self.assertIsNone(retirement(db,old))
            self.assertEqual(inspect_claim(root,'origin',TID)['session_id'],old)
            result=rec.authorise(root,path,'Fixture',prepared['approval_digest'])
            self.assertEqual(result['status'],'corrective_recovery_authorised')
            self.assertEqual(rec.authorise(root,path,'Fixture',prepared['approval_digest']),result)
            new=inspect_claim(root,'origin',TID)
            self.assertEqual(new['session_id'],prepared['session_id'])
            self.assertEqual(git(root,'rev-parse',new['commit']+'^'),claim['commit'])
            self.assertEqual(budgets.inspect_session(db,key),before_usage)
            self.assertEqual(git(original,'branch','--show-current'),prior_branch)
            self.assertEqual(git(candidate,'branch','--show-current'),branch)
            self.assertEqual(git(candidate,'status','--porcelain'),'')
            bundle=json.loads(path.read_text());parent=bundle['parent'];inp=bundle['plans'][TID]['input']
            self.assertEqual(rec.transferred(root,store,parent,inp['coding'],inp['worktree'])['commit'],new['commit'])
            with self.assertRaisesRegex(ValueError,'corrective_recovery_retirement_not_proven'):
                rec.transferred(root,store,{**parent,'limits':{**parent['limits'],'max_provider_invocations':1}},inp['coding'],inp['worktree'])
