from copy import deepcopy
import json
import pytest

import engine.workflow as workflow_module
from engine.cli import main
from engine.permissions import PermissionDecision
from engine.registry import ROOT
from engine.self_build import cancel_execution, resume_execution
from engine.state import ExecutionStateStore
from engine.workflow import _registry_pins, validate_workflow


TOOL = {"id": "schema.validate", "version": "1.0.0"}


def _flow():
    return {
        "id": "self-build-test",
        "version": "1.0.0",
        "steps": [{
            "id": "validate",
            "depends_on": [],
            "tool": deepcopy(TOOL),
            "input_mapping": {
                "schema_id": {"literal": "https://automation-rig.local/contracts/tool-side-effects.v1.schema.json"},
                "data": {"literal": {"resource_kind": "filesystem", "reversibility": "reversible"}},
            },
            "output_mapping": {},
        }],
    }


def _store_with_interrupted_execution(path, *, pins=None):
    flow = _flow()
    plan = validate_workflow(flow)
    assert plan.status == "ready", plan
    registry_pins = pins if pins is not None else _registry_pins(plan, ROOT)
    store = ExecutionStateStore(path)
    record = store.begin_execution("self-build-resume", {"workflow": flow}, registry_pins)
    store.start_step(record.execution_id, "validate", idempotent=True, checkpoint={"attempts": 1})
    store.interrupt_step(record.execution_id)
    return store, flow, record.execution_id


def _authorize(operation, _record):
    return operation in {"process.execute", "process.cancel"}


def _dispatch_permission(_request):
    return PermissionDecision(True, "allowed")


def test_pause_after_active_dispatch_resumes_without_replaying_completed_effect(tmp_path, monkeypatch):
    from engine.workflow import execute_workflow
    flow = _flow()
    second = deepcopy(flow["steps"][0])
    second.update(id="second", depends_on=["validate"])
    flow["steps"].append(second)
    store = ExecutionStateStore(tmp_path / "pause.sqlite")
    calls = []

    def dispatch(invocation, *, permission_check):
        calls.append(invocation)
        if len(calls) == 1:
            record = store.get_execution_by_key("pause-flow")
            store.request_pause(record.execution_id)
        return {"status": "success", "result": {"valid": True}, "evidence": {"proof": "fixture"}}

    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatch)
    paused = execute_workflow(flow, permission_check=_dispatch_permission, state_store=store,
                              idempotency_key="pause-flow", max_attempts=1, time_limit_seconds=30)
    assert paused["error"]["code"] == "pause_requested"
    assert paused["completed_steps"] == ["validate"]
    assert len(calls) == 1
    denied = resume_execution(paused["execution_id"], state_store=store,
                              authorize=lambda *a: False, permission_check=_dispatch_permission)
    assert denied["status"] == "denied"
    assert store.get_execution(paused["execution_id"]).task["pause_requested"]
    resumed = resume_execution(paused["execution_id"], state_store=store,
                               authorize=_authorize, permission_check=_dispatch_permission)
    assert resumed["status"] == "success"
    assert len(calls) == 2


def test_resume_by_persisted_id_revalidates_pins_and_dispatches_next_safe_step(tmp_path, monkeypatch):
    store, _flow_value, execution_id = _store_with_interrupted_execution(tmp_path / "state.sqlite")
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda invocation, *, permission_check: calls.append(invocation) or {
        "status": "success", "result": {"valid": True}, "evidence": {"proof": "mocked"}
    })

    result = resume_execution(
        execution_id, state_store=store, authorize=_authorize,
        permission_check=_dispatch_permission,
    )

    assert result["status"] == "success"
    assert result["execution_id"] == execution_id
    assert len(calls) == 1
    assert store.get_execution(execution_id).status == "completed"


def test_stale_registry_blocks_resume_before_dispatch(tmp_path, monkeypatch):
    store, _flow_value, execution_id = _store_with_interrupted_execution(
        tmp_path / "state.sqlite", pins={"tool:schema.validate": "0.0.0"}
    )
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: calls.append(args))

    result = resume_execution(
        execution_id, state_store=store, authorize=_authorize,
        permission_check=_dispatch_permission,
    )

    assert result["status"] == "blocked"
    assert result["error"]["code"] == "registry_changed"
    assert calls == []
    assert store.get_execution(execution_id).status == "interrupted"


def test_resume_denial_precedes_workflow_mutation_or_dispatch(tmp_path, monkeypatch):
    store, _flow_value, execution_id = _store_with_interrupted_execution(tmp_path / "state.sqlite")
    before = store.get_execution(execution_id)
    calls = []
    monkeypatch.setattr(workflow_module, "dispatch_tool", lambda *args, **kwargs: calls.append(args))

    result = resume_execution(
        execution_id, state_store=store, authorize=lambda *_: False,
        permission_check=_dispatch_permission,
    )

    after = store.get_execution(execution_id)
    assert result["status"] == "denied"
    assert result["error"]["code"] == "resume_permission_denied"
    assert after == before
    assert calls == []


def test_cancel_requires_permission_and_persists_cooperative_request(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    record = store.begin_execution("cancel-idle", {"workflow": _flow()}, {"tool:schema.validate": "1.0.0"})
    denied = cancel_execution(record.execution_id, state_store=store, authorize=lambda *_: False)
    assert denied["status"] == "denied"
    assert store.get_execution(record.execution_id).task.get("cancel_requested") is None

    result = cancel_execution(record.execution_id, state_store=store, authorize=_authorize)
    saved = store.get_execution(record.execution_id)
    assert result["status"] == "cancelled"
    assert saved.status == "interrupted"
    assert saved.task["cancel_requested"] is True


def test_running_cancel_is_cooperative_and_stops_after_active_dispatch_returns(tmp_path, monkeypatch):
    store, _flow_value, execution_id = _store_with_interrupted_execution(tmp_path / "state.sqlite")

    def dispatch(invocation, *, permission_check):
        requested = cancel_execution(execution_id, state_store=store, authorize=_authorize)
        assert requested["status"] == "cancellation_requested"
        return {"status": "success", "result": {"valid": True}, "evidence": {"proof": "mocked"}}

    monkeypatch.setattr(workflow_module, "dispatch_tool", dispatch)
    result = resume_execution(
        execution_id, state_store=store, authorize=_authorize,
        permission_check=_dispatch_permission,
    )

    saved = store.get_execution(execution_id)
    assert result["status"] == "interrupted"
    assert result["error"]["code"] == "cancellation_requested"
    assert saved.task["cancel_requested"] is True
    assert saved.status == "interrupted"
    assert saved.steps[0]["status"] == "completed"


def test_cancelled_non_idempotent_running_step_requires_reconciliation(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    record = store.begin_execution("cancel-side-effect", {"workflow": _flow()}, {"tool:schema.validate": "1.0.0"})
    store.start_step(record.execution_id, "validate", idempotent=False, checkpoint={"attempts": 1})

    result = cancel_execution(record.execution_id, state_store=store, authorize=_authorize)
    saved = store.interrupt_step(record.execution_id)

    assert result["status"] == "cancellation_requested"
    assert saved.status == "reconciliation_required"
    assert saved.steps[0]["status"] == "reconciliation_required"
    assert saved.task["cancel_requested"] is True


def test_cli_resume_and_cancel_remain_default_denied_without_runtime_grant(capsys):
    assert main(["build", "resume", "--execution-id", "execution-example"]) == 2
    resume = json.loads(capsys.readouterr().out)
    assert resume["status"] == "denied"
    assert resume["error"]["required_permission"] == "process.execute"

    assert main(["build", "cancel", "--execution-id", "execution-example"]) == 2
    cancel = json.loads(capsys.readouterr().out)
    assert cancel["status"] == "denied"
    assert cancel["error"]["required_permission"] == "process.cancel"


def _manifest_status(root, name, status, *, active_skills=None):
    path = root / name
    value = json.loads(path.read_text())
    value['status'] = status
    if active_skills is not None:
        value['active_skills'] = active_skills
    path.write_text(json.dumps(value))


def test_preparation_does_not_activate_production_workflow(tmp_path, monkeypatch):
    import engine.self_build as self_build
    root = tmp_path / 'inactive-registry'
    (root / 'workflows').mkdir(parents=True)
    flow = json.loads((ROOT / 'workflows/improve_rig.json').read_text())
    flow['status'] = 'planned'
    (root / 'workflows/improve_rig.json').write_text(json.dumps(flow))
    monkeypatch.setattr(self_build, 'ROOT', root)
    result = self_build.prepare_self_candidate({'intent':'rig_build','workspace_id':'rig-build'},
        {'workspace_id':'rig-build','workspace_type':'implementation'},
        state_store=ExecutionStateStore(tmp_path/'state.db'), idempotency_key='planned', repo_root=root)
    assert result == {'status':'blocked','error':{'code':'inactive_workflow'}}


def _prepare_fixture(tmp_path, monkeypatch):
    import shutil, subprocess
    import engine.dispatch as dispatch
    import engine.self_build as self_build
    import tools.delivery.select_next_self as selector
    import tools.workspace.discover as discovery
    root = tmp_path / 'trusted'
    for folder in ('contracts','agents','skills','tools','governance','workflows','rig-build','engine'):
        shutil.copytree(ROOT/folder,root/folder,ignore=shutil.ignore_patterns('__pycache__','*.pyc','builds'))
    # These are test-only activations. Actual source manifests remain planned.
    _manifest_status(root,'workflows/improve_rig.json','active')
    agent=json.loads((root/'agents/delivery.json').read_text())
    _manifest_status(root,'agents/delivery.json','active',active_skills=['delivery.manage_backlog','delivery.plan_self','delivery.prepare_worktree'])
    _manifest_status(root,'skills/delivery/prepare_worktree.json','active')
    _manifest_status(root,'tools/git/manifests/worktree.json','active')
    monkeypatch.setattr(workflow_module,'ROOT',root)
    monkeypatch.setattr(self_build,'ROOT',root)
    monkeypatch.setattr(dispatch,'ROOT',root)
    # Trusted dispatch imports modules from their source files, so patch the
    # root providers used at import time, not just previously imported modules.
    import engine.registry as registry
    import engine.foundation as foundation
    monkeypatch.setattr(registry, 'ROOT', root)
    monkeypatch.setattr(foundation, 'ROOT', root)
    monkeypatch.setattr(selector,'ROOT',root)
    monkeypatch.setattr(discovery,'FOUNDATION_ROOT',root)
    assert registry.validate_registry(root) == []
    # Fixture grants exercise the real evaluator with concrete scopes, never a
    # production grant or approval store. The test may deny the branch grant.
    class FixtureGrants:
        deny = False
        def grant_sets_for(self, *, principal, workflow, workspace, permission, scope):
            grant={'principal':principal,'workflow':workflow,'workspace':workspace,
                'permission':permission,'scope':scope,'effect':'allow',
                'validity':{'expires_at':'2099-01-01T00:00:00Z'}}
            return {layer: [] if self.deny and permission=='git.branch' else [grant]
                for layer in ('agent','workflow','workspace')}
    grants=FixtureGrants()
    import engine.grants as grant_module
    import engine.cli as cli
    monkeypatch.setattr(grant_module,'LazyGrantStore',lambda _:grants)
    monkeypatch.setattr(cli,'LazyGrantStore',lambda _:grants)
    workspace=tmp_path/'workspace'; workspace.mkdir()
    repository=workspace/'repo'; repository.mkdir()
    candidates=workspace/'candidates'; candidates.mkdir()
    def git(*args):
        return subprocess.run(['git','-C',str(repository),*args],check=True,capture_output=True,text=True).stdout.strip()
    git('init','-q'); (repository/'module.py').write_text('original\n'); git('add','module.py')
    git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','initial')
    store=ExecutionStateStore(tmp_path/'state.db')
    # Explicit eligible task in the isolated copy: real SELF is now complete.
    # Never regress canonical lifecycle or rely on which production task happens to be ready.
    from engine.backlog import flatten_items
    backlog_path = root / 'rig-build/backlog.json'
    backlog = json.loads(backlog_path.read_text())
    selected_fixture_task = next(t for t in flatten_items(backlog) if t['id'] == 'RIG-0004.5')
    selected_fixture_task['status'] = 'ready'
    backlog_path.write_text(json.dumps(backlog))
    # Run David's genuine planner, not a stub, to establish the exact expected task.
    planned=cli.build_plan_self_development(state_store=store,idempotency_key='fixture-plan',repo_root=root)
    assert planned['status']=='selected',planned
    task=planned['selected_id']
    payload={'workspace_id':'rig-build','workspace_type':'implementation','backlog_id':task,
        'workspace_root':str(workspace),'repository_path':str(repository),'worktree_root':str(candidates),
        'target_path':str(candidates/'candidate'),'baseline_sha':git('rev-parse','HEAD')}
    return root,store,grants,payload


def test_selected_task_preparation_real_registered_chain(tmp_path, monkeypatch):
    from engine.self_build import prepare_self_candidate
    from pathlib import Path
    root,store,grants,payload=_prepare_fixture(tmp_path,monkeypatch)
    result=prepare_self_candidate({'request_id':'fixture','intent':'rig_build','workspace_id':'rig-build'},payload,
        state_store=store,idempotency_key='self-one',repo_root=root)
    assert result['status']=='candidate_prepared',result
    assert result['task_id']==payload['backlog_id']
    assert [x['skill_id'] for x in result['planning']['trace']['skills']]==[
        'intake.parse','intake.classify','intake.resolve_target','intake.validate','delivery.plan_self']
    assert result['preparation']['trace']['skill_id']=='delivery.prepare_worktree'
    assert result['candidate']['baseline_sha']==payload['baseline_sha']
    assert Path(result['candidate']['worktree_path'],'module.py').read_text()=='original\n'
    assert result['integration_performed'] is False
    assert result['preparation']['trace']['ai_invocations']==0
    # Replay returns the persisted preparation, not a second Git operation.
    replay=prepare_self_candidate({'request_id':'fixture','intent':'rig_build','workspace_id':'rig-build'},payload,
        state_store=store,idempotency_key='self-one',repo_root=root)
    assert replay['status']=='candidate_prepared',replay
    assert replay['preparation']['execution_id']==result['preparation']['execution_id']


def test_selected_task_mismatch_stops_before_git(tmp_path, monkeypatch):
    from engine.self_build import prepare_self_candidate
    from pathlib import Path
    root,store,grants,payload=_prepare_fixture(tmp_path,monkeypatch)
    payload['backlog_id']='RIG-9999.1'
    result=prepare_self_candidate({'request_id':'fixture','intent':'rig_build','workspace_id':'rig-build'},payload,
        state_store=store,idempotency_key='self-one',repo_root=root)
    assert result['error']['code']=='selected_task_scope_mismatch',result
    assert not Path(payload['target_path']).exists()


def test_selected_task_missing_git_grant_stops_before_creation(tmp_path, monkeypatch):
    from engine.self_build import prepare_self_candidate
    from pathlib import Path
    root,store,grants,payload=_prepare_fixture(tmp_path,monkeypatch)
    grants.deny=True
    result=prepare_self_candidate({'request_id':'fixture','intent':'rig_build','workspace_id':'rig-build'},payload,
        state_store=store,idempotency_key='self-one',repo_root=root)
    assert result['error']['code']=='candidate_preparation_not_successful',result
    assert not Path(payload['target_path']).exists()


def test_noah_fixed_external_binding_resolves_only_when_active(tmp_path, monkeypatch):
    import shutil
    from engine.workflow import resolve_agent_skill_subset
    root=tmp_path/'registry'
    for folder in ('contracts','agents','skills','tools'):
        shutil.copytree(ROOT/folder,root/folder,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    agent_path=root/'agents/testing.json'
    agent=json.loads(agent_path.read_text())
    _manifest_status(root,'agents/testing.json','planned',active_skills=['testing.execute'])
    _manifest_status(root,'tools/testing/manifests/run.json','planned')
    agent=json.loads(agent_path.read_text())
    assert resolve_agent_skill_subset(agent,root).error['code']=='inactive_agent'
    _manifest_status(root,'agents/testing.json','active',active_skills=['testing.execute'])
    agent=json.loads(agent_path.read_text())
    _manifest_status(root,'skills/testing/execute.json','active')
    assert resolve_agent_skill_subset(agent,root).error['code']=='inactive_tool'
    _manifest_status(root,'tools/testing/manifests/run.json','active')
    resolved=resolve_agent_skill_subset(agent,root)
    assert resolved.status=='resolved',resolved.error
    assert resolved.skills[0]['bindings'][0]['tool']['id']=='testing.run'
    # A different agent cannot use the role-specific external exception.
    agent['id']='quality'
    assert resolve_agent_skill_subset(agent,root).error['code']=='non_deterministic_tool'


@pytest.mark.parametrize("completion", [False, True, "novel", "pre-missing", "pre-skipped", "post-missing", "post-skipped", "lifecycle", "source-lifecycle", "native-environment"],
                         ids=["candidate", "completion", "novel", "pre-missing", "pre-skipped", "post-missing", "post-skipped", "lifecycle", "source-lifecycle", "native-environment"])
def test_prepared_candidate_registered_idris_and_noah_retains_full_evidence(tmp_path, monkeypatch, completion):
    """Actual registered chain; native isolation boundary replaced only in fixture.

    The candidate contains deliberately inert Python code and a real pytest
    assertion. This proves handoff/evidence, not macOS isolation or full SELF.
    """
    from contextlib import nullcontext
    import hashlib
    import shutil
    import subprocess
    import sys
    from pathlib import Path
    from engine.backlog import flatten_items
    from engine.candidate_isolation import MacOSCandidateIsolation
    from engine.evidence import source_fingerprint, validate_recorded_test_run
    from engine.self_build import execute_prepared_self_candidate, prepare_self_candidate

    root, store, grants, worktree = _prepare_fixture(tmp_path, monkeypatch)
    shutil.copytree(ROOT/'config', root/'config')
    novel = completion == 'novel'
    if not novel:
        # Explicit inactive Moshe fixture, independent of production activation.
        agent_path = root / 'agents/release.json'
        release_agent = json.loads(agent_path.read_text())
        release_agent['status'] = 'planned'
        release_agent.pop('active_skills', None)
        agent_path.write_text(json.dumps(release_agent))
        _manifest_status(root, 'skills/release/prepare_integrated_manifest.json', 'planned')
        _manifest_status(root, 'tools/release/manifests/build_manifest.json', 'planned')
    calls = []
    if novel:
        # Disposable provider configuration only. The existing model's small
        # operational probe cap is not enlarged in production by this test.
        from providers.codex_cli import CodexCLIAdapter
        from providers.openai_responses import OpenAIResponsesAdapter
        auth = tmp_path/'provider-auth'; auth.mkdir(mode=0o700)
        (auth/'auth.json').write_text('{"synthetic_fixture_only":true}'); (auth/'auth.json').chmod(0o600)
        home = tmp_path/'operator-home'; home.mkdir(mode=0o700)
        monkeypatch.setenv('HOME',str(home)); monkeypatch.setenv('CODEX_HOME',str(home/'.codex'))
        monkeypatch.setenv('RIG_CODEX_AUTH_HOME',str(auth))
        executable=tmp_path/'codex'; executable.write_text('#!/bin/sh\nexit 99\n'); executable.chmod(0o700)
        config_path=root/'config/providers.json'; config=json.loads(config_path.read_text())
        provider=config['providers']['openai']; provider['enabled']=True
        provider['transports']['cli']['executable']=str(executable)
        provider['models']['subscription-default']['max_context_bytes']=32768
        assert provider['transports']['api']['enabled'] is False
        config_path.write_text(json.dumps(config))
        def external_provider(self, payload, **kwargs):
            assert self._process_policy_factory is not None
            calls.append(payload)
            return {'output':{'summary':'mocked external provider','changes':[{'path':edit,
                'previous_sha256':previous,'edits':[{'before':'value = "before"\n','after':'value = "after"\n'}]}]},'usage':{'input_tokens':100,'output_tokens':50}}
        monkeypatch.setattr(CodexCLIAdapter,'invoke',external_provider)
        monkeypatch.setattr(OpenAIResponsesAdapter,'invoke',lambda *a,**k:pytest.fail('API fallback attempted'))
    for role, skill, tool in (('development','development/implement','ai/execute_coding_task'),
                              ('testing','testing/execute','testing/run')):
        _manifest_status(root,f'agents/{role}.json','active',active_skills=[skill.replace('/','.')])
        _manifest_status(root,f'skills/{skill}.json','active')
        namespace,name=tool.split('/')
        _manifest_status(root,f'tools/{namespace}/manifests/{name}.json','active')
    if completion:
        for role, skills, tools in (
            ('development', ['prepare_changeset','commit_changeset','integrate_candidate'], ['git/stage','git/commit','git/merge']),
            ('testing',['execute_retained'],[]),
            ('quality',['evaluate_gate'],['quality/evaluate_rules']),
            ('release',['prepare_integrated_manifest'],['release/build_manifest'])):
            if role == 'release' and not novel:
                continue  # Engineering must work while Moshe is still planned.
            agent=json.loads((root/f'agents/{role}.json').read_text())
            _manifest_status(root, f'agents/{role}.json', 'active', active_skills=list(dict.fromkeys(agent.get('active_skills',[])+[f'{role}.{name}' for name in skills])))
            for skill in skills:
                _manifest_status(root, f'skills/{role}/{skill}.json', 'active')
            for tool in tools:
                ns,name=tool.split('/')
                _manifest_status(root,f'tools/{ns}/manifests/{name}.json','active')
        # Immutable test registry: validate once and reuse those exact results.
        # This is test-only caching; production performs its normal revalidation.
        from functools import lru_cache
        import engine.dispatch as dispatch_module
        validator = lru_cache(maxsize=None)(workflow_module.validate_registry)
        assert validator(root) == []
        monkeypatch.setattr(workflow_module, 'validate_registry', validator)
        monkeypatch.setattr(dispatch_module, 'validate_registry', validator)
        monkeypatch.setattr(workflow_module, '_contract_schemas', lru_cache(maxsize=None)(workflow_module._contract_schemas))
        monkeypatch.setattr(dispatch_module, '_load_schemas', lru_cache(maxsize=None)(dispatch_module._load_schemas))
    # Real source selection from the fixture's authoritative backlog.
    task=next(t for t in flatten_items(json.loads((root/'rig-build/backlog.json').read_text()))
              if t['id']==worktree['backlog_id'])
    edit=next(p for p in task['files_to_modify'] if p.startswith('engine/') and p.endswith('.py'))
    targets=sorted({p for field in ('files_to_read','files_to_modify') for p in task[field]
                    if p.startswith('tests/') and p.endswith('.py')})
    assert targets
    # The miniature fixture implements only a synthetic edit. Its disposable
    # trusted policy declares the exact actual pytest identities for that edit.
    # Never substitute these mappings into the production catalogue.
    spec_path = root / 'rig-build/requirements/test_specifications.json'
    specs = json.loads(spec_path.read_text())
    fixture_nodes = [p.removesuffix('.py').replace('/', '.') + '::test_candidate_change' for p in targets]
    for spec in specs['items']:
        if spec['id'] in task['test_refs']:
            for index, case in enumerate(spec['cases']):
                case['pytest_node_id'] = fixture_nodes[index % len(fixture_nodes)]
    spec_path.write_text(json.dumps(specs))
    repository=Path(worktree['repository_path'])
    source=repository/edit; source.parent.mkdir(parents=True,exist_ok=True)
    source.write_text('value = "before"\n')
    previous=hashlib.sha256(source.read_bytes()).hexdigest()
    for test in targets:
        target=repository/test; target.parent.mkdir(parents=True,exist_ok=True)
        # Missing and skipped mandatory cases are real subprocess results. The
        # optional smoke case passes so a zero exit code alone cannot satisfy
        # either gate. In the post variants the same immutable test source
        # exercises a different outcome only in the integration worktree.
        test_body = ("from pathlib import Path\nimport pytest\n\n"
                     "def test_unrelated_smoke():\n    assert True\n\n") if isinstance(completion, str) and '-' in completion else "from pathlib import Path\n\n"
        assertion = f'    assert Path({edit!r}).read_text() == \'value = "after"\\n\'\n'
        if completion == 'pre-missing':
            test_body += 'def test_other_change():\n' + assertion
        elif completion == 'post-missing':
            test_body += ('if Path.cwd().name != "integration":\n'
                          '    def test_candidate_change():\n    ' + assertion)
        else:
            test_body += 'def test_candidate_change():\n'
            if completion == 'pre-skipped':
                test_body += '    pytest.skip("synthetic required test skip")\n'
            elif completion == 'post-skipped':
                test_body += '    if Path.cwd().name == "integration":\n        pytest.skip("synthetic postcheck skip")\n'
            test_body += assertion
        target.write_text(test_body)
    (repository/'rig-build').mkdir()
    shutil.copy2(root/'rig-build/backlog.json',repository/'rig-build/backlog.json')
    if novel:
        for name in ('AGENTS.md','governance/decisions/README.md','rig-build/requirements/functional.json','rig-build/requirements/non-functional.json'):
            dst=repository/name;dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/name,dst)
    if completion in ('lifecycle','source-lifecycle','native-environment'):
        # Complete canonical planning context for a disposable acceptance cycle.
        for folder in ('delivery', 'requirements', 'architecture'):
            shutil.copytree(root/'rig-build'/folder,repository/'rig-build'/folder)
        shutil.copytree(root/'governance',repository/'governance')
    (repository/'pyproject.toml').write_text('[tool.pytest.ini_options]\n')
    (repository/'.gitignore').write_text('.venv/\n__pycache__/\n.pytest_cache/\n')
    def git(*args):
        return subprocess.run(['git','-C',str(repository),*args],check=True,capture_output=True,text=True).stdout.strip()
    git('add','.'); git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','test fixture scope')
    worktree['baseline_sha']=git('rev-parse','HEAD')
    request={'request_id':'execution-fixture','intent':'rig_build','workspace_id':'rig-build'}
    # Isolated test state only; no real provider is needed for deterministic edit.
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR',str(tmp_path/'shared-state'))
    # The actual pytest process still runs through ProcessPolicy. This is a
    # portable fixture substitute for the native macOS sandbox, not a production fallback.
    monkeypatch.setattr(MacOSCandidateIsolation,'prepare',lambda self,command,cwd,*,deadline_monotonic:nullcontext((command,{})))
    coding={'execution_id':'fixture-execution','provider':'openai','model':'subscription-default',
        'reason':'Fixture deterministic edit','approval_id':'not-used-for-deterministic-edit',
        'cancellation_token':'fixture-cancel','edit_scope':[edit],'transport_mode':'cli_only',
        'budget':{'max_invocations':1,'max_input_tokens':1024,'max_output_tokens':256,'timeout_seconds':60,
                  'max_retries':0,'max_local_context_bytes':1024},
        'deterministic_edit':{'previous_sha256':previous,'before':'before','after':'after'}}
    if novel:
        from engine.approvals import ApprovalStore
        coding['deterministic_edit']=None
        coding['reason']='Novel fixture edit'
        coding['approval_id']='fixture-novel-provider'
        coding['budget']['max_local_context_bytes']=32768
        state=tmp_path/'shared-state/state'; state.mkdir(parents=True,exist_ok=True)
        resource={'execution_id':coding['execution_id'],'provider':coding['provider'],'model':coding['model'],
            'workflow_id':'improve_rig','workspace_id':'rig-build','task_id':task['id'],
            'edit_scope':json.dumps(coding['edit_scope'],separators=(',',':')),'transport':'cli',
            'budget':json.dumps(coding['budget'],sort_keys=True,separators=(',',':'))}
        assert ApprovalStore(state/'approvals.db').record({'approval_ref':coding['approval_id'],
            'principal':'development','action':'ai.execute_coding','approval_kind':'workflow_continuation',
            'resource':resource,'fingerprint':'a'*64,'source_fingerprint':'a'*64,'target_fingerprint':'a'*64,
            'approved_by':'fixture-human','rationale':'Disposable offline fixture only',
            'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}).status=='stored'
    source_options={}
    if completion in ('source-lifecycle','native-environment'):
        git('checkout','-qb','rig/fixture-source')
        source_options={'source_root':str(repository),'milestone_id':'MS-0.1.1-SELF'}
        for p in ['skills/delivery/plan_source.json','skills/delivery/plan_session.json','skills/delivery/activate_story.json','tools/delivery/manifests/activate_story.json']:
            _manifest_status(root,p,'active')
        agent=json.loads((root/'agents/delivery.json').read_text())
        agent['active_skills'] = list(dict.fromkeys([
            *agent['active_skills'], 'delivery.plan_source', 'delivery.plan_session', 'delivery.activate_story'
        ]))
        if completion == 'native-environment':
            for p in ['skills/delivery/prepare_interpreter.json','tools/environment/manifests/provision_interpreter.json']:
                _manifest_status(root,p,'active')
            if 'delivery.prepare_interpreter' not in agent['active_skills']:
                agent['active_skills'].append('delivery.prepare_interpreter')
        (root/'agents/delivery.json').write_text(json.dumps(agent))
    key='execution-chain'
    prepared=prepare_self_candidate(request,worktree,state_store=store,idempotency_key=key,repo_root=root,**source_options)
    assert prepared['status']=='candidate_prepared',prepared
    candidate=Path(prepared['candidate']['worktree_path'])
    blocked=execute_prepared_self_candidate(request,worktree,coding,state_store=store,idempotency_key=key,repo_root=root,**source_options)
    assert blocked['error']['code']=='candidate_interpreter_unavailable',blocked
    assert (candidate/edit).read_text()=='value = "before"\n'
    if completion != 'native-environment':
        (candidate/'.venv').mkdir()
        (candidate/'.venv'/'bin').mkdir()
        # The fixture uses the current Python environment, not a new package install.
        (candidate/'.venv'/'bin'/'python').symlink_to(Path(sys.executable).resolve())
        # For venv Python, pyvenv.cfg is needed to resolve the existing dependencies.
        if (Path(sys.prefix)/'pyvenv.cfg').is_file():
            shutil.copy2(Path(sys.prefix)/'pyvenv.cfg',candidate/'.venv'/'pyvenv.cfg')
            # Reuse the current test environment's site packages within this fixture.
            (candidate/'.venv'/'lib').symlink_to(Path(sys.prefix)/'lib',target_is_directory=True)
    else:
        source_options['interpreter_provision']={'approved_interpreter':str(Path(sys.executable).absolute()),'expected_config_sha256':hashlib.sha256((Path(sys.executable).parent.parent/'pyvenv.cfg').read_bytes()).hexdigest()}
    outside={**coding,'edit_scope':['module.py']}
    blocked=execute_prepared_self_candidate(request,worktree,outside,state_store=store,idempotency_key=key,repo_root=root,**source_options)
    assert blocked['error']['code']=='coding_scope_outside_selected_task',blocked
    if completion:
        from engine.self_build import run_bounded_self_candidate
        from engine.approvals import ApprovalStore
        from tools.quality.evaluate_rules import assessment_fingerprint
        integration={**worktree,'workspace_type':'integration','target_path':str(candidate.parent/'integration')}
        def run(**extra):
            return run_bounded_self_candidate(request,worktree,coding,integration,state_store=store,
                idempotency_key=key,repo_root=root,author_name='Fixture',author_email='fixture@example.invalid',cli_authenticated=novel,**source_options,**extra)
        assert run(max_items=2)['reason_code']=='invalid_execution_bounds'
        exhausted=run_bounded_self_candidate(request,worktree,{**coding,'deterministic_edit':None},integration,
            state_store=store,idempotency_key=key,repo_root=root,author_name='Fixture',
            author_email='fixture@example.invalid',max_ai_invocations=0)
        assert exhausted['status']=='stopped' and exhausted['reason_code']=='invocation_budget_exhausted'
        paused=run()
        if completion in ('pre-missing', 'pre-skipped'):
            assert paused['status']=='blocked' and not paused['integration_performed'],paused
            assert 'candidate_test_gate:' in paused.get('detail', ''),paused
            assert store.get_execution_by_key(f'{key}:stage') is None
            assert store.get_execution_by_key(f'{key}:merge') is None
            return
        assert paused['status']=='paused' and paused['reason_code']=='independent_quality_approval_required',paused
        ref=paused['test_evidence_ref']; fingerprint=paused['source_fingerprint']
        assert json.loads((candidate/ref).read_text())['actor']=='Noah'
        checks=[{'check_id':'tests','category':'tests','mandatory':True,'status':'passed',
                 'source_fingerprint':fingerprint,'evidence_ref':ref,'summary':'Actual fixture pytest'}]
        # Other independent assessments are deliberately synthetic fixture records,
        # not evidence that these checks ran against the production Rig.
        for cat in ('contracts','traceability','security','permission','architecture'):
            artifact=f'rig-build/builds/{task["id"].split(".")[0]}/evidence/fixture-{cat}.json'
            (candidate/artifact).write_text(json.dumps({'task_id':task['id'], 'verification_status':'passed',
                 'source_fingerprint':{'digest':fingerprint}}))
            checks.append({'check_id':cat,'category':cat,'mandatory':True,'status':'passed',
                 'source_fingerprint':fingerprint,'evidence_ref':artifact,'summary':'Synthetic fixture '+cat})
        quality={'task_id':task['id'],'source_root':str(candidate),'implementer':'development','evaluator':'quality',
            'source_fingerprint':fingerprint,'current_source_fingerprint':fingerprint,'coverage_applicable':False,
            'checks':checks,'exceptions':[],'assessment_approval_ref':'fixture-candidate-quality'}
        def endorse(q):
            artifacts={c['evidence_ref']:(candidate/c['evidence_ref']).read_bytes() for c in q['checks']}
            approval={'approval_ref':q['assessment_approval_ref'],'approval_kind':'workflow_continuation',
                'action':'quality.assess','principal':'quality','approved_by':'fixture-human',
                'resource':{'resource':'quality_assessment','task_id':task['id']},'source_fingerprint':fingerprint,
                'target_fingerprint':fingerprint,'fingerprint':assessment_fingerprint(q,artifacts),
                'rationale':'Disposable synthetic fixture endorsement only','created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}
            (tmp_path/'shared-state/state').mkdir(parents=True,exist_ok=True)
            assert ApprovalStore(tmp_path/'shared-state/state/approvals.db').record(approval).status=='stored'
        failed=run(quality_request={**quality,'assessment_approval_ref':'missing-approval'})
        assert failed['status']=='blocked' and not failed['integration_performed'],failed
        assert store.get_execution_by_key(f'{key}:stage') is None
        failed_quality={**quality,'assessment_approval_ref':'fixture-failed-quality',
            'checks':[{**c,'status':'failed'} if c['category']=='security' else c for c in checks]}
        endorse(failed_quality)
        failed_gate=run(quality_request=failed_quality)
        assert failed_gate['status']=='blocked' and not failed_gate['integration_performed'],failed_gate
        assert store.get_execution_by_key(f'{key}:stage') is None
        endorse(quality)
        prepared=run(quality_request=quality)
        destination=Path(prepared['integration_path'])
        if completion != 'native-environment':
            assert prepared['status']=='paused' and prepared['reason_code']=='integration_interpreter_unavailable',prepared
            destination=Path(prepared['integration_path'])
            (destination/'.venv').symlink_to(candidate/'.venv',target_is_directory=True)
            # A venv symlink is intentionally rejected by the preflight; use a real
            # local directory with the same fixture interpreter and dependencies.
            (destination/'.venv').unlink()
            (destination/'.venv/bin').mkdir(parents=True)
            (destination/'.venv/bin/python').symlink_to(Path(sys.executable).resolve())
            if (candidate/'.venv/pyvenv.cfg').is_file():
                shutil.copy2(candidate/'.venv/pyvenv.cfg',destination/'.venv/pyvenv.cfg')
                (destination/'.venv/lib').symlink_to(Path(sys.prefix)/'lib',target_is_directory=True)
        else:
            assert prepared['reason_code']=='exact_merge_approval_required',prepared
        paused=run(quality_request=quality)
        assert paused['reason_code']=='exact_merge_approval_required',paused
        identity={'task_id':task['id'],'source_sha':paused['source_sha'],'target_sha':paused['target_sha']}
        merge_quality={**quality,'assessment_approval_ref':'fixture-merge-quality','checks':[*checks,
            {'check_id':'merge_identity','category':'other','mandatory':True,'status':'passed',
             'source_fingerprint':fingerprint,'evidence_ref':checks[1]['evidence_ref'],'summary':json.dumps(identity,sort_keys=True)}]}
        endorse(merge_quality)
        workspace=Path(worktree['workspace_root'])
        gate_ref=f'rig-build/builds/{task["id"].split(".")[0]}/evidence/fixture-merge.json'
        gate=workspace/gate_ref;gate.parent.mkdir(parents=True,exist_ok=True)
        gate.write_text(json.dumps({**identity,'status':'passed','agent_id':'quality','skill_id':'quality.evaluate_gate',
                                     'quality_request':merge_quality}))
        post=run(quality_request=quality,merge_gate_ref=gate_ref)
        if completion in ('post-missing', 'post-skipped'):
            assert post['status']=='blocked' and post['integration_performed'],post
            assert post['postcheck_passed'] is False and 'engineering_candidate' not in post,post
            assert 'candidate_test_gate:' in post.get('detail', ''),post
            return
        assert post['status']=='engineering_candidate_ready' and post['reason_code']=='authoritative_lifecycle_reconciliation_required',post
        assert post['lifecycle_changed'] is False and post['release_preparation']['status']=='not_requested'
        assert post['engineering_candidate']['postcheck_evidence_ref']==post['postcheck_evidence_ref']
        assert post['ai_invocations']==int(novel) and len(calls)==int(novel)
        assert post['engineering_candidate']['promotion_performed'] is False
        assert post['integration_performed'] and post['postcheck_passed'] and not post['lifecycle_changed']
        assert (destination/edit).read_text()=='value = "after"\n'
        assert source.read_text()=='value = "before"\n'
        assert json.loads((destination/post['postcheck_evidence_ref']).read_text())['actor']=='Noah'
        # Reopen persisted SQLite state and replay the same key; no second
        # commit/merge or provider call. This is store recovery, not a claim
        # of actual service/process restart.
        store=ExecutionStateStore(store.database)
        replay=run(quality_request=quality,merge_gate_ref=gate_ref)
        assert replay['merge_sha']==post['merge_sha'] and replay['postcheck_passed'],replay
        # Real registered Moshe reaches the unchanged canonical release gate.
        # It must not create a promotable manifest while the closure is pending.
        release_ref='rig-build/builds/REL-0.1.1/evidence/fixture-postmerge-quality.json'
        release_gate=destination/release_ref;release_gate.parent.mkdir(parents=True,exist_ok=True)
        release_gate.write_text(json.dumps({'status':'passed','source_fingerprint':fingerprint,
                                           'target_fingerprint':fingerprint}))
        release_request={'workspace_id':'rig-build','workspace_root':str(destination),'candidate_mode':True,
            'release_id':'REL-0.1.1','source_fingerprint':fingerprint,'stable_baseline_fingerprint':fingerprint,
            'test_evidence_refs':[post['postcheck_evidence_ref']],'migration_refs':[],
            'gate_evidence_ref':release_ref,'output_path':'rig-build/builds/REL-0.1.1/evidence/candidate-manifest.json'}
        blocked=run(quality_request=quality,merge_gate_ref=gate_ref,manifest_request=release_request)
        assert blocked['status']=='engineering_candidate_ready' and blocked['release_preparation']['status']=='blocked',blocked
        if novel:
            assert 'integrated_regression_required' in json.dumps(blocked['release_preparation']['detail']),blocked
        else:
            assert blocked['release_preparation']['reason_code']=='release_binding_unavailable',blocked
        assert blocked['engineering_candidate']==post['engineering_candidate']
        assert len(calls)==int(novel)
        assert not (destination/release_request['output_path']).exists()
        # The disposable canonical closure still includes the selected unaccepted story.
        from engine.regression import assess_release_checkpoint
        closure=assess_release_checkpoint(destination,checkpoint='build',release_id='REL-0.1.1',policy_root=root)
        assert closure['status']=='blocked' and task['id'] in closure['pending_gates'],closure
        assert closure['reason_code']=='trusted_current_full_regression_required',closure
        if completion in ('lifecycle','source-lifecycle','native-environment'):
            from engine.backlog import update_task_status
            from engine.regression import reviewed_scope_digest
            from engine.workflow import execute_registered_skill
            current_backlog=destination/'rig-build/backlog.json'
            revision=hashlib.sha256(current_backlog.read_bytes()).hexdigest()
            activated=update_task_status(destination/'rig-build',task['id'],'active',revision,repo_root=destination)
            assert activated.success,activated
            manifest=source_fingerprint(destination)
            accepted_task=next(t for t in flatten_items(json.loads(current_backlog.read_text())) if t['id']==task['id'])
            review={'reviewer':'fixture-independent-reviewer','implementer':'development',
                    'source_fingerprint':manifest['digest'],'tasks':[{'task_id':task['id'],'verdict':'accepted',
                    'scope_digest':reviewed_scope_digest(destination,manifest,accepted_task)}]}
            review_ref=f'rig-build/builds/{task["parent_id"]}/evidence/fixture-whole-task-review.json'
            review_file=destination/review_ref;review_file.parent.mkdir(parents=True,exist_ok=True)
            review_file.write_text(json.dumps(review))
            acceptance_ref='fixture-whole-task-approval'
            review_store=ApprovalStore(tmp_path/'shared-state/state/approvals.db')
            assert review_store.record({'approval_ref':acceptance_ref,'approval_kind':'workflow_continuation',
                'action':'quality.assess','principal':review['reviewer'],'approved_by':'fixture-human',
                'resource':{'resource':'independent_assessment','evidence_ref':review_ref},
                'source_fingerprint':manifest['digest'],'target_fingerprint':manifest['digest'],
                'fingerprint':hashlib.sha256(review_file.read_bytes()).hexdigest(),
                'rationale':'Disposable fixture independent scope verdict only',
                'created_at':'2020-01-01T00:00:00Z','expires_at':'2099-01-01T00:00:00Z'}).status=='stored'
            for p in ['tools/delivery/manifests/reconcile_story.json','skills/delivery/reconcile_story.json']:
                _manifest_status(root,p,'active')
            delivery_manifest=root/'agents/delivery.json'
            delivery=json.loads(delivery_manifest.read_text())
            if 'delivery.reconcile_story' not in delivery['active_skills']:
                delivery['active_skills'].append('delivery.reconcile_story')
                # Persist test-only registration in the isolated trusted registry.
                # Wave 4 rejects caller-only activation; never weaken that check.
                delivery_manifest.write_text(json.dumps(delivery))
            payload={'source_root':str(destination),'task_id':task['id'],
                     'test_evidence_ref':post['postcheck_evidence_ref'],'independent_review_ref':acceptance_ref,
                     'expected_revision':activated.revision}
            lifecycle=execute_registered_skill(delivery,'delivery.reconcile_story',payload,workflow_id='improve_rig',
                permission_check=lambda req:PermissionDecision(True,'allowed'),state_store=store,
                idempotency_key='fixture-lifecycle-reconcile',max_attempts=1,time_limit_seconds=60,repo_root=root)
            assert lifecycle['status']=='success',lifecycle
            reconciled=next(t for t in flatten_items(json.loads(current_backlog.read_text())) if t['id']==task['id'])
            assert reconciled['status']=='verified'
            assert reconciled['acceptance_criteria']==task['acceptance_criteria']
            from engine.self_build import commit_integrated_lifecycle
            commit_args={'reconciliation_execution_id':lifecycle['execution_id'],
                'integration_execution_id':store.get_execution_by_key(key+':integration-worktree').execution_id,
                'state_store':store,'idempotency_key':key+':lifecycle-metadata',
                'author_name':'Fixture','author_email':'fixture@example.invalid',
                'workspace_root':worktree['workspace_root'],'repo_root':root}
            metadata=commit_integrated_lifecycle(destination,**commit_args)
            assert metadata['status']=='committed',metadata
            committed_backlog=json.loads(subprocess.check_output(['git','-C',str(destination),'show','HEAD:rig-build/backlog.json']))
            assert next(t for t in flatten_items(committed_backlog) if t['id']==task['id'])['status']=='verified'
            for retained_ref,expected_hash in lifecycle['output']['retained_evidence'].items():
                retained_bytes=subprocess.check_output(['git','-C',str(destination),'show','HEAD:'+retained_ref])
                assert hashlib.sha256(retained_bytes).hexdigest()==expected_hash
            assert git('rev-parse','HEAD')==worktree['baseline_sha']
            replay_metadata=commit_integrated_lifecycle(destination,**commit_args)
            assert replay_metadata['commit_sha']==metadata['commit_sha'],replay_metadata
            exact=current_backlog.read_bytes();current_backlog.write_bytes(exact+b'\n')
            changed_metadata=commit_integrated_lifecycle(destination,**commit_args)
            assert changed_metadata['reason_code']=='lifecycle_metadata_changed_after_reconciliation'
            current_backlog.write_bytes(exact)
        store.request_cancellation(post['execution_id'])
        assert run(quality_request=quality,merge_gate_ref=gate_ref)['reason_code']=='cancellation_requested'
        return
    result=execute_prepared_self_candidate(request,worktree,coding,state_store=store,idempotency_key=key,repo_root=root)
    assert result["status"]=="candidate_tested",result.get("implementation") if result.get("error",{}).get("code")=="implementation_not_successful" else result.get("testing",result.get("error"))
    assert result['integration_performed'] is False
    assert result['implementation']['trace']['ai_invocations']==0
    assert (candidate/edit).read_text()=='value = "after"\n'
    assert source.read_text()=='value = "before"\n'
    assert result['testing']['trace']['skill_id']=='testing.execute'
    record=result['testing']['output']['evidence_record']
    assert record['actor']=='Noah' and record['task_id']==task['id']
    assert record['result']['passed_count']==len(targets)
    assert validate_recorded_test_run(record,repo_root=candidate,current_source_fingerprint=source_fingerprint(candidate))['status']=='eligible'
    checkpoint=store.get_execution(result['testing']['execution_id']).steps[0]['checkpoint']
    assert checkpoint['output']['evidence_record']==record


def test_acceptance_allocation_preserves_release_gate_and_independent_story():
    from engine.backlog import flatten_items
    from engine.planning import load_planning_baseline, derive_milestone_closures, validate_planning_baseline
    baseline = load_planning_baseline(ROOT)
    assert not validate_planning_baseline(baseline, ROOT)
    tasks = {t['id']: t for t in flatten_items(baseline.backlog)}
    story, release_work = tasks['RIG-0020.2'], tasks['RIG-0011.21']
    assert story['acceptance_allocation']['release_work_ref'] == release_work['id']
    assert story['id'] in release_work['dependencies']
    assert release_work['id'] not in story['dependencies']
    assert release_work['execution_phase'] == 'post_engineering_closure'
    assert release_work['dispatchable'] is False
    closures, issues = derive_milestone_closures(baseline.backlog, baseline.milestones)
    assert not issues
    assert story['id'] in closures['MS-0.1.1-SELF']
    assert all(release_work['id'] not in closure for closure in closures.values())
    release = next(r for r in baseline.releases['items'] if r['id'] == 'REL-0.1.1')
    assert release_work['id'] in release['post_closure_work_refs']
    assert 'RIG-0020.3' in closures['MS-0.1.1-SELF']
    ac = next(a for a in baseline.acceptance_criteria['items'] if a['backlog_ref'] == story['id'])
    assert ac['criteria'] == story['acceptance_criteria']
    assert story['acceptance_allocation']['retained_story_criterion'] == ac['criteria'][-1]


def test_bounded_deadline_persists_across_store_reopen(tmp_path, monkeypatch):
    """The original persisted deadline stops a resumed coordinator before dispatch."""
    import engine.state as state_module
    import engine.self_build as coordinator
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from copy import deepcopy

    store = ExecutionStateStore(tmp_path/'state.db')
    request = {'request_id': 'expired-fixture', 'intent': 'rig_build'}
    worktree = {'workspace_id': 'rig-build', 'backlog_id': 'RIG-0020.2',
                'workspace_root': str(tmp_path), 'repository_path': str(tmp_path/'repo'),
                'worktree_root': str(tmp_path/'candidates'), 'baseline_sha': 'a'*40,
                'target_path': str(tmp_path/'candidates/implementation')}
    integration = {**worktree, 'workspace_type': 'integration',
                   'target_path': str(tmp_path/'candidates/integration')}
    coding = {'budget': {'max_invocations': 1, 'max_retries': 0}, 'deterministic_edit': {}}
    pinned = {'workflow': {'id':'improve_rig'}, 'input': {'request':request, 'worktree':worktree,
              'coding':coding, 'integration':integration, 'author_name':'Fixture',
              'author_email':'fixture@example.invalid','max_items':1,'max_ai_invocations':0,
              'time_limit_seconds': 1}}
    monkeypatch.setattr(state_module, '_now', lambda: (datetime.now(timezone.utc)-timedelta(seconds=60)).isoformat())
    record = store.begin_execution('expired:bounded', pinned, {'bounded_coordinator':'1.0.0'})
    monkeypatch.setattr(coordinator, 'execute_prepared_self_candidate',
                        lambda *a,**k: pytest.fail('expired coordinator dispatched work'))
    reopened = ExecutionStateStore(store.database)
    result = coordinator.run_bounded_self_candidate(request, worktree, coding, integration,
        state_store=reopened, idempotency_key='expired', author_name='Fixture',
        author_email='fixture@example.invalid', max_ai_invocations=0,time_limit_seconds=1)
    assert result['status']=='stopped' and result['reason_code']=='time_limit_reached',result
    assert result['execution_id']==record.execution_id
    assert reopened.get_execution_by_key('expired:bounded').created_at == record.created_at
    assert reopened.get_execution_by_key('expired:implement') is None
    assert not Path(worktree['target_path']).exists()
