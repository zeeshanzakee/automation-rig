import copy
import json
import shutil
from pathlib import Path
import pytest
from engine.permissions import PermissionDecision
from engine.registry import ROOT, validate_registry, validate_trusted_registration
from engine import dispatch
from tools.workspace import provision as tool


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for folder in ['contracts','tools','skills','agents','config','engine']:
        shutil.copytree(ROOT/folder,tmp_path/folder)
    path=tmp_path/'rig-build/architecture';path.mkdir(parents=True)
    shutil.copyfile(ROOT/'rig-build/architecture/permission-vocabulary.json',path/'permission-vocabulary.json')
    monkeypatch.setattr(dispatch,'ROOT',tmp_path)
    monkeypatch.setattr(tool,'ROOT',tmp_path)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(tmp_path.parent/(tmp_path.name+'-trusted')))
    assert validate_registry(tmp_path) == []
    return tmp_path


def payload():
    return {'request':{'request_id':'new-1','intent':'new_project','workspace_id':'demo'},'name':'Demo',
        'initial_requirements':{'items':[{'id':'REQ-001','title':'Initial structured requirement','status':'proposed'}]},
        'initial_backlog':{'items':[{'id':'PRJ-001','title':'Initial delivery work','status':'proposed','requirement_refs':['REQ-001']}]}}


def allow(_):return PermissionDecision(True,'allowed')


def activate(root):
    p=root/'tools/workspace/manifests/provision.json';d=json.loads(p.read_text());d['status']='active';p.write_text(json.dumps(d))


def invoke(root,p=None,permission=allow):
    activate(root)
    return dispatch.dispatch_tool({'tool_id':'workspace.provision','version':'1.0.0','payload':p or payload(),'context':{}},permission_check=permission)


def test_planned_provision_binding_valid_but_inactive(workspace):
    p=workspace/'tools/workspace/manifests/provision.json'
    m=json.loads(p.read_text());m['status']='planned';p.write_text(json.dumps(m))
    assert validate_trusted_registration(m,workspace)['validation_result']=='passed'
    result=dispatch.dispatch_tool({'tool_id':'workspace.provision','version':'1.0.0','payload':payload(),'context':{}},permission_check=allow)
    assert result['status']=='denied'
    assert not (workspace/'projects').exists()


def test_registered_provision_initialises_proposed_owned_records_without_ai(workspace,monkeypatch):
    from engine.ai_gateway import AIGateway
    monkeypatch.setattr(AIGateway,'invoke',lambda *a,**k:pytest.fail('structured provisioning must not call AI'))
    requested=[]
    result=invoke(workspace,permission=lambda request: requested.append(request) or allow(request))
    assert next(q['scope'] for q in requested if q['permission']=='telemetry.publish')['visibility']=='workspace'
    assert result['status']=='success',result
    output=result['result'];assert output['status']=='provisioned',output
    target=workspace/'projects/demo'
    assert (target/'.git').is_dir()
    assert (target/'monitoring/start.py').is_file()
    assert json.loads((target/'requirements/functional.json').read_text())==payload()['initial_requirements']
    assert json.loads((target/'backlog.json').read_text())==payload()['initial_backlog']
    assert output['handoff']['requirements_owner']=='requirements'
    assert output['handoff']['backlog_owner']=='delivery'
    before=(target/'backlog.json').read_bytes()
    assert invoke(workspace)['result']['reason_code']=='workspace_exists'
    assert (target/'backlog.json').read_bytes()==before


@pytest.mark.parametrize('fault',['traversal','reserved','verified','broken_link','duplicate_req','symlink'])
def test_provision_rejects_invalid_scope_or_initial_lifecycle_without_project(workspace,fault,tmp_path):
    p=payload()
    if fault=='traversal':p['request']['workspace_id']='../escape'
    if fault=='reserved':p['request']['workspace_id']='rig-build'
    if fault=='verified':p['initial_backlog']['items'][0]['status']='done'
    if fault=='broken_link':p['initial_backlog']['items'][0]['requirement_refs']=['MISSING']
    if fault=='duplicate_req':p['initial_requirements']['items']*=2
    if fault=='symlink':
        target=workspace.parent/(workspace.name+'-outside');target.mkdir()
        (workspace/'projects').symlink_to(target,target_is_directory=True)
    result=invoke(workspace,p)
    assert result['status']!='success' or result['result']['status']!='provisioned',result
    assert not (workspace/'projects/demo').exists()


@pytest.mark.parametrize('permission',tool.PERMISSIONS)
def test_missing_any_provision_grant_makes_no_project(workspace,permission):
    result=invoke(workspace,permission=lambda r:PermissionDecision(r['permission']!=permission,'denied' if r['permission']==permission else 'allowed'))
    assert result['status']=='denied'
    assert not (workspace/'projects').exists()


def test_point_of_use_requires_trusted_context(workspace):
    assert tool.run(payload(),{})['status']=='denied'
    assert not (workspace/'projects').exists()


def test_new_project_registered_workflow_disposable_execution(workspace,monkeypatch):
    from engine import workflow
    from engine.state import ExecutionStateStore
    activate(workspace)
    monkeypatch.setattr(workflow,'ROOT',workspace)
    flow=json.loads((ROOT/'workflows/new_project.json').read_text());flow['status']='active'
    result=workflow.execute_workflow(flow,permission_check=allow,state_store=ExecutionStateStore(workspace.parent/'provision-run.sqlite'),idempotency_key='project-test',max_attempts=1,time_limit_seconds=30,repo_root=workspace,input_payload=payload())
    assert result['status']=='success',result
    assert result['outputs']['provision']['status']=='provisioned'


def test_revoked_write_grant_before_publish_does_not_leave_project(workspace):
    writes=[]
    def permissions(request):
        if request['permission']=='filesystem.write':
            writes.append(True)
            if len(writes)>=3:return PermissionDecision(False,'grant_expired')
        return allow(request)
    result=invoke(workspace,permission=permissions)
    assert result['result']['status']=='denied',result
    assert result['result']['reason_code']=='permission_revoked'
    assert not (workspace/'projects/demo').exists()
    assert not list((workspace/'projects').glob('.stage-*'))
