"""Recover a settled corrective proposal without another provider invocation.

An owner-approved successor has a separate exact zero-provider plan. Both
historical candidates, usage settlements and claim commits remain unchanged.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
from uuid import uuid4

from engine.retained_proposal_recovery import derive, digest, git, materialise, require, git_effect
from engine.runtime_paths import shared_state_database


def prove_rework_origin(root,db,old,active,env,payload,claim):
    """Early review is limited to an authorised, quiescent corrective attempt."""
    from engine.session_retirement import retirement
    from engine.grants import envelope_fingerprint
    from engine.stage_denial_recovery import released_envelopes
    from engine.quality_rework import prompt_feedback
    from engine.retained_continuation import digest as original_digest
    from engine.git_lifecycle import _slug
    coding=payload['coding'];value=coding.get('rework');sid=env['session_id'];tid=active['task_id']
    require(isinstance(value,dict) and 'rework_recovery' not in coding,'corrective_origin_required')
    prompt_feedback(value,tid,coding['edit_scope'])
    rejection=retirement(db,value['proof']['old_session'])
    require(rejection and rejection.get('kind')=='independent_quality_rejection'
            and rejection.get('successor_session')==sid
            and rejection.get('review_digest')==original_digest(value)
            and rejection.get('successor_goal_digest')==envelope_fingerprint(env)
            and payload['worktree']['workspace_type']=='implementation-'+sid
            and payload['integration']['workspace_type']=='integration-'+sid
            and claim['feature_branch']=='rig/rig-build/implementation-'+_slug(sid)+'/'+_slug(tid)
            and git(root,'rev-parse',claim['commit']+'^')==value['proof']['old_claim_commit'],
            'corrective_authority_lineage_unverified')
    # Release receipts and quiescence are required even when the session expired.
    released_envelopes(root,(env,active['plan']['task_envelope']))
    require(not old.task.get('cancel_requested'),'corrective_cancel_requested')
    key='continuation:'+sid+':'
    native=key+'story:'+tid+':native:'
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        rows=c.execute('SELECT idempotency_key,status,current_step FROM executions WHERE substr(idempotency_key,1,?)=?',
                       (len(key),key)).fetchall()
    require(all(row[2] is None and (row[1] in {'completed','interrupted','pending'}
                or (row[1]=='reconciliation_required' and row[0]==native+'implement'))
                for row in rows),'corrective_effects_not_quiescent')
    require(not any(row[0].startswith(native) and row[0][len(native):].split(':')[0] in
                {'test','assessment-preparation','quality','stage','commit','integration-worktree','merge','postcheck','reconcile','metadata'}
                for row in rows),'corrective_execution_already_advanced')


def prepare(root,sid,*,duration=172800):
    from engine.quality_commission import locked
    from engine.task_claims import inspect_claim
    from engine.session_prepare import preview,write_preview
    from engine.session_retirement import retirement
    root=Path(root).resolve(strict=True);db=shared_state_database(root)
    require(type(duration) is int and 1<=duration<=172800,'corrective_recovery_duration_invalid')
    with locked(root,sid):
        proof,changes,old,payload,review=derive(root,sid,rework_review=True)
        require(retirement(db,sid) is None,'corrective_recovery_already_retired')
        claim=proof['old_claim'];tid=proof['task_id'];co=old['coordination']
        observed=inspect_claim(root,co['remote'],tid)
        require(observed and all(observed.get(k)==v for k,v in claim.items()),'corrective_recovery_claim_changed')
        new='recovered-'+uuid4().hex[:12]
        source=Path(payload['source_root']).parent/(new+'-source')
        require(source.is_relative_to(Path(old['workspace_root'])) and source.parent.resolve()==source.parent
                and not source.exists(),'corrective_recovery_source_invalid')
        base=proof['controller_commit']
        commit=materialise(root,base,changes,proof,(payload['author_name'],payload['author_email']))
        ref='refs/heads/rig/recovered-proposal/'+new
        git_effect(root,'update-ref',ref,commit,'0'*len(commit))
        git(root,'worktree','add','-b','rig/trial/'+new,str(source),base)
        bundle=preview(root,source,Path(old['workspace_root']),Path(old['worktree_root']),
                       Path(payload['interpreter_provision']['approved_interpreter']),milestone=payload['milestone_id'],
                       task_ids=[tid],routing={},duration=duration,remote=co['remote'],canonical_ref=co['canonical_ref'],
                       session_id=new,author_name=payload['author_name'],author_email=payload['author_email'],
                       max_context_bytes=40000,external_commit=commit,rework_recovery=proof)
        require(bundle['parent']['coordination']==co and bundle['parent']['limits']['max_provider_invocations']==0
                and not bundle['provider_approval_previews'],'corrective_recovery_zero_provider_required')
        folder=write_preview(bundle,root)
        return {'status':'corrective_recovery_preview_written','session_id':new,'old_session':sid,'source':str(source),
                'preview':str(folder/'preview.json'),'session':str(folder/'session.json'),
                'approval_digest':bundle['parent_approval']['envelope_fingerprint'],
                'recovered_commit':commit,'review_digest':digest(proof),'changed_files':proof['changes'],
                'actual_reported':proof['actual_reported'],'limits':bundle['parent']['limits'],
                'expires_at':bundle['parent']['expires_at'],'provider_invocations':0,'claim_mutation':False}


def validate_preview(root,parent,payload):
    """Reconstruct authoritative proposal under current source; bind full bytes."""
    from engine.external_change import ZERO_BUDGET,is_external
    coding=payload['coding'];proof=coding['rework_recovery'];sid=parent['session_id'];tid=proof['task_id']
    actual,changes,old,prior,review=derive(root,proof['old_session'],rework_review=True)
    external=coding.get('deterministic_edit')
    require(proof==actual and sid!=proof['old_session'] and 'rework' not in coding
            and parent['coordination']==old['coordination'] and parent['task_allowlist']==[tid]
            and parent['workspace_root']==old['workspace_root'] and parent['worktree_root']==old['worktree_root']
            and parent['initial_baseline_sha']==parent['controller_commit']==proof['controller_commit']
            and parent['limits']['max_provider_invocations']==0 and payload['max_ai_invocations']==0
            and coding['budget']==ZERO_BUDGET and is_external(external)
            and external['baseline_commit']==proof['controller_commit'] and external['changes']==changes
            and git(root,'rev-parse',external['origin_commit']+'^')==proof['controller_commit']
            and coding['edit_scope']==[c['path'] for c in changes]
            and payload['worktree']['workspace_type']=='implementation-'+sid
            and payload['integration']['workspace_type']=='integration-'+sid
            and payload['worktree']['backlog_id']==payload['integration']['backlog_id']==tid,
            'corrective_recovery_preview_changed')
    return old,review


def authorise(root,path,owner,confirmed):
    from engine.quality_commission import locked,owner_required
    from engine.goal_authority import approve_goal,approval_records,_read
    from engine.task_claims import inspect_claim,transfer_claim,remote_story_status
    from engine.session_retirement import retirement
    from engine.git_lifecycle import _slug
    root=Path(root).resolve(strict=True);path=Path(path).absolute();owner_required(owner)
    bundle=json.loads(_read(path));parent=bundle['parent'];sid=parent['session_id']
    tid=parent['task_allowlist'][0];payload=bundle['plans'][tid]['input']
    proof=payload['coding']['rework_recovery'];old_sid=proof['old_session'];claim=proof['old_claim']
    require(old_sid!=sid,'corrective_recovery_fresh_session_required')
    db=shared_state_database(root)
    with locked(root,old_sid),locked(root,sid):
        old,review=validate_preview(root,parent,payload)
        identity,_=approval_records(path,owner,root)
        require(identity==confirmed,'corrective_recovery_digest_mismatch')
        source=Path(next(c['scope']['source_root'] for c in parent['capabilities']
                         if c['scope'].get('resource')=='continuation_session'))
        receipt={'kind':'corrective_known_overrun_recovery','session_id':old_sid,
                 'execution_id':proof['old_execution'],'successor_session':sid,
                 'review_digest':digest(proof),'successor_goal_digest':identity,'retired_by':owner,
                 'provider_invocations':0,'historical_records_modified':False,'status':'retired'}
        existing=retirement(db,old_sid)
        require(existing is None or all(existing.get(k)==v for k,v in receipt.items()),
                'corrective_recovery_already_retired_to_different_successor')
        co=old['coordination'];remote=co['remote'];branch='rig/rig-build/implementation-'+_slug(sid)+'/'+_slug(tid)
        require(remote_story_status(root,remote,co['canonical_ref'],tid) in {'proposed','ready','active'},
                'corrective_recovery_story_not_eligible')
        current=inspect_claim(root,remote,tid)
        require(current and (all(current.get(k)==v for k,v in claim.items())
                or (existing and current['session_id']==sid and current['machine_id']==claim['machine_id']
                    and current['feature_branch']==branch and git(root,'rev-parse',current['commit']+'^')==claim['commit'])),
                'corrective_recovery_claim_changed')
        approve_goal(path,owner,confirmed,root)
        if existing is None:
            with closing(sqlite3.connect(db,timeout=10)) as c,c:
                c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
                c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(old_sid,json.dumps({**review,**receipt,
                     'retired_at':datetime.now(timezone.utc).isoformat()},sort_keys=True)))
        if current['session_id']!=sid:
            result=transfer_claim(source,remote,tid,expected_commit=claim['commit'],machine_id=claim['machine_id'],
                       old_session_id=old_sid,new_session_id=sid,feature_branch=claim['feature_branch'],new_feature_branch=branch)
            require(result['status']=='transferred','corrective_recovery_claim_transfer_unconfirmed')
        return {'status':'corrective_recovery_authorised','session_id':sid,'source':str(source),
                'session':str(path.parent/'session.json'),'approval_ref':sid+'-owner',
                'provider_invocations':0,'old_candidates_preserved':True}


def transferred(root,store,parent,coding,worktree):
    from engine.session_retirement import retirement
    from engine.grants import envelope_fingerprint
    from engine.task_claims import inspect_claim
    from engine.git_lifecycle import _slug
    from engine.external_change import ZERO_BUDGET,is_external
    sid=parent['session_id'];proof=coding['rework_recovery'];tid=worktree['backlog_id']
    receipt=retirement(store.database,proof['old_session'])
    require(receipt and receipt['kind']=='corrective_known_overrun_recovery'
            and receipt['successor_session']==sid and receipt['review_digest']==digest(proof)
            and receipt['successor_goal_digest']==envelope_fingerprint(parent)
            and parent['limits']['max_provider_invocations']==0 and coding['budget']==ZERO_BUDGET
            and is_external(coding['deterministic_edit']) and proof['task_id']==tid
            and worktree['workspace_type']=='implementation-'+sid,
            'corrective_recovery_retirement_not_proven')
    current=inspect_claim(root,parent['coordination']['remote'],tid)
    require(current and current['session_id']==sid and current['machine_id']==parent['coordination']['machine_id']
            and current['feature_branch']=='rig/rig-build/implementation-'+_slug(sid)+'/'+_slug(tid)
            and current['base_commit']==parent['initial_baseline_sha']
            and git(root,'rev-parse',current['commit']+'^')==proof['old_claim']['commit'],
            'corrective_recovery_transfer_not_proven')
    return {**current,'status':'acquired'}


def runtime_check(root,store,coding,worktree):
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get()
    require(ctx is not None,'corrective_recovery_native_authority_required')
    transferred(root,store,ctx['parent'],coding,worktree)


def main(argv=None):
    from engine.registry import ROOT
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('prepare');a.add_argument('old_session');a.add_argument('--duration',type=int,default=172800)
    a=sub.add_parser('authorise');a.add_argument('preview',type=Path);a.add_argument('--owner',required=True);a.add_argument('--confirm-digest',required=True)
    args=p.parse_args(argv)
    try:
        value=prepare(ROOT,args.old_session,duration=args.duration) if args.command=='prepare' else authorise(ROOT,args.preview,args.owner,args.confirm_digest)
        print(json.dumps(value,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as exc:
        print(json.dumps({'status':'blocked','reason_code':str(exc) if isinstance(exc,ValueError) else type(exc).__name__,'provider_invocations':0}));return 2


if __name__=='__main__':raise SystemExit(main())
