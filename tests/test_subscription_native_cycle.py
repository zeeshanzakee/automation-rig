"""Synthetic CLI smoke test, not acceptance of the real RIG-0002.5 story."""
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import pytest

from tests.test_session_prepare import checkouts, git, route


@pytest.mark.parametrize("complete", [False, True, "empty", "missing-test", "provider-timeout"], ids=["pause-before-quality", "fixture-approved-integration", "empty-proposal", "missing-test-deliverable", "provider-timeout"])
def test_native_subscription_through_noah(checkouts, monkeypatch, complete):
    from engine import registry, foundation, self_build, grants, workflow, dispatch, runtime
    from engine.candidate_isolation import MacOSCandidateIsolation
    from engine.operator_session import approve_envelope, run_session
    from engine.session_prepare import preview, write_preview
    from engine.approvals import ApprovalStore
    from engine.grants import envelope_fingerprint
    from engine.runtime_paths import shared_state_database
    from engine.state import ExecutionStateStore
    from engine.task_claims import read_claim
    import tools.workspace.discover as discovery
    import tools.ai.execute_coding_task as coding_tool
    root, source, workspace, trees, _, state = checkouts
    tid = 'RIG-0002.5'
    for module in (registry, foundation, self_build, grants, workflow, dispatch, runtime, coding_tool):
        monkeypatch.setattr(module, 'ROOT', root)
    monkeypatch.setattr(discovery, 'FOUNDATION_ROOT', root)
    # No native sandbox certification: only a network-free synthetic subprocess
    # and synthetic pytest run here. No real credentials or provider used.
    monkeypatch.setattr(MacOSCandidateIsolation, 'prepare', lambda self, command, cwd, *, deadline_monotonic: nullcontext((command, {})))
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('CODEX_API_KEY', raising=False)
    auth = state.parent / 'fixture-auth'; auth.mkdir(mode=0o700)
    (auth/'auth.json').write_text('{}'); (auth/'auth.json').chmod(0o600)
    monkeypatch.setenv('RIG_CODEX_AUTH_HOME', str(auth))
    interpreter = Path(sys.executable).absolute()
    assert (interpreter.parent.parent/'pyvenv.cfg').is_file(), 'run regression in the project virtualenv'
    assert interpreter.resolve() == Path(sys._base_executable).resolve(), 'use a symlink-based virtualenv for native provisioning'
    shutil.copytree(Path(__file__).resolve().parents[1]/"engine", root/"engine", ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
    # The synthetic CLI creates a new indexer; the real project may already
    # have implemented it. Remove only the copied preimage in this fixture.
    (root/'engine/knowledge/indexer.py').unlink(missing_ok=True)
    assert not (root/'tests/test_knowledge.py').exists()
    from engine.backlog import flatten_items
    backlog_path = root/'rig-build/backlog.json'
    backlog = json.loads(backlog_path.read_text())
    task = next(t for t in flatten_items(backlog) if t['id']==tid)
    task['coding_context_selection'] = {
        'engine/vector.py': {
            'mode':'interfaces',
            'symbols':['VectorAccessContext','collection','index','search']
        }
    }
    backlog_path.write_text(json.dumps(backlog, indent=2)+'\n')
    specpath = root/'rig-build/requirements/test_specifications.json'
    specs = json.loads(specpath.read_text())
    spec = next(s for s in specs['items'] if s['id']=='TST-RIG-0002.5')
    for i, case in enumerate(spec['cases']):
        case['pytest_node_id'] = f'tests.test_knowledge::test_fixture_{i}'
    specpath.write_text(json.dumps(specs, indent=2)+'\n')
    (root/'pyproject.toml').write_text('[tool.pytest.ini_options]\n')
    (root/'.gitignore').write_text('.venv/\n__pycache__/\n.pytest_cache/\n')
    git(root,'add','.'); git(root,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-m','fixture-only test mappings')
    base = git(root,'rev-parse','HEAD')
    git(source,'merge','--ff-only',base);git(source,'branch','-m','rig/fixture-subscription')
    remote=workspace/'remote.git';remote.mkdir();git(remote,'init','--bare')
    git(root,'remote','add','origin',str(remote));git(root,'push','origin',base+':refs/heads/fixture-canonical')
    state.mkdir(mode=0o700);(state/'machine-id').write_text('fixture-machine');(state/'machine-id').chmod(0o600)
    cli=Path(shutil.which('codex')).resolve(strict=True)
    assert cli == state.parent/'bin/codex-fixture'
    changes={'changes':[{'path':'engine/knowledge/indexer.py','previous_sha256':None,'content':'FIXTURE_VALUE = 42\n'},
                        {'path':'tests/test_knowledge.py','previous_sha256':None,'content':'from pathlib import Path\n'+''.join(f'def test_fixture_{i}():\n    assert Path("engine/knowledge/indexer.py").read_text() == "FIXTURE_VALUE = 42\\n"\n' for i in range(4))}], 'summary':'Synthetic smoke test only'}
    expected_scope = {c['path'] for c in changes['changes']}
    if complete == 'empty':
        changes['changes'] = []
    elif complete == 'missing-test':
        changes['changes'] = changes['changes'][:1]
    cli.write_text('#!'+str(interpreter)+'\nimport sys,json\nfrom pathlib import Path\n'+
        'prompt=json.loads(sys.stdin.read())\ntask=json.loads(prompt["task"]["prompt"])\nassert len(task["test_specifications"][0]["cases"])==4\nfiles={f["path"]:f for f in task["source_context"]["files"]}\nassert files["engine/vector.py"]["kind"]=="python_interfaces"\ninterfaces=files["engine/vector.py"]["content"]\nassert interfaces["implementation_bodies_omitted"] is True\nassert any(i["symbol"]=="collection" and i.get("signature","").startswith("def collection(") for i in interfaces["interfaces"])\nassert files["engine/knowledge/indexer.py"]["kind"]=="new_file"\nassert {r["id"] for r in files["rig-build/requirements/functional.json"]["content"]}=={"REQ-005","REQ-021"}\nassert set(prompt["edit_scope"])=='+repr(expected_scope)+'\n'+
        'Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_text('+repr(json.dumps(changes))+')\n'+
        'print(json.dumps({"type":"turn.completed","usage":{"input_tokens":100,"output_tokens":50}}))\n')
    if complete == 'provider-timeout':
        # Read the real request, emit a synthetic error event, and overrun the
        # fixture-only invocation limit. Never reach a production provider.
        cli.write_text('#!'+str(interpreter)+'\nimport sys, json, time\n'+
            'json.loads(sys.stdin.read())\nprint(json.dumps({"type":"error","message":"private synthetic text"}), flush=True)\ntime.sleep(30)\n')
    cli.chmod(0o700)
    validator=lru_cache(None)(workflow.validate_registry)
    assert validator(root)==[]
    monkeypatch.setattr(workflow,'validate_registry',validator);monkeypatch.setattr(dispatch,'validate_registry',validator)
    monkeypatch.setattr(workflow,'_contract_schemas',lru_cache(None)(workflow._contract_schemas))
    monkeypatch.setattr(dispatch,'_load_schemas',lru_cache(None)(dispatch._load_schemas))
    selected_route=route(tid)
    if complete == 'provider-timeout':
        selected_route['invocation_budget']['timeout_seconds']=3
    b=preview(root,source,workspace,trees,interpreter,milestone='MS-0.1',task_ids=[tid],routing={tid:selected_route},session_id='fixture-cli',author_name='Fixture',author_email='fixture@example.invalid',max_context_bytes=32768,remote='origin',canonical_ref='refs/heads/fixture-canonical')
    parent=b['parent'];plan=b['plans'][tid];child=plan['task_envelope']
    if complete is True:
        # Fixture-only longer decision window, set BEFORE recording approvals.
        plan['input']['approval_wait_seconds']=30
        parent['execution_plans'][tid]['sha256']=hashlib.sha256((json.dumps(plan,indent=2)+'\n').encode()).hexdigest()
        from engine.operator_session import approval_preview
        b['parent_approval']=approval_preview(parent,root)
    write_preview(b,root)
    for env, ref in ((parent,'fixture-owner'),(child,plan['provisioning_approval_ref'])):
        assert approve_envelope(env,approval_ref=ref,approved_by='synthetic-fixture',confirm_digest=envelope_fingerprint(env),root=root)['status']=='stored'
    provider=b['provider_approval_previews'][tid]
    db=shared_state_database(root); approvals=ApprovalStore(db.parent/'approvals.db')
    assert approvals.record({**provider,'approval_kind':'workflow_continuation','fingerprint':hashlib.sha256(json.dumps(provider['resource'],sort_keys=True,separators=(',',':')).encode()).hexdigest(),'source_fingerprint':parent['source_fingerprint'],'target_fingerprint':parent['target_fingerprint'],'approved_by':'synthetic-fixture','rationale':'Disposable synthetic CLI test only','created_at':datetime.now(timezone.utc).isoformat(),'expires_at':parent['expires_at']}).status=='stored'
    store=ExecutionStateStore(db)
    if complete is True:
        from tests.test_native_continuation_cycles import IndependentFixtureAssessor
        with IndependentFixtureAssessor((root,store,parent,source,[plan],approvals,base)) as assessor:
            result=run_session(parent,source,approval_ref='fixture-owner',root=root)
        assert not assessor.errors,assessor.errors
    else:
        result=run_session(parent,source,approval_ref='fixture-owner',root=root)
    prefix='continuation:fixture-cli:story:'+tid+':native'
    impl=store.get_execution_by_key(prefix+':implement')
    tested=store.get_execution_by_key(prefix+':test')
    if complete == 'provider-timeout':
        assert result['status']=='blocked', result
        assert result['reason_code']=='session_accounting_reconciliation_required', result
        assert result['failure']['stage']=='implementation' and result['failure']['provider_invocations']==1, result
        assert result['failure']['cause_code']=='cli_timeout_after_provider_error_event', result
        assert impl.status=='reconciliation_required' and tested is None
        candidate=Path(plan['input']['worktree']['target_path'])
        assert not (candidate/'engine/knowledge/indexer.py').exists()
        assert not (candidate/'tests/test_knowledge.py').exists()
        assert read_claim(root,'origin',tid) is not None
        assert result['operator_parent_cleanup']['status']=='released'
        with sqlite3.connect(db) as conn:
            assert conn.execute('SELECT invocations,unknown FROM continuation_budgets WHERE session_id=?',('continuation:fixture-cli',)).fetchone()==(1,1)
            assert conn.execute('SELECT generation_attempts,blocked FROM ai_budget_executions WHERE execution_id=?',('fixture-cli-0',)).fetchone()==(1,1)
            assert conn.execute('SELECT COUNT(*) FROM ai_execution_leases').fetchone()==(0,)
            usage=[json.loads(r[0]) for r in conn.execute('SELECT payload_json FROM usage_event_keys')]
            assert {u['status'] for u in usage}=={'started','failed'} and len(usage)==2
            assert all(u['input_tokens'] is None and u['output_tokens'] is None for u in usage)
        assert 'private synthetic text' not in json.dumps(result)
        return
    if complete in ('empty', 'missing-test'):
        assert result['status']=='blocked',result
        expected_reason = 'implementation_no_changes' if complete == 'empty' else 'implementation_test_files_missing'
        assert result['reason_code']==expected_reason+':'+tid,result
        assert result['failure']['stage']=='implementation' and result['failure']['provider_invocations']==1,result
        from engine.operator_session import session_status
        assert session_status('fixture-cli',root)['failure']==result['failure']
        assert tested is None, 'Noah must not dispatch with missing implementation deliverables'
        candidate=Path(plan['input']['worktree']['target_path'])
        assert not (candidate/'tests/test_knowledge.py').exists()
        assert read_claim(root,'origin',tid) is not None
        assert result['operator_parent_cleanup']['status']=='released'
        if complete == 'empty':
            assert impl.status=='reconciliation_required'
            assert impl.steps[0]['checkpoint']['last_outcome']['error']['code']=='implementation_no_changes'
            assert not (candidate/'engine/knowledge/indexer.py').exists()
        else:
            assert impl.status=='completed'
            assert (candidate/'engine/knowledge/indexer.py').is_file()
        with sqlite3.connect(db) as conn:
            assert conn.execute('SELECT invocations,unknown FROM continuation_budgets WHERE session_id=?',('continuation:fixture-cli',)).fetchone()==(1,0)
            usage=[json.loads(r[0]) for r in conn.execute('SELECT payload_json FROM usage_event_keys')]
            assert len([u for u in usage if u['status']=='succeeded'])==1
        return
    assert impl and impl.status=='completed', (result,impl.steps if impl else None)
    assert tested and tested.status=='completed', (result,tested.steps if tested else None)
    candidate=Path(plan['input']['worktree']['target_path'])
    assert (candidate/'engine/knowledge/indexer.py').read_text()=='FIXTURE_VALUE = 42\n'
    assert (candidate/'tests/test_knowledge.py').is_file()
    with sqlite3.connect(db) as conn:
        usage=[json.loads(r[0]) for r in conn.execute('SELECT payload_json FROM usage_event_keys')]
        settled=json.loads(conn.execute('SELECT actual_json FROM continuation_reservations WHERE effect_key=?',('provider:fixture-cli-0',)).fetchone()[0])
        invocations,unknown=conn.execute('SELECT invocations,unknown FROM continuation_budgets WHERE session_id=?',('continuation:fixture-cli',)).fetchone()
    assert len([u for u in usage if u['status']=='started'])==1
    assert len([u for u in usage if u['status']=='succeeded' and u['input_tokens']==100 and u['output_tokens']==50 and u['cost_amount'] is None])==1
    assert invocations==1 and unknown==0 and settled['metered_exposure_microusd']==0
    if complete is True:
        assert result['status']=='completed',result
        assert result['checkpoint']['completed']==[tid]
        integrated=Path(plan['next_source_root'])
        from engine.backlog import flatten_items
        task=next(t for t in flatten_items(json.loads((integrated/'rig-build/backlog.json').read_text())) if t['id']==tid)
        assert task['status']=='verified'
        assert (integrated/'engine/knowledge/indexer.py').read_text()=='FIXTURE_VALUE = 42\n'
        # Production semantics: ownership persists until remote publication.
        assert tid in result['checkpoint']['retained_remote_claims']
        before=read_claim(root,'origin',tid)
        git(integrated,'push','origin','HEAD:refs/heads/fixture-canonical')
        from engine.task_claims import release, remote_story_status
        assert remote_story_status(root,'origin','refs/heads/fixture-canonical',tid)=='verified'
        assert release(root,'origin',tid,before)['status']=='released'
        assert read_claim(root,'origin',tid) is None
        # Completed-session replay must never invoke the synthetic provider again.
        replay=run_session(parent,source,approval_ref='fixture-owner',root=root)
        assert replay['status']=='completed',replay
        with sqlite3.connect(db) as conn:
            assert conn.execute('SELECT count(*) FROM usage_event_keys').fetchone()[0]==len(usage)
    else:
        assert result['reason_code']=='independent_quality_approval_required:'+tid,result
        assert read_claim(root,'origin',tid) is not None
    assert git(root,'rev-parse','HEAD')==base
    assert result['operator_parent_cleanup']['status']=='released'
