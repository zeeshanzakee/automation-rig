"""Actual local venv creation through the registered tool; no downloads/providers."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tests.test_runtime import runtime
from engine.permissions import PermissionDecision
from engine.workflow import execute_registered_skill


def test_registered_local_interpreter_creation_and_replay(runtime):
    root,store,checks,allowed=runtime
    source=Path(sys.executable).absolute();config=source.parent.parent/'pyvenv.cfg'
    candidate=root.parent/'candidate';candidate.mkdir()
    for p in [root/'tools/environment/manifests/provision_interpreter.json',root/'skills/delivery/prepare_interpreter.json']:
        d=json.loads(p.read_text());d['status']='active';p.write_text(json.dumps(d))
    agent=json.loads((root/'agents/delivery.json').read_text())
    if 'delivery.prepare_interpreter' not in agent['active_skills']:
        agent['active_skills'].append('delivery.prepare_interpreter')
    payload={'candidate_root':str(candidate),'approved_interpreter':str(source),'expected_config_sha256':hashlib.sha256(config.read_bytes()).hexdigest()}
    result=execute_registered_skill(agent,'delivery.prepare_interpreter',payload,workflow_id='improve_rig',permission_check=allowed,
        state_store=store,idempotency_key='candidate-interpreter',max_attempts=1,time_limit_seconds=60,repo_root=root)
    assert result['status']=='success',result
    python=candidate/'.venv/bin/python'
    probe=subprocess.run([str(python),'-c','import pytest,jsonschema;print("local-dependencies-ready")'],capture_output=True,text=True,check=True)
    assert probe.stdout.strip()=='local-dependencies-ready'
    replay=execute_registered_skill(agent,'delivery.prepare_interpreter',payload,workflow_id='improve_rig',permission_check=allowed,
        state_store=store,idempotency_key='candidate-interpreter',max_attempts=1,time_limit_seconds=60,repo_root=root)
    assert replay['execution_id']==result['execution_id']
    assert any(r['permission']=='process.execute' and '--without-pip' in r['scope']['argv'] for r in checks)
    assert not (candidate/'.venv/bin/pip').exists()


def test_partial_interpreter_environment_is_never_overwritten(runtime):
    root,store,checks,allowed=runtime
    candidate=root.parent/'partial';(candidate/'.venv').mkdir(parents=True)
    sentinel=candidate/'.venv/user-data';sentinel.write_text('preserve')
    for p in [root/'tools/environment/manifests/provision_interpreter.json',root/'skills/delivery/prepare_interpreter.json']:
        d=json.loads(p.read_text());d['status']='active';p.write_text(json.dumps(d))
    actor=json.loads((root/'agents/delivery.json').read_text())
    if 'delivery.prepare_interpreter' not in actor['active_skills']:
        actor['active_skills'].append('delivery.prepare_interpreter')
    source=Path(sys.executable).absolute()
    result=execute_registered_skill(actor,'delivery.prepare_interpreter',{'candidate_root':str(candidate),'approved_interpreter':str(source),
        'expected_config_sha256':hashlib.sha256((source.parent.parent/'pyvenv.cfg').read_bytes()).hexdigest()},
        workflow_id='improve_rig',permission_check=allowed,state_store=store,idempotency_key='partial-environment',
        max_attempts=1,time_limit_seconds=60,repo_root=root)
    assert result['status']=='blocked'
    assert sentinel.read_text()=='preserve'
    assert list((candidate/'.venv').iterdir())==[sentinel]
