from __future__ import annotations

import hashlib
import json

from jsonschema import Draft202012Validator
import pytest

from engine.ai_gateway import GatewayResult
from engine.permissions import PermissionDecision
import tools.ai.execute_coding_task as coding_tool


def _payload(repository, worktree, *, path="src/module.py", expected=None):
    return {
        "execution_id": "test-execution-1", "workspace_id": "rig-build", "task_id": "RIG-0008.9",
        "workflow_id": "improve_rig", "workspace_root": str(repository.parent),
        "repository_path": str(repository), "worktree_path": str(worktree), "branch": "rig/rig-build/implementation/RIG-0008.9",
        "provider": "openai", "model": "gpt-6-luna", "task_prompt": "Make a scoped change",
        "reason": "The deterministic path cannot express this implementation", "approval_id": "test-approval",
        "cancellation_token": "test-cancel", "edit_scope": [path],
        "budget": {"max_invocations": 3, "max_input_tokens": 30000, "max_output_tokens": 12000,
                   "timeout_seconds": 600, "max_retries": 2},
    }


class MockGateway:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def invoke(self, request):
        self.requests.append(request)
        return self.response


def _permissions():
    return {name: {"resource": name} for name in [
        "ai.execute_coding", "ai.invoke", "network.external", "filesystem.read", "filesystem.write",
        "filesystem.create", "telemetry.publish", "approval.read"]}


def test_tool_applies_only_exact_provider_changes_in_isolated_candidate(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    worktree = tmp_path / "candidate"
    repository.mkdir()
    (worktree / "src").mkdir(parents=True)
    source = worktree / "src/module.py"
    source.write_text("before\n")
    previous = hashlib.sha256(source.read_bytes()).hexdigest()
    response = GatewayResult("succeeded", output={"summary": "updated module", "changes": [
        {"path": "src/module.py", "previous_sha256": previous, "content": "after\n"}]},
        usage={"input_tokens": 22, "cached_tokens": 4, "output_tokens": 7, "reasoning_tokens": 1,
               "duration_ms": 12, "cost_amount": None, "cost_currency": None}, execution_id="test-execution-1",
        invocation_count=1)
    gateway = MockGateway(response)
    monkeypatch.setattr(coding_tool, "_build_gateway", lambda _payload, _context: gateway)
    checks = []
    context = {"_trusted_permission_scopes": _permissions(),
               "_trusted_permission_check": lambda permission, scope: checks.append((permission, scope)) or PermissionDecision(True, "allowed")}

    result = coding_tool.run(_payload(repository, worktree, expected=previous), context)

    assert result["status"] == "succeeded"
    assert source.read_text() == "after\n"
    assert result["changed_files"] == [{"path": "src/module.py", "sha256": hashlib.sha256(b"after\n").hexdigest()}]
    assert result["usage"]["cached_tokens"] == 4
    assert set(permission for permission, _scope in checks) == set(_permissions())
    assert gateway.requests[0]["budget"]["max_invocations"] == 3
    schema = json.loads((coding_tool.ROOT / "contracts/ai-execute_coding_task-output.v1.schema.json").read_text())
    assert Draft202012Validator(schema).is_valid(result)


def test_tool_rejects_provider_path_outside_granted_edit_scope(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    worktree = tmp_path / "candidate"
    repository.mkdir()
    (worktree / "src").mkdir(parents=True)
    original = worktree / "src/module.py"
    original.write_text("safe\n")
    expected = hashlib.sha256(original.read_bytes()).hexdigest()
    response = GatewayResult("succeeded", output={"summary": "bad", "changes": [
        {"path": "../outside.py", "previous_sha256": None, "content": "bad\n"}]},
        usage={"input_tokens": 1, "output_tokens": 1}, execution_id="test-execution-1", invocation_count=1)
    monkeypatch.setattr(coding_tool, "_build_gateway", lambda _payload, _context: MockGateway(response))
    context = {"_trusted_permission_scopes": _permissions(),
               "_trusted_permission_check": lambda _permission, _scope: PermissionDecision(True, "allowed")}

    result = coding_tool.run(_payload(repository, worktree, expected=expected), context)

    assert (result["status"], result["error_code"]) == ("failed", "provider_edit_scope_violation")
    assert original.read_text() == "safe\n"


def test_tool_denies_without_every_required_scoped_permission(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    worktree = tmp_path / "candidate"
    repository.mkdir()
    (worktree / "src").mkdir(parents=True)
    source = worktree / "src/module.py"
    source.write_text("safe\n")
    gateway_called = []
    monkeypatch.setattr(coding_tool, "_build_gateway", lambda *_args: gateway_called.append(True))
    permissions = _permissions()
    permissions.pop("network.external")
    context = {"_trusted_permission_scopes": permissions,
               "_trusted_permission_check": lambda _permission, _scope: PermissionDecision(True, "allowed")}

    result = coding_tool.run(_payload(repository, worktree), context)

    assert result["error_code"] == "permission_denied"
    assert gateway_called == []


def test_build_gateway_uses_production_selector_and_durable_api_accounting(tmp_path,monkeypatch):
    from engine.approvals import ApprovalStore
    config=json.loads((coding_tool.ROOT/'config/providers.json').read_text())
    config['providers']['openai']['enabled']=True
    config['providers']['openai']['transports']['api']['enabled']=True
    (tmp_path/'config').mkdir();(tmp_path/'config/providers.json').write_text(json.dumps(config))
    monkeypatch.setattr(coding_tool,'ROOT',tmp_path)
    state=tmp_path.parent/(tmp_path.name+'-trusted');(state/'state').mkdir(parents=True)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(state))
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-test-only')
    from tests import test_ai_dispatch_scope as scope_fixture
    from pathlib import Path
    fixture=scope_fixture._payload(tmp_path)
    p={**_payload(Path(fixture["repository_path"]),Path(fixture["worktree_path"])),
       **fixture,"transport_mode":"api_only"}
    p["budget"].update(max_retries=2,timeout_seconds=120)
    from engine import dispatch, machine_policy
    monkeypatch.setattr(dispatch,"ROOT",tmp_path)
    monkeypatch.setattr(machine_policy,"ROOT",tmp_path)
    monkeypatch.setattr(coding_tool,"_macos",lambda:True)
    monkeypatch.setattr(coding_tool,"_keychain_credential",lambda:"synthetic-protected-key")
    context={'_trusted_permission_scopes':dispatch._ai_coding_permission_scopes(p),
             '_trusted_permission_check':lambda *_:PermissionDecision(True,'allowed')}
    calls=[]
    class Adapter:
        def __init__(self,*,api_key):
            assert api_key == "synthetic-protected-key"
        def count_input_tokens(self,*a,**k):calls.append('count');return 10
        def invoke(self,*a,**k):calls.append('invoke');return {'output':{'summary':'no changes','changes':[]},'usage':{'input_tokens':10,'output_tokens':2,'cached_tokens':0,'reasoning_tokens':0}}
    monkeypatch.setattr(coding_tool,'OpenAIResponsesAdapter',Adapter)
    store=ApprovalStore(state/'state/approvals.db')
    store.record({'approval_ref':p['approval_id'],'principal':'development','action':'ai.execute_coding','approval_kind':'workflow_continuation',
        'resource':{'execution_id':p['execution_id'],'provider':p['provider'],'model':p['model'],'workflow_id':p['workflow_id'],'workspace_id':p['workspace_id'],'task_id':p['task_id'],'edit_scope':json.dumps(tuple(p['edit_scope']),separators=(',',':')),'transport':'api'},
        'fingerprint':'a'*64,'source_fingerprint':'a'*64,'target_fingerprint':'a'*64,'approved_by':'human-operator','rationale':'Disposable API transport integration fixture only','created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'})
    # A configured environment key is insufficient, even with the exact coding approval.
    result=coding_tool.run(p,context)
    assert result["error_code"]=="api_credentials_unavailable" and not calls
    settings={"coding_api_credentials":"macos_keychain"}
    review=machine_policy.change(tmp_path,"setup",settings)
    machine_policy.change(tmp_path,"setup",settings,review["digest"])
    result=coding_tool.run(p,context)
    assert (result['status'],result['error_code'])==('failed','implementation_no_changes'),json.dumps(result)
    assert result['ai_invocations']==1 and result['usage']['input_tokens']==10
    assert calls==['count','invoke']
    import sqlite3
    with sqlite3.connect(state/'state/rig.db') as connection:
        assert connection.execute('select generation_attempts,output_spent,in_flight from ai_budget_executions').fetchone()==(1,2,0)
    monkeypatch.delenv('OPENAI_API_KEY')
    monkeypatch.setattr(coding_tool,"_macos",lambda:False)
    result=coding_tool.run({**p,'execution_id':'second'},context)
    assert result['error_code']=='api_credentials_unavailable'
    assert calls==['count','invoke']


def test_build_gateway_constructs_cli_adapter_only_for_authorised_selected_cli(tmp_path, monkeypatch):
    from providers.codex_cli import CodexCLIAdapter

    stable = tmp_path / "stable"
    stable.mkdir()
    operator_home = tmp_path / "operator-home"
    auth_home = tmp_path / "provider-owned-codex-home"
    operator_home.mkdir(mode=0o700)
    auth_home.mkdir(mode=0o700)
    auth_file = auth_home / "auth.json"
    auth_file.write_text('{"synthetic_fixture_only":true}')
    auth_file.chmod(0o600)
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.setenv("RIG_CODEX_AUTH_HOME", str(auth_home))
    monkeypatch.setenv("CODEX_HOME", str(operator_home / ".codex"))
    repository = tmp_path / "repo"
    worktree = tmp_path / "candidate"
    repository.mkdir()
    worktree.mkdir()
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    monkeypatch.setattr(coding_tool, "ROOT", stable)
    monkeypatch.setattr(coding_tool, "shared_state_root", lambda _root: tmp_path / "state-root")
    monkeypatch.setattr(coding_tool, "shared_state_database", lambda _root: tmp_path / "state-root/rig.db")
    monkeypatch.setattr(coding_tool, "OpenAIResponsesAdapter",
                        lambda: pytest.fail("CLI selection constructed API adapter"))
    config = {
        "default": "openai", "execution_mode": "cli_only",
        "budget_policy": {"max_task_duration_seconds": 600, "max_cli_context_bytes": 8192},
        "providers": {"openai": {
            "enabled": True,
            "models": {"fixture-model": {"max_input_tokens": 30000, "max_output_tokens": 12000,
                                           "transport_only": "cli"}},
            "transports": {
                "api": {"enabled": False, "default_model": "fixture-model"},
                "cli": {"enabled": True, "default_model": "fixture-model", "executable": str(executable)},
            },
        }},
    }
    permissions = _permissions()
    permissions["process.execute"] = {
        "resource": "process", "workspace_id": "rig-build",
        "task_id": "RIG-0008.3", "transport": "cli",
    }
    permissions["network.external"] = {
        "resource": "provider_endpoint", "provider": "openai", "transport": "cli",
        "destinations": '["auth.openai.com:443","chatgpt.com:443"]',
    }
    context = {"_trusted_permission_scopes": permissions,
               "_trusted_permission_check": lambda *_args: PermissionDecision(True, "allowed"),
               "_trusted_cli_authenticated": True}
    payload = _payload(repository, worktree)
    payload.update(model="fixture-model", transport_mode="cli_only")
    payload["budget"]["max_local_context_bytes"] = 4096

    gateway = coding_tool._build_gateway(payload, context, config_override=config)

    assert gateway.transport_selection.transport == "cli"
    assert isinstance(gateway._adapters["openai"], CodexCLIAdapter)
    assert gateway._adapters["openai"]._process_policy_factory is not None
    output = worktree / ".rig-codex-fixture" / "last-message.json"
    output.parent.mkdir(mode=0o700)
    policy = gateway._adapters["openai"]._process_policy_factory(
        [str(executable.resolve()), "exec", "--ephemeral"], worktree, (output,))
    assert policy.candidate_isolation.authentication_home == auth_home
    assert policy.candidate_isolation.provider_egress is True
    assert "CODEX_HOME" in policy.allowed_environment_keys


def test_provider_auth_context_must_be_private_and_separate_from_operator_session(tmp_path, monkeypatch):
    from engine.candidate_isolation import provider_auth_home_ready

    operator_home = tmp_path / "operator-home"
    operator_codex = operator_home / ".codex"
    operator_codex.mkdir(parents=True, mode=0o700)
    operator_auth = operator_codex / "auth.json"
    operator_auth.write_text('{"fixture":true}')
    operator_auth.chmod(0o600)
    dedicated = tmp_path / "provider-owned"
    dedicated.mkdir(mode=0o700)
    provider_auth = dedicated / "auth.json"
    provider_auth.write_text('{"fixture":true}')
    provider_auth.chmod(0o600)
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.setenv("CODEX_HOME", str(operator_codex))

    assert provider_auth_home_ready(dedicated) == dedicated
    assert provider_auth_home_ready(operator_codex) is None
    provider_auth.chmod(0o644)
    assert provider_auth_home_ready(dedicated) is None


def test_coding_approval_is_transport_bound_and_cannot_authorize_cli_with_api_approval():
    scope={'execution_id':'e','provider':'openai','model':'m','workflow_id':'improve_rig','workspace_id':'rig-build','task_id':'RIG-0008.3','edit_scope':('a.py',),'transport':'api'}
    resource={k:scope[k] for k in ['execution_id','provider','model','workflow_id','workspace_id','task_id']}
    resource['edit_scope']=json.dumps(scope['edit_scope'],separators=(',',':'))
    record={'approval_ref':'a','principal':'development','approved_by':'human-operator','action':'ai.execute_coding','resource':resource,'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}
    store=type('Store',(),{'lookup':lambda self,_:record})()
    check=coding_tool._approval_check(store,'development')
    assert not check('a',scope)
    resource['transport']='api'
    assert check('a',scope)
    cli_scope={**scope,'transport':'cli','budget':{'max_invocations':1,'max_local_context_bytes':4096}}
    assert not check('a',cli_scope)
    record['created_at']='2098-01-01T00:00:00Z'
    assert not check('a',scope)


# Publication uses the source identity captured before provider latency.
def _publication_case(tmp_path, monkeypatch, *, paths=("src/module.py",), mutation=None):
    repository=tmp_path/'repo';repository.mkdir()
    worktree=tmp_path/'candidate';(worktree/'src').mkdir(parents=True)
    changes=[]
    for path in paths:
        source=worktree/path;source.write_text('before\n')
        changes.append({'path':path,'previous_sha256':hashlib.sha256(b'before\n').hexdigest(),'content':'after\n'})
    response=GatewayResult('succeeded',output={'summary':'scoped change','changes':changes},
        usage={'input_tokens':9,'output_tokens':4},execution_id='test-execution-1',invocation_count=1)
    class Gateway:
        def invoke(self, request):
            if mutation:mutation(worktree,changes)
            return response
    monkeypatch.setattr(coding_tool,'_build_gateway',lambda *_:Gateway())
    payload=_payload(repository,worktree);payload['edit_scope']=list(paths)
    context={'_trusted_permission_scopes':_permissions(),
        '_trusted_permission_check':lambda *_:PermissionDecision(True,'allowed')}
    return worktree,payload,context


def test_publication_rejects_late_parent_alias_without_outside_write(tmp_path,monkeypatch):
    outside=tmp_path/'outside';outside.mkdir();(outside/'module.py').write_text('before\n')
    def mutate(worktree,_):
        (worktree/'src').rename(worktree/'original-src')
        (worktree/'src').symlink_to(outside,target_is_directory=True)
    worktree,payload,context=_publication_case(tmp_path,monkeypatch,mutation=mutate)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert result['error_code']=='source_changed_during_invocation'
    assert (outside/'module.py').read_text()=='before\n'
    assert (worktree/'original-src/module.py').read_text()=='before\n'
    assert not list(outside.glob('.rig-candidate-*'))
    assert result['usage']['input_tokens']==9


def test_publication_rejects_late_leaf_alias_without_outside_write(tmp_path,monkeypatch):
    outside=tmp_path/'outside.py';outside.write_text('before\n')
    def mutate(worktree,_):
        (worktree/'src/module.py').unlink();(worktree/'src/module.py').symlink_to(outside)
    _,payload,context=_publication_case(tmp_path,monkeypatch,mutation=mutate)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert outside.read_text()=='before\n'


def test_publication_rejects_late_worktree_alias(tmp_path,monkeypatch):
    def mutate(worktree,_):
        worktree.rename(tmp_path/'saved-candidate')
        worktree.symlink_to(tmp_path/'saved-candidate',target_is_directory=True)
    _,payload,context=_publication_case(tmp_path,monkeypatch,mutation=mutate)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert (tmp_path/'saved-candidate/src/module.py').read_text()=='before\n'


def test_publication_binds_pre_provider_hash_even_if_response_names_intervening_edit(tmp_path,monkeypatch):
    def mutate(worktree,changes):
        (worktree/'src/module.py').write_text('user edit\n')
        changes[0]['previous_sha256']=hashlib.sha256(b'user edit\n').hexdigest()
    worktree,payload,context=_publication_case(tmp_path,monkeypatch,mutation=mutate)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert (worktree/'src/module.py').read_text()=='user edit\n'


def test_publication_rejects_replaced_original_even_with_identical_bytes(tmp_path,monkeypatch):
    def mutate(worktree,_):
        original=worktree/'src/module.py';original.rename(worktree/'src/saved.py');original.write_text('before\n')
    worktree,payload,context=_publication_case(tmp_path,monkeypatch,mutation=mutate)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert (worktree/'src/module.py').read_text()=='before\n'


def test_publication_rechecks_all_targets_after_staging_before_any_replace(tmp_path,monkeypatch):
    worktree,payload,context=_publication_case(tmp_path,monkeypatch,paths=('src/module.py','src/second.py'))
    original=coding_tool.os.fsync;triggered=[]
    def fsync(fd):
        original(fd)
        if not triggered:
            triggered.append(True);(worktree/'src/second.py').write_text('user edit\n')
    monkeypatch.setattr(coding_tool.os,'fsync',fsync)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert result['changed_files']==[]
    assert (worktree/'src/module.py').read_text()=='before\n'
    assert (worktree/'src/second.py').read_text()=='user edit\n'
    assert not list((worktree/'src').glob('.rig-candidate-*'))


def test_publication_parent_swap_during_staging_cleans_pinned_parent(tmp_path,monkeypatch):
    worktree,payload,context=_publication_case(tmp_path,monkeypatch)
    outside=tmp_path/'outside';outside.mkdir();(outside/'module.py').write_text('outside\n')
    original=coding_tool.os.fsync;triggered=[]
    def fsync(fd):
        original(fd)
        if not triggered:
            triggered.append(True);(worktree/'src').rename(worktree/'saved-src');(worktree/'src').symlink_to(outside,target_is_directory=True)
    monkeypatch.setattr(coding_tool.os,'fsync',fsync)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert (outside/'module.py').read_text()=='outside\n'
    assert (worktree/'saved-src/module.py').read_text()=='before\n'
    assert not list((worktree/'saved-src').glob('.rig-candidate-*'))
    assert not list(outside.glob('.rig-candidate-*'))


def test_publication_revoked_permission_leaves_original(tmp_path,monkeypatch):
    worktree,payload,context=_publication_case(tmp_path,monkeypatch)
    writes=[]
    def check(permission,_):
        if permission=='filesystem.write':writes.append(True)
        return PermissionDecision(not (permission=='filesystem.write' and len(writes)>1),'allowed' if len(writes)<=1 else 'revoked')
    context['_trusted_permission_check']=check
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert result['error_code']=='permission_denied'
    assert (worktree/'src/module.py').read_text()=='before\n'


def test_publication_creates_scoped_new_file_and_rejects_duplicate_paths(tmp_path,monkeypatch):
    worktree,payload,context=_publication_case(tmp_path,monkeypatch)
    (worktree/'src/module.py').unlink()
    response=GatewayResult('succeeded',output={'summary':'new','changes':[{'path':'src/module.py','previous_sha256':None,'content':'new\n'}]},usage={},execution_id='e',invocation_count=1)
    monkeypatch.setattr(coding_tool,'_build_gateway',lambda *_:MockGateway(response))
    assert coding_tool.run(payload,context)['status']=='succeeded'
    assert (worktree/'src/module.py').read_text()=='new\n'
    response.output['changes']=[{'path':'src/module.py','previous_sha256':hashlib.sha256(b'new\n').hexdigest(),'content':'bad\n'}]*2
    result=coding_tool.run(payload,context)
    assert result['status']=='failed'
    assert (worktree/'src/module.py').read_text()=='new\n'


def test_publication_reports_actual_partial_result_and_preserves_later_user_edit(tmp_path,monkeypatch):
    worktree,payload,context=_publication_case(tmp_path,monkeypatch,paths=('src/module.py','src/second.py'))
    original=coding_tool.os.replace
    def replace(src,dst,**kwargs):
        original(src,dst,**kwargs)
        if dst=='module.py':(worktree/'src/second.py').write_text('user edit\n')
    monkeypatch.setattr(coding_tool.os,'replace',replace)
    result=coding_tool.run(payload,context)
    assert result['status']=='blocked'
    assert result['error_code']=='source_changed_during_invocation'
    assert result['changed_files']==[{'path':'src/module.py','sha256':hashlib.sha256(b'after\n').hexdigest()}]
    assert (worktree/'src/second.py').read_text()=='user edit\n'
    assert result['usage']['output_tokens']==4
    assert not list((worktree/'src').glob('.rig-candidate-*'))


def test_publication_rechecks_parent_binding_after_reading_original(tmp_path,monkeypatch):
    worktree=(tmp_path/'candidate').resolve();(worktree/'src').mkdir(parents=True)
    (worktree/'src/module.py').write_text('before\n')
    outside=tmp_path/'outside';outside.mkdir();(outside/'module.py').write_text('before\n')
    expected=coding_tool._edit_state(worktree,'src/module.py')
    original=coding_tool.hashlib.sha256;changed=[]
    class Digest:
        def __init__(self,*args,**kwargs):self.value=original(*args,**kwargs)
        def update(self,chunk):
            if not changed:
                changed.append(True)
                (worktree/'src').rename(tmp_path/'moved-src')
                (worktree/'src').symlink_to(outside,target_is_directory=True)
            self.value.update(chunk)
        def hexdigest(self):return self.value.hexdigest()
    monkeypatch.setattr(coding_tool.hashlib,'sha256',Digest)
    assert not coding_tool._edit_unchanged(worktree,'src/module.py',expected)
    assert (tmp_path/'moved-src/module.py').read_text()=='before\n'
    assert (outside/'module.py').read_text()=='before\n'


def test_publication_creates_missing_scoped_parent(tmp_path, monkeypatch):
    worktree, payload, context = _publication_case(tmp_path, monkeypatch)
    payload['edit_scope'] = ['new/nested/module.py']
    response = GatewayResult('succeeded', output={'summary':'new','changes':[{'path':'new/nested/module.py','previous_sha256':None,'content':'new\n'}]}, usage={}, execution_id='e', invocation_count=1)
    monkeypatch.setattr(coding_tool, '_build_gateway', lambda *_: MockGateway(response))
    assert coding_tool.run(payload, context)['status'] == 'succeeded'
    assert (worktree/'new/nested/module.py').read_text() == 'new\n'

def test_missing_parent_creation_rejects_symlink(tmp_path):
    worktree = (tmp_path/'candidate').resolve()
    worktree.mkdir()
    outside = tmp_path/'outside'
    outside.mkdir()
    (worktree/'new').symlink_to(outside, target_is_directory=True)
    assert coding_tool._path_in_worktree(worktree, 'new/nested/module.py') is None
    assert not (outside/'nested').exists()


@pytest.mark.parametrize("response_kind", ["empty", "identical", "changed"])
def test_nonempty_material_change_contract(tmp_path, monkeypatch, response_kind):
    repository = tmp_path / "repo"
    repository.mkdir()
    candidate = tmp_path / "candidate"
    (candidate / "src").mkdir(parents=True)
    target = candidate / "src/module.py"
    target.write_text("before\n")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    changes = [] if response_kind == "empty" else [{"path": "src/module.py",
        "previous_sha256": digest, "content": "before\n" if response_kind == "identical" else "after\n"}]
    gateway = MockGateway(GatewayResult("succeeded", output={"changes": changes, "summary": "fixture"},
        usage={"input_tokens": 10, "output_tokens": 2}, invocation_count=1))
    monkeypatch.setattr(coding_tool, "_build_gateway", lambda *_: gateway)
    context = {"_trusted_permission_scopes": _permissions(),
               "_trusted_permission_check": lambda *_: PermissionDecision(True, "allowed")}
    result = coding_tool.run(_payload(repository, candidate), context)
    assert result["ai_invocations"] == 1 and result["usage"]["output_tokens"] == 2
    proposal = json.loads(gateway.requests[0]["input"]["prompt"])["proposal_contract"]
    assert proposal["files"] == [{"path": "src/module.py", "previous_sha256": digest, "exists": True}]
    if response_kind == "changed":
        assert result["status"] == "succeeded" and target.read_text() == "after\n"
    else:
        assert (result["status"], result["error_code"], result["changed_files"]) == ("failed", "implementation_no_changes", [])
        assert target.read_text() == "before\n"


def test_materialised_context_edit_hash_mismatch_denies_before_provider(tmp_path, monkeypatch):
    repository = tmp_path / 'repo'; repository.mkdir()
    worktree = tmp_path / 'candidate'; (worktree / 'src').mkdir(parents=True)
    target = worktree / 'src/module.py'; target.write_text('local change\n')
    payload = _payload(repository, worktree)
    payload['task_prompt'] = json.dumps({'source_context': {'files': [
        {'path': 'src/module.py', 'sha256': hashlib.sha256(b'committed\n').hexdigest(),
         'kind': 'full', 'content': 'committed\n'}]}})
    gateway = MockGateway(None)
    monkeypatch.setattr(coding_tool, '_build_gateway', lambda *_: gateway)
    context = {'_trusted_permission_scopes': _permissions(),
               '_trusted_permission_check': lambda *_: PermissionDecision(True, 'allowed')}
    result = coding_tool.run(payload, context)
    assert result['error_code'] == 'coding_context_edit_state_changed'
    assert result['ai_invocations'] == 0 and gateway.requests == []
    assert target.read_text() == 'local change\n'
