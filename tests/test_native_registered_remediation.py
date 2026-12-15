"""Finite disposable grants through registered Noah and the real native boundary.

On Darwin the positive case executes actual pytest; on unsupported hosts it
must fail closed. No provider, production authorisations or real credentials.
"""
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import platform
import shutil
import subprocess
import sys

import pytest

from engine.registry import ROOT


def test_registered_noah_finite_grants_and_native_boundary(tmp_path, monkeypatch):
    import engine.registry as registry
    import engine.dispatch as dispatch
    import engine.workflow as workflow
    from engine.backlog import flatten_items
    from engine.cli import _permission_check
    from engine.evidence import source_fingerprint
    from engine.grants import LazyGrantStore
    from engine.runtime_paths import runtime_grant_path
    from engine.state import ExecutionStateStore
    from engine.regression import validate_candidate_test_run

    trusted = tmp_path/'trusted'; candidate = tmp_path/'candidate'; candidate.mkdir()
    for folder in ('contracts','agents','skills','tools','governance','workflows','rig-build','engine'):
        shutil.copytree(ROOT/folder, trusted/folder, ignore=shutil.ignore_patterns('__pycache__','*.pyc','builds','runtime-grants.json'))
    monkeypatch.setattr(registry, 'ROOT', trusted)
    monkeypatch.setattr(workflow, 'ROOT', trusted)
    monkeypatch.setattr(dispatch, 'ROOT', trusted)
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(tmp_path/'trusted-state'))
    # Activate only this test-owned registry, not the actual checkout.
    def activate(rel, **updates):
        p=trusted/rel; data=json.loads(p.read_text()); data.update(status='active', **updates)
        p.write_text(json.dumps(data)); return data
    agent=activate('agents/testing.json', active_skills=['testing.execute_retained'])
    activate('skills/testing/execute_retained.json'); activate('tools/testing/manifests/run.json')
    # Synthetic canaries only, at the same categories of protected paths.
    protected = tmp_path/'trusted-state/state/canary'; protected.parent.mkdir(parents=True)
    protected.write_text('synthetic protected data')
    operator_home=tmp_path/'operator-home'; operator_home.mkdir()
    auth=operator_home/'.codex'; auth.mkdir(); secret=auth/'auth.json'; secret.write_text('synthetic credential canary')
    monkeypatch.setenv('HOME', str(operator_home)); monkeypatch.delenv('CODEX_HOME', raising=False)
    (candidate/'tests').mkdir(); (candidate/'rig-build').mkdir()
    task_id='RIG-0007.11'
    backlog=json.loads((ROOT/'rig-build/backlog.json').read_text())
    task=next(t for t in flatten_items(backlog) if t['id']==task_id)
    task.update(files_to_read=[], files_to_modify=['tests/test_smoke.py'], scope=['tests/test_smoke.py'], scope_consistency_required=False)
    for field in ('approved_scope','acceptance_criteria_edit_paths','scope_corrections','implementation_scope_reconciliation'):
        task.pop(field, None)
    (candidate/'rig-build/backlog.json').write_text(json.dumps(backlog))
    # The trusted miniature verification policy is explicit; no real story is
    # being accepted by the canary smoke test.
    (trusted/'rig-build/backlog.json').write_text(json.dumps(backlog))
    spec_file=trusted/'rig-build/requirements/test_specifications.json'
    specs=json.loads(spec_file.read_text())
    for spec in specs['items']:
        if spec['id'] in task['test_refs']:
            for case in spec['cases']:
                case['pytest_node_id']='tests.test_smoke::test_smoke'
    spec_file.write_text(json.dumps(specs))
    # Direct and descendant attempts are confined to synthetic canaries only.
    (candidate/'tests/test_smoke.py').write_text(f'''from pathlib import Path
import subprocess, sys
import pytest

def test_smoke():
    for target in ({str(protected)!r}, {str(secret)!r}):
        with pytest.raises(OSError):
            Path(target).read_bytes()
        with pytest.raises(OSError):
            Path(target).write_text("should never happen")
        child = subprocess.run([sys.executable, "-c", "from pathlib import Path; Path(" + repr(target) + ").read_bytes()"], capture_output=True)
        assert child.returncode != 0
''')
    (candidate/'pyproject.toml').write_text('[tool.pytest.ini_options]\n')
    (candidate/'.gitignore').write_text('.venv/\n__pycache__/\n.pytest_cache/\n')
    (candidate/'.venv/bin').mkdir(parents=True)
    python=candidate/'.venv/bin/python'; python.symlink_to(Path(sys.executable).resolve())
    if (Path(sys.prefix)/'pyvenv.cfg').is_file():
        shutil.copy2(Path(sys.prefix)/'pyvenv.cfg', candidate/'.venv/pyvenv.cfg')
        (candidate/'.venv/lib').symlink_to(Path(sys.prefix)/'lib', target_is_directory=True)
    subprocess.run(['git','init','-q',str(candidate)],check=True,capture_output=True)
    label='a'*24; relative=f'rig-build/builds/RIG-0007/evidence/noah-test-run-{task_id}-{label}.xml'
    record_ref=relative[:-4]+'.json'
    payload={'workspace_id':'rig-build','workspace_root':str(candidate),'task_id':task_id,
             'test_targets':['tests/test_smoke.py'],'evidence_label':label}
    # Construct the finite inventory BEFORE dispatch, not from incoming requests.
    workspace={'workspace_id':'rig-build'}
    git=Path(shutil.which('git')).absolute()
    def process_scope(exe, argv):
        return {**workspace,'resource':'process','executable':str(exe.resolve()),'invocation':str(exe),
                'cwd':str(candidate),'argv':json.dumps(argv,separators=(',',':'),ensure_ascii=False)}
    expected=[('testing.execute',{**workspace,'resource':'test_execution','task_id':task_id,
              'profile':'pytest.task_scoped.v1','targets':'["tests/test_smoke.py"]'}),
              ('filesystem.read',{**workspace,'resource':'filesystem','path':str(candidate)}),
              ('process.execute',process_scope(python,['-m','pytest','-q','tests/test_smoke.py',f'--junitxml={relative}'])),
              ('process.execute',process_scope(git,['-c','core.quotePath=true','ls-files','--cached','--others','--exclude-standard'])),
              ('evidence.write',{**workspace,'resource':'test_evidence','path':str(candidate/relative)}),
              ('evidence.write',{**workspace,'resource':'test_evidence','path':str(candidate/record_ref)})]
    expires=(datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
    grants=[{'grant_id':f'fixture-{i}','principal':'testing','workflow':'improve_rig','workspace':'rig-build',
             'permission':perm,'scope':scope,'effect':'allow','validity':{'expires_at':expires},
             'provenance':'Disposable explicit finite test inventory, no operational permission'} for i,(perm,scope) in enumerate(expected)]
    data={'version':'1.0.0','authorization':{'authorizing_party':'human_operator','authorized_on':datetime.now(timezone.utc).date().isoformat(),
          'authorization_record':'disposable-test-fixture','purpose':'registered Noah canary only','exclusions':['production operations and real credentials']},'grants':grants}
    path=runtime_grant_path(trusted); path.parent.mkdir(parents=True)
    resolver=LazyGrantStore(trusted)
    check=_permission_check(resolver,'testing','improve_rig','rig-build')
    store=ExecutionStateStore(tmp_path/'trusted-state/state/fixture.db')
    def replace_inventory(value):
        new=path.with_suffix('.tmp'); new.write_text(json.dumps(value)); new.chmod(0o600); new.replace(path)
    def run(key):
        return workflow.execute_registered_skill(agent,'testing.execute_retained',payload,workflow_id='improve_rig',
            permission_check=check,state_store=store,idempotency_key=key,max_attempts=1,time_limit_seconds=120,repo_root=trusted)
    def denied(result, reason):
        assert result['status']=='blocked',result
        record=store.get_execution(result['execution_id'])
        decisions=record.steps[0]['checkpoint']['last_outcome']['evidence']['permission_decisions']
        assert decisions == [{'permission':'testing.execute','decision':'deny','reason_code':reason}],decisions
        assert not (candidate/relative).exists()
    denied(run('missing'), 'grant_store_unavailable')
    expired=copy.deepcopy(data); expired['grants'][0]['validity']['expires_at']='2000-01-01T00:00:00Z'
    replace_inventory(expired); denied(run('expired'), 'grant_expired')
    broad=copy.deepcopy(data); del broad['grants'][0]['scope']['task_id']
    replace_inventory(broad); denied(run('broader'), 'grant_missing')
    replace_inventory(data)
    # Warm this exact grant; then revoke it in the same resolver instance.
    registration=json.loads((trusted/'tools/testing/manifests/run.json').read_text())
    req={'permission':expected[0][0],'scope':expected[0][1],
         'tool_registration':{k:registration[k] for k in ('id','status','permissions')}}
    assert check(req).allowed
    revoked=copy.deepcopy(data); revoked['grants'].pop(0)
    replace_inventory(revoked); denied(run('revoked'), 'grant_missing')
    replace_inventory(data)
    result=run('restored')
    if platform.system()=='Darwin':
        assert result['status']=='success',result
        output=result['output']
        assert output['status']=='passed',result
        assert validate_candidate_test_run(candidate,trusted,task_id,output['evidence_record'],source=source_fingerprint(candidate))['status']=='eligible'
        assert (candidate/record_ref).is_file()
    else:
        assert result['status']=='blocked' and result['error']['business_status']=='blocked_environment',result
        assert 'candidate_isolation_unavailable' in json.dumps(result),result
        assert not (candidate/relative).exists()
    assert protected.read_text()=='synthetic protected data'
    assert secret.read_text()=='synthetic credential canary'
    assert result['trace']['ai_invocations']==0
