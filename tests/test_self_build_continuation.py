"""Session admission/stop fixtures using actual grants, approvals and David dispatch.

These cases are not the outstanding three complete engineering-cycle proof.
"""
import json
import hashlib
import shutil
import subprocess
from pathlib import Path
import pytest
from tests.test_runtime import runtime
from engine.grants import envelope_fingerprint,provision_operating_envelope
from engine.evidence import source_fingerprint
from engine.approvals import ApprovalStore
from engine.self_build import continue_backlog


@pytest.fixture
def session(runtime,monkeypatch,request):
    import engine.self_build as coordinator
    import engine.grants as grants
    from engine.runtime_paths import runtime_grant_path,shared_state_root
    root,store,_,_=runtime
    for module in [coordinator,grants]:monkeypatch.setattr(module,'ROOT',root)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(root.parent/'external-state'))
    source=root.parent/'workspace/source'
    for folder in ['rig-build','governance']:
        shutil.copytree(root/folder,source/folder)
    p=source/'rig-build/backlog.json';d=json.loads(p.read_text())
    from engine.backlog import flatten_items
    next(t for t in flatten_items(d) if t['id']=='RIG-0005.13')['status']='ready'
    target=next(t for t in flatten_items(d) if t['id']=='RIG-0005.13')

    p.write_text(json.dumps(d,indent=2)+'\n')
    source_tasks={t['id']:t for t in flatten_items(json.loads(p.read_text()))}
    assert target['status']=='ready' and target['dispatchable'] is True
    assert all(source_tasks[dep]['status']=='verified' for dep in target['dependencies'])
    p=source/'rig-build/delivery/milestones.json';d=json.loads(p.read_text());next(m for m in d['items'] if m['id']=='MS-0.2')['status']='planned';p.write_text(json.dumps(d,indent=2)+'\n')
    p=root/'skills/delivery/plan_session.json';d=json.loads(p.read_text());d['status']='active';p.write_text(json.dumps(d))
    p=root/'agents/delivery.json';d=json.loads(p.read_text())
    if 'delivery.plan_session' not in d['active_skills']:
        d['active_skills'].append('delivery.plan_session')
    p.write_text(json.dumps(d))
    for directory in [root,source]:subprocess.run(['git','init','-q',str(directory)],check=True)
    session_scope={'resource':'continuation_session','workspace_id':'rig-build','session_id':'fixture','source_root':str(source)}
    capabilities=[{'principal':p,'workflow':w,'permission':permission,'scope':scope,'effect':'allow','approval_ref':'fixture-cap-'+str(i)}
      for i,(p,w,permission,scope) in enumerate([
       ('operator_runtime','registered_workflow_runtime','process.execute',session_scope),
       ('delivery','david.plan_next','backlog.read',{'resource':'backlog','workspace_id':'rig-build','source_root':str(source)}),
       ('delivery','david.plan_next','delivery.plan',{'resource':'delivery','workspace_id':'rig-build','milestone_id':'MS-0.2','source_root':str(source)})])]
    options=getattr(request,'param',False)
    execution_plans={}
    if isinstance(options,dict) and options.get('external_plan'):
        plan_dir=shared_state_root(root)/'plans';plan_dir.mkdir(parents=True,exist_ok=True)
        plan_file=plan_dir/'fixture-plan.json';plan_file.write_text('{}\n')
        execution_plans={'RIG-0005.13':{'path':str(plan_file),'sha256':hashlib.sha256(plan_file.read_bytes()).hexdigest()}}
        capabilities.append({'principal':'operator_runtime','workflow':'registered_workflow_runtime','permission':'approval.read',
          'scope':{'resource':'execution_plan','workspace_id':'rig-build','task_id':'RIG-0005.13','path':str(plan_file)},
          'effect':'allow','approval_ref':'fixture-plan-read'})
    envelope={'session_id':'fixture','workspace_id':'rig-build','source_fingerprint':source_fingerprint(root)['digest'],
       'target_fingerprint':source_fingerprint(source)['digest'],'expires_at':'2099-01-01T00:00:00Z',
       'workspace_root':str(source.parent),'worktree_root':str(source.parent/'candidates'),
       'task_allowlist':['RIG-0005.13'],'milestone_allowlist':['MS-0.2'],
       'limits':{'max_stories':3,'max_duration_seconds':3600,'max_provider_invocations':0,'max_input_tokens':0,
                  'max_output_tokens':0,'max_cost_microusd':0,'paid_api_fallback':False,'max_retries':0},
       'capabilities':capabilities,'stop_conditions':['missing_authority','invalid_evidence'],
       'continue_independent_when_blocked':options is True,'execution_plans':execution_plans}
    assert envelope['task_allowlist']==['RIG-0005.13']
    if isinstance(options,dict) and options.get('limit_one'):envelope['limits']['max_stories']=1
    state=shared_state_root(root)/'state';state.mkdir(parents=True,exist_ok=True)
    approvals=ApprovalStore(state/'approvals.db');fp=envelope_fingerprint(envelope)
    base={'approval_kind':'permission_grant','fingerprint':fp,'source_fingerprint':envelope['source_fingerprint'],
      'target_fingerprint':envelope['target_fingerprint'],'approved_by':'fixture-human','rationale':'Isolated session fixture',
      'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-02T00:00:00Z'}
    for cap in capabilities:
        assert approvals.record({**base,'approval_ref':cap['approval_ref'],'principal':cap['principal'],'action':cap['permission'],'resource':cap['scope']}).status=='stored'
    assert approvals.record({**base,'approval_ref':'fixture-install','principal':'operator_runtime','action':'filesystem.write',
      'resource':{'resource':'runtime_grants','session_id':'fixture','path':str(runtime_grant_path(root))}}).status=='stored'
    receipt=provision_operating_envelope(envelope,approval_ref='fixture-install',approval_store=approvals,repo_root=root)
    return root,source,store,envelope,receipt


def test_registered_session_persists_precise_missing_plan_without_reselection_loop(session):
    root,source,store,envelope,receipt=session
    result=continue_backlog(envelope,source,state_store=store,repo_root=root)
    assert result['reason_code']=='canonical_registered_engineering_plan_required:RIG-0005.13',result
    parent=store.get_execution_by_key('continuation:fixture')
    assert parent.status=='interrupted'
    assert parent.steps[0]['checkpoint']['completed']==[]
    assert parent.steps[0]['checkpoint']['reason_code']==result['reason_code']
    # No story or provider effect is charged when the engineering contract is absent.
    from engine.budgets import DurableBudgetStore
    assert DurableBudgetStore(store.database,'inspection').session_snapshot('continuation:fixture')['stories']==0


def test_session_authority_revocation_is_checked_on_restart(session):
    from engine.grants import release_operating_envelope
    root,source,store,envelope,receipt=session
    first=continue_backlog(envelope,source,state_store=store,repo_root=root)
    release_operating_envelope(receipt['envelope_fingerprint'],receipt['grant_ids'],repo_root=root)
    before=store.get_execution_by_key('continuation:fixture')
    second=continue_backlog(envelope,source,state_store=store,repo_root=root)
    assert second['reason_code']=='session_authority_denied'
    assert store.get_execution(before.execution_id)==before


@pytest.mark.parametrize('session',[True],indirect=True)
def test_approved_independent_continuation_durably_excludes_unchanged_blocker(session):
    import sqlite3
    root,source,store,envelope,_=session
    result=continue_backlog(envelope,source,state_store=store,repo_root=root)
    assert result['reason_code']=='all_authorised_stories_blocked',result
    assert result['checkpoint']['excluded']=={'RIG-0005.13':'canonical_registered_engineering_plan_required:RIG-0005.13'}
    with sqlite3.connect(store.database) as db:
        before=db.execute("SELECT count(*) FROM executions WHERE idempotency_key LIKE 'continuation:fixture:select:%'").fetchone()[0]
    assert before==1
    again=continue_backlog(envelope,source,state_store=store,repo_root=root)
    assert again['reason_code']=='all_authorised_stories_blocked'
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT count(*) FROM executions WHERE idempotency_key LIKE 'continuation:fixture:select:%'").fetchone()[0]==before


@pytest.mark.parametrize('session',[{'external_plan':True}],indirect=True)
def test_external_operational_plan_is_hash_bound_without_a_source_fingerprint_cycle(session):
    root,source,store,envelope,_=session
    plan=Path(envelope['execution_plans']['RIG-0005.13']['path'])
    before=source_fingerprint(source)
    plan.write_text('{"changed_after_approval":true}\n')
    assert source_fingerprint(source)==before
    result=continue_backlog(envelope,source,state_store=store,repo_root=root)
    assert result['reason_code']=='execution_plan_fingerprint_changed:RIG-0005.13',result
    assert store.get_execution_by_key('continuation:fixture').steps[0]['checkpoint']['completed']==[]


@pytest.mark.parametrize('session',[{'limit_one':True}],indirect=True)
def test_completed_step_crash_window_finishes_without_new_dispatch(session):
    """Ledger protocol fixture only; not evidence of an engineering cycle."""
    from engine.state import ExecutionStateStore
    from engine.budgets import DurableBudgetStore
    from datetime import datetime
    root,source,store,envelope,_=session
    key='continuation:'+envelope['session_id'];tid=envelope['task_allowlist'][0]
    task={'workflow':{'id':'continue_backlog'},'envelope':envelope,'initial_source_root':str(source),
          'runtime_approval_fingerprint':envelope_fingerprint(envelope)}
    record=store.begin_execution(key,task,{'continuation':'1.0.0','trusted_source':envelope['source_fingerprint']})
    cp={'completed':[tid],'source_root':str(source),'source_digest':envelope['target_fingerprint'],
        'active':None,'excluded':{},'reason_code':'session_story_limit_reached'}
    store.start_step(record.execution_id,'session',idempotent=True,checkpoint=cp)
    store.complete_step(record.execution_id,'session',cp)
    budget=DurableBudgetStore(store.database,'fixture')
    limits={k:envelope['limits'].get(k,0) for k in ['max_stories','max_duration_seconds','max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd']}
    budget.begin_session(key,limits,datetime.fromisoformat(envelope['expires_at'].replace('Z','+00:00')).timestamp())
    budget.reserve_session_effect(key,key+':story:'+tid,stories=1)
    before=(source/'rig-build/backlog.json').read_bytes()
    recovered=continue_backlog(envelope,source,state_store=ExecutionStateStore(store.database),repo_root=root)
    assert recovered['status']=='completed',recovered
    assert store.get_execution(record.execution_id).status=='completed'
    assert budget.session_snapshot(key)['stories']==1
    assert (source/'rig-build/backlog.json').read_bytes()==before
    assert store.get_execution_by_key(key+':story:'+tid) is None
