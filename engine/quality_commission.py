"""Owner-side review/endorsement of real native quality checkpoints.

No provider invocations, grant installation, merge, task transition or release.
Solomon's registered preparation is read from the ledger; human judgments are
explicit, separately endorsed, source-bound and never manufactured by the CLI.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import sys

from engine.approvals import ApprovalStore
from engine.backlog import flatten_items, _atomic_write
from engine.evidence import source_fingerprint
from engine.git_source_identity import verify_checkout
from engine.quality import REQUIRED_CATEGORIES
from engine.regression import validate_candidate_test_run, reviewed_scope_digest
from engine.retained_continuation import completed, digest, git, historical, require
from engine.runtime_paths import shared_state_database, shared_state_root
from engine.state import ExecutionStateStore
from tools.quality.evaluate_rules import assessment_fingerprint
from tools.release.build_manifest import _write_immutable


def owner_required(owner):
    require(bool(owner.strip()) and owner==owner.strip() and owner.casefold() not in {'development','delivery','quality','testing','operator_runtime','solomon','idris','noah','david','moshe','adam','mary','aharon','khwarizmi'},
            'independent_human_owner_required')


@contextmanager
def locked(root, sid):
    from engine.platform_support import posix_locks
    require(re.fullmatch(r'[A-Za-z0-9_-]{1,60}',sid),'session_id_invalid')
    db=shared_state_database(root);fcntl=posix_locks();fds=[]
    try:
        for lock in [db.parent/f'operator-session-{sid}.lock',
                     db.parent/('continuation-'+hashlib.sha256(('continuation:'+sid).encode()).hexdigest()+'.lock')]:
            fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);fds.append(fd)
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise ValueError('session_writer_active') from exc
        yield
    finally:
        for fd in reversed(fds):os.close(fd)


def handover(root, path, owner, confirmed):
    from engine.goal_authority import approval_records, _read
    from engine.task_claims import inspect_claim, transfer_claim, remote_story_status
    owner_required(owner)
    identity,records=approval_records(path,owner,root)
    require(identity==confirmed,'reviewed_envelope_identity_mismatch')
    bundle=json.loads(_read(path));parent=bundle['parent'];sid=parent['session_id']
    require(bundle['status']=='retained_preview','retained_preview_required')
    with locked(root,sid):
        require(approval_records(path,owner,root)==(identity,records),'retained_goal_changed')
        db=shared_state_database(root);store=ExecutionStateStore(db);approvals=ApprovalStore(db.parent/'approvals.db')
        require(all((r:=approvals.lookup(a['approval_ref'])) is not None and all(r.get(k)==v for k,v in a.items())
                    for a in records),'retained_goal_not_approved')
        tid=parent['task_allowlist'][0];payload=bundle['plans'][tid]['input'];origin=payload['retained_origin']
        proof,old,prior,candidate,tests,claim,targets=historical(root,store,origin['old_session'])
        require(proof==origin and store.get_execution_by_key('continuation:'+sid) is None,'retained_handover_identity_changed')
        co=parent['coordination'];remote=co['remote'];source=Path(payload['source_root'])
        require(remote_story_status(root,remote,co['canonical_ref'],tid) in {'proposed','ready','active'},'retained_remote_story_not_eligible')
        observed=inspect_claim(root,remote,tid)
        if observed and observed.get('session_id')==sid:
            require(observed['machine_id']==claim['machine_id'] and observed['feature_branch']==claim['feature_branch']
                    and git(root,'rev-parse',observed['commit']+'^')==claim['commit'],'retained_claim_lineage_invalid')
            return {'status':'already_transferred','claim':observed,'provider_invocations':0}
        require(observed and all(observed.get(k)==claim[k] for k in ('commit','machine_id','session_id','feature_branch')),
                'retained_remote_claim_changed')
        result=transfer_claim(source,remote,tid,expected_commit=claim['commit'],machine_id=claim['machine_id'],
                              old_session_id=claim['session_id'],new_session_id=sid,feature_branch=claim['feature_branch'])
        require(result['status']=='transferred','retained_claim_transfer_not_confirmed')
        return {'status':'claim_transferred','claim':result,'provider_invocations':0}


def checkpoint(root,sid):
    from engine.session_retirement import retirement
    db=shared_state_database(root);store=ExecutionStateStore(db);key='continuation:'+sid
    run=store.get_execution_by_key(key)
    require(run is not None and run.status=='interrupted' and run.current_step is None
            and not run.task.get('cancel_requested') and not retirement(db,sid),'paused_live_session_required')
    env=run.task['envelope']
    require(env['session_id']==sid and verify_checkout(root,env['controller_commit'])
            and datetime.fromisoformat(env['expires_at'].replace('Z','+00:00'))>datetime.now(timezone.utc),
            'current_controller_and_unexpired_session_required')
    cp=run.steps[0]['checkpoint'];active=cp['active'];tid=active['task_id'];payload=active['resolved_input']
    decision_namespace(env,sid,tid)  # Reject missing, duplicate or changed session scope before review.
    effect=key+':story:'+tid;native=store.get_execution_by_key(effect)
    require(native is not None and native.status=='interrupted' and native.current_step is None
            and native.task['input']==payload,'paused_native_story_required')
    ncp=native.steps[0]['checkpoint']
    candidate=Path(payload['worktree']['target_path'])
    require(candidate.resolve(strict=True)==candidate and candidate.is_relative_to(Path(env['worktree_root'])),
            'candidate_scope_invalid')
    return store,env,cp,tid,payload,effect+':native',ncp,candidate


def quality_report(root,sid):
    store,env,cp,tid,payload,key,ncp,candidate=checkpoint(root,sid)
    require(cp['reason_code']=='independent_quality_approval_required:'+tid,'pre_quality_checkpoint_required')
    rec,out=completed(store,key+':assessment-preparation','skill-quality-prepare_review')
    report=out['report']
    from tools.quality.prepare_review import prepare
    actual=prepare(root,candidate,tid,payload['worktree']['baseline_sha'],payload['coding']['edit_scope'],report['test_evidence_ref'])
    require(out['status']=='prepared' and actual==report,'quality_preparation_receipt_changed')
    return {'status':'quality_review_required','session_id':sid,'task_id':tid,
            'preparation_execution_id':rec.execution_id,'report':report,'provider_invocations':0}


def safe_file(root,ref):
    path=root/ref
    require(not Path(ref).is_absolute() and '..' not in Path(ref).parts and path.is_relative_to(root)
            and path.resolve()==path and path.suffix=='.json'
            and 'evidence' in Path(ref).parts,'quality_artifact_path_invalid')
    return path


def encode(value):return (json.dumps(value,indent=2,sort_keys=True)+'\n').encode()


def write_immutable(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    require(path.resolve()==path,'quality_artifact_path_invalid')
    require(_write_immutable(path,data) in {'manifest_prepared','manifest_already_prepared'},'quality_artifact_write_conflict')


def approval_record(env,ref,owner,principal,fp,resource,identity,rationale):
    return {'approval_ref':ref,'approval_kind':'workflow_continuation','action':'quality.assess',
            'principal':principal,'approved_by':owner,'resource':resource,'source_fingerprint':fp,
            'target_fingerprint':fp,'fingerprint':identity,'rationale':rationale,'expires_at':env['expires_at']}


def decision_namespace(env, sid, tid):
    """Keep historical single-story identities, isolate immutable decisions in batches."""
    tasks=env['task_allowlist']
    require(sid==env['session_id'] and len(tasks)==len(set(tasks)) and tid in tasks
            and re.fullmatch(r'[A-Za-z0-9_-]{1,60}',sid)
            and re.fullmatch(r'[a-zA-Z0-9_-]+(?:[.][a-zA-Z0-9_-]+)*',tid),
            'decision_scope_mismatch')
    return sid if len(tasks)==1 else sid+'.'+tid


def prepare_quality(root,sid,owner,judgments):
    owner_required(owner)
    view=quality_report(root,sid);report=view['report'];tid=view['task_id'];fp=report['source_fingerprint']
    store,env,cp,current,payload,key,ncp,candidate=checkpoint(root,sid)
    require(current==tid and report.get('task_id',tid)==tid,'quality_review_story_changed')
    prefix=decision_namespace(env,sid,tid) if len(env.get('task_allowlist',()))>1 else sid
    require(not report['findings'],'unresolved_preparation_findings')
    manual=(REQUIRED_CATEGORIES-{'tests'})|{'coverage'}
    require(isinstance(judgments,dict) and set(judgments)==manual,'all_independent_category_judgments_required')
    # Explicit independent judgment, not an invented scanner receipt. Require
    # actual review scope and substantive rationale, with no failed/unknown pass.
    for cat,item in judgments.items():
        require(isinstance(item,dict) and set(item)=={'status','reviewed_evidence','rationale'}
                and item['status']=='passed' and isinstance(item['reviewed_evidence'],str)
                and len(item['reviewed_evidence'].strip())>=10 and isinstance(item['rationale'],str)
                and len(item['rationale'].strip())>=20,'independent_category_review_incomplete:'+cat)
    ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/{prefix}-quality-review.json'
    audit={'task_id':tid,'verification_status':'passed','source_fingerprint':{'digest':fp},
           'actor':owner,'review_kind':'human_independent_category_assessment',
           'preparation_execution_id':view['preparation_execution_id'],'preparation':report,'judgments':judgments}
    checks=[{'check_id':'tests','category':'tests','mandatory':True,'status':'passed','source_fingerprint':fp,
             'evidence_ref':report['test_evidence_ref'],'summary':'Registered Noah passing mandatory evidence'}]
    for cat in sorted(manual):
        checks.append({'check_id':cat,'category':cat,'mandatory':True,'status':'passed','source_fingerprint':fp,
                       'evidence_ref':ref,'summary':judgments[cat]['rationale']})
    request={'task_id':tid,'implementer':'development','evaluator':'quality','source_root':str(candidate),
             'source_fingerprint':fp,'current_source_fingerprint':fp,'coverage_applicable':True,
             'checks':checks,'exceptions':[],'assessment_approval_ref':prefix+'-quality'}
    artifacts={report['test_evidence_ref']:(candidate/report['test_evidence_ref']).read_bytes(),ref:encode(audit)}
    record=approval_record(env,prefix+'-quality',owner,'quality',fp,{'resource':'quality_assessment','task_id':tid},
                           assessment_fingerprint(request,artifacts),'Independent human reviewed exact candidate facts and category judgments.')
    return {'stage':'quality','session_id':sid,'request':request,'artifact_ref':ref,'artifact':audit,'approval':record}


def decisions(candidate,payload):
    path=safe_file(candidate,payload['decisions_ref'])
    return json.loads(path.read_bytes()) if path.exists() else {}


def prepare_merge(root,sid,owner):
    owner_required(owner)
    store,env,cp,tid,payload,key,ncp,candidate=checkpoint(root,sid)
    prefix=decision_namespace(env,sid,tid)
    require(cp['reason_code']=='exact_merge_approval_required:'+tid,'exact_merge_checkpoint_required')
    last=ncp['last_native_result'];doc=decisions(candidate,payload);q=doc['quality_request']
    ref=q['assessment_approval_ref'];approval=ApprovalStore(shared_state_database(root).parent/'approvals.db').lookup(ref)
    if len(env['task_allowlist'])>1:
        require(ref==prefix+'-quality' and q['task_id']==tid,'quality_story_binding_changed')
    artifacts={c['evidence_ref']:safe_file(candidate,c['evidence_ref']).read_bytes() for c in q['checks']}
    require(approval is not None and approval['fingerprint']==assessment_fingerprint(q,artifacts)
            and source_fingerprint(candidate)['digest']==q['source_fingerprint'],'quality_endorsement_changed')
    qkey=hashlib.sha256(json.dumps(q,sort_keys=True).encode()).hexdigest()
    _,quality=completed(store,key+':quality:'+qkey,'skill-quality-evaluate_gate')
    require(quality['status']=='passed','solomon_quality_not_passed')
    _,commit=completed(store,key+':commit','skill-development-commit_changeset')
    _,target=completed(store,key+':integration-worktree','skill-delivery-prepare_worktree')
    integrated=Path(target['worktree_path'])
    require(commit['commit_sha']==last['source_sha']==git(candidate,'rev-parse','HEAD')
            and target['baseline_sha']==last['target_sha']==git(integrated,'rev-parse','HEAD')
            and verify_checkout(integrated,target['baseline_sha']),'exact_merge_identity_changed')
    identity={'task_id':tid,'source_sha':commit['commit_sha'],'target_sha':target['baseline_sha']}
    fp=q['source_fingerprint'];q={**q,'assessment_approval_ref':prefix+'-merge','checks':[*q['checks'],
         {'check_id':'merge_identity','category':'other','mandatory':True,'status':'passed','source_fingerprint':fp,
          'evidence_ref':q['checks'][0]['evidence_ref'],'summary':json.dumps(identity,sort_keys=True)}]}
    gate={**identity,'status':'passed','agent_id':'quality','skill_id':'quality.evaluate_gate','quality_request':q}
    ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/{prefix}-merge-gate.json'
    record=approval_record(env,prefix+'-merge',owner,'quality',fp,{'resource':'quality_assessment','task_id':tid},
                          assessment_fingerprint(q,artifacts),'Independent human approved the exact source and target commits.')
    return {'stage':'merge','session_id':sid,'artifact_ref':ref,'artifact':gate,'approval':record}


def prepare_acceptance(root,sid,owner,rationale):
    owner_required(owner)
    require(isinstance(rationale,str) and len(rationale.strip())>=20,'independent_acceptance_rationale_required')
    store,env,cp,tid,payload,key,ncp,candidate=checkpoint(root,sid)
    prefix=decision_namespace(env,sid,tid)
    require(cp['reason_code']=='independent_whole_task_acceptance_required:'+tid,'whole_task_acceptance_checkpoint_required')
    result=ncp['engineering_result'];integrated=Path(result['integration_path'])
    src=source_fingerprint(integrated);fp=src['digest']
    _,post=completed(store,key+':postcheck','skill-testing-execute_retained')
    ref=post['record_ref'];record=post['evidence_record']
    require(ref==result['postcheck_evidence_ref'] and json.loads(safe_file(integrated,ref).read_text())==record
            and record['actor']=='Noah' and validate_candidate_test_run(integrated,root,tid,record,source=src)['status']=='eligible'
            and fp==result['source_fingerprint'],'current_integrated_noah_evidence_required')
    task=next(t for t in flatten_items(json.loads((integrated/'rig-build/backlog.json').read_text())) if t['id']==tid)
    require(task['status']=='active','integrated_active_story_required')
    artifact={'reviewer':'quality','implementer':'development','source_fingerprint':fp,
              'tasks':[{'task_id':tid,'verdict':'accepted','scope_digest':reviewed_scope_digest(integrated,src,task)}]}
    ref=f'rig-build/builds/{tid.split(".")[0]}/evidence/{prefix}-independent-review.json'
    approval=approval_record(env,prefix+'-acceptance',owner,'quality',fp,{'resource':'independent_assessment','evidence_ref':ref},
                             hashlib.sha256(encode(artifact)).hexdigest(),rationale)
    return {'stage':'acceptance','session_id':sid,'artifact_ref':ref,'artifact':artifact,'approval':approval,
            'postcheck_evidence_ref':post['record_ref'],'test_result':record['result'],'integrated':str(integrated)}


def endorse(root,sid,stage,owner,confirmed,judgments=None,rationale=None):
    with locked(root,sid):
        preview=build(root,sid,stage,owner,judgments,rationale)
        require(digest(preview)==confirmed,'reviewed_quality_digest_mismatch')
        return persist_decision(root,sid,stage,preview)


def persist_decision(root,sid,stage,preview):
        # Caller must hold both native session locks and validate the exact decision.
        store,env,cp,tid,payload,key,ncp,candidate=checkpoint(root,sid)
        doc=decisions(candidate,payload)
        field={'quality':'quality_request','merge':'merge_gate_ref','acceptance':'independent_review_ref'}[stage]
        value=preview['request'] if stage=='quality' else preview['artifact_ref'] if stage=='merge' else preview['approval']['approval_ref']
        require(field not in doc or doc[field]==value,'existing_independent_decision_differs')
        base=candidate if stage=='quality' else Path(env['workspace_root']) if stage=='merge' else Path(preview['integrated'])
        write_immutable(safe_file(base,preview['artifact_ref']),encode(preview['artifact']))
        approvals=ApprovalStore(shared_state_database(root).parent/'approvals.db');record=preview['approval']
        previous=approvals.lookup(record['approval_ref'])
        if previous is None:
            insert = approvals.record_delegated if record['approval_kind']=='delegated_quality' else approvals.record
            require(insert({**record,'created_at':datetime.now(timezone.utc).isoformat()}).status=='stored','independent_approval_write_failed')
        else:require(all(previous.get(k)==v for k,v in record.items()),'independent_approval_conflict')
        doc[field]=value
        _atomic_write(safe_file(candidate,payload['decisions_ref']),encode(doc))
        return {'status':'independent_decision_recorded','stage':stage,'approval_ref':record['approval_ref'],
                'provider_invocations':0,'execution_started':False,'release_approved':False}


def build(root,sid,stage,owner,judgments=None,rationale=None):
    if stage=='quality':return prepare_quality(root,sid,owner,judgments)
    if stage=='merge':return prepare_merge(root,sid,owner)
    return prepare_acceptance(root,sid,owner,rationale)


def story_review(task, judgments=None):
    """Prepare Solomon's AC review. This is a read-only worksheet, never an approval."""
    require(not task.get("subtasks") and task["status"] != "cancelled", "active_leaf_required")
    criteria = task["acceptance_criteria"]
    require(isinstance(criteria,list) and criteria and all(isinstance(c,str) and c.strip() for c in criteria),
            "no_reviewable_criteria")
    template = [{"ordinal":i, "criterion":s, "verdict":"pending", "evidence":[], "rationale":""}
                for i,s in enumerate(criteria, 1)]
    if judgments is None:
        judgments = dict(task=task["id"], judgments=template)
    require(isinstance(judgments,dict) and set(judgments)=={"task","judgments"}
            and judgments["task"] == task["id"] and isinstance(judgments["judgments"],list)
            and len(judgments["judgments"]) == len(template), "exact_story_judgments_required")
    pending = []
    for row,want in zip(judgments["judgments"], template):
        require(isinstance(row,dict) and set(row)==set(want) and type(row["ordinal"]) is int
                and row["ordinal"]==want["ordinal"] and row["criterion"]==want["criterion"]
                and row["verdict"] in ("passed","failed","pending")
                and isinstance(row["evidence"],list) and isinstance(row["rationale"],str)
                and all(isinstance(e,str) and e.strip() for e in row["evidence"]),
                "invalid_story_judgment")
        if row["verdict"]!="pending":
            require(row["evidence"] and row["rationale"].strip(), "criterion_evidence_required")
        if row["verdict"]!="passed":
            pending.append(row["ordinal"])
    return {"worksheet":judgments,"open_criteria":pending, "reviewer":"quality",
            "status":"criteria_outstanding" if pending else "ready_for_independent_endorsement",
            "acceptance_issued":False, "dispatch_authorised":False, "release_authorised":False}


def main(argv=None):
    from engine.registry import ROOT
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('handover');a.add_argument('--preview',type=Path,required=True);a.add_argument('--approved-by',required=True);a.add_argument('--confirm-digest',required=True)
    a=sub.add_parser('report');a.add_argument('session_id')
    a=sub.add_parser('criteria');a.add_argument('task');a.add_argument('--judgments',type=Path)
    for c in ('preview','endorse'):
        a=sub.add_parser(c);a.add_argument('session_id');a.add_argument('--stage',choices=['quality','merge','acceptance'],required=True)
        a.add_argument('--approved-by',required=True);a.add_argument('--judgments',type=Path);a.add_argument('--rationale')
        if c=='endorse':a.add_argument('--confirm-digest',required=True)
    x=p.parse_args(argv)
    try:
        if x.command=='handover':result=handover(ROOT,x.preview,x.approved_by,x.confirm_digest)
        elif x.command=='report':result=quality_report(ROOT,x.session_id)
        elif x.command=='criteria':
            doc=json.loads((ROOT/"rig-build/backlog.json").read_bytes())
            task=next(t for t in flatten_items(doc) if t["id"]==x.task)
            result=story_review(task,json.loads(x.judgments.read_text()) if x.judgments else None)
        else:
            judgments=json.loads(x.judgments.read_text()) if x.judgments else None
            if x.command=='preview':
                result=build(ROOT,x.session_id,x.stage,x.approved_by,judgments,x.rationale)
                result={**result,'review_digest':digest(result),'status':'independent_review_required','provider_invocations':0}
            else:result=endorse(ROOT,x.session_id,x.stage,x.approved_by,x.confirm_digest,judgments,x.rationale)
        print(json.dumps(result,indent=2));return 0
    except (ValueError,OSError,KeyError,TypeError,RuntimeError,StopIteration) as exc:
        print(json.dumps({'status':'blocked','reason_code':str(exc),'provider_invocations':0}));return 2


if __name__=='__main__':sys.exit(main())
