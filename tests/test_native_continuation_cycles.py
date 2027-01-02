"""Native coordinator fixtures. Independent decisions are fixture-only evidence.

No coordinator, permission evaluator, selection, lifecycle, Git or pytest effect
is mocked. Only the unavailable native sandbox boundary is substituted.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
import pytest
from tests.test_runtime import runtime
from tests.test_self_build import _manifest_status
from engine.state import ExecutionStateStore
from engine.backlog import flatten_items
from engine.evidence import source_fingerprint
from engine.approvals import ApprovalStore
from engine.grants import envelope_fingerprint,provision_operating_envelope
from engine.operation_authority import POLICY,operation_scope
from engine.runtime_paths import shared_state_root,runtime_grant_path


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    from engine.backlog import _atomic_write
    _atomic_write(path,(json.dumps(value,indent=2)+'\n').encode())


def git(repo,*args):
    return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.PIPE,text=True).strip()


@pytest.fixture
def native_session(runtime,monkeypatch,request):
    external_first=getattr(request,"param",False)
    root,store,_,_=runtime
    import engine.registry as registry
    import engine.foundation as foundation
    import engine.self_build as self_build
    import engine.grants as grants_module
    import tools.workspace.discover as discovery
    for module in [registry,foundation,self_build,grants_module]:monkeypatch.setattr(module,'ROOT',root)
    monkeypatch.setattr(discovery,'FOUNDATION_ROOT',root)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(root.parent/'protected-state'))
    from engine.candidate_isolation import MacOSCandidateIsolation
    monkeypatch.setattr(MacOSCandidateIsolation,'prepare',lambda self,command,cwd,*,deadline_monotonic:nullcontext((command,{})))
    roles={
      'delivery':['manage_backlog','plan_session','plan_source','prepare_worktree','activate_story','refine_source','prepare_interpreter','reconcile_story'],
      'development':['implement','prepare_changeset','commit_changeset','integrate_candidate'],
      'testing':['execute','execute_retained'],'quality':['evaluate_gate']}
    for role,skills in roles.items():
        _manifest_status(root,f'agents/{role}.json','active',active_skills=[role+'.'+s for s in skills])
        for skill in skills:_manifest_status(root,f'skills/{role}/{skill}.json','active')
    tools=['git/worktree','git/stage','git/commit','git/merge','ai/execute_coding_task','testing/run','quality/evaluate_rules',
           'delivery/activate_story','delivery/refine_source','delivery/reconcile_story','environment/provision_interpreter']
    for tool in tools:
        ns,name=tool.split('/');_manifest_status(root,f'tools/{ns}/manifests/{name}.json','active')
    _manifest_status(root,'workflows/improve_rig.json','active')
    _manifest_status(root,'workflows/engineering_story.json','active')
    workspace=root.parent/'workspace';repo=workspace/'repo';trees=workspace/'worktrees';trees.mkdir(parents=True);repo.mkdir()
    (workspace/'stable').mkdir();(workspace/'stable/source.py').write_text('protected stable fixture\n')
    ids=['RIG-0001.43','RIG-0005.13','RIG-0005.21']
    backlog=json.loads((root/'rig-build/backlog.json').read_text())
    template=next(t for t in flatten_items(backlog) if t['id']=='RIG-0005.13')
    for index,tid in enumerate(ids):
        task=next(t for t in flatten_items(backlog) if t['id']==tid)
        # All are explicitly scoped disposable implementation tasks. Production
        # requirements, broader obligations and lifecycle remain untouched.
        for key in ['definition_of_ready','preconditions','required_permission_scopes','architecture_refs','implementation_kind','dispatchable','approved_intent','required_permissions_review','type']:
            if key in template:task[key]=json.loads(json.dumps(template[key]))
        task.update(implementation_steps=['Apply the exact bounded before/after edit and run the declared real test.'],title=f'Isolated fixture change {index}',description=f'Synthetic fixture {index}: before to after',requirement_refs=[f'REQ-{971+index}'],status='proposed',priority=f'P{index}',scope=[f'engine/story{index}.py',f'tests/test_story{index}.py'],
            files_to_read=[f'engine/story{index}.py',f'tests/test_story{index}.py'],
            files_to_modify=[f'engine/story{index}.py',f'tests/test_story{index}.py'],
            acceptance_criteria=[f'Isolated fixture story {index} changes before to after and passes its real test.'])
        # Give later stories higher priority, but dependency admission must
        # wait for each predecessor's actual verified lifecycle commit.
        task['priority']=f'P{2-index}'
        if index:task['dependencies']=list(dict.fromkeys([*task['dependencies'],ids[index-1]]))
        (repo/'engine').mkdir(exist_ok=True);(repo/'tests').mkdir(exist_ok=True)
        (repo/f'engine/story{index}.py').write_text('value = "before"\n')
        (repo/f'tests/test_story{index}.py').write_text(f'from pathlib import Path\ndef test_change():\n    assert Path("engine/story{index}.py").read_text() == \'value = "after"\\n\'\n')
    write(root/'rig-build/backlog.json',backlog)
    dependency_path=root/'rig-build/delivery/dependencies.json'
    dependencies=json.loads(dependency_path.read_text())
    for dep in dependencies['items']:
        if dep.get('backlog_ref') in ids:
            dep['depends_on']=next(t['dependencies'] for t in flatten_items(backlog) if t['id']==dep['backlog_ref'])
    write(dependency_path,dependencies)
    from engine.planning import derive_milestone_closures
    milestones_path=root/'rig-build/delivery/milestones.json'
    milestones=json.loads(milestones_path.read_text())
    closures,issues=derive_milestone_closures(backlog,milestones)
    assert not issues,issues
    for milestone in milestones['items']:
        milestone['dependency_closure_refs']=list(closures[milestone['id']])
    write(milestones_path,milestones)
    requirements=json.loads((root/'rig-build/requirements/functional.json').read_text())
    criteria=json.loads((root/'rig-build/requirements/acceptance_criteria.json').read_text())
    specs=json.loads((root/'rig-build/requirements/test_specifications.json').read_text())
    trace=json.loads((root/'rig-build/requirements/traceability.json').read_text())
    epics=json.loads((root/'rig-build/delivery/epics.json').read_text())
    for index,tid in enumerate(ids):
        task=next(t for t in flatten_items(backlog) if t['id']==tid);requirement=task['requirement_refs'][0]
        requirements['items'].append({'id':requirement,'title':task['title'],'backlog_refs':[tid],
            'design_status':'approved','implementation_status':'planned_or_partial','acceptance_criteria_refs':task['acceptance_criteria_refs']})
        next(e for e in epics['items'] if e['id']==task['epic_ref'])['requirement_refs'].append(requirement)
        for row in criteria['items']:
            if row['id'] in task['acceptance_criteria_refs']:
                row.update(title=task['title'],requirement_ref=requirement,criteria=task['acceptance_criteria'])
        for row in trace['items']:
            if row.get('backlog_ref')==tid:row.update(requirement_ref=requirement,title=task['title'])
        for spec in specs['items']:
            if spec['id'] in task['test_refs']:
                spec.update(title=task['title'],requirement_ref=requirement,cases=[{'id':spec['id']+'-01',
                    'input_or_setup':'Isolated synthetic before source','expected':'Registered edit produces after and actual pytest passes',
                    'pytest_node_id':f'tests.test_story{index}::test_change'}])
    for filename,data in [('requirements/functional.json',requirements),('requirements/acceptance_criteria.json',criteria),
            ('requirements/test_specifications.json',specs),('requirements/traceability.json',trace),('delivery/epics.json',epics)]:
        write(root/'rig-build'/filename,data)
    for folder in ['rig-build','governance']:shutil.copytree(root/folder,repo/folder)
    from engine.planning import load_planning_baseline,validate_planning_baseline
    assert validate_planning_baseline(load_planning_baseline(repo),repo)==[]
    (repo/'pyproject.toml').write_text('[tool.pytest.ini_options]\n')
    (repo/'.gitignore').write_text('.venv/\n__pycache__/\n.pytest_cache/\n')
    git(repo,'init','-q');git(repo,'checkout','-qb','rig/fixture-source');git(repo,'add','.')
    git(repo,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','isolated fixture')
    baseline=git(repo,'rev-parse','HEAD')
    external=None
    if external_first:
        # A real external Git commit based on the original source, with
        # independent code and test bytes. The source checkout stays clean.
        contribution=workspace/'external'
        git(repo,'worktree','add','-b','external-fixture',str(contribution))
        (contribution/'engine/story0.py').write_text('value = "after"\n')
        with (contribution/'tests/test_story0.py').open('a') as f:f.write('\n# externally contributed test\n')
        git(contribution,'add','engine/story0.py','tests/test_story0.py')
        git(contribution,'-c','user.name=External','-c','user.email=external@example.invalid','commit','-qm','external implementation')
        from engine.external_change import compile_change
        external=compile_change(repo,baseline,git(contribution,'rev-parse','HEAD'),['engine/story0.py','tests/test_story0.py'])
    git(root,'init','-q')
    # Registry bytes are immutable after this point. Cache validation only for
    # this frozen test registry; production revalidation remains unchanged.
    from functools import lru_cache
    import engine.workflow as workflow
    import engine.dispatch as dispatch
    validator=lru_cache(None)(workflow.validate_registry)
    assert validator(root)==[]
    monkeypatch.setattr(workflow,'validate_registry',validator);monkeypatch.setattr(dispatch,'validate_registry',validator)
    monkeypatch.setattr(workflow,'_contract_schemas',lru_cache(None)(workflow._contract_schemas))
    monkeypatch.setattr(dispatch,'_load_schemas',lru_cache(None)(dispatch._load_schemas))
    (shared_state_root(root)/'state').mkdir(parents=True,exist_ok=True)
    approvals=ApprovalStore(shared_state_root(root)/'state/approvals.db')
    initial=source_fingerprint(repo)['digest'];controller=source_fingerprint(root)['digest']
    common={'workspace_id':'rig-build','source_fingerprint':controller,'target_fingerprint':initial,
      'expires_at':'2099-01-01T00:00:00Z','workspace_root':str(workspace),'worktree_root':str(trees),
      'milestone_allowlist':['MS-0.2'],'limits':{'max_stories':3,'max_duration_seconds':3600,'max_provider_invocations':0,
      'max_input_tokens':0,'max_output_tokens':0,'max_cost_microusd':0,'paid_api_fallback':False,'max_retries':0},
      'operation_authority':POLICY,'approved_executables':[str(Path(sys.executable).resolve()),str(Path(shutil.which('git')).resolve())],
      'stop_conditions':['expiry','revocation','invalid_evidence']}
    parent={**common,'session_id':'native-three','authority_role':'session','task_allowlist':ids,
            'initial_baseline_sha':baseline,'execution_plans':{},'capabilities':[]}
    def cap(principal,wf,permission,scope,activation='session',ref=None):
        result={'principal':principal,'workflow':wf,'permission':permission,'scope':scope,'effect':'allow',
          'activation':activation,'approval_ref':ref or 'parent-'+str(len(parent['capabilities']))}
        parent['capabilities'].append(result);return result
    cap('operator_runtime','registered_workflow_runtime','process.execute',{'resource':'continuation_session','workspace_id':'rig-build','session_id':parent['session_id'],'source_root':str(repo)})
    control=parent['capabilities'][0]['scope']
    cap('operator_runtime','registered_workflow_runtime','process.cancel',control)
    cap('operator_runtime','registered_workflow_runtime','monitoring.read',control)
    # Task-operation catalogs include only each actual registered tool's declared permissions.
    catalogs=[('intake','adam.intake',['request.parse','request.classify','request.check_completeness','workspace.discover','workspace.resolve','schema.validate']),
      ('delivery','david.plan_next',['delivery.select_next']),
      ('delivery','improve_rig',['delivery.activate_story','delivery.refine_source','git.worktree','environment.provision_interpreter','delivery.reconcile_story']),
      ('development','improve_rig',['ai.execute_coding_task','git.stage','git.commit','git.merge']),
      ('testing','improve_rig',['testing.run']),('quality','improve_rig',['quality.evaluate_rules']),
      ('operator_runtime','registered_workflow_runtime',['process.execute'])]
    manifests={json.loads(p.read_text())['id']:json.loads(p.read_text()) for p in root.glob('tools/*/manifests/*.json')}
    tasks=[];plans=[]
    for index,tid in enumerate(ids):
        child={**common,'session_id':'task-'+str(index),'authority_role':'task','task_allowlist':[tid],'capabilities':[]}
        for role,wf,toolids in catalogs:
            for toolid in toolids:
                for permission in manifests[toolid]['permissions']:
                    # Network authority is optional and only
                    # emitted for explicitly profiled tasks.
                    if toolid == 'testing.run' and permission == 'network.local':
                        from engine.test_network import profile
                        if profile(tid) is None:
                            continue
                    if external_first and index==0 and toolid=='ai.execute_coding_task' and permission not in {'filesystem.read','filesystem.write','filesystem.create'}:continue
                    catalog=cap(role,wf,permission,operation_scope(parent,child,tid,toolid,permission),'task')
                    child['capabilities'].append({**catalog,'approval_ref':f'task-{index}-{len(child["capabilities"])}'})
        for permission in manifests['delivery.refine_source']['permissions']:
            cap('delivery','david.refine_session',permission,operation_scope(parent,parent,tid,'delivery.refine_source',permission))
        candidate=trees/f'candidate{index}';integration=trees/f'integration{index}'
        worktree={'workspace_id':'rig-build','workspace_type':'implementation','backlog_id':tid,'workspace_root':str(workspace),
          'repository_path':str(repo),'worktree_root':str(trees),'target_path':str(candidate),'baseline_sha':'$session.baseline_sha'}
        coding={'execution_id':f'fixture-{index}','provider':'openai','model':'subscription-default','reason':'Synthetic deterministic fixture',
          'approval_id':'unused','cancellation_token':'fixture','edit_scope':[f'engine/story{index}.py'],'transport_mode':'cli_only',
          'budget':{'max_invocations':1,'max_input_tokens':1024,'max_output_tokens':256,'timeout_seconds':60,'max_retries':0,'max_local_context_bytes':1024},
          'deterministic_edit':{'previous_sha256':hashlib.sha256(b'value = "before"\n').hexdigest(),'before':'before','after':'after'}}
        if external_first and index==0:
            from engine.external_change import ZERO_BUDGET
            coding.update(provider='external',model='git',edit_scope=[c['path'] for c in external['changes']],
                          budget=dict(ZERO_BUDGET),deterministic_edit=external)
        payload={'request':{'request_id':f'fixture-{index}','intent':'rig_build','workspace_id':'rig-build'},'worktree':worktree,
          'integration':{**worktree,'workspace_type':'integration','target_path':str(integration)},'coding':coding,
          'source_root':'$session.source_root','milestone_id':'MS-0.2','author_name':'Fixture','author_email':'fixture@example.invalid',
          'interpreter_provision':{'approved_interpreter':str(Path(sys.executable).absolute()),'expected_config_sha256':hashlib.sha256((Path(sys.executable).parent.parent/'pyvenv.cfg').read_bytes()).hexdigest()},
          'max_ai_invocations':0,'decisions_ref':f'rig-build/builds/{tid.split(".")[0]}/evidence/decisions-{index}.json','approval_wait_seconds':30}
        plan={'workflow_id':'engineering_story','input':payload,'next_source_root':str(integration),'task_envelope':child,'provisioning_approval_ref':f'install-task-{index}'}
        plan_path=shared_state_root(root)/f'plans/story{index}.json';write(plan_path,plan)
        parent['execution_plans'][tid]={'path':str(plan_path),'sha256':hashlib.sha256(plan_path.read_bytes()).hexdigest()}
        cap('operator_runtime','registered_workflow_runtime','approval.read',{'resource':'execution_plan','workspace_id':'rig-build','task_id':tid,'path':str(plan_path)})
        tasks.append(child);plans.append(plan)
    # Raw session planner read scopes are exact for each successive source root.
    for source in [repo]+[trees/f'integration{i}' for i in range(3)]:
        for permission in manifests['delivery.select_next']['permissions']:
            # Same scope contract as delivery.select_next's registered binding.
            scope={'resource':'backlog' if permission=='backlog.read' else 'delivery','workspace_id':'rig-build','source_root':str(source)}
            if permission=='delivery.plan':scope['milestone_id']='MS-0.2'
            cap('delivery','david.plan_next',permission,scope)
    def approve_envelope(env,ref,install=False):
        fp=envelope_fingerprint(env)
        fixed={'approval_kind':'permission_grant','fingerprint':fp,'source_fingerprint':controller,'target_fingerprint':initial,
          'approved_by':'fixture-operator','rationale':'Isolated finite fixture authority','created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-02T00:00:00Z'}
        for c in env['capabilities']:
            assert approvals.record({**fixed,'approval_ref':c['approval_ref'],'principal':c['principal'],'action':c['permission'],'resource':c['scope']}).status=='stored'
        assert approvals.record({**fixed,'approval_ref':ref,'principal':'operator_runtime','action':'filesystem.write',
            'resource':{'resource':'runtime_grants','session_id':env['session_id'],'path':str(runtime_grant_path(root))}}).status=='stored'
        if install:provision_operating_envelope(env,approval_ref=ref,approval_store=approvals,repo_root=root)
    for i,child in enumerate(tasks):approve_envelope(child,f'install-task-{i}')
    approve_envelope(parent,'install-session',True)
    return root,store,parent,repo,plans,approvals,baseline


class IndependentFixtureAssessor:
    """External fixture actor. Publishes decisions; never drives execution."""
    def __init__(self,fixture,control=None):
        self.root,self.store,self.envelope,self.repo,self.plans,self.approvals,_=fixture
        self.stop=threading.Event();self.errors=[];self.done=set();self.control=control;self.controlled=False
        self.thread=threading.Thread(target=self.loop,daemon=True)
    def __enter__(self):self.thread.start();return self
    def __exit__(self,*args):self.stop.set();self.thread.join(5)
    def endorse(self,q,candidate):
        from tools.quality.evaluate_rules import assessment_fingerprint
        artifacts={c['evidence_ref']:(candidate/c['evidence_ref']).read_bytes() for c in q['checks']}
        fp=q['source_fingerprint']
        record={'approval_ref':q['assessment_approval_ref'],'approval_kind':'workflow_continuation',
          'action':'quality.assess','principal':'quality','approved_by':'fixture-human',
          'resource':{'resource':'quality_assessment','task_id':q['task_id']},'source_fingerprint':fp,'target_fingerprint':fp,
          'fingerprint':assessment_fingerprint(q,artifacts),'rationale':'Independent synthetic fixture endorsement only',
          'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}
        existing=self.approvals.lookup(record['approval_ref'])
        if existing is not None:
            assert all(existing.get(k)==v for k,v in record.items()),'fixture endorsement identity changed'
        else:
            result=self.approvals.record(record)
            assert result.status=='stored',result
    def loop(self):
        try:
            while not self.stop.wait(.02):
                for index,plan in enumerate(self.plans):self.assess(index,plan)
        except Exception as exc:
            import traceback
            self.errors.append(traceback.format_exc())
    def assess(self,index,plan):
        from engine.regression import reviewed_scope_digest
        tid=self.envelope['task_allowlist'][index];candidate=Path(plan['input']['worktree']['target_path'])
        destination=Path(plan['next_source_root']);decisions_path=candidate/plan['input']['decisions_ref']
        key='continuation:'+self.envelope['session_id']+':story:'+tid+':native'
        # Evidence is accepted only once the actual Noah workflow completed.
        test_run=self.store.get_execution_by_key(key+':test')
        if test_run is None or test_run.status!='completed':return
        if self.control and not self.controlled:
            self.controlled=True;self.control(self)
            return
        if (index,'quality') not in self.done:
            # Use the exact completed Noah execution receipt.
            steps=[step for step in test_run.steps
                   if step['step_id']=='execute_tests'
                   and step['status']=='completed']
            assert len(steps)==1
            output=steps[0]['checkpoint']['output']
            ref=output['record_ref']
            report=output['evidence_record']
            file=candidate/ref
            assert json.loads(file.read_text())==report
            assert report['actor']=='Noah'
            assert report['task_id']==tid
            assert report['result']['outcome']=='passed'
            fp=source_fingerprint(candidate)['digest']
            assert report['source_fingerprint']['digest']==fp
            checks=[{'check_id':'tests','category':'tests','mandatory':True,'status':'passed','source_fingerprint':fp,'evidence_ref':ref,'summary':'Actual fixture pytest'}]
            for cat in ['contracts','traceability','security','permission','architecture']:
                artifact=f'rig-build/builds/{tid.split(".")[0]}/evidence/fixture-{index}-{cat}.json'
                write(candidate/artifact,{'task_id':tid,'verification_status':'passed','source_fingerprint':{'digest':fp}})
                checks.append({'check_id':cat,'category':cat,'mandatory':True,'status':'passed','source_fingerprint':fp,'evidence_ref':artifact,'summary':'Independent synthetic fixture '+cat})
            quality={'task_id':tid,'source_root':str(candidate),'implementer':'development','evaluator':'quality',
              'source_fingerprint':fp,'current_source_fingerprint':fp,'coverage_applicable':False,'checks':checks,'exceptions':[],
              'assessment_approval_ref':f'fixture-quality-{index}'}
            self.endorse(quality,candidate);write(decisions_path,{'quality_request':quality});self.done.add((index,'quality'))
        doc=json.loads(decisions_path.read_text());quality=doc['quality_request']
        integration=self.store.get_execution_by_key(key+':integration-worktree')
        commit=self.store.get_execution_by_key(key+':commit')
        if integration is None or integration.status!='completed' or commit is None or commit.status!='completed':return
        if (index,'merge') not in self.done:
            identity={'task_id':tid,'source_sha':git(candidate,'rev-parse','HEAD'),'target_sha':git(destination,'rev-parse','HEAD')}
            merge_quality={**quality,'assessment_approval_ref':f'fixture-merge-{index}','checks':[*quality['checks'],
              {'check_id':'merge_identity','category':'other','mandatory':True,'status':'passed','source_fingerprint':quality['source_fingerprint'],
               'evidence_ref':quality['checks'][0]['evidence_ref'],'summary':json.dumps(identity,sort_keys=True)}]}
            self.endorse(merge_quality,candidate)
            gate_ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/fixture-merge-{index}.json'
            write(Path(self.envelope['workspace_root'])/gate_ref,{**identity,'status':'passed','agent_id':'quality','skill_id':'quality.evaluate_gate','quality_request':merge_quality})
            doc['merge_gate_ref']=gate_ref;write(decisions_path,doc);self.done.add((index,'merge'))
        post=self.store.get_execution_by_key(key+':postcheck')
        if post is None or post.status!='completed' or (index,'review') in self.done:return
        task=next(t for t in flatten_items(json.loads((destination/'rig-build/backlog.json').read_text())) if t['id']==tid)
        if task['status']!='active':return
        manifest=source_fingerprint(destination)
        review={'reviewer':'fixture-independent-reviewer','implementer':'development','source_fingerprint':manifest['digest'],
          'tasks':[{'task_id':tid,'verdict':'accepted','scope_digest':reviewed_scope_digest(destination,manifest,task)}]}
        review_ref=f'rig-build/builds/{task["parent_id"]}/evidence/fixture-review-{index}.json';write(destination/review_ref,review)
        ref=f'fixture-review-{index}'
        assert self.approvals.record({'approval_ref':ref,'approval_kind':'workflow_continuation','action':'quality.assess',
          'principal':review['reviewer'],'approved_by':'fixture-human','resource':{'resource':'independent_assessment','evidence_ref':review_ref},
          'source_fingerprint':manifest['digest'],'target_fingerprint':manifest['digest'],'fingerprint':hashlib.sha256((destination/review_ref).read_bytes()).hexdigest(),
          'rationale':'Independent synthetic fixture scope verdict only','created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}).status=='stored'
        doc['independent_review_ref']=ref;write(decisions_path,doc);self.done.add((index,'review'))


def test_three_native_coordinator_cycles_and_durable_completed_recovery(native_session):
    from engine.self_build import continue_backlog
    from engine.budgets import DurableBudgetStore
    root,store,envelope,repo,plans,_,baseline=native_session
    before=source_fingerprint(root)['digest']
    with IndependentFixtureAssessor(native_session) as assessor:
        result=continue_backlog(envelope,repo,state_store=store,repo_root=root)
    assert not assessor.errors,assessor.errors
    assert result['status']=='completed',result
    assert result['checkpoint']['completed']==envelope['task_allowlist']
    assert result['checkpoint']['reason_code']=='session_story_limit_reached'
    status=session_control(native_session,'status')
    assert status['execution']['session']['completed_task_ids']==envelope['task_allowlist']
    assert status['execution']['session']['reason_code']=='session_story_limit_reached'
    previous=None
    for index,tid in enumerate(envelope['task_allowlist']):
        prefix='continuation:'+envelope['session_id']+':story:'+tid+':native'
        assert store.get_execution_by_key(prefix.removesuffix(':native')).status=='completed'
        import sqlite3
        with sqlite3.connect(store.database) as db:
            records=db.execute('SELECT idempotency_key,created_at,updated_at,status FROM executions WHERE idempotency_key LIKE ? ORDER BY created_at',(prefix+'%',)).fetchall()
        def receipt(suffix):
            matches=[r for r in records if r[0]==prefix+':'+suffix or r[0].startswith(prefix+':'+suffix+':')]
            assert len(matches)==1,(suffix,matches)
            assert matches[0][3]=='completed',matches[0]
            return matches[0]
        sequence=[receipt(s) for s in ['implement','test','quality','stage','commit','integration-worktree','merge','postcheck','integrated-readiness','integrated-activation','reconcile','metadata:stage','metadata:commit']]
        assert [r[1] for r in sequence]==sorted(r[1] for r in sequence)
        if previous:assert sequence[0][1]>previous[2]
        previous=sequence[-1]
        assert (Path(plans[index]['next_source_root'])/f'engine/story{index}.py').read_text()=='value = "after"\n'
    final=Path(plans[-1]['next_source_root'])
    tasks={t['id']:t for t in flatten_items(json.loads((final/'rig-build/backlog.json').read_text()))}
    assert all(tasks[tid]['status']=='verified' for tid in envelope['task_allowlist'])
    assert git(repo,'rev-parse','HEAD')==baseline
    assert (repo.parent/'stable/source.py').read_text()=='protected stable fixture\n'
    assert source_fingerprint(root)['digest']==before
    inventory=json.loads(runtime_grant_path(root).read_text())
    assert not any(g['scope'].get('session_id','').startswith('task-') for g in inventory['grants'])
    budget=DurableBudgetStore(store.database,'continuation-runtime').session_snapshot('continuation:'+envelope['session_id'])
    assert budget['stories']==3 and budget['invocations']==0,budget
    # Read an isolated snapshot of the real fixture ledger through the owner CLI.
    from engine import native_delivery
    import sqlite3
    from contextlib import closing
    snapshot=native_delivery.shared_state_database(root)
    assert not snapshot.exists()
    with closing(sqlite3.connect(store.database)) as src, closing(sqlite3.connect(snapshot)) as dst:
        src.backup(dst)
    snapshot.chmod(0o600)
    view=native_delivery.status(root,envelope['session_id'],detailed=True)
    review=native_delivery.sequence_review(view)
    assert review['status']=='review_required',review
    assert not review['independent_acceptance'] and not review['release_approved']
    assert len(review['stories'])==3
    retain_trace(native_session,'three-cycles',result)
    assert store.get_execution_by_key('continuation:'+envelope['session_id']).status=='completed'
    import sqlite3
    with sqlite3.connect(store.database) as db:count_before=db.execute('SELECT COUNT(*) FROM executions').fetchone()[0]
    replay=continue_backlog(envelope,repo,state_store=ExecutionStateStore(store.database),repo_root=root)
    with sqlite3.connect(store.database) as db:assert db.execute('SELECT COUNT(*) FROM executions').fetchone()[0]==count_before
    assert replay['status']=='completed' and replay['checkpoint']['completed']==envelope['task_allowlist']


@pytest.mark.parametrize('native_session',[True],indirect=True)
def test_external_commit_through_native_development_loop(native_session):
    # Use the same independent fixture assessor, real registered skills, Git
    # publication, postmerge testing and lifecycle acceptance as Step 108B.
    test_three_native_coordinator_cycles_and_durable_completed_recovery(native_session)
    _,store,envelope,_,plans,_,_=native_session
    from engine.external_change import is_external
    assert is_external(plans[0]['input']['coding']['deterministic_edit'])
    result=Path(plans[-1]['next_source_root'])/'tests/test_story0.py'
    assert result.read_text().endswith('# externally contributed test\n')
    key='continuation:'+envelope['session_id']+':story:'+envelope['task_allowlist'][0]+':native:implement'
    record=store.get_execution_by_key(key)
    assert record.status=='completed'
    assert record.task['input']['deterministic_edit']['origin_commit']==plans[0]['input']['coding']['deterministic_edit']['origin_commit']


def session_control(fixture,operation):
    from engine.runtime import operate
    from engine.cli import _permission_check
    from engine.grants import LazyGrantStore
    root,store,envelope,*_=fixture
    parent=store.get_execution_by_key('continuation:'+envelope['session_id'])
    return operate({'operation':operation,'execution_id':parent.execution_id,'approval_fingerprint':envelope_fingerprint(envelope)},
      state_store=ExecutionStateStore(store.database),repo_root=root,
      permission_check=_permission_check(LazyGrantStore(root),'operator_runtime','registered_workflow_runtime','rig-build',
        approval_fingerprint=envelope_fingerprint(envelope),repo_root=root))


@pytest.mark.parametrize('control',['pause','cancel','revocation','expiry'])
def test_native_inflight_controls_preserve_completed_effects(native_session,monkeypatch,control):
    from engine.self_build import continue_backlog
    from engine.grants import release_operating_envelope
    root,store,envelope,repo,plans,_,_=native_session
    def change(actor):
        if control in {'pause','cancel'}:
            response=session_control(native_session,control)
            assert response['status']==('pause_requested' if control=='pause' else 'cancellation_requested'),response
        elif control=='revocation':
            data=json.loads(runtime_grant_path(root).read_text())
            ids=[g['grant_id'] for g in data['grants'] if g['scope'].get('resource')=='continuation_session']
            release_operating_envelope(envelope_fingerprint(envelope),ids,repo_root=root)
        else:
            import engine.permissions as permissions
            from datetime import datetime,timezone
            class AdvancedClock(datetime):
                @classmethod
                def now(cls,tz=None):return datetime(2100,1,1,tzinfo=timezone.utc)
            monkeypatch.setattr(permissions,'datetime',AdvancedClock)
    with IndependentFixtureAssessor(native_session,change) as actor:
        result=continue_backlog(envelope,repo,state_store=store,repo_root=root)
    assert not actor.errors, "\n".join(actor.errors)
    assert actor.controlled
    assert result['status']=='blocked',result
    parent=store.get_execution_by_key('continuation:'+envelope['session_id'])
    assert parent.steps[0]['checkpoint']['completed']==[]
    first_key='continuation:'+envelope['session_id']+':story:'+envelope['task_allowlist'][0]+':native:test'
    tested_before=store.get_execution_by_key(first_key)
    evidence_id=tested_before.execution_id
    retained_test_steps=tested_before.steps
    assert not any(g['scope'].get('session_id','').startswith('task-') for g in json.loads(runtime_grant_path(root).read_text())['grants'])
    assert store.get_execution_by_key(first_key.removesuffix(':test')+':commit') is None
    if control=='pause':
        paused_status=session_control(native_session,'status')
        assert paused_status['execution']['status']=='interrupted'
        assert paused_status['execution']['session']['reason_code']=='pause_requested'
        with IndependentFixtureAssessor(native_session) as actor:
            resumed=session_control(native_session,'resume')
        assert not actor.errors, "\n".join(actor.errors)
        assert resumed['status']=='completed',resumed
        tested_after=store.get_execution_by_key(first_key)
        assert tested_after.execution_id==evidence_id and tested_after.steps==retained_test_steps
        assert tested_after.updated_at==tested_before.updated_at
        assert resumed['checkpoint']['completed']==envelope['task_allowlist']
        from engine.budgets import DurableBudgetStore
        assert DurableBudgetStore(store.database,'inspection').session_snapshot('continuation:'+envelope['session_id'])['stories']==3
        retain_trace(native_session,'pause-restart-resume',resumed)
    elif control=='cancel':
        assert session_control(native_session,'recover')['status']=='blocked'
    else:
        denied=continue_backlog(envelope,repo,state_store=ExecutionStateStore(store.database),repo_root=root)
        assert denied['reason_code']=='session_authority_denied',denied


def retain_trace(fixture,label,result):
    import os,sqlite3
    directory=os.environ.get('RIG_FIXTURE_EVIDENCE_DIR')
    if not directory:return
    root,store,envelope,repo,plans,_,_=fixture
    with sqlite3.connect(store.database) as db:
        executions=[]
        for key,status,task,steps in db.execute('SELECT idempotency_key,status,task_json,steps_json FROM executions ORDER BY created_at,execution_id'):
            executions.append({'key':key,'status':status,'workflow':json.loads(task).get('workflow',{}).get('id'),
              'steps':[{'step_id':s['step_id'],'status':s['status'],'dispatch':s.get('checkpoint',{}).get('dispatch_evidence'),
                'error':s.get('checkpoint',{}).get('last_outcome',{}).get('error')} for s in json.loads(steps)]})
    write(Path(directory)/(label+'.json'),{'evidence_kind':'isolated_fixture_only','result':result,'executions':executions,
      'controller_fingerprint':envelope['source_fingerprint'],'initial_source':envelope['target_fingerprint']})
