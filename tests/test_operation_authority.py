"""Real grant/approval evaluation for opt-in finite registered operations."""
import json
import shutil
import subprocess
import sys
from pathlib import Path
import pytest
from tests.test_runtime import runtime
from engine.approvals import ApprovalStore
from engine.grants import LazyGrantStore,envelope_fingerprint,provision_operating_envelope,release_operating_envelope
from engine.evidence import source_fingerprint
from engine.cli import _permission_check
from engine.operation_authority import operation_scope,task_authority_context,operation_context,POLICY
from engine.workflow import execute_workflow


@pytest.fixture
def authority(runtime,monkeypatch):
    import engine.grants as grants_module
    from engine.runtime_paths import shared_state_root,runtime_grant_path
    root,store,_,_=runtime
    monkeypatch.setattr(grants_module,'ROOT',root)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(root.parent/'protected-state'))
    workspace=root.parent/'workspace';source=workspace/'source';source.mkdir(parents=True)
    worktrees=workspace/'worktrees';worktrees.mkdir()
    for p in [root,source]:subprocess.run(['git','init','-q',str(p)],check=True)
    state=shared_state_root(root)/'state';state.mkdir(parents=True,exist_ok=True)
    approvals=ApprovalStore(state/'approvals.db')
    task_id='RIG-0005.13';effect='continuation:fixture:story:'+task_id
    control={'resource':'continuation_session','workspace_id':'rig-build','session_id':'parent','source_root':str(source)}
    base={'workspace_id':'rig-build','source_fingerprint':source_fingerprint(root)['digest'],
      'target_fingerprint':source_fingerprint(source)['digest'],'expires_at':'2099-01-01T00:00:00Z',
      'workspace_root':str(workspace),'worktree_root':str(worktrees),'task_allowlist':[task_id],
      'milestone_allowlist':['MS-0.2'],'limits':{'max_stories':1,'max_duration_seconds':3600,'max_provider_invocations':0,
      'max_input_tokens':0,'max_output_tokens':0,'max_cost_microusd':0,'paid_api_fallback':False,'max_retries':0},
      'operation_authority':POLICY,'approved_executables':[str(Path(sys.executable).resolve()),str(Path(shutil.which('git')).resolve())],
      'stop_conditions':['expiry','revocation','invalid_evidence']}
    task={**base,'session_id':'task','authority_role':'task'}
    projected=operation_scope(base,task,task_id,'schema.validate','filesystem.read')
    catalog={'principal':'intake','workflow':'operation_fixture','permission':'filesystem.read','scope':projected,
             'effect':'allow','activation':'task','approval_ref':'parent-catalog'}
    parent={**base,'session_id':'parent','authority_role':'session','capabilities':[
      {'principal':'operator_runtime','workflow':'registered_workflow_runtime','permission':'process.execute','scope':control,
       'effect':'allow','activation':'session','approval_ref':'parent-control'},catalog]}
    task['capabilities']=[{**catalog,'approval_ref':'task-operation'}]
    path=runtime_grant_path(root)
    def install(env,ref):
        fp=envelope_fingerprint(env)
        fixed={'approval_kind':'permission_grant','fingerprint':fp,'source_fingerprint':env['source_fingerprint'],
          'target_fingerprint':env['target_fingerprint'],'approved_by':'fixture-operator','rationale':'Finite isolated operation fixture',
          'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-02T00:00:00Z'}
        for cap in env['capabilities']:
            assert approvals.record({**fixed,'approval_ref':cap['approval_ref'],'principal':cap['principal'],
                'action':cap['permission'],'resource':cap['scope']}).status=='stored'
        assert approvals.record({**fixed,'approval_ref':ref,'principal':'operator_runtime','action':'filesystem.write',
            'resource':{'resource':'runtime_grants','session_id':env['session_id'],'path':str(path)}}).status=='stored'
        return provision_operating_envelope(env,approval_ref=ref,approval_store=approvals,repo_root=root)
    install(parent,'install-parent')
    assert not any(g['scope'].get('resource')=='registered_task_operation' for g in json.loads(path.read_text())['grants'])
    receipt=install(task,'install-task')
    lazy=LazyGrantStore(root)
    control_check=_permission_check(lazy,'operator_runtime','registered_workflow_runtime','rig-build',
        approval_fingerprint=envelope_fingerprint(parent),repo_root=root)
    registration=json.loads((root/'tools/process/manifests/execute.json').read_text())
    def admission():
        d=control_check({'permission':'process.execute','scope':control,'tool_registration':registration})
        return None if d.allowed else d.reason_code
    context={'parent':parent,'task':task,'task_id':task_id,'effect':effect,'state_store':store,'source_root':str(source),
             'repo_root':str(root),'admission':admission,'interpreter_environment':str(Path(sys.executable).parent.parent)}
    return root,store,context,lazy,path,receipt


def flow():
    return {'id':'operation_fixture','version':'1.0.0','steps':[{'id':'validate','depends_on':[],
      'tool':{'id':'schema.validate','version':'1.0.0'},'input_mapping':{
      'schema_id':{'literal':'https://automation-rig.local/contracts/tool-side-effects.v1.schema.json'},
      'data':{'literal':{'resource_kind':'filesystem','reversibility':'reversible'}}},'output_mapping':{}}]}


def run(authority,suffix='first'):
    root,store,context,lazy,_,_=authority
    token=task_authority_context.set(context)
    try:
        check=_permission_check(lazy,'intake','operation_fixture','rig-build',
            approval_fingerprint=envelope_fingerprint(context['task']),repo_root=root)
        return execute_workflow(flow(),permission_check=check,state_store=store,
            idempotency_key=context['effect']+':native:'+suffix,max_attempts=1,time_limit_seconds=30,repo_root=root)
    finally:task_authority_context.reset(token)


def test_real_signed_operation_grant_executes_and_task_cleanup_removes_authority(authority):
    root,store,context,lazy,path,receipt=authority
    result=run(authority)
    assert result['status']=='success',result
    assert result['outputs']['validate']['valid'] is True
    release_operating_envelope(receipt['envelope_fingerprint'],receipt['grant_ids'],repo_root=root)
    denied=run(authority,'after-cleanup')
    assert denied['status']=='blocked'
    assert not any(g['scope'].get('task_id')==context['task_id'] for g in json.loads(path.read_text())['grants'])


def test_concrete_revocation_cannot_be_overridden_by_operation_scope(authority):
    root,store,context,lazy,path,_=authority
    inventory=json.loads(path.read_text())
    inventory['grants'].append({'grant_id':'fixture-revocation','principal':'intake','workflow':'operation_fixture','workspace':'rig-build',
      'permission':'filesystem.read','scope':{'resource':'filesystem','path':str(root/'contracts')},'effect':'deny',
      'provenance':'Independent fixture revocation','validity':{'expires_at':'2099-01-01T00:00:00Z'}})
    path.write_text(json.dumps(inventory))
    result=run(authority)
    assert result['status']=='blocked',result
    record=store.get_execution(result['execution_id'])
    assert 'explicit_deny' in json.dumps(record.steps)


def test_operation_capability_requires_live_owned_native_frame(authority):
    root,store,context,lazy,_,_=authority
    token=task_authority_context.set(context)
    try:
        check=_permission_check(lazy,'intake','operation_fixture','rig-build',
            approval_fingerprint=envelope_fingerprint(context['task']),repo_root=root)
        registration={'id':'schema.validate','status':'active','permissions':['filesystem.read']}
        denied=check({'permission':'filesystem.read','scope':{'resource':'filesystem','path':str(root/'contracts')},'tool_registration':registration})
        assert not denied.allowed and denied.reason_code=='native_operation_context_required'
    finally:task_authority_context.reset(token)


def test_relative_stage_paths_remain_bound_to_candidate_and_traversal_denies(authority):
    from engine.operation_authority import authorised_scope
    root,store,context,lazy,_,_=authority
    candidate=Path(context['parent']['worktree_root'])/'candidate';candidate.mkdir()
    child=context['task'];scope=operation_scope(context['parent'],child,context['task_id'],'git.stage','git.stage')
    child['capabilities'].append({'principal':'development','workflow':'improve_rig','permission':'git.stage','scope':scope})
    owner=store.begin_execution(context['effect']+':stage',{'workflow':{'id':'fixture'}},{})
    store.start_step(owner.execution_id,'stage',idempotent=False,checkpoint={})
    token=operation_context.set({'tool_id':'git.stage','execution_id':owner.execution_id,'step_id':'stage','idempotency_key':owner.idempotency_key})
    try:
        resource={'resource':'git_index','path':str(candidate),'paths':json.dumps(['engine/story.py'])}
        assert authorised_scope(context,'development','improve_rig','git.stage',{'id':'git.stage'},resource)==scope
        with pytest.raises(ValueError,match='operation_paths_invalid'):
            authorised_scope(context,'development','improve_rig','git.stage',{'id':'git.stage'},{**resource,'paths':json.dumps(['../escape'])})
    finally:operation_context.reset(token)


@pytest.mark.parametrize('boundary',['root','outside','trusted'])
def test_provisioning_rejects_unbounded_or_trusted_worktree_roots(authority,boundary):
    from engine.grants import GrantStoreError
    root,store,context,lazy,path,_=authority
    env=json.loads(json.dumps(context['task']));before=path.read_bytes()
    if boundary=='root':env['workspace_root']='/'
    elif boundary=='outside':env['worktree_root']=str(root.parent/'outside')
    else:env['worktree_root']=str(root/'untrusted-candidates')
    # Boundary validation precedes approval lookup and never mutates inventory.
    with pytest.raises(GrantStoreError,match='operating_envelope_boundary_invalid'):
        provision_operating_envelope(env,approval_ref='not-approved',approval_store=None,repo_root=root)
    assert path.read_bytes()==before
