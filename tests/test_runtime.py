"""Registered host-runtime fixtures; no live activation or shared state."""
import json
import shutil
from pathlib import Path

import pytest
from engine.permissions import PermissionDecision
from engine.state import ExecutionStateStore
from engine.registry import ROOT
from engine.runtime import operate


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    import engine.runtime as runtime_module
    import engine.workflow as workflow
    import engine.dispatch as dispatch
    root = tmp_path / 'source'
    for name in ('contracts', 'tools', 'config', 'agents', 'skills', 'workflows', 'rig-build', 'governance', 'engine'):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns('__pycache__', '.rig'))
    config = root / 'tools/process/manifests/execute.json'
    data = json.loads(config.read_text()); data['status'] = 'active'; config.write_text(json.dumps(data))
    flow = {'id':'fixture_runtime', 'status':'active','version':'1.0.0','steps':[
        {'id':'validate','depends_on':[], 'tool':{'id':'schema.validate','version':'1.0.0'},
         'input_mapping':{'schema_id':{'literal':'https://automation-rig.local/contracts/tool-side-effects.v1.schema.json'},
                          'data':{'literal':{'resource_kind':'filesystem','reversibility':'reversible'}}}, 'output_mapping':{}}]}
    (root / 'workflows/fixture_runtime.json').write_text(json.dumps(flow))
    for module in (runtime_module, workflow, dispatch):monkeypatch.setattr(module, 'ROOT', root)
    store = ExecutionStateStore(tmp_path / 'external/state.sqlite')
    checks=[]
    def allowed(request):
        checks.append(request)
        return PermissionDecision(True,'allowed')
    return root,store,checks,allowed


def start():
    return {'operation':'start','workflow_id':'fixture_runtime','idempotency_key':'fixture-1',
            'max_duration_seconds':60,'approval_fingerprint':'a'*64}


def test_actual_registered_dispatch_and_durable_status(runtime):
    root, store, checks, allowed = runtime
    result=operate(start(),state_store=store,permission_check=allowed,repo_root=root)
    assert result['status']=='success', result
    assert result['outputs']['validate']['valid'] is True
    record=store.get_execution(result['execution_id'])
    assert record.steps[0]['checkpoint']['dispatch_evidence']['binding']=='tools.schema.validate:run'
    checks.clear()
    again=operate(start(),state_store=ExecutionStateStore(store.database),permission_check=allowed,repo_root=root)
    assert again['status']=='success'
    assert all(c['permission']!='filesystem.read' for c in checks)
    status=operate({'operation':'status','execution_id':record.execution_id,'approval_fingerprint':'a'*64},
                   state_store=store,permission_check=allowed,repo_root=root)
    assert status['execution']['steps']==[{'step_id':'validate','status':'completed'}]
    assert 'input' not in status['execution']


def test_inactive_or_denied_runtime_has_no_execution(runtime):
    root,store,checks,allowed=runtime
    denied=operate(start(),state_store=store,permission_check=lambda r:PermissionDecision(False,'expired'),repo_root=root)
    assert denied['status']=='denied'
    assert store.get_execution_by_key('fixture-1') is None
    p=root/'tools/process/manifests/execute.json';d=json.loads(p.read_text());d['status']='planned';p.write_text(json.dumps(d))
    assert operate(start(),state_store=store,permission_check=allowed,repo_root=root)['error']['code']=='runtime_inactive'
    assert not checks


def test_recovery_blocks_changed_workflow_and_approval(runtime):
    root,store,checks,allowed=runtime
    result=operate(start(),state_store=store,permission_check=allowed,repo_root=root)
    req={'operation':'recover','execution_id':result['execution_id'],'approval_fingerprint':'b'*64}
    assert operate(req,state_store=store,permission_check=allowed,repo_root=root)['error']['code']=='runtime_approval_changed'
    p=root/'workflows/fixture_runtime.json';p.write_text(p.read_text()+'\n')
    req['approval_fingerprint']='a'*64
    assert operate(req,state_store=store,permission_check=allowed,repo_root=root)['error']['code']=='registered_workflow_changed'


def test_control_operations_pause_resume_and_cancel_real_workflow(runtime):
    root,store,checks,allowed=runtime
    p=root/'workflows/fixture_runtime.json'; flow=json.loads(p.read_text())
    second=json.loads(json.dumps(flow['steps'][0])); second.update(id='second',depends_on=['validate'])
    flow['steps'].append(second);p.write_text(json.dumps(flow))
    requested=[]
    def controller(req):
        if req['permission']=='filesystem.read' and not requested:
            record=store.get_execution_by_key('fixture-1')
            control={'operation':'pause','execution_id':record.execution_id,'approval_fingerprint':'a'*64}
            denied=operate(control,state_store=store,permission_check=lambda r:PermissionDecision(False,'revoked'),repo_root=root)
            assert denied['status']=='denied'
            assert not store.get_execution(record.execution_id).task.get('pause_requested')
            requested.append(operate(control,state_store=store,permission_check=allowed,repo_root=root))
        return allowed(req)
    paused=operate(start(),state_store=store,permission_check=controller,repo_root=root)
    assert paused['error']['code']=='pause_requested'
    assert paused['completed_steps']==['validate']
    resumed=operate({'operation':'resume','execution_id':paused['execution_id'],'approval_fingerprint':'a'*64},
                    state_store=ExecutionStateStore(store.database),permission_check=allowed,repo_root=root)
    assert resumed['status']=='success',resumed
    assert resumed['completed_steps']==['validate','second']
    # Start a separate durable cycle and cancel it while paused at a safe boundary.
    requested.clear(); req=start();req['idempotency_key']='fixture-2'
    def cancellation(req):
        if req['permission']=='filesystem.read' and not requested:
            r=store.get_execution_by_key('fixture-2');requested.append(True)
            assert operate({'operation':'cancel','execution_id':r.execution_id,'approval_fingerprint':'a'*64},
                           state_store=store,permission_check=allowed,repo_root=root)['status']=='cancellation_requested'
        return allowed(req)
    cancelled=operate(req,state_store=store,permission_check=cancellation,repo_root=root)
    assert cancelled['error']['code']=='cancellation_requested'
    recovered=operate({'operation':'recover','execution_id':cancelled['execution_id'],'approval_fingerprint':'a'*64},
                      state_store=store,permission_check=allowed,repo_root=root)
    assert recovered['error']['code']=='cancellation_requested'


def test_registered_david_readiness_uses_canonical_dor_and_cas(runtime):
    from engine.backlog import flatten_items
    from engine.workflow import execute_registered_skill
    import hashlib
    root,store,checks,allowed=runtime
    path=root/'rig-build/backlog.json';data=json.loads(path.read_text())
    task=next(t for t in flatten_items(data) if t['id']=='RIG-0005.13')
    # Disposable proposed implementation, with all predecessor obligations retained.
    task['status']='proposed'
    path.write_text(json.dumps(data,indent=2)+'\n')
    for p in [root/'tools/delivery/manifests/transition_ready.json',root/'skills/delivery/refine_readiness.json']:
        d=json.loads(p.read_text());d['status']='active';p.write_text(json.dumps(d))
    p=root/'agents/delivery.json';agent=json.loads(p.read_text());agent['active_skills']=list(dict.fromkeys(agent['active_skills']+['delivery.refine_readiness']));p.write_text(json.dumps(agent))
    payload={'task_id':task['id'],'expected_revision':hashlib.sha256(path.read_bytes()).hexdigest()}
    result=execute_registered_skill(agent,'delivery.refine_readiness',payload,workflow_id='fixture-readiness',
          permission_check=allowed,state_store=store,idempotency_key='fixture-ready',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert result['status']=='success',result
    current=next(t for t in flatten_items(json.loads(path.read_text())) if t['id']==task['id'])
    assert current['status']=='ready'
    assert current['acceptance_criteria']==task['acceptance_criteria']
    # A stale revision cannot transition another item or erase concurrent work.
    before=path.read_bytes()
    from engine.refinement import transition_task_readiness
    stale=transition_task_readiness(root,task['id'],'0'*64,permission_check=lambda *args:PermissionDecision(True,'allowed'))
    assert stale['reason_code']=='revision_conflict'
    assert path.read_bytes()==before


def test_registered_david_source_selection_requires_exact_source_scope(runtime):
    from engine.backlog import flatten_items
    from engine.workflow import execute_registered_skill
    root,store,checks,allowed=runtime
    authority=root.parent/'authoritative-candidate'
    for folder in ['rig-build','governance']:
        shutil.copytree(root/folder,authority/folder)
    p=authority/'rig-build/backlog.json'; data=json.loads(p.read_text())
    task=next(t for t in flatten_items(data) if t['id']=='RIG-0005.13');task['status']='ready'
    p.write_text(json.dumps(data,indent=2)+'\n')
    p=authority/'rig-build/delivery/milestones.json';data=json.loads(p.read_text())
    next(m for m in data['items'] if m['id']=='MS-0.2')['status']='planned'
    p.write_text(json.dumps(data,indent=2)+'\n')
    p=root/'skills/delivery/plan_source.json';data=json.loads(p.read_text());data['status']='active';p.write_text(json.dumps(data))
    agent_file=root/'agents/delivery.json'
    agent=json.loads(agent_file.read_text());agent['active_skills'].remove('delivery.plan_source');agent_file.write_text(json.dumps(agent))
    agent['active_skills'].append('delivery.plan_source')
    payload={'workspace_id':'rig-build','milestone_id':'MS-0.2','source_root':str(authority)}
    def check(request):
        # Existing unbound planning grants cannot be reused for another source.
        scope=request['scope']
        return PermissionDecision(scope.get('source_root')==str(authority),'allowed' if scope.get('source_root')==str(authority) else 'explicit_deny')
    # A caller-only activation must not bypass the canonical registry.
    unregistered=execute_registered_skill(agent,'delivery.plan_source',payload,workflow_id='fixture-source-selection',
          permission_check=check,state_store=store,idempotency_key='fixture-source-unregistered',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert unregistered['status']=='blocked',unregistered
    assert unregistered['error']['code']=='registered_agent_or_skill_changed'
    assert unregistered['execution_id'] is None
    assert store.get_execution_by_key('fixture-source-unregistered') is None
    # Commission the skill in the isolated fixture registry, not the production catalogue.
    agent_file.write_text(json.dumps(agent))
    result=execute_registered_skill(agent,'delivery.plan_source',payload,workflow_id='fixture-source-selection',
          permission_check=check,state_store=store,idempotency_key='fixture-source-select',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert result['status']=='success',result
    assert result['output']['selected']['id']==task['id']
    denied=execute_registered_skill(agent,'delivery.plan_source',payload,workflow_id='fixture-source-selection',
          permission_check=lambda r:PermissionDecision(False,'scope_mismatch'),state_store=store,
          idempotency_key='fixture-source-denied',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert denied['status']=='blocked'


def test_registered_skill_composition_persists_child_dispatch_and_resumes(runtime):
    root,store,checks,allowed=runtime
    path=root/'workflows/fixture_runtime.json'
    flow={'id':'fixture_runtime','version':'1.0.0','status':'active','steps':[
        {'id':name,'depends_on':[] if i==0 else ['first'],'skill':{'id':'intake.classify','version':'1.0.0'},
         'input_mapping':{'request':{'literal':{'request_id':name,'intent':'rig_build','workspace_id':'rig-build'}}},'output_mapping':{}}
        for i,name in enumerate(['first','second'])]}
    path.write_text(json.dumps(flow))
    paused=[]
    def check(req):
        if req['permission']=='filesystem.read' and not paused:
            r=store.get_execution_by_key('fixture-1')
            store.request_pause(r.execution_id);paused.append(True)
        return allowed(req)
    first=operate(start(),state_store=store,permission_check=check,repo_root=root)
    assert first['error']['code']=='pause_requested',first
    parent=store.get_execution(first['execution_id'])
    child=parent.steps[0]['checkpoint']['child_result']
    assert child['trace']['agent_id']=='intake'
    assert child['trace']['skill_id']=='intake.classify'
    assert child['output']['route_id']=='improve_rig'
    actual=store.get_execution(child['execution_id'])
    assert actual.steps[0]['checkpoint']['dispatch_evidence']['binding']=='tools.request.classify:run'
    restored=ExecutionStateStore(store.database)
    resume_request={'operation':'resume','execution_id':parent.execution_id,'approval_fingerprint':'a'*64}
    denied=operate(resume_request,state_store=restored,
                   permission_check=lambda req:PermissionDecision(False,'revoked'),repo_root=root)
    assert denied['status']=='denied'
    assert restored.get_execution(child['execution_id'])==actual
    owner=root/'agents/intake.json'; original=owner.read_bytes()
    changed=json.loads(original);changed['purpose']+=' changed after interruption';owner.write_text(json.dumps(changed))
    stale=operate(resume_request,state_store=restored,permission_check=allowed,repo_root=root)
    assert stale['error']['code']=='registry_changed'
    assert restored.get_execution(parent.execution_id).task['pause_requested']
    owner.write_bytes(original)
    result=operate({'operation':'resume','execution_id':parent.execution_id,'approval_fingerprint':'a'*64},
                   state_store=restored,permission_check=allowed,repo_root=root)
    assert result['status']=='success',result
    assert result['completed_steps']==['first','second']
    assert restored.get_execution(child['execution_id'])==actual
    assert 'skill:intake.classify' in restored.get_execution(parent.execution_id).registry_versions


def test_registered_no_work_skill_remains_no_work_after_pause_restart(runtime):
    root,store,checks,allowed=runtime
    flow={'id':'fixture_runtime','version':'1.0.0','status':'active','steps':[
      {'id':'select','depends_on':[],'skill':{'id':'delivery.manage_backlog','version':'1.0.0'},
       'input_mapping':{'workspace_id':{'literal':'rig-build'},'milestone_id':{'literal':'MS-0.1.1-ADAM'}},'output_mapping':{}},
      {'id':'engineering','depends_on':['select'],'skill':{'id':'intake.classify','version':'1.0.0'},
       'input_mapping':{'request':{'literal':{'request_id':'no-work','intent':'rig_build','workspace_id':'rig-build'}}},'output_mapping':{}}]}
    (root/'workflows/fixture_runtime.json').write_text(json.dumps(flow))
    once=[]
    def check(req):
        if req['permission']=='delivery.plan' and not once:
            store.request_pause(store.get_execution_by_key('fixture-1').execution_id);once.append(True)
        return allowed(req)
    paused=operate(start(),state_store=store,permission_check=check,repo_root=root)
    assert paused['error']['code']=='pause_requested',paused
    assert paused['outputs']['select']['status']=='no_work',paused
    result=operate({'operation':'resume','execution_id':paused['execution_id'],'approval_fingerprint':'a'*64},
                   state_store=ExecutionStateStore(store.database),permission_check=allowed,repo_root=root)
    assert result['status']=='success',result
    assert result['outputs']['engineering']['reason']=='dependency_no_work'
    assert store.get_execution_by_key('fixture-1:skill:engineering') is None


def test_registered_external_story_activation_requires_ready_and_exact_revision(runtime):
    from engine.backlog import flatten_items
    from engine.workflow import execute_registered_skill
    import hashlib
    root,store,checks,allowed=runtime
    source=root.parent/'implementation-source'
    for folder in ['rig-build','governance']:shutil.copytree(root/folder,source/folder)
    import subprocess
    subprocess.run(['git','init','-q',str(source)],check=True)
    subprocess.run(['git','-C',str(source),'symbolic-ref','HEAD','refs/heads/rig/fixture-source'],check=True)
    p=source/'rig-build/backlog.json';d=json.loads(p.read_text())
    task=next(t for t in flatten_items(d) if t['id']=='RIG-0005.13');task['status']='ready'
    p.write_text(json.dumps(d,indent=2)+'\n')
    original=task['acceptance_criteria'][:]
    for path in [root/'tools/delivery/manifests/activate_story.json',root/'skills/delivery/activate_story.json']:
        d=json.loads(path.read_text());d['status']='active';path.write_text(json.dumps(d))
    agent=json.loads((root/'agents/delivery.json').read_text())
    if 'delivery.activate_story' not in agent['active_skills']:
        agent['active_skills'].append('delivery.activate_story')
    payload={'source_root':str(source),'task_id':task['id'],'expected_revision':hashlib.sha256(p.read_bytes()).hexdigest()}
    result=execute_registered_skill(agent,'delivery.activate_story',payload,workflow_id='improve_rig',permission_check=allowed,
        state_store=store,idempotency_key='external-activation',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert result['status']=='success',result
    active=next(t for t in flatten_items(json.loads(p.read_text())) if t['id']==task['id'])
    assert active['status']=='active' and active['acceptance_criteria']==original
    assert result['output']['backlog_revision']==hashlib.sha256(p.read_bytes()).hexdigest()
    before=p.read_bytes()
    replay=execute_registered_skill(agent,'delivery.activate_story',payload,workflow_id='improve_rig',permission_check=allowed,
        state_store=store,idempotency_key='external-activation',max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert replay['execution_id']==result['execution_id'] and p.read_bytes()==before


def test_native_story_executor_cannot_be_run_as_an_empty_declarative_workflow(runtime):
    from engine.workflow import validate_workflow,execute_workflow
    root,store,checks,allowed=runtime
    descriptor=json.loads((root/'workflows/engineering_story.json').read_text())
    descriptor['status']='active'
    plan=validate_workflow(descriptor,root)
    assert plan.status=='blocked' and plan.error['code']=='host_executor_required'
    denied=execute_workflow(descriptor,permission_check=allowed,state_store=store,idempotency_key='no-empty-success',
                           max_attempts=1,time_limit_seconds=30,repo_root=root)
    assert denied['status']=='blocked'
    assert store.get_execution_by_key('no-empty-success') is None
    request={**start(),'workflow_id':'engineering_story','input':{}}
    path=root/'workflows/engineering_story.json'
    inactive_descriptor={**descriptor,'status':'planned'}
    path.write_text(json.dumps(inactive_descriptor))
    inactive=operate(request,state_store=store,permission_check=allowed,repo_root=root)
    assert inactive['error']['code']=='registered_workflow_unavailable'
    path.write_text(json.dumps(descriptor))
    invalid=operate(request,state_store=store,permission_check=allowed,repo_root=root)
    assert invalid['error']['code']=='engineering_story_input_invalid'
    assert store.get_execution_by_key('fixture-1') is None
