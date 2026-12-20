"""Bounded commissioning recovery from the independently reviewed Step 95 successor.

Retain the completed engineering and merge receipts. New authority is required;
only registered worktree preparation, interpreter provisioning, Noah postcheck
and the ordinary reconciliation/metadata paths may run. This deliberately
supports the exact reviewed commissioning successor, not arbitrary adoption.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from engine.retained_continuation import (require, git, digest, completed, historical,
    zero_handover_accounting, _zero_authority, _quiescent_native_effects)
from engine.evidence import source_fingerprint, validate_recorded_test_run
from engine.git_source_identity import verify_checkout
from engine.regression import reviewed_scope_digest, validate_candidate_test_run, _passing_nodes
from engine.backlog import flatten_items
from engine.runtime_paths import shared_state_database

OLD_SESSION = 'retained-2e5ce669cccc'
TASK = 'RIG-0002.5'
OLD_CONTROLLER = '86a6247c3565ba9616ee662ac0a71b2dfa1d474a'
OLD_RECEIPTS = 'fe2dc78ba5576f25c641b6b9f1ecd1e8d561db39afc4c38064a87dbc2021af30'
OLD_CLAIM = 'fca9a4aef9c3a5fcaed7438fbb0843945f3afcf1'
OLD_FP = '808f0e62ef44b974fa261e06148a4a0774041a7fd3a3fe167df9b81c2d94134b'
MERGE = '2d375eb724a38645c579680df98f291972dba1a6'
CANDIDATE = 'f53dae22831847f4f078ddcadbfdb220c829c16f'
SUCCESSOR = '68dc1cd41b7aee0c766066a9a962df73a323fe58'
SUCCESSOR_FP = '0b98657c78ec00dc8d57eb2f0e8836c8b71e7eeb119c93b4d4e28abb4b0b252c'
SCOPE = '96976409da0859aba2991631df962ea8a6f6ef4b19cfa6cd334b6a88a09f9b6a'
FULL_REF = 'rig-build/builds/RIG-0002/evidence/step95-full-regression-20261219T102537Z-754413c8.json'
FULL_HASH = '0ba6a5e18666d05a6348c8b4743062c03ec75f58c47684b7a0078f1cae546fa7'
XML_HASH = 'de10849cc472c83a580074177b28f4cbf7030b88aa3fb530dafca451aea5f0c3'
POST_REF = 'rig-build/builds/RIG-0002/evidence/noah-test-run-RIG-0002.5-e04cc27023cbd947c5cb3df0.json'
POST_HASH = 'e7ff349f1f00ccb697c02bc9b6f22a82ec609cf4c56166b98b3bbf96e2205825'
DELTA = {
    'rig-build/backlog.json':'a4476195bc0eaf9a3c999d5d2bd0d509df73b202891be15acce41378beb95f1d',
    'tests/test_session_prepare.py':'d915c1011bf62820741446b5b72f9dc88f4f393ea212e4c8e5d633edc33dc8cb',
    'tests/test_subscription_native_cycle.py':'96013c637c09ff8a13d2701efe6283ea0f59338ea71fe87262fae1bad8c66a93',
}

def _file(root, ref):
    relative=Path(ref)
    require(not relative.is_absolute() and '..' not in relative.parts,'postmerge_artifact_scope_invalid')
    p=root/relative
    require(p.is_file() and p.resolve(strict=True)==p and p.is_relative_to(root),'postmerge_artifact_missing:'+ref)
    return p.read_bytes()

def _sha(data):
    return hashlib.sha256(data).hexdigest()

def _rows(store,key):
    with closing(sqlite3.connect(Path(store.database).as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        return [dict(r) for r in c.execute('SELECT * FROM executions WHERE idempotency_key=? OR idempotency_key LIKE ? ORDER BY idempotency_key',(key,key+':%'))]

def _receipt_check(store,key):
    require(digest(_rows(store,key))==OLD_RECEIPTS,'postmerge_historical_receipts_changed')

def _successor(root,path,old):
    require(path.is_absolute() and path.resolve(strict=True)==path
            and path.is_relative_to(Path(old['workspace_root']))
            and git(root,'rev-parse','--path-format=absolute','--git-common-dir')==
                git(path,'rev-parse','--path-format=absolute','--git-common-dir')
            and verify_checkout(path,SUCCESSOR)
            and git(path,'rev-list','--parents','-n','1','HEAD').split()==[SUCCESSOR,MERGE]
            and sorted(git(path,'diff','--name-only',MERGE,SUCCESSOR).splitlines())==sorted(DELTA),
            'postmerge_successor_identity_invalid')
    for ref,sha in DELTA.items():
        require(_sha(_file(path,ref))==sha,'postmerge_successor_delta_changed:'+ref)
    source=source_fingerprint(path)
    tasks={t['id']:t for t in flatten_items(json.loads(_file(path,'rig-build/backlog.json')))}
    require(source['digest']==SUCCESSOR_FP and tasks[TASK]['status']=='active'
            and tasks['RIG-0002.8']['defect_record']['disposition']=='open'
            and tasks['RIG-0007.29']['defect_record']['disposition']=='open'
            and tasks['RIG-0007.29']['dispatchable'] is False
            and reviewed_scope_digest(path,source,tasks[TASK])==SCOPE,'postmerge_successor_scope_changed')
    raw=_file(path,FULL_REF); record=json.loads(raw); xml=_file(path,record['junit_xml']['path'])
    require(_sha(raw)==FULL_HASH and _sha(xml)==XML_HASH and len(_passing_nodes(xml))==1056
            and validate_recorded_test_run(record,repo_root=path,current_source_fingerprint=source)['status']=='eligible',
            'postmerge_full_regression_changed')
    return source

def derive(root,store,old_session,successor):
    """Recalculate proof from immutable ledger and exact reviewed source bytes."""
    require(old_session==OLD_SESSION and Path(store.database).resolve()==shared_state_database(root).resolve(),
            'postmerge_unreviewed_session')
    key='continuation:'+old_session; effect=key+':story:'+TASK
    _receipt_check(store,key)
    parent=store.get_execution_by_key(key); native=store.get_execution_by_key(effect)
    cp=parent.steps[0]['checkpoint']; active=cp['active']; ncp=native.steps[0]['checkpoint']
    env=parent.task['envelope']; payload=native.task['input']; result=ncp['engineering_result']; claim=active['remote_claim']
    expiry=datetime.fromisoformat(env['expires_at'].replace('Z','+00:00')).timestamp()
    require(parent.status==native.status=='interrupted' and parent.current_step is None and native.current_step is None
            and not parent.task.get('cancel_requested') and not native.task.get('cancel_requested')
            and env['session_id']==old_session and env['controller_commit']==OLD_CONTROLLER
            and expiry<datetime.now(timezone.utc).timestamp() and cp['completed']==[]
            and cp['reason_code']=='independent_whole_task_acceptance_required:'+TASK
            and active['phase']=='selected' and ncp['phase']=='reconciliation' and active['resolved_input']==payload
            and claim['commit']==OLD_CLAIM and claim['session_id']==old_session and claim['task_id']==TASK
            and result['status']=='engineering_candidate_ready' and result['merge_sha']==MERGE
            and result['source_sha']==CANDIDATE and result['source_fingerprint']==OLD_FP
            and result['postcheck_passed'] is True and result['integration_performed'] is True
            and result['ai_invocations']==payload['max_ai_invocations']==0
            and _zero_authority(env) and _zero_authority(active['plan']['task_envelope']),
            'postmerge_checkpoint_invalid')
    _quiescent_native_effects(store,key,effect)
    prior=payload['retained_origin']
    proof,_,_,candidate,tests,previous_claim,targets=historical(root,store,prior['old_session'],new_key=effect+':native')
    require(prior==proof and targets==['tests/test_knowledge.py']
            and git(root,'rev-parse',claim['commit']+'^')==previous_claim['commit'],
            'postmerge_origin_or_claim_changed')
    zero=zero_handover_accounting(store,key,effect,expiry)
    require(zero=='c0b74a157ae7c2f89d13e10c9c3d2ef12da234f2c2062397aee461596c135513',
            'postmerge_accounting_changed')
    _,commit=completed(store,effect+':native:commit','skill-development-commit_changeset')
    _,merge=completed(store,effect+':native:merge','skill-development-integrate_candidate')
    _,dest=completed(store,effect+':native:integration-worktree','skill-delivery-prepare_worktree')
    _,post=completed(store,effect+':native:postcheck','skill-testing-execute_retained')
    _,activation=completed(store,effect+':native:integrated-activation','skill-delivery-activate_story')
    integrated=Path(dest['worktree_path'])
    require(commit['commit_sha']==CANDIDATE and merge['status']=='pending_postcheck'
            and merge['result']['merge_sha']==MERGE and result['integration_path']==str(integrated)
            and verify_checkout(integrated,MERGE,allow_lifecycle=True)
            and source_fingerprint(integrated)['digest']==OLD_FP and activation['status']=='active'
            and verify_checkout(Path(candidate['worktree_path']),CANDIDATE),
            'postmerge_completed_effect_changed')
    raw=_file(integrated,POST_REF);record=json.loads(raw)
    require(result['postcheck_evidence_ref']==post['record_ref']==POST_REF
            and post['evidence_record']==record and _sha(raw)==POST_HASH
            and validate_candidate_test_run(integrated,root,TASK,record,source=source_fingerprint(integrated))['status']=='eligible',
            'postmerge_original_postcheck_changed')
    successor=Path(successor)
    _successor(root,successor,env)
    _receipt_check(store,key)
    origin={'old_session':old_session,'old_claim_commit':claim['commit'],
            'receipt_set_sha256':OLD_RECEIPTS,'successor_path':str(successor),
            'successor_commit':SUCCESSOR,'source_fingerprint':SUCCESSOR_FP,
            'reviewed_scope_digest':SCOPE,'regression_record_sha256':FULL_HASH,
            'accounting_digest':digest({'origin':proof['accounting_digest'],'zero_handover':zero})}
    return origin,env,payload,candidate,tests,claim,targets

def authorised(root,store,payload,new_key):
    """Native context and current direct CAS claim required before any new effect."""
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get()
    require(ctx is not None and ctx['state_store'] is store and new_key==ctx['effect']+':native'
            and ctx['task_id']==TASK and ctx['source_root']==payload['source_root'] and not ctx['admission'](),
            'postmerge_native_authority_required')
    parent,child=ctx['parent'],ctx['task']
    require(parent.get('execution_plan_mode')!='owner_managed' and _zero_authority(parent) and _zero_authority(child)
            and payload.get('max_ai_invocations')==0 and 'retained_origin' not in payload,
            'postmerge_frozen_zero_provider_authority_required')
    origin=payload['postmerge_origin']
    proof,old,previous,_,_,claim,targets=derive(root,store,origin['old_session'],origin['successor_path'])
    require(origin==proof and parent['session_id']!=old['session_id']
            and all(parent[k]==old[k] for k in ('initial_baseline_sha','target_fingerprint','coordination','workspace_root','worktree_root'))
            and payload['coding']==previous['coding'] and payload['request']==previous['request']
            and payload['interpreter_provision']==previous['interpreter_provision']
            and payload['milestone_id']==previous['milestone_id']
            and all(payload['worktree'][k]==previous['worktree'][k] for k in previous['worktree'] if k!='repository_path'),
            'postmerge_reviewed_origin_mismatch')
    current=store.get_execution_by_key('continuation:'+parent['session_id'])
    active=current.steps[0]['checkpoint']['active']; observed=active['remote_claim']
    sid=parent['session_id']
    dest=Path(parent['worktree_root'])/(sid+'-integration')
    expected={**previous['integration'],'repository_path':payload['source_root'],'target_path':str(dest),
              'workspace_type':'reconciliation-'+sid}
    require(active['resolved_input']==payload and active['plan']['task_envelope']==child
            and active['plan']['next_source_root']==str(dest) and payload['integration']==expected
            and payload['worktree']['repository_path']==payload['source_root']
            and observed['session_id']==sid and observed['task_id']==TASK
            and observed['machine_id']==claim['machine_id'] and observed['feature_branch']==claim['feature_branch']
            and git(root,'rev-parse',observed['commit']+'^')==claim['commit'],
            'postmerge_plan_or_claim_transfer_invalid')
    return targets

def preparation(root,store,payload,new_key,invoke,targets):
    """Only registered operations; no implementation, quality replay or second merge."""
    from engine.preflight import resolve_interpreter
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get()
    require(ctx is not None and not ctx['admission'](),'postmerge_native_authority_required')
    require(targets==['tests/test_knowledge.py'],'postmerge_test_targets_changed')
    request={**payload['integration'],'baseline_sha':SUCCESSOR}
    prepared=invoke('delivery','delivery.prepare_worktree',request,'integration-worktree')
    require(prepared.get('status')=='success','postmerge_worktree_preparation_failed')
    dest=prepared['output']; source=Path(dest['worktree_path'])
    require(str(source)==request['target_path'] and dest['baseline_sha']==SUCCESSOR
            and verify_checkout(source,SUCCESSOR) and source_fingerprint(source)['digest']==SUCCESSOR_FP,
            'postmerge_registered_worktree_identity_invalid')
    provision=invoke('delivery','delivery.prepare_interpreter',
        {**payload['interpreter_provision'],'candidate_root':str(source)},'integration-interpreter')
    require(provision.get('status')=='success' and resolve_interpreter(source).source=='workspace_venv',
            'postmerge_interpreter_unavailable')
    require(not ctx['admission'](),'postmerge_native_authority_expired')
    post=invoke('testing','testing.execute_retained',
        {'workspace_id':'rig-build','workspace_root':str(source),'task_id':TASK,'test_targets':targets,
         'evidence_label':_sha((new_key+':postcheck').encode())[:24]},'postcheck')
    require(post.get('status')=='success','postmerge_registered_noah_failed')
    output=post['output'];ref=output['record_ref']; record=output['evidence_record']
    source_id=source_fingerprint(source)
    require(output['status']=='passed' and record['actor']=='Noah' and record['task_id']==TASK
            and json.loads(_file(source,ref))==record and source_id['digest']==SUCCESSOR_FP
            and record['result']['passed_count']==35
            and validate_candidate_test_run(source,root,TASK,record,source=source_id)['status']=='eligible',
            'postmerge_registered_noah_evidence_invalid')
    require(not ctx['admission'](),'postmerge_native_authority_expired')
    return {'status':'engineering_candidate_ready','reason_code':'authoritative_lifecycle_reconciliation_required',
            'task_id':TASK,'integration_path':str(source),'candidate_path':str(source),
            'source_fingerprint':SUCCESSOR_FP,'merge_sha':MERGE,'integration_performed':True,
            'postcheck_passed':True,'postcheck_evidence_ref':ref,'ai_invocations':0,
            'postmerge_origin':payload['postmerge_origin'],'successor_commit':SUCCESSOR,
            'merge_replayed':False,'historical_receipts_preserved':True}
