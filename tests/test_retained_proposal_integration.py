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
            # Simulate the adopted proposal applying successfully but hitting the
            # exact native sandbox bind denial. Preserve both historical ledgers.
            plan=json.loads(Path(new['preview']).read_text())
            env2=plan['parent'];payload2=plan['plans'][tid]['input']
            retry=new['session_id'];retry_key='continuation:'+retry;effect=retry_key+':story:'+tid
            candidate2=Path(payload2['worktree']['target_path'])
            git(root,'worktree','add','-b',branch,str(candidate2),current)
            external=payload2['coding']['deterministic_edit']
            for entry in external['changes']:
                (candidate2/entry['path']).write_text(entry['content'])
            label='a'*24
            junit=candidate2/f'rig-build/builds/RIG-0007/evidence/noah-test-run-{tid}-{label}.xml'
            junit.parent.mkdir(parents=True,exist_ok=True)
            import xml.etree.ElementTree as ET
            suite=ET.Element('testsuite')
            for name in ('test_provision','test_dashboard_transport_without_deprecation_warning',
                         'test_scope_and_invalid_edit','test_concurrent_project_provisioning_persists_distinct_ports'):
                case=ET.SubElement(suite,'testcase',name=name)
                ET.SubElement(case,'failure',message='PermissionError: [Errno 1] Dashboard port allocation permission denied: 9000').text='Operation not permitted'
            junit.write_bytes(ET.tostring(suite))
            expiry2=datetime.fromtimestamp(time.time()-10,timezone.utc)
            env2['expires_at']=expiry2.isoformat()
            budgets.begin_session(retry_key,{k:v for k,v in env2['limits'].items() if k in limits},time.time()+100)
            budgets.reserve_session_effect(retry_key,effect,stories=1)
            claim2=inspect_claim(root,'origin',tid)
            cp2=dict(reason_code='tool_business_outcome_unsuccessful:'+tid,completed=[],
                     active=dict(task_id=tid,phase='selected',remote_claim=claim2,resolved_input=payload2))
            test_input=dict(workspace_id='rig-build',workspace_root=str(candidate2),
                            task_id=tid,test_targets=['tests/test_foundation.py'],evidence_label=label)
            def insert2(key,workflow,inp,cp,status,**fields):
                task2={'workflow':{'id':workflow},'input':inp,**fields}
                with sqlite3.connect(db) as c:
                    c.execute('INSERT INTO executions VALUES (?,?,?,?,?,?,?,?,?)',
                              (key,key,json.dumps(task2),'{}',status,None,json.dumps([{'status':status,'checkpoint':cp}]),'fixture','fixture'))
            insert2(retry_key,'continue_backlog',{},cp2,'interrupted',envelope=env2)
            insert2(effect+':native:implement','skill-development-implement',{},
                    {'output':{'status':'succeeded','ai_invocations':0,
                    'changed_files':[{'path':x['path'],'sha256':r.sha(x['content'].encode())} for x in external['changes']]}},'completed')
            insert2(effect+':native:test','skill-testing-execute_retained',test_input,
                    {'input':test_input,'last_outcome':{'error':{'code':'tool_business_outcome_unsuccessful','business_status':'failed'}}},
                    'reconciliation_required')
            with sqlite3.connect(db) as c:
                c.execute('UPDATE continuation_budgets SET expires_at=? WHERE session_id=?',(expiry2.timestamp(),retry_key))
            retry_before=budgets.inspect_session(db,retry_key)
            # A new maintenance commit must not alter the original reviewed scope.
            (root/'docs'/'fixture-retest-marker.md').write_text('Offline retest fixture\n')
            git(root,'add','docs/fixture-retest-marker.md')
            r.git_effect(root,'commit','-qm','Fixture retest maintenance',author=('Fixture','f@invalid'))
            git(root,'push','origin','HEAD:refs/heads/main')
            nextbase=git(root,'rev-parse','HEAD')
            third=workspace/'third-source';thirdtrees=workspace/'third-candidates';thirdtrees.mkdir()
            git(root,'worktree','add','-b','fixture-retest',str(third),nextbase)
            retry_audit=r.audit(root,old,retry_session=retry)
            assert retry_audit['proof']['failed_test_execution']==effect+':native:test'
            before_junit=junit.read_bytes()
            junit.write_bytes(before_junit.replace(b'Operation not permitted',b'unrelated failure',1))
            with self.assertRaisesRegex(ValueError,'retest_unrelated_failure'):
                r.audit(root,old,retry_session=retry)
            junit.write_bytes(before_junit)
            retest=r.prepare(root,old,third,workspace,thirdtrees,interpreter,
                             retry_session=retry,review_digest=retry_audit['review_digest'],
                             author_name='Fixture',author_email='f@invalid')
            assert retest['provider_invocations']==0
            approve_goal(Path(retest['preview']),'Fixture',retest['approval_digest'],root)
            result2=r.handover(root,old,Path(retest['preview']),'Fixture',retest['approval_digest'],retry_session=retry)
            assert result2['status']=='claim_transferred',result2
            assert inspect_claim(root,'origin',tid)['session_id']==retest['session_id']
            assert budgets.inspect_session(db,retry_key)==retry_before
            assert budgets.inspect_session(db,key)==orig
            assert junit.read_bytes()==before_junit
            assert store.get_execution(effect+':native:test').status=='reconciliation_required'
            # Simulate the latest zero-provider attempt: all mapped tests pass
            # but the old gate cannot compare path/dotted identities.
            from engine.evidence import source_fingerprint
            from engine.grants import envelope_fingerprint
            from engine.runtime_paths import runtime_grant_path
            from engine.passing_test_recovery import retire_passing
            from engine.session_retirement import retirement
            thirdplan=json.loads(Path(retest['preview']).read_text())
            env3=thirdplan['parent'];plan3=thirdplan['plans'][tid];payload3=plan3['input']
            sid3=retest['session_id'];key3='continuation:'+sid3;effect3=key3+':story:'+tid
            candidate3=Path(payload3['worktree']['target_path'])
            git(root,'worktree','add','-b',branch,str(candidate3),nextbase)
            ext3=payload3['coding']['deterministic_edit']
            for entry in ext3['changes']:(candidate3/entry['path']).write_text(entry['content'])
            ref=f'rig-build/builds/RIG-0007/evidence/noah-test-run-{tid}-'+'b'*24
            xml=candidate3/(ref+'.xml');xml.parent.mkdir(parents=True,exist_ok=True)
            names=['test_dashboard_transport_invalid_configuration_fails',
                   'test_dashboard_transport_without_deprecation_warning','test_provision','test_scope_and_invalid_edit']
            suite=ET.Element('testsuite',tests=str(len(names)),failures='0',errors='0',skipped='0')
            for name in names:ET.SubElement(suite,'testcase',classname='tests.test_foundation',name=name)
            xml.write_bytes(ET.tostring(suite))
            src=source_fingerprint(candidate3);fp={k:src[k] for k in ('digest','files')}
            now=datetime.now(timezone.utc).isoformat()
            record=dict(schema_version='1.0.0',verification_status='captured',task_id=tid,actor='Noah',
                        command=[str(interpreter),'-m','pytest','-q','tests/test_foundation.py','--junitxml='+ref+'.xml'],
                        interpreter=str(interpreter),dependency_config_fingerprint='a'*64,
                        source_fingerprint={**fp,'before':fp,'after':fp,'tested':fp},
                        started_at=now,finished_at=now,
                        result=dict(exit_code=0,total_count=len(names),passed_count=len(names),failed_count=0,
                                    blocked_count=0,skipped_count=0,outcome='passed'),
                        junit_xml=dict(path=ref+'.xml',sha256=r.sha(xml.read_bytes())),
                        environment=dict(python='3.12',platform='fixture',working_directory=str(candidate3)))
            evidence=candidate3/(ref+'.json');evidence.write_text(json.dumps(record))
            from engine.regression import validate_candidate_test_run
            assert validate_candidate_test_run(candidate3,root,tid,record,source=src)['status']=='eligible'
            expiry3=datetime.fromisoformat(env3['expires_at']).timestamp()
            budgets.begin_session(key3,{k:v for k,v in env3['limits'].items() if k in limits},expiry3)
            budgets.reserve_session_effect(key3,effect3,stories=1)
            claim3=inspect_claim(root,'origin',tid)
            cp3=dict(reason_code='bounded_execution_reconciliation_required:'+tid,completed=[],
                     active=dict(task_id=tid,phase='selected',remote_claim=claim3,resolved_input=payload3,plan=plan3))
            insert2(key3,'continue_backlog',{},cp3,'interrupted',envelope=env3)
            insert2(effect3,'engineering_story',payload3,{'last_native_result':{
                'status':'blocked','reason_code':'bounded_execution_reconciliation_required',
                'detail':'candidate_test_gate:mandatory_test_nodes_missing','execution_id':effect3+':native:bounded',
                'task_id':tid,'ai_invocations':0,'integration_performed':False,'lifecycle_changed':False}},'interrupted')
            insert2(effect3+':native:bounded','bounded',{}, {},'pending')
            insert2(effect3+':native:implement','skill-development-implement',{},
                    {'output':{'status':'succeeded','ai_invocations':0,
                    'changed_files':[{'path':x['path'],'sha256':r.sha(x['content'].encode())} for x in ext3['changes']]}},'completed')
            insert2(effect3+':native:test','skill-testing-execute_retained',
                    {'workspace_root':str(candidate3),'task_id':tid},
                    {'output':{'status':'passed','evidence_record':record,'record_ref':ref+'.json'}},'completed')
            inventory=runtime_grant_path(root);history=inventory.parent/'history';history.mkdir(parents=True)
            inventory.write_text(json.dumps({'grants':[]}))
            for envelope in (env3,plan3['task_envelope']):
                fingerprint=envelope_fingerprint(envelope)
                (history/('released-'+fingerprint+'.json')).write_text(json.dumps({
                     'envelope_fingerprint':fingerprint,
                     'released_grant_ids':[f'envelope-{fingerprint}-{i}' for i in [i for i,c in enumerate(envelope['capabilities']) if c.get('activation','session')==envelope.get('authority_role','session')]]}))
            args=dict(retry_session=retry,passing_session=sid3)
            review3=r.audit(root,old,**args)
            assert review3['proof']['passing_count']==len(names)
            assert review3['retirement_status']=='retirement_review_required'
            assert expiry3>time.time()
            before3=budgets.inspect_session(db,key3)
            with self.assertRaisesRegex(ValueError,'proposal_review_digest_mismatch'):
                retire_passing(root,old,retry,sid3,'Fixture','wrong')
            assert retirement(db,sid3) is None
            # A restored grant or active writer must not permit early retirement.
            fingerprint=envelope_fingerprint(env3)
            inventory.write_text(json.dumps({'grants':[{'grant_id':f'envelope-{fingerprint}-0'}]}))
            with self.assertRaisesRegex(ValueError,'passing_recovery_grants_still_installed'):
                retire_passing(root,old,retry,sid3,'Fixture',review3['review_digest'])
            inventory.write_text(json.dumps({'grants':[]}))
            fourth=workspace/'fourth-source';fourthtrees=workspace/'fourth-candidates';fourthtrees.mkdir()
            git(root,'worktree','add','-b','fixture-passing-recovery',str(fourth),nextbase)
            opts=dict(**args,review_digest=review3['review_digest'],author_name='Fixture',author_email='f@invalid')
            with self.assertRaisesRegex(ValueError,'passing_recovery_retirement_required'):
                r.prepare(root,old,fourth,workspace,fourthtrees,interpreter,**opts)
            receipt=retire_passing(root,old,retry,sid3,'Fixture',review3['review_digest'])
            assert receipt['status']=='retired' and receipt['provider_invocations']==0
            assert retire_passing(root,old,retry,sid3,'Fixture',review3['review_digest'])==receipt
            fourthplan=r.prepare(root,old,fourth,workspace,fourthtrees,interpreter,**opts)
            assert fourthplan['provider_invocations']==0
            approve_goal(Path(fourthplan['preview']),'Fixture',fourthplan['approval_digest'],root)
            result3=r.handover(root,old,Path(fourthplan['preview']),'Fixture',fourthplan['approval_digest'],**args)
            assert result3['status']=='claim_transferred'
            assert budgets.inspect_session(db,key3)==before3
            assert store.get_execution(effect3+':native:test').status=='completed'
            assert store.get_execution(effect3+':native:bounded').status=='pending'
            assert json.loads(evidence.read_text())==record
            # Reconstruct yesterday's next boundary using the actual reviewed
            # third successor plan, real Git bytes and source-bound JUnit.
            from engine import retained_continuation as retained
            from engine import quality_commission as qc
            from tools.quality.prepare_review import prepare as prepare_review
            b4=json.loads(Path(fourthplan['preview']).read_text())
            env4=b4['parent'];plan4=b4['plans'][tid];p4=plan4['input']
            sid4=fourthplan['session_id'];key4='continuation:'+sid4;eff4=key4+':story:'+tid
            p4['source_root']=str(fourth)
            for part in ('worktree','integration'):p4[part]['baseline_sha']=nextbase
            candidate4=Path(p4['worktree']['target_path'])
            git(root,'worktree','add','-b',branch,str(candidate4),nextbase)
            external4=p4['coding']['deterministic_edit']
            for change in external4['changes']:(candidate4/change['path']).write_text(change['content'])
            xml4=candidate4/(ref+'.xml');xml4.parent.mkdir(parents=True,exist_ok=True);xml4.write_bytes(xml.read_bytes())
            fp4={k:v for k,v in source_fingerprint(candidate4).items() if k in ('digest','files')}
            record4={**record,'source_fingerprint':{**fp4,'before':fp4,'after':fp4,'tested':fp4},
                     'environment':{**record['environment'],'working_directory':str(candidate4)}}
            (candidate4/(ref+'.json')).write_text(json.dumps(record4))
            facts=prepare_review(root,candidate4,tid,nextbase,p4['coding']['edit_scope'],ref+'.json')
            assert facts['checks']['tests']=='passed'
            assert facts['checks']['security']=='review_required'
            assert {f['path'] for f in facts['changed_files']}=={c['path'] for c in external4['changes']}
            (candidate4/'unexpected.py').write_text('x=1\n')
            with self.assertRaisesRegex(ValueError,'review_passing_noah_evidence_required'):
                prepare_review(root,candidate4,tid,nextbase,p4['coding']['edit_scope'],ref+'.json')
            (candidate4/'unexpected.py').unlink()
            expiry4=datetime.fromtimestamp(time.time()-10,timezone.utc);env4['expires_at']=expiry4.isoformat()
            budgets.begin_session(key4,{k:v for k,v in env4['limits'].items() if k in limits},time.time()+100)
            budgets.reserve_session_effect(key4,eff4,stories=1)
            claim4=inspect_claim(root,'origin',tid)
            cp4=dict(reason_code='independent_quality_approval_required:'+tid,completed=[],
                     active=dict(task_id=tid,phase='selected',remote_claim=claim4,resolved_input=p4,plan=plan4))
            insert2(key4,'continue_backlog',{},cp4,'interrupted',envelope=env4)
            insert2(eff4,'engineering_story',p4,{'phase':'engineering','last_native_result':{
                'status':'paused','reason_code':'independent_quality_approval_required','ai_invocations':0,
                'candidate_path':str(candidate4),'source_fingerprint':fp4['digest'],'test_evidence_ref':ref+'.json',
                'integration_performed':False}},'interrupted')
            insert2(eff4+':native:worktree','skill-delivery-prepare_worktree',p4['worktree'],
                    {'output':{'status':'created','worktree_path':str(candidate4),'baseline_sha':nextbase,
                    'branch':branch,'repository_id':git(root,'rev-parse','--path-format=absolute','--git-common-dir')}},'completed')
            coding4=p4['coding']
            insert2(eff4+':native:implement','skill-development-implement',
                    {**coding4,'task_id':tid,'worktree_path':str(candidate4)},
                    {'output':{'status':'succeeded','task_id':tid,'execution_id':coding4['execution_id'],'ai_invocations':0,
                    'changed_files':[{'path':x['path'],'sha256':r.sha(x['content'].encode())} for x in external4['changes']]}},'completed')
            insert2(eff4+':native:test','skill-testing-execute_retained',
                    {'workspace_root':str(candidate4),'task_id':tid,'test_targets':['tests/test_foundation.py']},
                    {'output':{'status':'passed','evidence_record':record4,'record_ref':ref+'.json'}},'completed')
            with sqlite3.connect(db) as c:c.execute('UPDATE continuation_budgets SET expires_at=? WHERE session_id=?',(expiry4.timestamp(),key4))
            accounting4=budgets.inspect_session(db,key4)
            proof,*_=retained.historical(root,store,sid4)
            assert proof['candidate_fingerprint']==fp4['digest']
            assert proof['test_execution_id']==eff4+':native:test'
            with patch.object(retained.sys,'executable',str(interpreter)):
                adoption=retained.preview(root,sid4)
            assert adoption['provider_budget']['max_provider_invocations']==0
            assert adoption['candidate']==str(candidate4)
            preview4=Path(adoption['preview_path'])
            approve_goal(preview4,'Fixture',adoption['parent_digest'],root)
            transfer4=qc.handover(root,preview4,'Fixture',adoption['parent_digest'])
            assert transfer4['status']=='claim_transferred'
            assert inspect_claim(root,'origin',tid)['session_id']==adoption['session_id']
            assert budgets.inspect_session(db,key4)==accounting4
            assert store.get_execution(eff4+':native:test').status=='completed'
            assert json.loads((candidate4/(ref+'.json')).read_text())==record4
            # Exercise the actual registered Solomon skill with the disposable
            # fixture's scoped permission checker, not a direct tool shortcut.
            from engine.operation_authority import task_authority_context
            from engine.workflow import execute_registered_skill
            from engine.permissions import PermissionDecision
            adopted=json.loads(preview4.read_text());ad_env=adopted['parent'];ad_plan=adopted['plans'][tid]
            ad_sid=ad_env['session_id'];ad_key='continuation:'+ad_sid;ad_effect=ad_key+':story:'+tid
            ad_payload=ad_plan['input']
            ad_claim=inspect_claim(root,'origin',tid)
            ad_cp=dict(reason_code='independent_quality_approval_required:'+tid,completed=[],
                       active=dict(task_id=tid,phase='selected',remote_claim=ad_claim,resolved_input=ad_payload,plan=ad_plan))
            ad_last=dict(status='paused',reason_code='independent_quality_approval_required',ai_invocations=0,
                         candidate_path=str(candidate4),source_fingerprint=fp4['digest'],test_evidence_ref=ref+'.json',
                         integration_performed=False,retained_origin=proof)
            insert2(ad_key,'continue_backlog',{},ad_cp,'interrupted',envelope=ad_env)
            insert2(ad_effect,'engineering_story',ad_payload,{'phase':'engineering','last_native_result':ad_last},'interrupted')
            context=dict(parent=ad_env,task=ad_plan['task_envelope'],task_id=tid,source_root=ad_payload['source_root'],
                         effect=ad_effect,state_store=store,admission=lambda:None,repo_root=str(root))
            seed=dict(task_id=tid,source_root=str(candidate4),implementer='development',evaluator='quality',
                      source_fingerprint=fp4['digest'],current_source_fingerprint=fp4['digest'],coverage_applicable=False,exceptions=[],
                      checks=[dict(check_id='tests',category='tests',mandatory=True,status='passed',source_fingerprint=fp4['digest'],
                                   evidence_ref=ref+'.json',summary='Current registered Noah evidence')])
            token=task_authority_context.set(context)
            try:
                with patch('engine.workflow.ROOT',root):
                    prepared=execute_registered_skill(json.loads((root/'agents/quality.json').read_text()),
                    'quality.prepare_review',{'request':seed},workflow_id='improve_rig',
                    permission_check=lambda request:PermissionDecision(True,'allowed'),state_store=store,
                    idempotency_key=ad_effect+':native:assessment-preparation',repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert prepared['status']=='success',prepared
            assert prepared['output']['report']==facts
            report_view=qc.quality_report(root,ad_sid)
            assert report_view['report']==facts
            manual={cat:{'status':'passed','reviewed_evidence':'Offline fixture evidence only',
                         'rationale':'Synthetic test assurance, not a production finding.'}
                    for cat in ('contracts','traceability','permission','architecture','security','coverage')}
            quality=qc.prepare_quality(root,ad_sid,'Fixture',manual)
            decision=qc.endorse(root,ad_sid,'quality','Fixture',retained.digest(quality),manual)
            assert decision['status']=='independent_decision_recorded'
            assert qc.decisions(candidate4,ad_payload)['quality_request']==quality['request']
            # The same actual quality gate that will consume the human review.
            q=quality['request']
            import hashlib
            qkey=hashlib.sha256(json.dumps(q,sort_keys=True).encode()).hexdigest()
            token=task_authority_context.set(context)
            try:
                with patch('engine.workflow.ROOT',root):
                    evaluated=execute_registered_skill(json.loads((root/'agents/quality.json').read_text()),
                        'quality.evaluate_gate',{'request':q},workflow_id='improve_rig',
                        permission_check=lambda request:PermissionDecision(True,'allowed'),state_store=store,
                        idempotency_key=ad_effect+':native:quality:'+qkey,repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert evaluated['status']=='success' and evaluated['output']['status']=='passed',evaluated
            # Real dispatch denial, before any Git effect, reproduces the old
            # controller authorisation bug. No simulated success receipt.
            from engine import stage_denial_recovery as sr
            from engine.operation_authority import authorised_scope
            stage_input=dict(workspace_id='rig-build',workspace_root=str(workspace),
                             repository_path=str(candidate4),expected_repository_id=git(root,'rev-parse','--path-format=absolute','--git-common-dir'),
                             expected_branch=branch,allowed_paths=sorted(ad_payload['coding']['edit_scope']))
            def deny_old_stage(req):
                return PermissionDecision(False,'trusted_runtime_write_denied') if req['permission']=='git.stage' else PermissionDecision(True,'allowed')
            token=task_authority_context.set(context)
            try:
                with patch('engine.workflow.ROOT',root):
                    stage=execute_registered_skill(json.loads((root/'agents/development.json').read_text()),
                       'development.prepare_changeset',stage_input,workflow_id='improve_rig',
                       permission_check=deny_old_stage,state_store=store,idempotency_key=ad_effect+':native:stage',
                       repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert stage['status']=='blocked',stage
            assert not git(candidate4,'diff','--cached','--name-only')
            expiry_ad=datetime.fromisoformat(ad_env['expires_at']).timestamp()
            budgets.begin_session(ad_key,{k:v for k,v in ad_env['limits'].items() if k in limits},expiry_ad)
            budgets.reserve_session_effect(ad_key,ad_effect,stories=1)
            ad_cp['reason_code']='stage_not_successful:'+tid
            ad_last.update(status='blocked',reason_code='stage_not_successful',detail=stage,lifecycle_changed=False)
            with sqlite3.connect(db) as c:
                c.execute('UPDATE executions SET steps_json=? WHERE idempotency_key=?',
                          (json.dumps([{'status':'interrupted','checkpoint':ad_cp}]),ad_key))
                c.execute('UPDATE executions SET steps_json=? WHERE idempotency_key=?',
                          (json.dumps([{'status':'interrupted','checkpoint':{'phase':'engineering','last_native_result':ad_last}}]),ad_effect))
            for envelope in (ad_env,ad_plan['task_envelope']):
                fingerprint=envelope_fingerprint(envelope)
                (history/('released-'+fingerprint+'.json')).write_text(json.dumps({
                    'envelope_fingerprint':fingerprint,'released_grant_ids':[f'envelope-{fingerprint}-{i}'
                       for i,c in enumerate(envelope['capabilities']) if c.get('activation','session')==envelope.get('authority_role','session')]}))
            audit_ad=sr.audit(root,ad_sid)
            assert audit_ad['status']=='stage_denial_retirement_review_required'
            with self.assertRaisesRegex(ValueError,'stage_denial_review_digest_mismatch'):
                sr.retire(root,ad_sid,'Fixture','wrong')
            assert retirement(db,ad_sid) is None
            assert expiry_ad>time.time()
            assert sr.retire(root,ad_sid,'Fixture',audit_ad['review_digest'])['status']=='retired'
            with patch.object(retained.sys,'executable',str(interpreter)):
                final_adoption=retained.preview(root,ad_sid)
            final_path=Path(final_adoption['preview_path'])
            approve_goal(final_path,'Fixture',final_adoption['parent_digest'],root)
            assert qc.handover(root,final_path,'Fixture',final_adoption['parent_digest'])['status']=='claim_transferred'
            assert final_adoption['candidate']==str(candidate4)
            assert final_adoption['provider_invocations']==0
            assert store.get_execution_by_key(ad_effect+':native:stage').status=='reconciliation_required'
            final_bundle=json.loads(final_path.read_text());final_env=final_bundle['parent'];final_plan=final_bundle['plans'][tid]
            final_effect='continuation:'+final_env['session_id']+':story:'+tid
            final_context={**context,'parent':final_env,'task':final_plan['task_envelope'],
                           'effect':final_effect,'source_root':final_plan['input']['source_root']}
            insert2(final_effect,'engineering_story',final_plan['input'],{'phase':'engineering'},'interrupted')
            def checked(req):
                try:
                    authorised_scope(final_context,'development','improve_rig',req['permission'],req['tool_registration'],req['scope'])
                    return PermissionDecision(True,'allowed')
                except ValueError as exc:return PermissionDecision(False,str(exc))
            token=task_authority_context.set(final_context)
            try:
                with patch('engine.workflow.ROOT',root):
                    staged=execute_registered_skill(json.loads((root/'agents/development.json').read_text()),
                        'development.prepare_changeset',stage_input,workflow_id='improve_rig',
                        permission_check=checked,state_store=store,idempotency_key=final_effect+':native:stage',
                        repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert staged['status']=='success' and staged['output']['status']=='staged',staged
            assert git(candidate4,'diff','--cached','--name-only').splitlines()==sorted(c['path'] for c in external4['changes'])
            assert not git(root,'status','--short')
            assert retained.historical(root,store,ad_sid,new_key=final_effect+':native')[0]==audit_ad['proof']

            # Commit in the real linked candidate through the same corrected
            # registered policy, not a bypass of the shared directory guard.
            commit_input={**stage_input,'expected_staged_tree':staged['output']['staged_tree'],
                          'backlog_id':tid,'evidence_refs':sorted(qout for qout in evaluated['output']['evidence_refs']),
                          'author_name':'Fixture','author_email':'f@invalid'}
            token=task_authority_context.set(final_context)
            try:
                with patch('engine.workflow.ROOT',root):
                    committed=execute_registered_skill(json.loads((root/'agents/development.json').read_text()),
                        'development.commit_changeset',commit_input,workflow_id='improve_rig',
                        permission_check=checked,state_store=store,idempotency_key=final_effect+':native:commit',
                        repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert committed['status']=='success' and committed['output']['status']=='committed',committed
            assert not git(root,'status','--short')
            assert retained.historical(root,store,ad_sid,new_key=final_effect+':native')[0]==audit_ad['proof']

            # Reproduce the actual pre-merge contract mismatch after an
            # independently reviewed commit. An expired exact endorsement
            # induces a real pre-effect denial; Git and dispatch are real.
            from engine import merge_denial_recovery as mr
            final_sid=final_env['session_id']; final_key='continuation:'+final_sid
            final_payload=final_plan['input']; final_claim=inspect_claim(root,'origin',tid)
            final_cp={'reason_code':'exact_merge_approval_required:'+tid,'completed':[],
                      'active':{'task_id':tid,'phase':'selected','remote_claim':final_claim,
                                'resolved_input':final_payload,'plan':final_plan}}
            final_last={**ad_last,'status':'paused','reason_code':'exact_merge_approval_required',
                        'retained_origin':final_payload['retained_origin'],'integration_performed':False,
                        'source_sha':committed['output']['commit_sha']}
            insert2(final_key,'continue_backlog',{},final_cp,'interrupted',envelope=final_env)
            expiry_final=datetime.fromisoformat(final_env['expires_at']).timestamp()
            budgets.begin_session(final_key,{k:v for k,v in final_env['limits'].items() if k in limits},expiry_final)
            budgets.reserve_session_effect(final_key,final_effect,stories=1)
            qc.write_immutable(qc.safe_file(candidate4,final_payload['decisions_ref']),qc.encode({'quality_request':q}))
            def role_checked(role):
                def check(req):
                    try:
                        authorised_scope(final_context,role,'improve_rig',req['permission'],req['tool_registration'],req['scope'])
                        return PermissionDecision(True,'allowed')
                    except ValueError as exc:return PermissionDecision(False,str(exc))
                return check
            token=task_authority_context.set(final_context)
            try:
                with patch('engine.workflow.ROOT',root):
                    qfinal=execute_registered_skill(json.loads((root/'agents/quality.json').read_text()),
                        'quality.evaluate_gate',{'request':q},workflow_id='improve_rig',permission_check=role_checked('quality'),
                        state_store=store,idempotency_key=final_effect+':native:quality:'+qkey,repo_root=root,max_attempts=1,time_limit_seconds=30)
                    dest=execute_registered_skill(json.loads((root/'agents/delivery.json').read_text()),
                        'delivery.prepare_worktree',final_payload['integration'],workflow_id='improve_rig',
                        permission_check=role_checked('delivery'),state_store=store,
                        idempotency_key=final_effect+':native:integration-worktree',repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert qfinal['status']=='success',qfinal
            assert dest['status']=='success',dest
            dest=dest['output']; final_last.update(target_sha=dest['baseline_sha'],integration_path=dest['worktree_path'])
            def checkpoint_last():
                with sqlite3.connect(db) as c:
                    c.execute('UPDATE executions SET steps_json=? WHERE idempotency_key=?',
                              (json.dumps([{'status':'interrupted','checkpoint':final_cp}]),final_key))
                    c.execute('UPDATE executions SET steps_json=? WHERE idempotency_key=?',
                              (json.dumps([{'status':'interrupted','checkpoint':{'phase':'engineering','last_native_result':final_last}}]),final_effect))
            checkpoint_last()
            mg=qc.prepare_merge(root,final_sid,'Fixture')
            # Real denial: the exact merge approval expired prior to dispatch.
            # This exercises the same no-effect business denial without a mock.
            qc.write_immutable(qc.safe_file(workspace,mg['artifact_ref']),qc.encode(mg['artifact']))
            from engine.approvals import ApprovalStore
            approval_store=ApprovalStore(db.parent/'approvals.db')
            assert approval_store.record({**mg['approval'],'created_at':'2020-01-01T00:00:00Z',
                'expires_at':'2020-01-02T00:00:00Z'}).status=='stored'
            merge_input={'workspace_id':'rig-build','workspace_root':str(workspace),
                         'repository_path':final_payload['source_root'],'approved_worktree_root':final_payload['worktree']['worktree_root'],
                         'target_path':dest['worktree_path'],'expected_repository_id':dest['repository_id'],
                         'expected_target_branch':dest['branch'],'expected_target_sha':dest['baseline_sha'],
                         'source_sha':committed['output']['commit_sha'],
                         'gate_evidence':{**{k:v for k,v in mg['artifact'].items() if k!='quality_request'},
                             'evidence_ref':mg['artifact_ref'],'source_root':str(candidate4),'test_evidence_ref':ref+'.json'}}
            # An expired independently endorsed gate denies before Git effects.
            token=task_authority_context.set(final_context)
            try:
                with patch('engine.workflow.ROOT',root):
                    denied=execute_registered_skill(json.loads((root/'agents/development.json').read_text()),
                        'development.integrate_candidate',merge_input,workflow_id='improve_rig',
                        permission_check=role_checked('development'),state_store=store,
                        idempotency_key=final_effect+':native:merge',repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert denied['status']=='blocked',denied
            assert denied['output']['integrate_candidate']['reason_code']=='gate_evidence_invalid',denied
            final_cp['reason_code']='merge_not_successful:'+tid
            final_last.update(status='blocked',reason_code='merge_not_successful',integration_performed=None,
                              lifecycle_changed=False,detail=denied)
            checkpoint_last()
            for envelope in (final_env,final_plan['task_envelope']):
                fingerprint=envelope_fingerprint(envelope)
                (history/('released-'+fingerprint+'.json')).write_text(json.dumps({
                    'envelope_fingerprint':fingerprint,'released_grant_ids':[f'envelope-{fingerprint}-{i}'
                       for i,c in enumerate(envelope['capabilities']) if c.get('activation','session')==envelope.get('authority_role','session')]}))
            review=mr.audit(root,final_sid)
            with self.assertRaisesRegex(ValueError,'merge_recovery_review_digest_mismatch'):
                mr.retire(root,final_sid,'Fixture','wrong')
            assert mr.retire(root,final_sid,'Fixture',review['review_digest'])['status']=='retired'
            with patch.object(retained.sys,'executable',str(interpreter)):
                restarted=retained.preview(root,final_sid,duration=172800)
            assert restarted['committed_candidate_preserved'] is True
            assert restarted['provider_budget']['max_duration_seconds']==172800
            new_preview=Path(restarted['preview_path'])
            renewed=mr.renew(root,new_preview,'Fixture',restarted['parent_digest'])
            assert renewed['status']=='recovery_authorised' and renewed['candidate_commit']==committed['output']['commit_sha']
            assert renewed['provider_invocations']==0
            assert git(candidate4,'rev-parse','HEAD')==committed['output']['commit_sha']
            assert git(Path(dest['worktree_path']),'rev-parse','HEAD')==dest['baseline_sha']
            assert mr.audit(root,final_sid)['proof']==review['proof']
            # The new native authority adopts the existing commit receipt; it
            # then integrates through the real registered Git tool. Original
            # worktree and historical denial stay intact.
            resumed_bundle=json.loads(new_preview.read_text()); resumed_env=resumed_bundle['parent']
            resumed_plan=resumed_bundle['plans'][tid]; resumed_payload=resumed_plan['input']
            resumed_key='continuation:'+resumed_env['session_id']; resumed_effect=resumed_key+':story:'+tid
            resumed_claim=inspect_claim(root,'origin',tid)
            resumed_cp={'active':{'remote_claim':resumed_claim,'task_id':tid,'resolved_input':resumed_payload,
                                  'plan':resumed_plan}}
            insert2(resumed_key,'continue_backlog',{},resumed_cp,'interrupted',envelope=resumed_env)
            insert2(resumed_effect,'engineering_story',resumed_payload,{'phase':'engineering'},'interrupted')
            resumed_context={**final_context,'parent':resumed_env,'task':resumed_plan['task_envelope'],
                             'source_root':resumed_payload['source_root'],'effect':resumed_effect}
            def resume_checked(role):
                def check(req):
                    try:
                        authorised_scope(resumed_context,role,'improve_rig',req['permission'],req['tool_registration'],req['scope'])
                        return PermissionDecision(True,'allowed')
                    except ValueError as exc:return PermissionDecision(False,str(exc))
                return check
            token=task_authority_context.set(resumed_context)
            try:
                adopted=retained.recover(root,store,resumed_payload['retained_origin'],
                    resumed_payload['worktree'],resumed_payload['coding'],resumed_effect+':native')
                assert adopted['retained_commit']['commit_sha']==committed['output']['commit_sha']
                assert adopted['implementation']['trace']['ai_invocations']==0
                with patch('engine.workflow.ROOT',root):
                    new_dest=execute_registered_skill(json.loads((root/'agents/delivery.json').read_text()),
                        'delivery.prepare_worktree',resumed_payload['integration'],workflow_id='improve_rig',
                        permission_check=resume_checked('delivery'),state_store=store,
                        idempotency_key=resumed_effect+':native:integration-worktree',repo_root=root,max_attempts=1,time_limit_seconds=30)
                    assert new_dest['status']=='success',new_dest
                    new_dest=new_dest['output']; decisions=qc.decisions(candidate4,resumed_payload)
                    mg2=json.loads((workspace/decisions['merge_gate_ref']).read_text())
                    merge2={**merge_input,'repository_path':resumed_payload['source_root'],'target_path':new_dest['worktree_path'],
                            'expected_target_branch':new_dest['branch'],
                            'gate_evidence':{**{k:v for k,v in mg2.items() if k!='quality_request'},
                                'evidence_ref':decisions['merge_gate_ref'],'source_root':str(candidate4),'test_evidence_ref':ref+'.json'}}
                    success=execute_registered_skill(json.loads((root/'agents/development.json').read_text()),
                        'development.integrate_candidate',merge2,workflow_id='improve_rig',
                        permission_check=resume_checked('development'),state_store=store,
                        idempotency_key=resumed_effect+':native:merge',repo_root=root,max_attempts=1,time_limit_seconds=30)
            finally:task_authority_context.reset(token)
            assert success['status']=='success' and success['output']['status']=='pending_postcheck',json.dumps(success,indent=2)
            merged=Path(new_dest['worktree_path'])
            assert git(merged,'rev-list','--parents','-n','1','HEAD').split()[1:]==[dest['baseline_sha'],committed['output']['commit_sha']]
            assert source_fingerprint(merged)['digest']==fp4['digest']
            assert store.get_execution_by_key(resumed_effect+':native:commit') is None
            assert store.get_execution_by_key(resumed_effect+':native:implement') is None
            assert mr.audit(root,final_sid)['proof']==review['proof']
