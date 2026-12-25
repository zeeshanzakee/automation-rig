"""Focused recovery checks; fixtures confer no live operator authority."""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from engine import retained_continuation as rc
from engine.operation_authority import task_authority_context
from engine.operator_session import validate_envelope
from engine.session_prepare import validate_pending_input
from engine.state import ExecutionStateStore

ROOT=Path(__file__).resolve().parents[1]
TASK='RIG-0002.5'
OLD='trial-fixture'
NEW='retained-fixture'
KEY='continuation:'+OLD
EXEC='trial-fixture-0'
BRANCH='rig/rig-build/implementation/rig-0002-5'
HASH='a'*64
COMMIT='b'*40


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve()
        self.state=self.base/'state'
        self.state.mkdir(mode=0o700)
        self.env=patch.dict(os.environ,{'AUTOMATION_RIG_STATE_DIR':str(self.state)})
        self.env.start(); self.addCleanup(self.env.stop)
        self.store=ExecutionStateStore(self.state/'state/rig.db')
        self.expiry=(datetime.now(timezone.utc)-timedelta(hours=1)).timestamp()
        self.db=self.store.database
        with sqlite3.connect(self.db) as c:
            c.executescript("""
              CREATE TABLE continuation_budgets(session_id TEXT PRIMARY KEY, expires_at REAL,
                unknown INTEGER, invocations INTEGER, stories INTEGER, input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,cost_microusd INTEGER DEFAULT 0,limits_json TEXT);
              CREATE TABLE continuation_reservations(session_id TEXT,effect_key TEXT,
                settled INTEGER, actual_json TEXT,reservation_json TEXT);
              CREATE TABLE ai_budget_executions(execution_id TEXT,generation_attempts INTEGER,
                in_flight INTEGER,blocked INTEGER);
              CREATE TABLE ai_execution_leases(execution_id TEXT);
              CREATE TABLE usage_event_keys(event_key TEXT,payload_json TEXT);
            """)
            c.execute('INSERT INTO continuation_budgets(session_id,expires_at,unknown,invocations,stories) VALUES (?,?,?,?,?)',(KEY,self.expiry,0,1,1))
            actual=dict(ambiguous=False,billing_type='subscription',metered_exposure_microusd=0,input_tokens=20604,output_tokens=5881)
            c.execute('INSERT INTO continuation_reservations VALUES (?,?,?,?,?)',
                      (KEY,'provider:'+EXEC,1,json.dumps(actual),json.dumps({'invocations':1})))
            c.execute('INSERT INTO continuation_reservations VALUES (?,?,?,?,?)',
                      (KEY,'story',0,None,json.dumps({'invocations':0})))
            c.execute('INSERT INTO ai_budget_executions VALUES (?,?,?,?)',(EXEC,1,0,0))
            for phase in ('started','succeeded'):
                c.execute('INSERT INTO usage_event_keys VALUES (?,?)',(EXEC+phase,json.dumps(
                    dict(execution_id=EXEC,attempt_id=EXEC+':1',transport='cli',status=phase,billing_type='subscription',input_tokens=20604,output_tokens=5881))))
        self.origin=dict(old_session=OLD,old_execution_id='parent',native_execution_id='native',
            worktree_execution_id='worktree',implementation_execution_id='implement',test_execution_id='test',
            candidate_fingerprint=HASH,test_evidence_ref='rig-build/builds/RIG-0002/evidence/noah.json',
            old_claim_commit=COMMIT,accounting_digest=HASH,receipt_digest=HASH)
        self.coord=dict(remote='origin',machine_id='fixture-machine',canonical_ref='refs/heads/main')
        self.claim=dict(commit=COMMIT,session_id=OLD,machine_id='fixture-machine',task_id=TASK,feature_branch=BRANCH)

    def test_accounting_is_reproducible_and_read_only(self):
        before=self.db.read_bytes()
        first=rc.accounting(self.store,KEY,EXEC,self.expiry)
        self.assertEqual(first,rc.accounting(self.store,KEY,EXEC,self.expiry))
        self.assertEqual(before,self.db.read_bytes())

    def test_unexpired_accounting_requires_explicit_review_mode(self):
        future=(datetime.now(timezone.utc)+timedelta(hours=1)).timestamp()
        with sqlite3.connect(self.db) as c:
            c.execute('UPDATE continuation_budgets SET expires_at=?',(future,))
        with self.assertRaisesRegex(ValueError,'retained_session_accounting_invalid'):
            rc.accounting(self.store,KEY,EXEC,future)
        before=self.db.read_bytes()
        self.assertTrue(rc.accounting(self.store,KEY,EXEC,future,allow_unexpired=True))
        self.assertEqual(before,self.db.read_bytes())

    def test_ambiguous_and_live_provider_effects_fail_closed(self):
        for update in ('UPDATE continuation_budgets SET unknown=1',
                       'UPDATE ai_budget_executions SET in_flight=1',
                       "INSERT INTO ai_execution_leases VALUES ('trial-fixture-0')",
                       "UPDATE continuation_reservations SET settled=0 WHERE effect_key LIKE 'provider:%'"):
            # Keep one pytest/JUnit testcase per collected test method.
            with sqlite3.connect(self.db) as c:
                c.execute('BEGIN')
                c.execute(update)
                c.commit()
            with self.assertRaises(ValueError):
                rc.accounting(self.store,KEY,EXEC,self.expiry)
            with sqlite3.connect(self.db) as c:
                c.execute('UPDATE continuation_budgets SET unknown=0')
                c.execute('UPDATE ai_budget_executions SET in_flight=0')
                c.execute('DELETE FROM ai_execution_leases')
                c.execute("UPDATE continuation_reservations SET settled=1 WHERE effect_key LIKE 'provider:%'")

    def test_expired_zero_provider_accounting_is_read_only_and_fails_closed(self):
        key='continuation:'+NEW
        effect=key+':story:'+TASK
        with sqlite3.connect(self.db) as c:
            limits=dict(max_stories=1,max_provider_invocations=0,max_input_tokens=0,
                        max_output_tokens=0,max_cost_microusd=0)
            c.execute('INSERT INTO continuation_budgets(session_id,expires_at,unknown,invocations,stories,limits_json) VALUES (?,?,?,?,?,?)',
                      (key,self.expiry,0,0,1,json.dumps(limits)))
            c.execute('INSERT INTO continuation_reservations VALUES (?,?,?,?,?)',
                      (key,effect,0,None,json.dumps(dict(stories=1,invocations=0,input_tokens=0,output_tokens=0,cost_microusd=0))))
        before=self.db.read_bytes()
        d=rc.zero_handover_accounting(self.store,key,effect,self.expiry)
        self.assertEqual(d,rc.zero_handover_accounting(self.store,key,effect,self.expiry))
        self.assertEqual(before,self.db.read_bytes())
        with sqlite3.connect(self.db) as c:
            c.execute('INSERT INTO ai_execution_leases VALUES (?)',(NEW+'-0',))
        with self.assertRaisesRegex(ValueError,'retained_handover_provider_effect_present'):
            rc.zero_handover_accounting(self.store,key,effect,self.expiry)
        with sqlite3.connect(self.db) as c:
            c.execute('DELETE FROM ai_execution_leases')
            c.execute('UPDATE continuation_budgets SET invocations=1 WHERE session_id=?',(key,))
        with self.assertRaisesRegex(ValueError,'retained_handover_accounting_not_zero'):
            rc.zero_handover_accounting(self.store,key,effect,self.expiry)

    def test_native_authority_required(self):
        with self.assertRaisesRegex(ValueError,'retained_native_authority_required'):
            rc.recover(ROOT,self.store,self.origin,{},{},"arbitrary")

    def test_transferred_claim_must_exist_and_have_exact_parent(self):
        p=self.state/'machine-id';p.write_text('fixture-machine');p.chmod(0o600)
        successor={**self.claim,'session_id':NEW,'commit':'c'*40}
        with patch('engine.task_claims.inspect_claim',return_value=None),              patch('engine.task_claims.acquire') as acquire:
            with self.assertRaisesRegex(ValueError,'retained_claim_transfer_not_proven'):
                rc.transferred_claim(ROOT,self.coord,TASK,NEW,self.origin,BRANCH)
            acquire.assert_not_called()
        with patch('engine.task_claims.inspect_claim',return_value=successor),              patch('engine.task_claims.remote_story_status',return_value='ready'),              patch.object(rc,'git',return_value='d'*40):
            with self.assertRaisesRegex(ValueError,'retained_claim_transfer_not_proven'):
                rc.transferred_claim(ROOT,self.coord,TASK,NEW,self.origin,BRANCH)
        with patch('engine.task_claims.inspect_claim',return_value=successor),              patch('engine.task_claims.remote_story_status',return_value='ready'),              patch.object(rc,'git',return_value=COMMIT):
            self.assertEqual(rc.transferred_claim(ROOT,self.coord,TASK,NEW,self.origin,BRANCH)['status'],'acquired')

    def test_recover_rejects_expanded_provider_authority_and_mutated_proof(self):
        old={'session_id':OLD,'initial_baseline_sha':COMMIT,'target_fingerprint':HASH,'coordination':self.coord}
        zero={'max_provider_invocations':0,'max_input_tokens':0,'max_output_tokens':0,'max_cost_microusd':0}
        parent={**old,'session_id':NEW,'limits':zero,'capabilities':[]}
        child={**parent,'session_id':NEW+'-0'}
        worktree={'repository_path':'/new','backlog_id':TASK}
        coding={'execution_id':EXEC}
        payload={'worktree':{**worktree,'repository_path':'/old'},'coding':coding}
        ctx=dict(parent=parent,task=child,task_id=TASK,state_store=self.store,source_root='/new',
                 effect='continuation:'+NEW+':story:'+TASK,admission=lambda:None)
        candidate={'worktree_path':'/candidate'}
        tests={'status':'passed'}
        successor={**self.claim,'session_id':NEW,'commit':'c'*40}
        current=SimpleNamespace(steps=[{'checkpoint':{'active':{'remote_claim':successor}}}])
        token=task_authority_context.set(ctx)
        self.addCleanup(task_authority_context.reset,token)
        with patch.object(rc,'historical',return_value=(self.origin,old,payload,candidate,tests,self.claim,['tests/test_knowledge.py'])),              patch.object(self.store,'get_execution_by_key',return_value=current),              patch.object(rc,'git',return_value=COMMIT):
            key=ctx['effect']+':native'
            out=rc.recover(ROOT,self.store,self.origin,worktree,coding,key)
            self.assertEqual(out['implementation']['trace']['ai_invocations'],0)
            self.assertEqual(out['testing']['output'],tests)
            self.assertEqual(out['testing']['test_targets'],['tests/test_knowledge.py'])
            with self.assertRaisesRegex(ValueError,'retained_reviewed_origin_mismatch'):
                rc.recover(ROOT,self.store,{**self.origin,'candidate_fingerprint':'f'*64},worktree,coding,key)
            child['limits']={**zero,'max_provider_invocations':1}
            with self.assertRaisesRegex(ValueError,'retained_zero_provider_authority_required'):
                rc.recover(ROOT,self.store,self.origin,worktree,coding,key)
            child['limits']=zero
            child['capabilities']=[{'scope':{'tool_id':'ai.execute_coding_task'},'permission':'process.execute'}]
            with self.assertRaisesRegex(ValueError,'retained_zero_provider_authority_required'):
                rc.recover(ROOT,self.store,self.origin,worktree,coding,key)

    def test_historical_receipts_and_candidate_bytes_are_immutable(self):
        # Real Git identity and real SQLite rows, with a synthetic Noah
        # eligibility fixture. The archived real review is separately checked.
        repo=self.base/'repo';repo.mkdir()
        rc.git(repo,'init','-q')
        rc.git(repo,'config','user.name','Fixture')
        rc.git(repo,'config','user.email','fixture@example.invalid')
        (repo/'code.py').write_text('before\n')
        rc.git(repo,'add','code.py');rc.git(repo,'commit','-qm','seed')
        baseline=rc.git(repo,'rev-parse','HEAD')
        candidate=self.base/'trees/candidate';candidate.parent.mkdir()
        rc.git(repo,'worktree','add','-b',BRANCH,str(candidate),baseline)
        (candidate/'code.py').write_text('after\n')
        fp=rc.source_fingerprint(candidate)['digest']
        ref=self.origin['test_evidence_ref']
        evidence=candidate/ref;evidence.parent.mkdir(parents=True)
        record={'actor':'Noah','task_id':TASK,'source_fingerprint':{'digest':fp}}
        evidence.write_text(json.dumps(record))
        self.assertEqual(rc.source_fingerprint(candidate)['digest'],fp)
        worktree={'backlog_id':TASK,'target_path':str(candidate),'baseline_sha':baseline}
        coding={'execution_id':EXEC,'edit_scope':['code.py']}
        payload={'worktree':worktree,'coding':coding}
        env={'session_id':OLD,'expires_at':datetime.fromtimestamp(self.expiry,timezone.utc).isoformat(),
             'coordination':self.coord,'controller_commit':baseline,'task_allowlist':[TASK],
             'worktree_root':str(candidate.parent),'initial_baseline_sha':baseline,'target_fingerprint':HASH}
        parent_cp={'active':{'task_id':TASK,'phase':'selected','remote_claim':self.claim,'resolved_input':payload},
                   'completed':[],'reason_code':'independent_quality_approval_required:'+TASK}
        effect=KEY+':story:'+TASK
        last={'status':'paused','reason_code':'independent_quality_approval_required','ai_invocations':1,
              'candidate_path':str(candidate),'test_evidence_ref':ref,'source_fingerprint':fp}
        def insert(key,workflow,inp,cp,status='completed',**fields):
            task={'workflow':{'id':workflow},'input':inp,**fields}
            with sqlite3.connect(self.db) as c:
                c.execute('INSERT INTO executions VALUES (?,?,?,?,?,?,?, ?,?)',
                    (key,key,json.dumps(task),'{}',status,None,json.dumps([{'status':status,'checkpoint':cp}]),'fixture','fixture'))
        insert(KEY,'continue_backlog',{},parent_cp,'interrupted',envelope=env)
        insert(effect,'engineering_story',payload,{'phase':'engineering','last_native_result':last},'interrupted')
        insert(effect+':native:worktree','skill-delivery-prepare_worktree',worktree,
            {'output':{'status':'created','worktree_path':str(candidate),'baseline_sha':baseline,
                       'branch':BRANCH,'repository_id':rc.git(repo,'rev-parse','--path-format=absolute','--git-common-dir')}})
        insert(effect+':native:implement','skill-development-implement',
            {**coding,'worktree_path':str(candidate),'task_id':TASK},
            {'output':{'status':'succeeded','task_id':TASK,'execution_id':EXEC,'ai_invocations':1,
             'changed_files':[{'path':'code.py','sha256':hashlib.sha256((candidate/'code.py').read_bytes()).hexdigest()}]}})
        insert(effect+':native:test','skill-testing-execute_retained',{'workspace_root':str(candidate),'task_id':TASK,'test_targets':['tests/test_knowledge.py']},
            {'output':{'status':'passed','record_ref':ref,'evidence_record':record}})
        before=self.db.read_bytes()
        with patch.object(rc,'validate_candidate_test_run',return_value={'status':'eligible'}):
            proof,*_,targets=rc.historical(repo,self.store,OLD)
            self.assertEqual(targets,['tests/test_knowledge.py'])
            self.assertEqual(proof['candidate_fingerprint'],fp)
            self.assertEqual(before,self.db.read_bytes())
            # The adopted session keeps the original worktree, code and Noah
            # receipts, with its own expired zero-provider story reservation.
            newkey='continuation:'+NEW
            neweffect=newkey+':story:'+TASK
            limits=dict(max_stories=1,max_provider_invocations=0,max_input_tokens=0,
                        max_output_tokens=0,max_cost_microusd=0,paid_api_fallback=False)
            adopted_env={**env,'session_id':NEW,'limits':limits,'capabilities':[]}
            successor={**self.claim,'session_id':NEW,'commit':'c'*40}
            adopted={**payload,'retained_origin':proof,'max_ai_invocations':0}
            adopted_last={**last,'retained_origin':proof,'ai_invocations':0}
            adopted_cp={**parent_cp,'active':{**parent_cp['active'],
                'remote_claim':successor,'resolved_input':adopted,
                'plan':{'task_envelope':adopted_env}}}
            insert(newkey,'continue_backlog',{},adopted_cp,'interrupted',envelope=adopted_env)
            insert(neweffect,'engineering_story',adopted,
                   {'phase':'engineering','last_native_result':adopted_last},'interrupted')
            insert(neweffect+':native:bounded','bounded',{}, {},'interrupted')
            with sqlite3.connect(self.db) as c:
                c.execute('INSERT INTO continuation_budgets(session_id,expires_at,unknown,invocations,stories,limits_json) VALUES (?,?,?,?,?,?)',
                          (newkey,self.expiry,0,0,1,json.dumps(limits)))
                c.execute('INSERT INTO continuation_reservations VALUES (?,?,?,?,?)',
                          (newkey,neweffect,0,None,json.dumps(dict(stories=1,invocations=0,input_tokens=0,output_tokens=0,cost_microusd=0))))
            actual_git=rc.git
            def claim_git(root,*args):
                if args==('rev-parse',successor['commit']+'^'):return COMMIT
                return actual_git(root,*args)
            with patch.object(rc,'git',side_effect=claim_git):
                newproof,*_,newtargets=rc.historical(repo,self.store,NEW)
                self.assertEqual(newproof['old_session'],NEW)
                self.assertEqual(newproof['old_claim_commit'],successor['commit'])
                self.assertEqual(newproof['candidate_fingerprint'],fp)
                self.assertEqual(newproof['test_execution_id'],proof['test_execution_id'])
                self.assertEqual(newtargets,targets)
                self.assertNotEqual(newproof['accounting_digest'],proof['accounting_digest'])
                with self.assertRaisesRegex(ValueError,'retained_handover_cycle_or_depth'):
                    rc.historical(repo,self.store,NEW,_seen=(NEW,))
                insert(neweffect+':native:quality:fixture','quality',{}, {},'completed')
                with self.assertRaisesRegex(ValueError,'retained_handover_already_advanced'):
                    rc.historical(repo,self.store,NEW)
            (candidate/'code.py').write_text('tampered\n')
            with self.assertRaisesRegex(ValueError,'retained_implementation_bytes_changed'):
                rc.historical(repo,self.store,OLD)

    def test_preview_has_frozen_plan_and_zero_provider_permissions(self):
        workspace=self.base/'workspace';trees=workspace/'worktrees'/'old-candidates'
        trees.mkdir(parents=True)
        old_source=trees.parent/'old-source';old_source.mkdir()
        old=dict(workspace_id='rig-build',target_fingerprint=HASH,initial_baseline_sha=COMMIT,
            workspace_root=str(workspace),worktree_root=str(trees),stop_conditions=['expiry','revocation','invalid_evidence'],
            session_id=OLD,coordination=self.coord)
        worktree=dict(workspace_id='rig-build',workspace_type='implementation',backlog_id=TASK,
            workspace_root=str(workspace),repository_path=str(old_source),worktree_root=str(trees),
            target_path=str(trees/'candidate'),baseline_sha=COMMIT)
        interpreter=self.base/'venv/bin/python';interpreter.parent.mkdir(parents=True)
        interpreter.symlink_to(sys.executable)
        cfg=interpreter.parent.parent/'pyvenv.cfg';cfg.write_text('fixture')
        payload=dict(request=dict(request_id=EXEC,intent='rig_build',workspace_id='rig-build'),
            worktree=worktree,integration={**worktree,'workspace_type':'integration','target_path':str(trees/'old-integration')},
            coding=dict(execution_id=EXEC,budget=dict(max_invocations=1,max_retries=0)),source_root=str(old_source),
            milestone_id='MS-0.1',author_name='Fixture',author_email='fixture@example.invalid',
            interpreter_provision=dict(approved_interpreter=str(interpreter),expected_config_sha256=hashlib.sha256(cfg.read_bytes()).hexdigest()),
            max_ai_invocations=1,decisions_ref='rig-build/builds/RIG-0002/evidence/old-decisions.json',approval_wait_seconds=0)
        candidate={'worktree_path':worktree['target_path']}
        def fake_git(root,*args):
            if args[:2]==('worktree','add'):Path(args[4]).mkdir();return ''
            return COMMIT
        with patch.object(rc,'historical',return_value=(self.origin,old,payload,candidate,{},self.claim,['tests/test_knowledge.py'])),              patch.object(rc,'git',side_effect=fake_git),patch.object(rc,'verify_checkout',return_value=True),              patch.object(rc,'source_fingerprint',return_value={'digest':HASH}),              patch('engine.task_claims.inspect_claim',return_value=self.claim),              patch('engine.planning.load_planning_baseline'),              patch('engine.planning.evaluate_definition_of_ready',return_value=SimpleNamespace(dor_passed=True,status='ready')),              patch.object(rc.sys,'executable',str(interpreter)):
            result=rc.preview(ROOT,OLD,duration=600)
        b=json.loads(Path(result['preview_path']).read_text());parent=b['parent'];plan=b['plans'][TASK];child=plan['task_envelope']
        self.assertFalse(b['approvals_issued'])
        self.assertFalse(result['claim_transferred'])
        self.assertEqual(result['postcheck_targets'],['tests/test_knowledge.py'])
        self.assertNotIn('execution_plan_mode',parent)
        self.assertEqual(plan['input']['retained_origin'],self.origin)
        self.assertEqual(plan['input']['max_ai_invocations'],0)
        self.assertEqual(parent['execution_plans'][TASK]['sha256'],hashlib.sha256(Path(parent['execution_plans'][TASK]['path']).read_bytes()).hexdigest())
        self.assertEqual(b['provider_approval_previews'],{})
        for e in (parent,child):
            validate_envelope(e,ROOT)
            self.assertEqual(e['limits']['max_provider_invocations'],0)
            self.assertEqual(e['limits']['max_input_tokens'],0)
            self.assertTrue(all(not cap['permission'].startswith('ai.') and cap['scope'].get('tool_id')!='ai.execute_coding_task' for cap in e['capabilities']))
        self.assertTrue(validate_pending_input(plan['input'],ROOT,Path(result['source']),COMMIT))


if __name__=='__main__':
    unittest.main()
