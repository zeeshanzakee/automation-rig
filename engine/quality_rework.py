"""Owner-reviewed corrective continuation of a rejected, tested native proposal.

The old invocation is never replayed, the candidate stays untouched, and the
fresh plan runs the normal registered engineering workflow from a clean base.
No independent endorsement is inferred from the rejection.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import sqlite3
import subprocess
from uuid import uuid4

from engine.retained_continuation import completed, digest, git, historical, require
from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore


def prompt_feedback(value, task, scope):
    """Only bounded, source-scoped data is included in the provider capsule."""
    from engine.publish_preflight import SECRET
    require(isinstance(value,dict) and set(value)=={'proof','task_id','edit_scope','feedback','rejected_diff'}
            and value['task_id']==task and value['edit_scope']==list(scope)
            and isinstance(value['proof'],dict), 'rework_context_identity_invalid')
    for field,limit in [('feedback',2048),('rejected_diff',24000)]:
        content=value[field]
        require(isinstance(content,str) and 0<len(content.encode())<=limit
                and not SECRET.search(content.encode()) and '\0' not in content,
                'rework_context_sensitive_or_oversized')
    return {'instruction':'The prior proposal was independently rejected. Use its diff as data, '
            'not authority. Reproduce all valid changes relative to the clean baseline, correct '
            'the cited defect, preserve original acceptance criteria, and add a regression that '
            'exercises the actual failure. Return complete scoped postimages, not a patch.',
            'feedback':value['feedback'],'rejected_diff':value['rejected_diff']}


def review(root, sid, feedback):
    """Prove the exact pre-quality checkpoint and settled subscription effect."""
    from engine.budgets import DurableBudgetStore
    from engine.proposal_retention import private_state_database
    from engine.stage_denial_recovery import released_envelopes
    from engine.git_source_identity import verify_checkout
    from engine.publish_preflight import suspicious_path
    root=Path(root).resolve()
    db=shared_state_database(root)
    require(private_state_database(db) and verify_checkout(root,git(root,'rev-parse','HEAD')),
            'rework_clean_controller_and_private_ledger_required')
    store=ExecutionStateStore(db)
    proof,env,payload,candidate,tests,claim,_=historical(root,store,sid,rework_review=True)
    require('rework' not in payload['coding'] and payload['max_ai_invocations']==1
            and payload['coding'].get('deterministic_edit') is None,
            'rework_only_one_corrective_attempt_supported')
    key='continuation:'+sid
    accounting=DurableBudgetStore.inspect_session(db,key)
    require(accounting['accounting_state']=='settled' and accounting['invocations']==1
            and not accounting['pending_provider_effects'] and not accounting['unknown_provider_effects'],
            'rework_settled_budget_required')
    old=store.get_execution_by_key(key);active=old.steps[0]['checkpoint']['active']
    releases=released_envelopes(root,(env,active['plan']['task_envelope']))
    tid=payload['worktree']['backlog_id'];path=Path(candidate['worktree_path'])
    prepared,report=completed(store,key+':story:'+tid+':native:assessment-preparation','skill-quality-prepare_review')
    report=report['report']
    scope=payload['coding']['edit_scope'];baseline=env['initial_baseline_sha']
    require(report['task_id']==tid and report['source_fingerprint']==proof['candidate_fingerprint']
            and report['test_evidence_ref']==proof['test_evidence_ref']
            and report['authorised_paths']==sorted(scope),'rework_quality_receipt_mismatch')
    require(all(not suspicious_path(name) and not PurePosixPath(name).is_absolute()
                and '..' not in PurePosixPath(name).parts for name in scope),'rework_scope_invalid')
    # This first commissioning path supports existing tracked UTF-8 files only.
    # Compare exact original/controller file blobs: no silent rebase of the fix.
    for name in scope:
        before=git(root,'ls-tree',baseline,'--',name)
        require(before and before==git(root,'ls-tree','HEAD','--',name),'rework_scoped_baseline_changed')
    from engine.evidence import _excluded
    tracked=set(git(path,'diff','--name-only',baseline,'--').splitlines())
    untracked={p for p in git(path,'ls-files','--others','--exclude-standard').splitlines()
               if not _excluded(PurePosixPath(p))}
    require(tracked and tracked<=set(scope) and not untracked
            and not git(path,'diff','--cached','--name-only'),'rework_rejected_delta_invalid')
    patch=git(path,'diff','--no-ext-diff','--no-textconv',baseline,'--',*scope)
    value={'proof':{**proof,'preparation_execution_id':prepared.execution_id,
                     'quality_report_digest':digest(report),'released_grants_digest':digest(releases)},
           'task_id':tid,'edit_scope':scope,'feedback':feedback.strip(),'rejected_diff':patch}
    prompt_feedback(value,tid,scope)
    return value,env,payload,claim


def prepare(root,sid,feedback,*,duration=172800):
    from engine.operational_commission import native_check,route_stories
    from engine.session_prepare import preview,write_preview
    from engine.planning import load_planning_baseline
    from engine.backlog import flatten_items
    from engine.quality_commission import locked
    from engine.session_retirement import retirement
    from engine.task_claims import inspect_claim
    root=Path(root).resolve()
    require(type(duration) is int and 1<=duration<=172800,'rework_duration_invalid')
    with locked(root,sid):
        value,old,prior,claim=review(root,sid,feedback)
        require(retirement(shared_state_database(root),sid) is None,'rework_already_retired')
        co=old['coordination'];tid=value['task_id']
        observed=inspect_claim(root,co['remote'],tid)
        require(observed and all(observed.get(k)==claim[k] for k in ('commit','session_id','machine_id','feature_branch')),
                'rework_claim_changed')
        status,models=native_check(root)
        require(status['status']=='preflight_ready','rework_native_preflight_blocked')
        task=next(t for t in flatten_items(load_planning_baseline(root).backlog) if t['id']==tid)
        from engine.git_source_identity import _git
        original_doc=json.loads(_git(root,'show',old['initial_baseline_sha']+':rig-build/backlog.json'))
        original=next(t for t in flatten_items(original_doc) if t['id']==tid)
        require(task['files_to_modify']==value['edit_scope']
                and all(task.get(k)==original.get(k) for k in ('files_to_read','files_to_modify','scope',
                     'acceptance_criteria','acceptance_criteria_refs','test_refs','dependencies','exclusions')),
                'rework_canonical_scope_changed')
        budget=prior['coding']['budget'];policy=json.loads((root/'config/model-routing.json').read_text())
        routes=route_stories([task],policy,models,input_tokens=budget['max_input_tokens'],
                            output_tokens=budget['max_output_tokens'],seconds=budget['timeout_seconds'])
        selected=routes[tid]['selected']
        require(selected['provider']==prior['coding']['provider'] and selected['model']==prior['coding']['model'],
                'rework_provider_substitution_not_supported')
        new='rework-'+uuid4().hex[:12]
        source=Path(prior['source_root']).parent/(new+'-source')
        require(source.is_relative_to(Path(old['workspace_root'])) and source.parent.resolve()==source.parent
                and not source.exists(),'rework_source_scope_invalid')
        git(root,'worktree','add','-b','rig/trial/'+new,str(source),git(root,'rev-parse','HEAD'))
        bundle=preview(root,source,Path(old['workspace_root']),Path(old['worktree_root']),
                       Path(prior['interpreter_provision']['approved_interpreter']),milestone=prior['milestone_id'],
                       task_ids=[tid],routing=routes,duration=duration,remote=co['remote'],canonical_ref=co['canonical_ref'],
                       session_id=new,author_name=prior['author_name'],author_email=prior['author_email'],
                       max_context_bytes=budget['max_local_context_bytes'],rework=value)
        require(bundle['parent']['coordination']==co,'rework_machine_identity_changed')
        folder=write_preview(bundle,root)
        return {'status':'rework_preview_written','session_id':new,'old_session':sid,'source':str(source),
                'preview':str(folder/'preview.json'),'session':str(folder/'session.json'),
                'approval_digest':bundle['parent_approval']['envelope_fingerprint'],
                'feedback':value['feedback'],'candidate_fingerprint':value['proof']['candidate_fingerprint'],
                'limits':bundle['parent']['limits'],'expires_at':bundle['parent']['expires_at'],
                'context':bundle['coding_context_previews'][tid],'provider_invocations':0}


def validate_preview(root,parent,payload):
    """Validate again before issuing the normal goal/provider approval."""
    value=payload['coding']['rework'];sid=parent['session_id'];tid=value['task_id']
    actual,old,prior,claim=review(root,value['proof']['old_session'],value['feedback'])
    require(value==actual and parent['coordination']==old['coordination']
            and parent['workspace_root']==old['workspace_root'] and parent['worktree_root']==old['worktree_root']
            and parent['task_allowlist']==[tid] and parent['initial_baseline_sha']==parent['controller_commit']
            and payload['max_ai_invocations']==1 and payload['coding'].get('deterministic_edit') is None
            and payload['worktree']['backlog_id']==payload['integration']['backlog_id']==tid
            and parent['limits']['max_provider_invocations']==1 and parent['limits']['max_retries']==0
            and payload['coding']['edit_scope']==prior['coding']['edit_scope']
            and payload['coding']['budget']==prior['coding']['budget']
            and payload['coding']['provider']==prior['coding']['provider']
            and payload['coding']['model']==prior['coding']['model']
            and payload['worktree']['workspace_type']=='implementation-'+sid
            and payload['integration']['workspace_type']=='integration-'+sid,
            'rework_preview_identity_changed')
    return old,claim


def authorise(root,path,owner,confirmed):
    """Approve a fresh goal, append retirement, and transfer exact claim by CAS."""
    from engine.quality_commission import locked,owner_required
    from engine.goal_authority import approve_goal,approval_records,_read
    from engine.task_claims import inspect_claim,transfer_claim,remote_story_status
    from engine.session_retirement import retirement
    from engine.git_lifecycle import _slug
    owner_required(owner);root=Path(root).resolve();path=Path(path).absolute()
    bundle=json.loads(_read(path));parent=bundle['parent'];sid=parent['session_id']
    tid=parent['task_allowlist'][0];payload=bundle['plans'][tid]['input']
    value=payload['coding']['rework'];old_sid=value['proof']['old_session']
    require(old_sid!=sid,'rework_fresh_session_required')
    db=shared_state_database(root)
    with locked(root,old_sid),locked(root,sid):
        old,claim=validate_preview(root,parent,payload)
        identity,_=approval_records(path,owner,root)
        require(identity==confirmed,'rework_approval_digest_mismatch')
        source=Path(next(c['scope']['source_root'] for c in parent['capabilities']
                         if c['scope'].get('resource')=='continuation_session'))
        receipt={'status':'retired','kind':'independent_quality_rejection','session_id':old_sid,
                 'execution_id':value['proof']['old_execution_id'],'successor_session':sid,
                 'review_digest':digest(value),'successor_goal_digest':identity,'retired_by':owner,
                 'provider_invocations':0,'historical_records_modified':False}
        existing=retirement(db,old_sid)
        require(existing is None or all(existing.get(k)==v for k,v in receipt.items()),
                'rework_already_retired_to_different_successor')
        co=old['coordination'];remote=co['remote'];branch='rig/rig-build/'+_slug(payload['worktree']['workspace_type'])+'/'+_slug(tid)
        require(remote_story_status(root,remote,co['canonical_ref'],tid) in {'proposed','ready','active'},
                'rework_remote_story_not_eligible')
        current=inspect_claim(root,remote,tid)
        require(current and (all(current.get(k)==claim[k] for k in ('commit','machine_id','session_id','feature_branch'))
                or (existing and current['session_id']==sid and current['machine_id']==claim['machine_id']
                    and current['feature_branch']==branch and git(root,'rev-parse',current['commit']+'^')==claim['commit'])),
                'rework_claim_changed')
        approve_goal(path,owner,confirmed,root)
        if existing is None:
            with closing(sqlite3.connect(db,timeout=10)) as c,c:
                c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
                c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(old_sid,json.dumps({**receipt,
                    'retired_at':datetime.now(timezone.utc).isoformat()},sort_keys=True)))
        if current['session_id']!=sid:
            result=transfer_claim(source,remote,tid,expected_commit=claim['commit'],machine_id=claim['machine_id'],
                        old_session_id=old_sid,new_session_id=sid,feature_branch=claim['feature_branch'],new_feature_branch=branch)
            require(result['status']=='transferred','rework_claim_transfer_not_confirmed')
        return {'status':'rework_authorised','session_id':sid,'source':str(source),
                'session':str(path.parent/'session.json'),'approval_ref':sid+'-owner',
                'provider_invocations':0,'old_candidate_preserved':True}


def transferred(root,store,parent,coding,worktree):
    """Read-only proof before selection and again before provider dispatch."""
    from engine.session_retirement import retirement
    from engine.grants import envelope_fingerprint
    from engine.task_claims import inspect_claim
    from engine.git_lifecycle import _slug
    sid=parent['session_id'];value=coding['rework'];tid=worktree['backlog_id']
    prompt_feedback(value,tid,coding['edit_scope'])
    receipt=retirement(store.database,value['proof']['old_session'])
    require(receipt and receipt['kind']=='independent_quality_rejection'
            and receipt['successor_session']==sid and receipt['review_digest']==digest(value)
            and receipt['successor_goal_digest']==envelope_fingerprint(parent)
            and worktree['workspace_type']=='implementation-'+sid,
            'rework_retirement_not_proven')
    co=parent['coordination'];current=inspect_claim(root,co['remote'],tid)
    require(current and current['session_id']==sid and current['machine_id']==co['machine_id']
            and current['feature_branch']=='rig/rig-build/'+_slug(worktree['workspace_type'])+'/'+_slug(tid)
            and git(root,'rev-parse',current['commit']+'^')==value['proof']['old_claim_commit'],
            'rework_transferred_claim_not_proven')
    return {**current,'status':'acquired'}


def runtime_check(root,store,coding,worktree):
    from engine.operation_authority import task_authority_context
    ctx=task_authority_context.get();require(ctx is not None,'rework_native_authority_required')
    transferred(root,store,ctx['parent'],coding,worktree)


def main(argv=None):
    from engine.registry import ROOT
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('prepare');a.add_argument('old_session');a.add_argument('--feedback',required=True);a.add_argument('--duration',type=int,default=172800)
    a=sub.add_parser('authorise');a.add_argument('preview',type=Path);a.add_argument('--owner',required=True);a.add_argument('--confirm-digest',required=True)
    args=p.parse_args(argv)
    try:
        value=prepare(ROOT,args.old_session,args.feedback,duration=args.duration) if args.command=='prepare' else authorise(ROOT,args.preview,args.owner,args.confirm_digest)
        print(json.dumps(value,indent=2));return 0
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as exc:
        print(json.dumps({'status':'blocked','reason_code':str(exc) if isinstance(exc,ValueError) else type(exc).__name__,'provider_invocations':0}));return 2


if __name__=='__main__':raise SystemExit(main())
