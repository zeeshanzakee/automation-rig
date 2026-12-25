"""Owner-authorised, zero-provider handoff from an expired pre-quality session.

Read historical receipts; never rewrite the old session or its accounting.
A new native session runs every remaining registered engineering gate.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from uuid import uuid4

from engine.evidence import source_fingerprint
from engine.git_source_identity import verify_checkout
from engine.regression import validate_candidate_test_run
from engine.runtime_paths import shared_state_database, shared_state_root
from engine.state import ExecutionStateStore


def require(ok, code):
    if not ok:
        raise ValueError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True,
        env={**{k:v for k,v in os.environ.items() if not k.startswith('GIT_')},
             'GIT_OPTIONAL_LOCKS':'0','GIT_TERMINAL_PROMPT':'0'}, timeout=30).strip()


def completed(store, key, workflow):
    record = store.get_execution_by_key(key)
    require(record is not None and record.status == 'completed' and record.current_step is None
            and record.task.get('workflow',{}).get('id') == workflow
            and record.steps and all(s['status'] == 'completed' for s in record.steps),
            'retained_receipt_not_completed:'+workflow)
    output = record.steps[-1]['checkpoint'].get('output')
    require(isinstance(output,dict), 'retained_receipt_output_missing:'+workflow)
    return record, output


def accounting(store, key, provider_execution, expected_expiry, *, allow_unexpired=False):
    """Read exact settled provider accounting without creating tables or resetting clocks."""
    uri = Path(store.database).resolve(strict=True).as_uri()+'?mode=ro'
    with closing(sqlite3.connect(uri,uri=True,timeout=10)) as c:
        c.row_factory=sqlite3.Row
        b=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(key,)).fetchone()
        require(b is not None and b['expires_at']==expected_expiry and b['unknown']==0
                and b['invocations']==1 and b['stories']==1
                and (allow_unexpired or b['expires_at']<datetime.now(timezone.utc).timestamp()),
                'retained_session_accounting_invalid')
        p=c.execute('SELECT * FROM continuation_reservations WHERE session_id=? AND effect_key=?',
                    (key,'provider:'+provider_execution)).fetchone()
        require(p is not None and p['settled']==1 and p['actual_json'],
                'retained_provider_unsettled')
        pending=c.execute('SELECT reservation_json FROM continuation_reservations WHERE session_id=? AND settled=0',(key,)).fetchall()
        require(not any(json.loads(row[0])['invocations'] for row in pending),
                'retained_provider_pending')
        entry=c.execute('SELECT * FROM ai_budget_executions WHERE execution_id=?',(provider_execution,)).fetchone()
        require(entry is not None and entry['generation_attempts']==1 and entry['in_flight']==0 and entry['blocked']==0
                and not c.execute('SELECT 1 FROM ai_execution_leases WHERE execution_id=?',(provider_execution,)).fetchone(),
                'retained_provider_not_quiescent')
        usage=[]
        for row in c.execute('SELECT payload_json FROM usage_event_keys ORDER BY event_key'):
            event=json.loads(row[0])
            if event.get('execution_id')==provider_execution:
                usage.append(event)
        require(len(usage)==2 and {u['status'] for u in usage}=={'started','succeeded'},
                'retained_provider_usage_invalid')
        actual=json.loads(p['actual_json']); success=next(u for u in usage if u['status']=='succeeded')
        require(actual.get('ambiguous') is False and actual.get('billing_type')=='subscription'
                and success.get('billing_type')=='subscription'
                and all(u.get('attempt_id')==provider_execution+':1' and u.get('transport')=='cli' for u in usage)
                and actual.get('metered_exposure_microusd')==0
                and all(type(success.get(k)) is int and success[k]>=0 and actual.get(k)==success[k]
                        for k in ('input_tokens','output_tokens')),
                'retained_provider_usage_mismatch')
        return digest({'session':dict(b),'provider_reservation':dict(p),'invocation':dict(entry),'usage':usage})


def zero_handover_accounting(store, key, effect, expiry, *, allow_unexpired=False):
    """No provider effects in an expired adopted session; preserve its own ledger."""
    uri=Path(store.database).resolve(strict=True).as_uri()+'?mode=ro'
    with closing(sqlite3.connect(uri,uri=True,timeout=10)) as c:
        c.row_factory=sqlite3.Row
        b=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(key,)).fetchone()
        require(b is not None and b['expires_at']==expiry
                and (allow_unexpired or b['expires_at']<datetime.now(timezone.utc).timestamp()) and b['stories']==1
                and all(b[k]==0 for k in ('invocations','input_tokens','output_tokens','cost_microusd','unknown')),
                'retained_handover_accounting_not_zero')
        limits=json.loads(b['limits_json'])
        require(limits.get('max_stories')==1 and all(limits.get(k)==0 for k in
                ('max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd')),
                'retained_handover_budget_not_zero')
        rows=c.execute('SELECT * FROM continuation_reservations WHERE session_id=? ORDER BY effect_key',(key,)).fetchall()
        require(len(rows)==1 and rows[0]['effect_key']==effect and rows[0]['settled']==0
                and json.loads(rows[0]['reservation_json'])==dict(stories=1,invocations=0,input_tokens=0,output_tokens=0,cost_microusd=0),
                'retained_handover_reservation_invalid')
        # Original provider accounting remains separately proven by the recursive
        # origin. No provider invocation is assigned to this adopted session.
        prefix=key.removeprefix('continuation:')+'-'
        for table in ('ai_budget_executions','ai_execution_leases'):
            require(not c.execute('SELECT 1 FROM '+table+' WHERE substr(execution_id,1,?)=?',(len(prefix),prefix)).fetchone(),
                    'retained_handover_provider_effect_present')
        for row in c.execute('SELECT payload_json FROM usage_event_keys'):
            require(not str(json.loads(row[0]).get('execution_id','')).startswith(prefix),
                    'retained_handover_provider_usage_present')
        return digest({'session':dict(b),'reservation':dict(rows[0])})


def _quiescent_native_effects(store,key,effect, *, denied_stage=False, denied_merge=False):
    with closing(sqlite3.connect(Path(store.database).resolve().as_uri()+'?mode=ro',uri=True)) as c:
        prefix=key+':'
        rows=c.execute('SELECT idempotency_key,status,current_step FROM executions WHERE substr(idempotency_key,1,?)=?',
                       (len(prefix),prefix)).fetchall()
    require(all((row[1] in {'completed','interrupted','pending'} or
                 (denied_stage and row[0]==effect+':native:stage' and row[1]=='reconciliation_required') or
                 (denied_merge and row[0]==effect+':native:merge' and row[1]=='reconciliation_required'))
                and row[2] is None for row in rows),
            'retained_old_effect_not_quiescent')
    prefix=effect+':native:'
    return [row[0][len(prefix):] for row in rows if row[0].startswith(prefix)]


def _zero_authority(env):
    return (all(env['limits'].get(k)==0 for k in
            ('max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd'))
            and env['limits'].get('paid_api_fallback') is False
            and all(c['scope'].get('tool_id')!='ai.execute_coding_task' and not c['permission'].startswith('ai.')
                    for c in env['capabilities']))


def historical(root, store, old_session, *, new_key=None, _seen=(), stage_review=False, merge_review=False, rework_review=False):

    """Derive adoption identity exclusively from trusted historical records and live bytes."""
    require(old_session not in _seen and len(_seen)<32,'retained_handover_cycle_or_depth')
    require(re.fullmatch(r'[A-Za-z0-9_-]{1,100}',old_session) is not None,'retained_session_invalid')
    require(Path(store.database).resolve()==shared_state_database(root).resolve(),'retained_ledger_mismatch')
    key='continuation:'+old_session
    old=store.get_execution_by_key(key)
    require(old is not None and old.status=='interrupted' and old.current_step is None
            and not old.task.get('cancel_requested') and old.steps
            and old.task.get('workflow',{}).get('id')=='continue_backlog',
            'retained_parent_not_interrupted')
    env=old.task['envelope']; expiry=datetime.fromisoformat(env['expires_at'].replace('Z','+00:00')).timestamp()
    cp=old.steps[0]['checkpoint'];active=cp.get('active') or {};tid=active.get('task_id')
    denied_stage=cp.get('reason_code')=='stage_not_successful:'+str(tid)
    from engine.session_retirement import retirement
    denied_merge=cp.get('reason_code')=='merge_not_successful:'+str(tid)
    retired=retirement(store.database,old_session)
    require(rework_review or not retired or retired.get('kind')!='independent_quality_rejection',
            'retained_origin_rejected_for_rework')
    require(env['session_id']==old_session and (expiry<datetime.now(timezone.utc).timestamp()
            or denied_stage and (stage_review or retired) or denied_merge and (merge_review or retired) or rework_review)
            and env.get('coordination') and env.get('controller_commit'),'retained_parent_not_expired')
    require(not rework_review or (not denied_stage and not denied_merge and env['limits']['max_provider_invocations']==1),
            'rework_original_quality_boundary_required')
    require(not stage_review or denied_stage,'retained_stage_denial_required')
    require(not merge_review or denied_merge,'retained_merge_denial_required')
    require(tid in env['task_allowlist'] and not cp['completed'] and active.get('phase')=='selected'
            and (denied_stage or denied_merge or cp['reason_code']=='independent_quality_approval_required:'+tid),
            'retained_quality_checkpoint_required')
    claim=active['remote_claim']
    require(claim['session_id']==old_session and claim['task_id']==tid
            and claim['machine_id']==env['coordination']['machine_id'],'retained_claim_identity_invalid')
    effect=key+':story:'+tid
    native=store.get_execution_by_key(effect)
    require(native is not None and native.status=='interrupted' and native.current_step is None
            and not native.task.get('cancel_requested') and native.steps
            and native.task.get('workflow',{}).get('id')=='engineering_story',
            'retained_native_not_interrupted')
    ncp=native.steps[0]['checkpoint'];last=ncp.get('last_native_result',{})
    require(ncp.get('phase')=='engineering' and
            ((denied_stage and last.get('status')=='blocked' and last.get('reason_code')=='stage_not_successful'
              and last.get('integration_performed') is False and last.get('lifecycle_changed') is False)
             or (denied_merge and last.get('status')=='blocked' and last.get('reason_code')=='merge_not_successful'
              and last.get('integration_performed') is None and last.get('lifecycle_changed') is False)
             or (not denied_stage and not denied_merge and last.get('status')=='paused' and last.get('reason_code')=='independent_quality_approval_required'))
            and not last.get('integration_performed'),
            'retained_native_quality_boundary_invalid')
    payload=native.task['input']
    require(payload==active['resolved_input'],'retained_plan_identity_changed')
    original=payload['worktree'];coding=payload['coding']
    # Recover an expired zero-provider pre-quality adoption recursively. Do
    # not mistake the adoption for a new implementation or new Noah capture.
    prior=payload.get('retained_origin')
    if prior is not None:
        require(not rework_review,'rework_retained_origin_not_supported')
        require(isinstance(prior,dict) and last.get('retained_origin')==prior
                and last.get('ai_invocations')==0 and payload.get('max_ai_invocations')==0
                and _zero_authority(env) and _zero_authority(active['plan']['task_envelope']),
                'retained_handover_origin_invalid')
        effects=_quiescent_native_effects(store,key,effect,denied_stage=denied_stage,denied_merge=denied_merge)
        if not denied_stage and not denied_merge:
            require(all(k in {'bounded','assessment-preparation'} for k in effects),'retained_handover_already_advanced')
        original_proof,prior_env,prior_payload,candidate,tests,prior_claim,targets=historical(
            root,store,prior['old_session'],new_key=(effect+':native' if denied_merge else new_key),_seen=(*_seen,old_session))
        require(prior==original_proof and env['initial_baseline_sha']==prior_env['initial_baseline_sha']
                and env['target_fingerprint']==prior_env['target_fingerprint']
                and env['coordination']==prior_env['coordination']
                and coding==prior_payload['coding']
                and {k:v for k,v in original.items() if k!='repository_path'}==
                    {k:v for k,v in prior_payload['worktree'].items() if k!='repository_path'}
                and claim['feature_branch']==prior_claim['feature_branch']
                and git(root,'rev-parse',claim['commit']+'^')==prior_claim['commit']
                and last.get('candidate_path')==candidate['worktree_path']
                and last.get('source_fingerprint')==prior['candidate_fingerprint']
                and last.get('test_evidence_ref')==prior['test_evidence_ref'],
                'retained_handover_lineage_mismatch')
        stage_material=None
        if denied_stage:
            from engine.stage_denial_recovery import stage_proof
            stage_material=stage_proof(root,store,env,active,effect,last,candidate,tests,effects,new_key)
        merge_material=None
        if denied_merge:
            from engine.merge_denial_recovery import material
            merge_material=material(root,store,env,active,effect,last,candidate,tests,effects)
        zero=zero_handover_accounting(store,key,effect,expiry,allow_unexpired=denied_stage or denied_merge)
        proof={**original_proof,'old_session':old_session,'old_execution_id':old.execution_id,
               'native_execution_id':native.execution_id,'old_claim_commit':claim['commit'],
               'accounting_digest':digest({'prior':original_proof['accounting_digest'],'zero_handover':zero}),
               'receipt_digest':digest({'prior':original_proof,'parent_envelope':env,
                                        'native_input':payload,'native_result':last,'claim':claim,
                                        **({'stage_denial':stage_material} if denied_stage else {}),
                                        **({'merge_denial':merge_material} if denied_merge else {})})}
        if denied_stage and not stage_review:
            require(isinstance(retired,dict) and retired.get('kind')=='pre_dispatch_stage_denial_zero_provider'
                    and retired.get('review_digest')==digest(proof) and retired.get('execution_id')==old.execution_id,
                    'retained_stage_denial_retirement_required')
        if denied_merge and not merge_review:
            require(isinstance(retired,dict) and retired.get('kind')=='premerge_denial_zero_provider'
                    and retired.get('review_digest')==digest(proof) and retired.get('execution_id')==old.execution_id,
                    'retained_merge_denial_retirement_required')
        return proof,env,payload,candidate,tests,claim,targets
    require(not denied_stage and not denied_merge,'retained_stage_denial_origin_required')
    from engine.external_change import is_external, compile_change, ZERO_BUDGET
    external=coding.get('deterministic_edit')
    adopted=is_external(external)
    if adopted:
        child=active['plan']['task_envelope']
        def external_only(e):
            return (all(e['limits'].get(k)==0 for k in ('max_provider_invocations','max_input_tokens',
                                                        'max_output_tokens','max_cost_microusd'))
                    and e['limits'].get('paid_api_fallback') is False
                    and all(not c['permission'].startswith('ai.')
                            and (c['scope'].get('tool_id')!='ai.execute_coding_task'
                                 or c['permission'] in {'filesystem.read','filesystem.write','filesystem.create'})
                            for c in e['capabilities']))
        require(last.get('ai_invocations')==0 and payload['max_ai_invocations']==0
                and coding['budget']==ZERO_BUDGET and external_only(env) and external_only(child)
                and external['baseline_commit']==env['initial_baseline_sha']
                and compile_change(root,external['baseline_commit'],external['origin_commit'],coding['edit_scope'])==external,
                'retained_external_origin_invalid')
    else:
        require(last.get('ai_invocations')==1,'retained_original_provider_receipt_required')
    w, candidate=completed(store,effect+':native:worktree','skill-delivery-prepare_worktree')
    i, impl=completed(store,effect+':native:implement','skill-development-implement')
    t, tests=completed(store,effect+':native:test','skill-testing-execute_retained')
    path=Path(candidate['worktree_path'])
    require(candidate['status'] in {'created','reused'} and w.task['input']==original
            and str(path)==original['target_path']==last['candidate_path']
            and path.resolve(strict=True)==path and path.is_relative_to(Path(env['worktree_root']))
            and candidate['baseline_sha']==original['baseline_sha']==env['initial_baseline_sha']
            and candidate['branch']==claim['feature_branch']
            and git(path,'branch','--show-current')==candidate['branch']
            and git(path,'rev-parse','--path-format=absolute','--git-common-dir')==candidate['repository_id']
            and git(root,'rev-parse','--path-format=absolute','--git-common-dir')==candidate['repository_id'],
            'retained_candidate_identity_invalid')
    # After the newly authorised commit, the same immutable source may have a
    # different HEAD, but only the registered new-session commit receipt permits it.
    head=git(path,'rev-parse','HEAD')
    if head!=candidate['baseline_sha']:
        require(new_key is not None,'retained_candidate_head_changed')
        _c, committed=completed(store,new_key+':commit','skill-development-commit_changeset')
        require(committed['commit_sha']==head and _c.task['input']['repository_path']==str(path),
                'retained_candidate_commit_unproven')
    require(i.task['input']['worktree_path']==str(path) and i.task['input']['task_id']==tid
            and i.task['input']['execution_id']==coding['execution_id']
            and i.task['input']['edit_scope']==coding['edit_scope']
            and impl['status']=='succeeded' and impl['task_id']==tid
            and impl['execution_id']==coding['execution_id'] and impl['ai_invocations']==(0 if adopted else 1),
            'retained_implementation_identity_invalid')
    files=impl['changed_files']; scope=set(coding['edit_scope'])
    require(files and len({item['path'] for item in files})==len(files)
            and {item['path'] for item in files}<=scope,'retained_implementation_scope_invalid')
    for item in files:
        file=path/item['path']
        require(file.resolve(strict=True)==file and file.is_file()
                and hashlib.sha256(file.read_bytes()).hexdigest()==item['sha256'],
                'retained_implementation_bytes_changed')
    if adopted:
        expected={c['path']:hashlib.sha256(c['content'].encode()).hexdigest() for c in external['changes']}
        require({f['path']:f['sha256'] for f in files}==expected,
                'retained_external_postimages_mismatch')
        # Match exact committed-Git source delta and reject additional untracked
        # source (generated evidence and private interpreter files are excluded).
        from engine.evidence import _excluded
        from pathlib import PurePosixPath
        tracked=set(git(path,'diff','--name-only',external['baseline_commit'],'--').splitlines())
        untracked={p for p in git(path,'ls-files','--others','--exclude-standard').splitlines()
                   if not _excluded(PurePosixPath(p))}
        require(tracked|untracked==set(expected),
                'retained_external_scope_changed')
    # The Noah evidence schema does not retain test_targets. Read them from
    # the original completed registered input, which is included in receipt_digest.
    targets=t.task['input'].get('test_targets')
    require(isinstance(targets,list) and bool(targets)
            and all(isinstance(item,str) and re.fullmatch(r'tests/[A-Za-z0-9_./-]+\.py',item)
                    and '..' not in Path(item).parts for item in targets)
            and len(set(targets))==len(targets),'retained_postcheck_targets_invalid')
    source=source_fingerprint(path); record=tests['evidence_record']; ref=tests['record_ref']
    evidence=path/ref
    require(t.task['input']['workspace_root']==str(path) and t.task['input']['task_id']==tid
            and tests['status']=='passed' and ref==last['test_evidence_ref']
            and evidence.resolve(strict=True)==evidence and evidence.is_relative_to(path)
            and json.loads(evidence.read_text())==record and record['actor']=='Noah'
            and source['digest']==last['source_fingerprint']
            and validate_candidate_test_run(path,root,tid,record,source=source)['status']=='eligible',
            'retained_noah_evidence_invalid')
    # A pre-quality origin must have no original quality/commit/merge effects.
    require(not any(k.split(':')[0] in
                    {'quality','stage','commit','integration-worktree','merge','postcheck','reconcile','metadata'}
                    for k in _quiescent_native_effects(store,key,effect)),
            'retained_origin_already_advanced')
    proof={'old_session':old_session,'old_execution_id':old.execution_id,
           'native_execution_id':native.execution_id,'worktree_execution_id':w.execution_id,
           'implementation_execution_id':i.execution_id,'test_execution_id':t.execution_id,
           'candidate_fingerprint':source['digest'],'test_evidence_ref':ref,
           'old_claim_commit':claim['commit'],
           'accounting_digest':(zero_handover_accounting(store,key,effect,expiry) if adopted else accounting(store,key,coding['execution_id'],expiry,allow_unexpired=rework_review)),
           'receipt_digest':digest({'worktree':w.task,'candidate':candidate,'implementation':impl,
                                    'implementation_input':i.task['input'],'test':tests,'test_input':t.task['input']})}
    return proof,env,payload,candidate,tests,claim,list(targets)


def recover(root, store, origin, worktree, coding, new_key):
    """Native runtime only: the frozen, fresh zero-provider envelope authorises adoption."""
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get()
    require(ctx is not None and new_key==ctx['effect']+':native'
            and ctx['state_store'] is store and not ctx['admission'](),
            'retained_native_authority_required')
    parent, child=ctx['parent'], ctx['task']
    require(parent.get('execution_plan_mode')!='owner_managed'
            and ctx['source_root']==worktree['repository_path'],
            'retained_frozen_plan_required')
    for envelope in (parent,child):
        require(all(envelope['limits'].get(k)==0 for k in
                    ('max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd'))
                and all(c['scope'].get('tool_id')!='ai.execute_coding_task' and not c['permission'].startswith('ai.')
                        for c in envelope['capabilities']),
                'retained_zero_provider_authority_required')
    proof,old,payload,candidate,tests,claim,targets=historical(root,store,origin['old_session'],new_key=new_key)
    require(origin==proof and ctx['task_id']==payload['worktree']['backlog_id']
            and parent['session_id']!=old['session_id']
            and parent['initial_baseline_sha']==old['initial_baseline_sha']
            and parent['target_fingerprint']==old['target_fingerprint']
            and parent['coordination']==old['coordination']
            and coding==payload['coding']
            and {k:v for k,v in worktree.items() if k!='repository_path'}==
                {k:v for k,v in payload['worktree'].items() if k!='repository_path'},
            'retained_reviewed_origin_mismatch')
    # The native parent has already recovered the new remote claim. Require a
    # direct CAS handover from this exact retained claim, never an unclaimed gap.
    current=store.get_execution_by_key('continuation:'+parent['session_id'])
    active=current.steps[0]['checkpoint']['active']; successor=active['remote_claim']
    require(successor['session_id']==parent['session_id'] and successor['task_id']==ctx['task_id']
            and successor['machine_id']==claim['machine_id']
            and successor['feature_branch']==claim['feature_branch']
            and git(root,'rev-parse',successor['commit']+'^')==claim['commit'],
            'retained_claim_transfer_not_proven')
    retained_commit={}
    old_run=store.get_execution_by_key('continuation:'+old['session_id']) if 'session_id' in old else None
    if old_run and old_run.steps[0]['checkpoint'].get('reason_code')=='merge_not_successful:'+ctx['task_id']:
        from engine.merge_denial_recovery import prior_material
        m=prior_material(root,store,old['session_id'])
        retained_commit={'retained_commit':m['commit']}
    return {'status':'candidate_tested','task_id':ctx['task_id'],**retained_commit,
            'preparation':{'candidate':candidate},
            'implementation':{'trace':{'ai_invocations':0}},
            'testing':{'output':tests,'test_targets':targets}}


def transferred_claim(root, coordination, task_id, session_id, origin, feature_branch):
    """Inspect an already-transferred claim; never acquire or replace a missing one."""
    from engine.task_claims import inspect_claim, remote_story_status
    machine=shared_state_root(root)/'machine-id'
    require(not machine.is_symlink() and not machine.stat().st_mode&0o077
            and machine.read_text().strip()==coordination['machine_id'],'retained_machine_identity_invalid')
    observed=inspect_claim(root,coordination['remote'],task_id)
    require(observed is not None and observed['session_id']==session_id
            and observed['task_id']==task_id and observed['machine_id']==coordination['machine_id']
            and observed['feature_branch']==feature_branch
            and git(root,'rev-parse',observed['commit']+'^')==origin['old_claim_commit'],
            'retained_claim_transfer_not_proven')
    if coordination.get('canonical_ref'):
        require(remote_story_status(root,coordination['remote'],coordination['canonical_ref'],task_id)
                in {'proposed','ready','active'},'retained_remote_story_not_eligible')
    return {'status':'acquired',**observed}


def preview(root, old_session, *, duration=10800, postmerge_successor=None):
    """Create a clean source at the old seed, preview fresh authority only."""
    from engine.session_prepare import validate_pending_input,write_preview
    from engine.operator_session import approval_preview,validate_envelope
    from engine.operation_authority import POLICY,operation_scope
    from engine.task_claims import inspect_claim
    from engine.planning import load_planning_baseline,evaluate_definition_of_ready
    root=Path(root).resolve(strict=True)
    controller=git(root,'rev-parse','HEAD')
    require(verify_checkout(root,controller) and 1<=duration<=172800,'retained_controller_or_duration_invalid')
    database=shared_state_database(root)
    require(database.is_file() and not database.is_symlink(),'retained_ledger_missing')
    store=ExecutionStateStore(database)
    if postmerge_successor is None:
        origin,old,payload,candidate,tests,claim,targets=historical(root,store,old_session)
    else:
        from engine.postmerge_recovery import derive
        origin,old,payload,candidate,tests,claim,targets=derive(root,store,old_session,postmerge_successor)
    tid=payload['worktree']['backlog_id']; coordination=old['coordination']
    observed=inspect_claim(root,coordination['remote'],tid)
    require(observed and all(observed.get(k)==claim[k] for k in ('commit','session_id','machine_id','feature_branch')),
            'retained_remote_claim_changed')
    sid='retained-'+uuid4().hex[:12]
    source=Path(payload['source_root']).parent/(sid+'-source')
    # Match the existing approved workspace layout, not a caller-provided path.
    require(source.is_relative_to(Path(old['workspace_root'])) and source.parent.is_dir() and source.parent.resolve()==source.parent and not source.exists(),
            'retained_source_path_invalid')
    git(root,'worktree','add','-b','rig/trial/'+sid,str(source),old['initial_baseline_sha'])
    require(verify_checkout(source,old['initial_baseline_sha'])
            and source_fingerprint(source)['digest']==old['target_fingerprint'],
            'retained_seed_source_changed')
    tree=Path(old['worktree_root']);integration=tree/(sid+'-integration')
    old_run=store.get_execution_by_key('continuation:'+old_session)
    committed=bool(old_run and old_run.steps and old_run.steps[0]['checkpoint'].get('reason_code')=='merge_not_successful:'+tid)
    if committed:
        from engine.merge_denial_recovery import prior_material
        merge_material=prior_material(root,store,old_session)
        # Keep the historical denied target immutable. A fresh isolated branch
        # starts at the identical reviewed target commit.
    require(not integration.exists(),'retained_integration_exists')
    milestone=payload['milestone_id']
    readiness=evaluate_definition_of_ready(load_planning_baseline(source),tid,source)
    require(readiness.dor_passed and readiness.status in {'proposed','ready'},'retained_story_not_ready')
    base={k:old[k] for k in ('workspace_id','target_fingerprint','initial_baseline_sha','workspace_root','worktree_root','stop_conditions')}
    import shutil
    interpreter=Path(payload['interpreter_provision']['approved_interpreter'])
    require(Path(sys.executable).absolute()==interpreter and hashlib.sha256((interpreter.parent.parent/'pyvenv.cfg').read_bytes()).hexdigest()==payload['interpreter_provision']['expected_config_sha256'],
            'retained_primary_interpreter_changed')
    base.update(controller_commit=controller,source_fingerprint=source_fingerprint(root)['digest'],
                expires_at=(datetime.now(timezone.utc)+timedelta(seconds=duration)).isoformat(),
                task_allowlist=[tid],milestone_allowlist=[milestone],operation_authority=POLICY,
                approved_executables=[str(interpreter.resolve()),str(Path(shutil.which('git')).resolve())],
                approval_mode='envelope',limits=dict(max_stories=1,max_duration_seconds=duration,
                max_provider_invocations=0,max_input_tokens=0,max_output_tokens=0,max_cost_microusd=0,
                paid_api_fallback=False,max_retries=0))
    parent={**base,'session_id':sid,'authority_role':'session','coordination':coordination,
            'execution_plans':{},'capabilities':[],
            'continue_independent_when_blocked':False}
    child={**base,'session_id':sid+'-0','authority_role':'task','capabilities':[]}
    def add(principal,wf,perm,scope,activation='session'):
        cap=dict(principal=principal,workflow=wf,permission=perm,scope=scope,effect='allow',
                 activation=activation,approval_ref=f'{sid}-cap-{len(parent["capabilities"])}')
        parent['capabilities'].append(cap)
        if activation=='task':
            child['capabilities'].append({**cap,'approval_ref':f'{sid}-0-cap-{len(child["capabilities"])}'})
    manifests={m['id']:m for p in root.glob('tools/*/manifests/*.json') for m in [json.loads(p.read_text())]}
    for principal,wf,tools in (
        ('delivery','improve_rig',('delivery.activate_story','delivery.refine_source','git.worktree','environment.provision_interpreter','delivery.reconcile_story')),
        ('development','improve_rig',('git.stage','git.commit','git.merge')),
        ('testing','improve_rig',('testing.run',)),
        ('quality','improve_rig',('quality.evaluate_rules','quality.prepare_review',)),
        ('operator_runtime','registered_workflow_runtime',('process.execute',))):
        for tool in tools:
            require(manifests[tool]['status']=='active','retained_tool_inactive:'+tool)
            if postmerge_successor is not None and tool in {'git.merge','delivery.activate_story','delivery.refine_source','quality.prepare_review'}:
                continue
            for perm in manifests[tool]['permissions']:
                if tool=='testing.run' and perm=='network.local':
                    from engine.test_network import profile
                    if profile(tid) is None:continue
                if postmerge_successor is not None and tool=='quality.evaluate_rules' and perm!='filesystem.read':
                    continue
                add(principal,wf,perm,operation_scope(parent,child,tid,tool,perm),'task')
    for perm in manifests['delivery.refine_source']['permissions']:
        add('delivery','david.refine_session',perm,operation_scope(parent,parent,tid,'delivery.refine_source',perm))
    for point in (source,integration):
        for perm in manifests['delivery.select_next']['permissions']:
            scope={'resource':'backlog' if perm=='backlog.read' else 'delivery','workspace_id':'rig-build','source_root':str(point)}
            if perm=='delivery.plan':scope['milestone_id']=milestone
            add('delivery','david.plan_next',perm,scope)
    for perm in ('process.execute','process.cancel','monitoring.read'):
        add('operator_runtime','registered_workflow_runtime',perm,{'resource':'continuation_session','workspace_id':'rig-build','session_id':sid,'source_root':str(source)})
    plan_path=shared_state_root(root)/'plans'/sid/(tid+'.json')
    add('operator_runtime','registered_workflow_runtime','approval.read',{'resource':'execution_plan','workspace_id':'rig-build','task_id':tid,'path':str(plan_path)})
    new=json.loads(json.dumps(payload));new.update(source_root=str(source),max_ai_invocations=0,retained_origin=origin,
        decisions_ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/{sid}-decisions.json')
    new['worktree']['repository_path']=str(source)
    new['integration'].update(repository_path=str(source),target_path=str(integration))
    if committed:
        new['integration']['workspace_type']='integration-'+sid
    if postmerge_successor is not None:
        new.pop('retained_origin',None)
        new['postmerge_origin']=origin
        new['integration']['workspace_type']='reconciliation-'+sid
    plan={'workflow_id':'engineering_story','input':new,'next_source_root':str(integration),
          'task_envelope':child,'provisioning_approval_ref':sid+'-0-install'}
    parent['execution_plans'][tid]={'path':str(plan_path),'sha256':hashlib.sha256((json.dumps(plan,indent=2)+'\n').encode()).hexdigest()}
    require(validate_pending_input(new,root,source,old['initial_baseline_sha']),'retained_input_contract_invalid')
    validate_envelope(parent,root);validate_envelope(child,root)
    bundle={'status':'postmerge_preview' if postmerge_successor is not None else 'retained_preview','parent':parent,'plans':{tid:plan},
            'provider_approval_previews':{},'parent_approval':approval_preview(parent,root),
            'child_approvals':{tid:approval_preview(child,root)},'approvals_issued':False}
    folder=write_preview(bundle,root)
    return {'status':'postmerge_continuation_preview_written' if postmerge_successor is not None else 'retained_continuation_preview_written','session_id':sid,'old_session':old_session,
            'origin':origin,'controller_commit':controller,'source':str(source),'candidate':candidate['worktree_path'],
            'preview_path':str(folder/'preview.json'),'parent_digest':bundle['parent_approval']['envelope_fingerprint'],
            'child_digest':bundle['child_approvals'][tid]['envelope_fingerprint'],'expires_at':parent['expires_at'],
            'postcheck_targets':targets,'committed_candidate_preserved':committed,'provider_budget':parent['limits'],'approvals_issued':False,'claim_transferred':False,'provider_invocations':0}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--old-session',required=True);p.add_argument('--duration',type=int,default=10800)
    args=p.parse_args()
    try:
        print(json.dumps(preview(Path(__file__).resolve().parents[1],args.old_session,duration=args.duration),indent=2))
    except (ValueError,OSError,KeyError,TypeError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as exc:
        print(json.dumps({'status':'blocked','reason':str(exc) if isinstance(exc,ValueError) else type(exc).__name__},indent=2))
        sys.exit(2)
