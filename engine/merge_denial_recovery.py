"""Recover a denied zero-provider pre-merge boundary without replaying a commit.

Only a proved no-effect merge is eligible. Prior scope-bound human decisions
may be explicitly renewed by the same owner; no new quality judgment is made.
"""
from pathlib import Path
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from engine.retained_continuation import require, digest, git, completed
from engine.git_source_identity import verify_checkout
from engine.evidence import source_fingerprint
from engine.approvals import ApprovalStore
from engine.stage_denial_recovery import released_envelopes
from tools.quality.evaluate_rules import assessment_fingerprint


def material(root, store, env, active, effect, last, candidate, tests, effects):
    tid=active['task_id']; payload=active['resolved_input']; path=Path(candidate['worktree_path'])
    native=effect+':native'
    qkeys=[k for k in effects if k.startswith('quality:')]
    require(len(qkeys)==1 and set(effects)<=set(qkeys)|{'bounded','assessment-preparation','stage','commit',
            'integration-worktree','integration-interpreter','merge'},'merge_recovery_unexpected_effect')
    qrec,qout=completed(store,native+':'+qkeys[0],'skill-quality-evaluate_gate')
    q=qrec.task['input']['request']; fp=last['source_fingerprint']
    require(qout['status']=='passed' and qout['evaluation']['status']=='passed'
            and q['source_root']==str(path) and q['task_id']==tid
            and q['source_fingerprint']==q['current_source_fingerprint']==fp
            and any(c['category']=='tests' and c['mandatory'] and c['evidence_ref']==tests['record_ref']
                    for c in q['checks']), 'merge_recovery_quality_invalid')
    stage_rec,stage=completed(store,native+':stage','skill-development-prepare_changeset')
    commit_rec,commit=completed(store,native+':commit','skill-development-commit_changeset')
    dest_rec,dest=completed(store,native+':integration-worktree','skill-delivery-prepare_worktree')
    source=commit['commit_sha']; target=dest['baseline_sha']; destination=Path(dest['worktree_path'])
    require(stage['status']=='staged' and commit['status']=='committed'
            and stage['staged_tree']==commit['staged_tree']
            and git(path,'rev-parse','HEAD^{tree}')==commit['staged_tree']
            and set(commit['staged_paths'])==set(stage['staged_paths'])
            and set(commit['staged_paths'])<=set(payload['coding']['edit_scope'])
            and git(path,'rev-list','--parents','-n','1','HEAD').split()==[source,target]
            and set(git(path,'diff','--name-only',target,source).splitlines())==set(commit['staged_paths'])
            and not git(path,'diff','--cached','--name-only')
            and verify_checkout(path,source) and source_fingerprint(path)['digest']==fp
            and destination==Path(payload['integration']['target_path'])
            and destination.resolve(strict=True)==destination
            and verify_checkout(destination,target) and not git(destination,'ls-files','--unmerged')
            and not (Path(git(destination,'rev-parse','--path-format=absolute','--git-path','MERGE_HEAD'))).exists()
            and git(destination,'branch','--show-current')==dest['branch']
            and git(destination,'rev-parse','--path-format=absolute','--git-common-dir')==candidate['repository_id']==dest['repository_id']
            and source==last['source_sha'] and target==last['target_sha']==candidate['baseline_sha']
            and str(destination)==last['integration_path'],'merge_recovery_git_identity_invalid')
    merge=store.get_execution_by_key(native+':merge')
    require(merge is not None and merge.status=='reconciliation_required' and merge.current_step is None
            and merge.task['workflow']['id']=='skill-development-integrate_candidate'
            and len(merge.steps)==1 and last['detail']['execution_id']==merge.execution_id,'merge_recovery_receipt_invalid')
    outcome=merge.steps[0]['checkpoint']['last_outcome']; evidence=outcome['evidence']
    result=last['detail']['output']['integrate_candidate']
    require(outcome['status']=='denied' and evidence['binding']=='tools.git.merge:run'
            and evidence['output_sha256']==hashlib.sha256(json.dumps(result,sort_keys=True,separators=(',',':'),
                    ensure_ascii=False,allow_nan=False).encode()).hexdigest()
            and outcome['error']['code']=='tool_business_outcome_unsuccessful'
            and all(c['decision']=='allow' for c in evidence['permission_decisions'])
            and {c['permission'] for c in evidence['permission_decisions']}==
                {'git.merge','git.read','process.execute','approval.read','evidence.read','filesystem.read'}
            and result['reason_code'] in {'candidate_merge_scope_invalid','gate_evidence_invalid'}
            and result['status']=='denied','merge_recovery_not_known_denial')
    inp=merge.task['input']; gate=inp['gate_evidence']; workspace=Path(env['workspace_root'])
    require(inp['source_sha']==source and inp['expected_target_sha']==target
            and inp['target_path']==str(destination) and inp['expected_repository_id']==candidate['repository_id']
            and gate['source_root']==str(path) and gate['test_evidence_ref']==tests['record_ref']
            and gate['task_id']==tid,'merge_recovery_input_invalid')
    from engine.quality_commission import safe_file
    artifact=safe_file(workspace,gate['evidence_ref']); gate_doc=json.loads(artifact.read_bytes()); mq=gate_doc['quality_request']
    identity={'task_id':tid,'source_sha':source,'target_sha':target}
    require(all(gate_doc[k]==v for k,v in {**identity,'status':'passed','agent_id':'quality',
            'skill_id':'quality.evaluate_gate'}.items()) and
            {k:v for k,v in mq.items() if k not in {'checks','assessment_approval_ref'}}==
            {k:v for k,v in q.items() if k not in {'checks','assessment_approval_ref'}}
            and mq['checks'][:-1]==q['checks'] and mq['checks'][-1]['check_id']=='merge_identity'
            and mq['checks'][-1]['summary']==json.dumps(identity,sort_keys=True)
            and mq['checks'][-1]['category']=='other' and mq['checks'][-1]['source_fingerprint']==fp
            and mq['checks'][-1]['mandatory'] is True and mq['checks'][-1]['status']=='passed',
            'merge_recovery_gate_identity_invalid')
    store_approvals=ApprovalStore(Path(store.database).parent/'approvals.db',read_only=True)
    approvals=[]
    for request in (q,mq):
        artifacts={c['evidence_ref']:safe_file(path,c['evidence_ref']).read_bytes() for c in request['checks']}
        a=store_approvals.lookup(request['assessment_approval_ref'])
        require(a is not None and a['approval_kind']=='workflow_continuation' and a['action']=='quality.assess'
                and a['principal']=='quality' and a['resource']=={'resource':'quality_assessment','task_id':tid}
                and a['source_fingerprint']==a['target_fingerprint']==fp
                and a['fingerprint']==assessment_fingerprint(request,artifacts),
                'merge_recovery_approval_invalid')
        approvals.append(dict(a))
    require(approvals[0]['approved_by']==approvals[1]['approved_by'],'merge_recovery_owner_mismatch')
    releases=released_envelopes(root,(env,active['plan']['task_envelope']))
    return {'quality_request':q,'merge_gate':gate_doc,'approvals':approvals,'commit':commit,
            'destination':dest,'merge_execution_id':merge.execution_id,'merge_input':inp,
            'denial':outcome,'released':releases,'commit_execution_id':commit_rec.execution_id,
            'quality_execution_id':qrec.execution_id,'stage_execution_id':stage_rec.execution_id,
            'worktree_execution_id':dest_rec.execution_id}


def prior_material(root,store,sid):
    key='continuation:'+sid
    run=store.get_execution_by_key(key); cp=run.steps[0]['checkpoint']; active=cp['active']
    effect=key+':story:'+active['task_id']
    native=store.get_execution_by_key(effect); last=native.steps[0]['checkpoint']['last_native_result']
    from engine.retained_continuation import historical,_quiescent_native_effects
    prior=active['resolved_input']['retained_origin']
    _,_,_,candidate,tests,_,_=historical(root,store,prior['old_session'],new_key=effect+':native')
    return material(root,store,run.task['envelope'],active,effect,last,candidate,tests,
                    _quiescent_native_effects(store,key,effect,denied_merge=True))


def audit(root,sid):
    from engine.retained_continuation import historical
    from engine.runtime_paths import shared_state_database
    from engine.state import ExecutionStateStore
    store=ExecutionStateStore(shared_state_database(root))
    proof,env,payload,candidate,tests,claim,targets=historical(root,store,sid,merge_review=True)
    return {'status':'merge_denial_retirement_review_required','proof':proof,'review_digest':digest(proof),
            'candidate':candidate['worktree_path'],'provider_invocations':0,'commit_preserved':True}


def retire(root,sid,owner,confirmed):
    from engine.quality_commission import locked,owner_required
    from engine.runtime_paths import shared_state_database
    from engine.session_retirement import retirement
    from engine.proposal_retention import private_state_database
    owner_required(owner); db=shared_state_database(root)
    require(private_state_database(db) and verify_checkout(root,git(root,'rev-parse','HEAD')),
            'merge_recovery_private_clean_controller_required')
    with locked(root,sid):
        r=audit(root,sid)
        require(confirmed==r['review_digest'],'merge_recovery_review_digest_mismatch')
        prev=retirement(db,sid)
        if prev:
            require(prev['review_digest']==confirmed,'merge_recovery_retirement_conflict')
            return prev
        row={'status':'retired','kind':'premerge_denial_zero_provider','session_id':sid,
             'execution_id':r['proof']['old_execution_id'],'review_digest':confirmed,'retired_by':owner,
             'retired_at':datetime.now(timezone.utc).isoformat(),'provider_invocations':0,
             'historical_records_modified':False,'claim_mutation':False}
        with closing(sqlite3.connect(db,timeout=10)) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
            c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(sid,json.dumps(row,sort_keys=True)))
        return row


def renew(root, preview_path, owner, confirmed):
    """Explicit same-owner renewal of exact prior decisions and goal authority.

    The preview digest binds the immutable historical proof in the frozen plan.
    Only the approval reference and expiry change; evidence/checks stay identical.
    """
    from engine.goal_authority import approval_records, approve_goal, _read
    from engine.quality_commission import owner_required, locked, safe_file, write_immutable, encode, handover
    from engine.runtime_paths import shared_state_database
    from engine.state import ExecutionStateStore
    owner_required(owner)
    identity,records=approval_records(preview_path,owner,root)
    require(identity==confirmed,'merge_recovery_goal_digest_mismatch')
    bundle=json.loads(_read(preview_path)); parent=bundle['parent']; sid=parent['session_id']
    tid=parent['task_allowlist'][0]; payload=bundle['plans'][tid]['input']; old=payload['retained_origin']['old_session']
    db=shared_state_database(root); state=ExecutionStateStore(db)
    with locked(root,sid):
        require(approval_records(preview_path,owner,root)==(identity,records),'merge_recovery_goal_changed')
        m=prior_material(root,state,old)
        require(all(a['approved_by']==owner for a in m['approvals']),'merge_recovery_original_owner_required')
        q={**m['quality_request'],'assessment_approval_ref':sid+'-quality'}
        gate={**m['merge_gate'],'quality_request':{**m['merge_gate']['quality_request'],'assessment_approval_ref':sid+'-merge'}}
        candidate=Path(payload['worktree']['target_path']); workspace=Path(parent['workspace_root'])
        new_approvals=[]
        for request,previous in zip((q,gate['quality_request']),m['approvals']):
            artifacts={c['evidence_ref']:safe_file(candidate,c['evidence_ref']).read_bytes() for c in request['checks']}
            require(assessment_fingerprint(request,artifacts)==previous['fingerprint'],'merge_recovery_renewal_scope_changed')
            new_approvals.append({**{k:v for k,v in previous.items() if k!='created_at'},
                'approval_ref':request['assessment_approval_ref'],'expires_at':parent['expires_at']})
        approvals=ApprovalStore(db.parent/'approvals.db')
        for a in new_approvals:
            existing=approvals.lookup(a['approval_ref'])
            require(existing is None or all(existing.get(k)==v for k,v in a.items()),'merge_recovery_renewal_conflict')
        goal=approve_goal(preview_path,owner,confirmed,root)
        for a in new_approvals:
            if approvals.lookup(a['approval_ref']) is None:
                require(approvals.record({**a,'created_at':datetime.now(timezone.utc).isoformat()}).status=='stored',
                        'merge_recovery_renewal_write_failed')
        ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/{sid}-merge-gate.json'
        write_immutable(safe_file(workspace,ref),encode(gate))
        write_immutable(safe_file(candidate,payload['decisions_ref']),encode({'quality_request':q,'merge_gate_ref':ref}))
    claim=handover(root,preview_path,owner,confirmed)
    return {'status':'recovery_authorised','goal':goal,'claim':claim,'renewed_decisions':[a['approval_ref'] for a in new_approvals],
            'candidate_commit':m['commit']['commit_sha'],'provider_invocations':0,'whole_task_acceptance_approved':False}


def _execute(root,bundle,owner):
    from engine.operator_session import run_session
    from engine.quality_commission import prepare_acceptance, endorse
    parent=bundle['parent']; sid=parent['session_id']; tid=parent['task_allowlist'][0]
    source=Path(bundle['plans'][tid]['input']['source_root'])
    result=run_session(parent,source,approval_ref=sid+'-owner',root=root)
    if result.get('reason_code')!='independent_whole_task_acceptance_required:'+tid:
        return result
    # This is a genuine independent human decision under current policy,
    # not a new machine-output transcription or fabricated quality finding.
    from engine.quality_commission import checkpoint
    state,_,_,_,_,_,cp,_=checkpoint(root,sid)
    engineered=cp['engineering_result']; integrated=Path(engineered['integration_path'])
    from engine.backlog import flatten_items
    task=next(t for t in flatten_items(json.loads((integrated/'rig-build/backlog.json').read_text())) if t['id']==tid)
    record=json.loads((integrated/engineered['postcheck_evidence_ref']).read_text())
    print(json.dumps({'status':'independent_whole_task_acceptance_required','session_id':sid,'task_id':tid,
        'acceptance_criteria':task['acceptance_criteria'],'reviewed_commit':engineered['source_sha'],
        'integration_commit':engineered['merge_sha'],'integration_path':str(integrated),
        'postcheck_result':record['result'],'test_evidence_ref':engineered['postcheck_evidence_ref'],
        'provider_invocations':0,'release_approved':False},indent=2),flush=True)
    rationale=input('Independent acceptance rationale (blank to pause): ').strip()
    if not rationale:return result
    preview=prepare_acceptance(root,sid,owner,rationale)
    identity=digest(preview)
    print('Independent acceptance review digest:',identity,flush=True)
    confirm=input('Confirm exact whole-task acceptance digest (blank to pause): ').strip()
    if not confirm:return result
    endorse(root,sid,'acceptance',owner,confirm,rationale=rationale)
    return run_session(parent,source,approval_ref=sid+'-owner',root=root)


def main(argv=None):
    import argparse
    from engine.retained_continuation import preview
    from engine.goal_authority import _read
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    for command in ('prepare','recover'):
        p=sub.add_parser(command);p.add_argument('session_id');p.add_argument('--approved-by',required=True)
        p.add_argument('--duration',type=int,default=172800)
    for command in ('run','resume'):
        p=sub.add_parser(command);p.add_argument('preview',type=Path);p.add_argument('--approved-by',required=True)
    args=parser.parse_args(argv);root=Path(__file__).resolve().parents[1]
    try:
        if args.command in {'prepare','recover'}:
            r=audit(root,args.session_id)
            print(json.dumps({'status':r['status'],'session_id':args.session_id,'candidate':r['candidate'],
                'review_digest':r['review_digest'],'commit_preserved':True,'provider_invocations':0},indent=2),flush=True)
            confirmed=input('Confirm reviewed no-effect retirement digest: ').strip()
            retire(root,args.session_id,args.approved_by,confirmed)
            result=preview(root,args.session_id,duration=args.duration)
            print(json.dumps(result,indent=2),flush=True)
            if args.command=='prepare':return 0
            preview_path=Path(result['preview_path'])
        else:preview_path=args.preview
        bundle=json.loads(_read(preview_path)); parent=bundle['parent']
        if args.command!='resume':
            identity=bundle['parent_approval']['envelope_fingerprint']
            print(json.dumps({'session_id':parent['session_id'],'approval_digest':identity,
                'provider_budget':parent['limits'],'expires_at':parent['expires_at'],
                'original_decisions_renewal':'same owner, identical candidate/quality evidence and source/target commits only',
                'whole_task_acceptance_approved':False},indent=2),flush=True)
            confirm=input('Confirm exact goal and renewal digest: ').strip()
            result=renew(root,preview_path,args.approved_by,confirm)
            print(json.dumps({'status':result['status'],'candidate_commit':result['candidate_commit'],
                'renewed_decisions':result['renewed_decisions'],'provider_invocations':0},indent=2),flush=True)
        result=_execute(root,bundle,args.approved_by)
        print(json.dumps(result,indent=2))
        return 0 if result.get('status')=='completed' else 2
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error,EOFError) as exc:
        print(json.dumps({'status':'blocked','reason_code':str(exc),'provider_invocations':0}));return 2


if __name__=='__main__':
    import sys
    sys.exit(main())
