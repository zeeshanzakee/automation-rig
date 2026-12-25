"""Focused, offline goal scheduling and owner-only operation tests."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine.backlog import flatten_items
from engine.budgets import DurableBudgetStore
from engine.dependency_queue import goal_candidates, pending_dependencies
from engine.goal_authority import approve_goal
from engine.session_prepare import preview, write_preview
from engine.session_retirement import preview_retirement, retire, retirement
from engine.state import ExecutionStateStore
from engine.approvals import ApprovalStore

ROOT=Path(__file__).resolve().parents[1]


def row(tid,deps=(),status='proposed',**kwargs):
    return {'id':tid,'dependencies':list(deps),'status':status,'milestone_ref':'M',
            'type':'implementation','dispatchable':True,**kwargs}


def readiness(*blockers,status='proposed'):
    return SimpleNamespace(status=status,dor_passed=not blockers,blockers=blockers)


class DependencyTests(unittest.TestCase):
    def test_three_story_goal_recomputes_after_verified_source(self):
        a,b,c=row('a'),row('b',['a']),row('c',['b'])
        backlog={'items':[c,b,a]}
        result,wait=goal_candidates(backlog,['c','b','a'],
            {'a':readiness(),'b':readiness('dependency_not_verified'),'c':readiness('dependency_not_verified')},'M')
        self.assertEqual([t['id'] for t in result],['c','b','a'])
        self.assertEqual(wait,{'b':['a'],'c':['b']})
        self.assertEqual(pending_dependencies(backlog,['a','b','c']),wait)
        a['status']='active'
        self.assertEqual(pending_dependencies(backlog,['b','c']),wait)
        a['status']='verified'
        self.assertEqual(pending_dependencies(backlog,['b','c']),{'c':['b']})
        b['status']='verified'
        self.assertEqual(pending_dependencies(backlog,['c']),{})
    def test_unapproved_dependency_external_cycle_and_other_blockers_not_admitted(self):
        items=[row('a',['outside']),row('b',['a']),row('c',['d']),row('d',['c']),
               row('e'),row('f',['e']),row('g',status='blocked'),row('h',dispatchable_override=False)]
        items[-1]['dispatchable']=False
        ready={t['id']:readiness('dependency_not_verified') for t in items}
        ready['e']=readiness('planning_baseline_invalid')
        ready['g']=readiness(status='blocked');ready['h']=readiness()
        items.append(row('outside'))
        candidates,_=goal_candidates({'items':items},list(ready),ready,'M')
        self.assertEqual(candidates,[])


class OwnerApprovalTests(unittest.TestCase):
    def test_real_preview_frozen_batch_and_no_provider(self):
        with TemporaryDirectory() as tmp:
            temp=Path(tmp);workspace=temp/'workspace';workspace.mkdir()
            primary=workspace/'primary';primary.mkdir();root=workspace/'controller'
            for name in ['rig-build','governance','config','contracts','tools','agents','skills','workflows']:
                shutil.copytree(ROOT/name,primary/name,ignore=shutil.ignore_patterns('__pycache__','.venv'))
            bpath=primary/'rig-build/backlog.json';backlog=json.loads(bpath.read_text())
            task=next(t for t in flatten_items(backlog) if t['id']=='RIG-0002.5')
            later=next(t for t in flatten_items(backlog) if t['id']=='RIG-0002.6')
            task.update(status='proposed',evidence_status='not_run')
            for field in ('evidence_ref','implementation_evidence_ref'):task.pop(field,None)
            for item in flatten_items(backlog):
                record=item.get('defect_record') or {}
                for target in (task,later):
                    if (target['id'] in record.get('affected_refs',[]) and target['id'] in item.get('related_backlog_refs',[])
                            and not set(record['scope']).issubset(target['files_to_modify'])):
                        record['affected_refs'].remove(target['id']);item['related_backlog_refs'].remove(target['id'])
            bpath.write_text(json.dumps(backlog,indent=2)+'\n')
            shutil.copy2(ROOT/'AGENTS.md',primary/'AGENTS.md')
            (primary/'engine').mkdir();shutil.copy2(ROOT/'engine/vector.py',primary/'engine/vector.py')
            def git(repo,*args):return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.PIPE,text=True)
            git(primary,'init');git(primary,'add','.');git(primary,'-c','user.name=Test','-c','user.email=test@invalid','commit','-m','base')
            git(primary,'worktree','add','-b','controller',str(root))
            source=workspace/'source';trees=workspace/'trees';trees.mkdir()
            git(root,'worktree','add','-b','source',str(source))
            interpreter=temp/'venv/bin/python';interpreter.parent.mkdir(parents=True)
            interpreter.write_text('fixture');(interpreter.parent.parent/'pyvenv.cfg').write_text('fixture')
            cli=temp/'bin/codex';cli.parent.mkdir();cli.write_text('#!/bin/sh\nexit 99\n');cli.chmod(0o700)
            state=temp/'state';tid=task['id']
            route={'decision':'execute','task_id':tid,'agent_id':'idris','approval_required':False,
                   'invocation_budget':{'max_input_tokens':1000,'max_output_tokens':200,'timeout_seconds':60},
                   'selected':{'provider':'openai','model':'subscription-default','transport':'cli','billing':'subscription',
                               'max_input_tokens':1000,'max_output_tokens':200,'max_seconds':60}}
            with patch.dict(os.environ,{'AUTOMATION_RIG_STATE_DIR':str(state),'PATH':str(cli.parent)+os.pathsep+os.environ['PATH']}):
                bundle=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid,later['id']],
                               routing={tid:route,later['id']:{**route,'task_id':later['id']}},session_id='goal-fixture',standalone=True,
                               author_name='Fixture',author_email='test@invalid',max_context_bytes=65536)
                folder=write_preview(bundle,root);path=folder/'preview.json'
                digest=bundle['parent_approval']['envelope_fingerprint']
                self.assertNotIn('execution_plan_mode',bundle['parent'])
                self.assertEqual(bundle['deferred_dependencies'],{later['id']:[tid]})
                self.assertEqual(bundle['coding_context_previews'][later['id']]['status'],'deferred_until_dependencies_verified')
                with self.assertRaisesRegex(ValueError,'reviewed_envelope_identity_mismatch'):
                    approve_goal(path,'Owner','wrong',root)
                plan=folder/f'{tid}.json';original=plan.read_bytes();plan.write_bytes(original+b' ')
                with self.assertRaisesRegex(ValueError,'plan_changed'):
                    approve_goal(path,'Owner',digest,root)
                plan.write_bytes(original)
                result=approve_goal(path,'Owner',digest,root)
                self.assertEqual(result['status'],'goal_approved')
                self.assertEqual(len(result['records']),5)
                self.assertEqual(result['provider_invocations'],0)
                self.assertFalse(result['quality_merge_acceptance_release_approved'])
                from engine.runtime_paths import shared_state_database
                db=ApprovalStore(shared_state_database(root).parent/'approvals.db',read_only=True)
                self.assertEqual(db.lookup('goal-fixture-0-provider')['action'],'ai.execute_coding')
                self.assertEqual(db.lookup('goal-fixture-1-provider')['action'],'ai.execute_coding')
                self.assertEqual(db.lookup('goal-fixture-owner')['approval_kind'],'permission_grant')
                self.assertTrue(all(r['status']=='already_stored' for r in approve_goal(path,'Owner',digest,root)['records']))
                self.assertEqual(list(trees.iterdir()),[])
                self.assertEqual(git(root,'status','--porcelain'),'')
                self.assertEqual(git(source,'status','--porcelain'),'')

                # A corrective plan uses the same registered route, a unique
                # branch and exact prior diff as context, not a provider call here.
                state.mkdir(exist_ok=True)
                machine=state/'machine-id';machine.write_text('fixture-machine');machine.chmod(0o600)
                rework={'proof':{'old_session':'prior-fixture'},'task_id':tid,
                        'edit_scope':task['files_to_modify'],'feedback':'Fix the observed missing check.',
                        'rejected_diff':'diff --git a/example b/example\n-old\n+new'}
                repair=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],
                               routing={tid:route},session_id='rework-fixture',remote='origin',
                               author_name='Fixture',author_email='test@invalid',max_context_bytes=65536,rework=rework)
                native=repair['plans'][tid]['input']
                self.assertEqual(native['worktree']['workspace_type'],'implementation-rework-fixture')
                self.assertEqual(native['integration']['workspace_type'],'integration-rework-fixture')
                self.assertEqual(native['coding']['rework'],rework)
                self.assertEqual(repair['parent']['limits']['max_provider_invocations'],1)
                self.assertIn('independent_rework',repair['coding_context_previews'][tid]['component_bytes'])
                self.assertFalse(repair['approvals_issued'])
                self.assertEqual(list(trees.iterdir()),[])

                # A normal independent Git commit, with new implementation and test.
                # No provider executable is needed for the external route.
                external_tree=workspace/'contribution'
                git(primary,'worktree','add','-b','external-contribution',str(external_tree))
                (external_tree/'engine/knowledge').mkdir()
                (external_tree/'engine/knowledge/indexer.py').write_text('value = 1\n')
                (external_tree/'tests').mkdir()
                (external_tree/'tests/test_knowledge.py').write_text('def test_fixture():\n    assert True\n')
                git(external_tree,'add','engine/knowledge/indexer.py','tests/test_knowledge.py')
                git(external_tree,'-c','user.name=Fixture','-c','user.email=test@invalid','commit','-m','External contribution')
                commit=git(external_tree,'rev-parse','HEAD').strip()
                with patch('engine.session_prepare.shutil.which',side_effect=lambda name:None if name=='codex' else '/usr/bin/git'):
                    external=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',
                                     task_ids=[tid],routing={},external_commit=commit,session_id='external-fixture',
                                     standalone=True,author_name='Fixture',author_email='test@invalid',max_context_bytes=1024)
                self.assertEqual(external['parent']['limits']['max_provider_invocations'],0)
                self.assertEqual(external['parent']['limits']['max_input_tokens'],0)
                self.assertEqual(external['parent']['limits']['max_output_tokens'],0)
                self.assertEqual(external['provider_approval_previews'],{})
                self.assertEqual(external['coding_context_previews'][tid]['provider_prompt_bytes'],0)
                self.assertEqual(external['plans'][tid]['input']['coding']['deterministic_edit']['origin_commit'],commit)
                self.assertFalse(any(c['scope'].get('tool_id')=='ai.execute_coding_task' and
                                     c['permission'] not in {'filesystem.read','filesystem.write','filesystem.create'}
                                     for c in external['parent']['capabilities']))
                efolder=write_preview(external,root)
                reviewed=approve_goal(efolder/'preview.json','Owner',external['parent_approval']['envelope_fingerprint'],root)
                self.assertEqual(len(reviewed['records']),2)
                self.assertIsNone(db.lookup('external-fixture-0-provider'))
                self.assertEqual(list(trees.iterdir()),[])


class RetirementTests(unittest.TestCase):
    def test_old_receipts_immutable_and_claim_retained(self):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/'rig.db';store=ExecutionStateStore(db)
            sid='old-fixture';key='continuation:'+sid
            budget=DurableBudgetStore(db,'fixture')
            limits=dict(max_stories=2,max_duration_seconds=3600,max_provider_invocations=2,
                        max_input_tokens=32768,max_output_tokens=8192,max_cost_microusd=0)
            future=(datetime.now(timezone.utc)+timedelta(minutes=5)).timestamp()
            expired=(datetime.now(timezone.utc)-timedelta(minutes=5)).timestamp()
            budget.begin_session(key,limits,future)
            budget.reserve_session_effect(key,'provider:exec',invocations=1,input_tokens=16384,output_tokens=4096)
            budget.settle_session_effect(key,'provider:exec',input_tokens=14722,output_tokens=6416,
                                        cost_microusd=None,subscription_no_metered_charge=True)
            claim={'commit':'old-claim','task_id':'RIG-0002.6'}
            run=store.begin_execution(key,{'envelope':{'expires_at':datetime.fromtimestamp(expired,timezone.utc).isoformat()}},{})
            store.start_step(run.execution_id,'session',idempotent=True,checkpoint={
                'active':{'task_id':'RIG-0002.6','remote_claim':claim},'reason_code':'session_accounting_reconciliation_required'})
            store.interrupt_step(run.execution_id)
            with sqlite3.connect(db) as c:
                c.execute('UPDATE continuation_budgets SET expires_at=?,unknown=1 WHERE session_id=?',(expired,key))
                c.execute('INSERT INTO ai_budget_executions(execution_id,budget_json,gateway_id,started_at,generation_attempts) VALUES(?,?,?,?,?)',
                          ('exec','{}','fixture',expired,1))
                c.execute('CREATE TABLE usage_event_keys(event_key TEXT PRIMARY KEY,payload_json TEXT,event_id TEXT)')
                for status in ('started','succeeded'):
                    c.execute('INSERT INTO usage_event_keys VALUES(?,?,?)',(status,json.dumps({
                        'execution_id':'exec','attempt_id':'exec:1','status':status,'transport':'cli',
                        'billing_type':'subscription','input_tokens':14722,'output_tokens':6416}),status))
            def snapshot():
                with sqlite3.connect(db) as c:
                    return [c.execute(f'SELECT * FROM {table}').fetchall() for table in
                            ('executions','continuation_budgets','continuation_reservations','ai_budget_executions','usage_event_keys')]
            before=snapshot()
            review=preview_retirement(db,sid)
            self.assertEqual(review['known_overruns'][0]['excess'],{'output_tokens':2320})
            self.assertEqual(review['retained_claim'],claim)
            with self.assertRaisesRegex(ValueError,'reviewed_execution_identity_mismatch'):
                retire(db,sid,'wrong','Owner')
            self.assertEqual(before,snapshot())
            receipt=retire(db,sid,run.execution_id,'Owner')
            self.assertEqual(receipt['status'],'retired')
            self.assertEqual(retirement(db,sid),receipt)
            self.assertEqual(retire(db,sid,run.execution_id,'Owner'),receipt)
            self.assertEqual(before,snapshot())
            self.assertFalse(receipt['claim_mutation'])


if __name__=='__main__':unittest.main()
