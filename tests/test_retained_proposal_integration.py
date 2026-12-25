"""Offline commissioning fixture: real private ledger and local bare Git remote."""
import os,sys,subprocess,json,time,sqlite3,tempfile,unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
from engine import retained_proposal_recovery as r
from engine.state import ExecutionStateStore
from engine.budgets import DurableBudgetStore
from engine.usage import UsageLedger
from engine.task_claims import acquire,inspect_claim
from engine.proposal_retention import retain_proposal
from engine.session_retirement import retire
from engine.goal_authority import approve_goal
from engine.self_build import build_coding_context
from engine.planning import load_planning_baseline
from engine.runtime_paths import shared_state_database,shared_state_root
from tools.ai.execute_coding_task import proposal_prompt,PROPOSAL_SCHEMA
from engine.backlog import flatten_items
repo=Path(__file__).resolve().parents[1]
def git(path,*args):return r.git_effect(path,*args)
@unittest.skipUnless(os.name=='posix','Native POSIX authority fixture')
class RecoveryCommissioningFixture(unittest.TestCase):
    def test_expired_known_overrun_retires_and_transfers_exact_zero_provider_plan(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ):
            top=Path(td).resolve();workspace=top/'workspace';workspace.mkdir()
            root=workspace/'rig'; remote=top/'remote.git';remote.mkdir()
            git(remote,'init','--bare','-q')
            git(workspace,'clone','-q','--shared',str(repo),str(root))
            # CI shards use depth-one clones. Seed the local fixture with the
            # exact committed tree but no historical parents, so the new bare
            # remote need not accept a shallow update or fetch external history.
            tree=git(root,'rev-parse','HEAD^{tree}')
            base=r.git_effect(root,'commit-tree',tree,'-m','Fixture baseline',
                              author=('Fixture','f@invalid'))
            git(root,'checkout','--detach',base)
            assert git(root,'rev-parse','HEAD^{tree}')==tree
            git(root,'remote','set-url','origin',str(remote));git(root,'push','origin','HEAD:refs/heads/main')
            trees=workspace/'candidates';trees.mkdir();source=workspace/'session-source'
            candidate=trees/'old-0-candidate';branch='rig/rig-build/implementation/rig-0007-9'
            git(root,'worktree','add','-b',branch,str(candidate),base)
            # Simulate an intervening controller-only maintenance merge.
            (root/'docs'/'fixture-recovery-marker.md').write_text('Offline fixture only\n')
            git(root,'add','docs/fixture-recovery-marker.md')
            r.git_effect(root,'commit','-qm','Fixture controller update',author=('Fixture','f@invalid'))
            git(root,'push','origin','HEAD:refs/heads/main')
            current=git(root,'rev-parse','HEAD')
            git(root,'worktree','add','-b','fresh',str(source),current)
            old='old';tid='RIG-0007.9';eid=old+'-0';key='continuation:'+old
            state=top/'state';state.mkdir(mode=0o700)
            os.environ['AUTOMATION_RIG_STATE_DIR']=str(state)
            (state/'machine-id').write_text('fixture-machine');(state/'machine-id').chmod(0o600)
            db=shared_state_database(root);db.parent.mkdir(mode=0o700)
            store=ExecutionStateStore(db);db.chmod(0o600)
            budgets=DurableBudgetStore(db,'fixture-gateway')
            limits=dict(max_stories=1,max_duration_seconds=10800,max_provider_invocations=1,max_input_tokens=12000,max_output_tokens=6000,max_cost_microusd=0)
            expiry=time.time()+3600
            budgets.begin_session(key,limits,expiry)
            budgets.reserve_session_effect(key,'provider:'+eid,invocations=1,input_tokens=12000,output_tokens=6000)
            b=dict(max_invocations=1,max_input_tokens=12000,max_output_tokens=6000,timeout_seconds=240,max_retries=0,max_local_context_bytes=40000)
            budgets.begin(eid,b)
            assert budgets.reserve_generation(eid,12000,b,6000)
            assert budgets.settle_subscription(eid,input_tokens=14239,output_tokens=1110)
            budgets.settle_session_effect(key,'provider:'+eid,input_tokens=14239,output_tokens=1110,cost_microusd=None,subscription_no_metered_charge=True)
            ledger=UsageLedger(db);event=dict(attempt_id=eid+':1',execution_id=eid,provider='openai',model='subscription-default',transport='cli',billing_type='subscription',task_id=tid,workflow_id='improve_rig',workspace_id='rig-build')
            ledger.record(dict(event,status='started'));ledger.record(dict(event,status='succeeded',input_tokens=14239,output_tokens=1110))
            claim=acquire(candidate,'origin',tid,'fixture-machine',old,branch)
            trusted=load_planning_baseline(candidate);task=next(t for t in flatten_items(trusted.backlog) if t['id']==tid)
            coding=dict(execution_id=eid,approval_id=eid+'-provider',transport_mode='cli_only',provider='openai',model='subscription-default',edit_scope=task['files_to_modify'],budget=b,reason='Owner-reviewed deterministic model route')
            prompt,context=build_coding_context(task,trusted,coding['edit_scope'],['tests/test_foundation.py'],candidate,base,coding)
            entries={x['path']:x for x in json.loads(prompt)['source_context']['files']}
            names=sorted(coding['edit_scope']);files=[dict(path=n,previous_sha256=entries[n]['sha256'],exists=True) for n in names]
            pp=json.loads(proposal_prompt(prompt,files))
            content=(candidate/'pyproject.toml').read_text()
            before=next(line for line in content.splitlines() if line.startswith('version = '))
            prop=dict(summary='Fixture only',changes=[dict(path='pyproject.toml',previous_sha256=entries['pyproject.toml']['sha256'],edits=[dict(before=before,after=before+' # fixture only')])])
            retain_proposal(db,session_id=key,execution_id=eid,attempt_id=eid+':1',candidate=candidate,task_id=tid,approval_id=eid+'-provider',budget=b,prompt=pp,output=prop,usage=dict(input_tokens=14239,output_tokens=1110),schema=PROPOSAL_SCHEMA)
            expired=datetime.fromtimestamp(time.time()-30,timezone.utc)
            env=dict(session_id=old,task_allowlist=[tid],limits=dict(limits,paid_api_fallback=False),initial_baseline_sha=base,workspace_root=str(workspace),worktree_root=str(trees),coordination=dict(remote='origin',machine_id='fixture-machine',canonical_ref='refs/heads/main'),expires_at=expired.isoformat())
            payload=dict(coding=coding,worktree=dict(target_path=str(candidate),backlog_id=tid),milestone_id='MS-0.2')
            cp=dict(reason_code='session_known_budget_overrun',completed=[],active=dict(task_id=tid,phase='selected',remote_claim=claim,resolved_input=payload,plan=dict(input=payload)))
            run=store.begin_execution(key,dict(envelope=env),{})
            with sqlite3.connect(db) as c:
                c.execute('UPDATE executions SET status=?,steps_json=? WHERE execution_id=?',('interrupted',json.dumps([dict(checkpoint=cp)]),run.execution_id))
                c.execute('UPDATE continuation_budgets SET expires_at=? WHERE session_id=?',(expired.timestamp(),key))
            orig=budgets.inspect_session(db,key)
            audit=r.audit(root,old);assert audit['status']=='recovery_review_required';assert audit['proof']['observed_input_above_local_estimate']>0
            retire(db,old,run.execution_id,'Fixture')
            interpreter=Path(sys.executable)
            if not (interpreter.parent.parent/'pyvenv.cfg').exists():
                venv=top/'venv';subprocess.check_call([sys.executable,'-m','venv','--without-pip',str(venv)]);interpreter=venv/'bin/python'
            (workspace/'new-candidates').mkdir()
            new=r.prepare(root,old,source,workspace,workspace/'new-candidates',interpreter,review_digest=audit['review_digest'],author_name='Fixture',author_email='f@invalid')
            assert new['status']=='preview_written' and new['provider_invocations']==0
            try:r.handover(root,old,Path(new['preview']),'Fixture',new['approval_digest'])
            except ValueError as e:assert str(e)=='proposal_new_goal_not_approved',e
            else:raise AssertionError('no approval required')
            approve_goal(Path(new['preview']),'Fixture',new['approval_digest'],root)
            result=r.handover(root,old,Path(new['preview']),'Fixture',new['approval_digest']);assert result['status']=='claim_transferred',result
            assert r.handover(root,old,Path(new['preview']),'Fixture',new['approval_digest'])['status']=='already_transferred'
            assert inspect_claim(root,'origin',tid)['session_id']==new['session_id']
            assert budgets.inspect_session(db,key)==orig
            assert git(candidate,'rev-parse','HEAD')==base and git(candidate,'status','--porcelain')==''
            assert inspect_claim(root,'origin',tid)['base_commit']==current
