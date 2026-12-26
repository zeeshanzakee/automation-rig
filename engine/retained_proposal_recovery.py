"""Owner-only recovery of an expired, settled overrun via existing Git adoption.

No provider replay or direct candidate application. The old accounting is
immutable; prepare creates a reviewable Git object and zero-provider plan;
handover requires the exact new goal approval and compare-and-swap claim.
"""
from contextlib import closing, contextmanager
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from uuid import uuid4

from jsonschema import Draft202012Validator
from engine.backlog import flatten_items
from engine.external_change import compile_change, is_external
from engine.git_source_identity import _git, verify_checkout
from engine.goal_authority import approval_records, _read
from engine.planning import load_planning_baseline
from engine.proposal_retention import private_state_database
from engine.runtime_paths import shared_state_database
from engine.session_retirement import preview_retirement
from engine.state import ExecutionStateStore

ID = re.compile(r'[A-Za-z0-9_-]{1,60}\Z')


def require(ok, code):
    if not ok:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(value):
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False, allow_nan=False).encode())


def git(repo, *args):
    return _git(repo, *args).decode().strip()


def _record(db, sid):
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        row = c.execute('SELECT * FROM executions WHERE idempotency_key=?',
                        ('continuation:'+sid,)).fetchone()
    require(row is not None, 'proposal_old_session_missing')
    return ExecutionStateStore._record(row)


def _task(b, tid):
    tasks = [t for t in flatten_items(b.backlog) if t['id']==tid]
    require(len(tasks)==1,'proposal_task_identity_invalid')
    return tasks[0]


def reconstruct(candidate, proposal, files, entries):
    """Re-use the native exact-preimage, bounded anchored-edit validator."""
    from tools.ai.execute_coding_task import PROPOSAL_SCHEMA, _edit_state, _reconstruct_edit
    require(Draft202012Validator(PROPOSAL_SCHEMA).is_valid(proposal),
            'proposal_schema_invalid')
    by_path={f['path']:f for f in files}
    require(len(by_path)==len(files) and 0<len(proposal['changes'])<=len(files),
            'proposal_empty_or_duplicate_scope')
    changes=[];seen=set()
    for change in proposal['changes']:
        name=change['path']; f=by_path.get(name)
        require(f is not None and name not in seen and
                change['previous_sha256']==f['previous_sha256'],'proposal_scope_mismatch')
        seen.add(name)
        original=_edit_state(candidate,name)
        require(original[2]==f['previous_sha256'] and
                (original[1] is not None)==f['exists'] and original[3]==0o644,
                'proposal_candidate_preimage_or_mode_changed')
        raw=_reconstruct_edit(candidate,name,original,change,entries[name])
        require(len(raw)<=131072 and sha(raw)!=original[2],'proposal_size_or_noop')
        changes.append({'path':name,'previous_sha256':original[2],'content':raw.decode()})
    return sorted(changes,key=lambda c:c['path'])


def derive(root,sid,*,retired=False,rework_review=False):
    from engine.self_build import build_coding_context
    from tools.ai.execute_coding_task import proposal_prompt
    require(ID.fullmatch(sid),'proposal_session_id_invalid')
    root=Path(root).resolve(strict=True);db=shared_state_database(root)
    require(private_state_database(db),'proposal_database_not_private')
    review=preview_retirement(db,sid,allow_unexpired=True) if rework_review else preview_retirement(db,sid)
    require(review['status'] in {'retirement_review_required','retired'} and
            (not retired or review['status']=='retired'),'proposal_retirement_required')
    old=_record(db,sid)
    require(old.status=='interrupted' and old.current_step is None and
            old.execution_id==review['execution_id'] and old.steps,'proposal_session_not_quiescent')
    cp=old.steps[0]['checkpoint'];active=cp.get('active') or {}
    env=old.task['envelope'];tid=active.get('task_id');eid=sid+'-0';attempt=eid+':1'
    require(cp.get('reason_code')=='session_known_budget_overrun' and
            active.get('phase')=='selected' and not cp.get('completed') and
            env['session_id']==sid and env['task_allowlist']==[tid] and
            env['limits']['max_provider_invocations']==1 and not env['limits']['paid_api_fallback']
            and review['provider_execution_ids']==[eid],'proposal_overrun_checkpoint_required')
    claim=active['remote_claim'];payload=active['resolved_input'];coding=payload['coding']
    if rework_review:
        from engine.rework_overrun_recovery import prove_rework_origin
        prove_rework_origin(root,db,old,active,env,payload,claim)
    else:
        require('rework' not in coding,'proposal_rework_specific_recovery_required')
    from engine.budgets import DurableBudgetStore
    usage=DurableBudgetStore.inspect_session(db,'continuation:'+sid)
    require(usage['accounting_state']=='known_overrun' and not usage['unknown_provider_effects']
            and not usage['pending_provider_effects'] and usage['actual_reported']==review['actual_reported']
            and usage['reserved_exposure']==review['reserved_exposure']
            and usage['actual_metered_exposure_microusd']==0 and
            review['retained_claim']==claim,'proposal_retirement_evidence_changed')
    require(coding['execution_id']==eid and coding['approval_id']==eid+'-provider' and
            coding['transport_mode']=='cli_only' and coding['provider']=='openai' and
            coding['model']=='subscription-default' and payload['worktree']['backlog_id']==tid
            and claim['session_id']==sid and claim['task_id']==tid and
            claim['machine_id']==env['coordination']['machine_id'],'proposal_historical_scope_mismatch')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        require(not c.execute('SELECT 1 FROM ai_execution_leases WHERE execution_id=?',(eid,)).fetchone(),
                'proposal_provider_lease_active')
        row=c.execute('SELECT record_json,record_sha256 FROM retained_provider_proposals WHERE attempt_id=?',
                      (attempt,)).fetchone()
    require(row is not None,'proposal_not_retained')
    raw,record_hash=row
    require(sha(raw.encode())==record_hash,'proposal_retention_hash_mismatch')
    record=json.loads(raw);baseline=env['initial_baseline_sha']
    candidate=Path(payload['worktree']['target_path'])
    require(record['status']=='retained_unapproved' and record['version']==1 and
            record['proposal_contract_version']==2 and record['session_id']=='continuation:'+sid
            and record['execution_id']==eid and record['attempt_id']==attempt and record['task_id']==tid
            and record['approval_id']==coding['approval_id'] and record['baseline_commit']==baseline
            and record['candidate']==str(candidate) and record['budget']==coding['budget']
            and all(record['usage'][k]==review['actual_reported'][k] for k in ('input_tokens','output_tokens')),
            'proposal_retained_identity_mismatch')
    require(candidate.resolve(strict=True)==candidate and candidate.is_relative_to(Path(env['worktree_root']))
            and verify_checkout(candidate,baseline) and
            git(candidate,'rev-parse','--path-format=absolute','--git-common-dir')==
            git(root,'rev-parse','--path-format=absolute','--git-common-dir'),'proposal_candidate_not_clean_or_bound')
    from engine.git_lifecycle import _slug
    branch_type='implementation-'+sid if rework_review else 'implementation'
    require(claim['feature_branch']==f'rig/rig-build/{_slug(branch_type)}/{_slug(tid)}',
            'proposal_feature_branch_not_canonical')
    archive='rig/archive/proposal-'+sid+'/'+tid.lower()
    require(git(candidate,'branch','--show-current') in ({claim['feature_branch']} if rework_review else {claim['feature_branch'],archive})
            and claim['base_commit']==baseline,'proposal_candidate_branch_mismatch')
    original=load_planning_baseline(candidate);task=_task(original,tid)
    current=load_planning_baseline(root);scope=coding['edit_scope']
    require(task==_task(current,tid) and task['files_to_modify']==scope,'proposal_current_story_changed')
    targets=sorted({n for k in ('files_to_read','files_to_modify') for n in task[k]
                    if n.startswith('tests/') and n.endswith('.py')})
    old_prompt,context=build_coding_context(task,original,scope,targets,candidate,baseline,coding)
    commit=git(root,'rev-parse','HEAD')
    require(verify_checkout(root,commit),'proposal_controller_not_clean')
    git(root,'merge-base','--is-ancestor',baseline,commit)
    new_prompt,_=build_coding_context(task,current,scope,targets,root,commit,coding)
    a,b=json.loads(old_prompt),json.loads(new_prompt)
    b['source_context']['commit']=baseline
    require(a==b,'proposal_current_context_changed')
    entries={e['path']:e for e in a['source_context']['files']}
    files=[{'path':n,'previous_sha256':entries[n]['sha256'],'exists':entries[n]['sha256'] is not None}
           for n in sorted(scope)]
    expected=json.loads(proposal_prompt(old_prompt,files))['proposal_contract']['files']
    require(record['edit_scope']==expected,'proposal_retained_edit_contract_changed')
    changes=reconstruct(candidate,record['proposal'],expected,entries)
    proof={'old_session':sid,'old_execution':old.execution_id,'attempt_id':attempt,'task_id':tid,
           'original_baseline':baseline,'controller_commit':commit,'proposal_sha256':record_hash,
           'old_claim':{k:claim[k] for k in ('commit','machine_id','session_id','feature_branch')},
           'candidate':str(candidate),'archive_branch':archive,'actual_reported':review['actual_reported'],
           'original_input_reservation':review['reserved_exposure']['input_tokens'],
           'local_estimated_input_tokens':context['estimated_cli_input_tokens'],
           'observed_input_above_local_estimate':max(0,review['actual_reported']['input_tokens']-
                                                   context['estimated_cli_input_tokens']),
           'changes':[{'path':c['path'],'previous_sha256':c['previous_sha256'],
                       'postimage_sha256':sha(c['content'].encode()),'bytes':len(c['content'].encode())}
                      for c in changes]}
    return proof,changes,env,payload,review


def recovery_origin(root,sid,*,retired=False,retry_session=None,passing_session=None):
    proof,changes,env,payload,review=derive(root,sid,retired=retired or retry_session is not None)
    if retry_session is not None:
        from engine.failed_test_recovery import derive_retry
        proof,env,payload=derive_retry(Path(root).resolve(strict=True),proof,changes,env,retry_session)
    if passing_session is not None:
        from engine.session_retirement import retirement
        require(retry_session is not None and passing_session not in {sid,retry_session},'passing_recovery_previous_session_required')
        proof,env,payload=derive_retry(Path(root).resolve(strict=True),proof,changes,env,passing_session,passing=True)
        receipt=retirement(shared_state_database(root),passing_session)
        require((receipt is None and not retired) or (receipt is not None
                and receipt.get('kind')=='passing_test_zero_provider'
                and receipt.get('review_digest')==digest(proof)), 'passing_recovery_retirement_required')
        review=receipt or {'status':'retirement_review_required'}
    return proof,changes,env,payload,review


def audit(root,sid,*,retry_session=None,passing_session=None):
    proof,_,_,_,review=recovery_origin(root,sid,retry_session=retry_session,passing_session=passing_session)
    return {'status':'recovery_review_required','proof':proof,'review_digest':digest(proof),
            'retirement_status':review['status'],'provider_invocations':0,'claim_mutation':False}


def git_effect(repo,*args,data=None,index=None,author=None):
    env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0',GIT_OPTIONAL_LOCKS='0')
    if index is not None:env['GIT_INDEX_FILE']=str(index)
    if author is not None:
        env.update(GIT_AUTHOR_NAME=author[0],GIT_COMMITTER_NAME=author[0],
                   GIT_AUTHOR_EMAIL=author[1],GIT_COMMITTER_EMAIL=author[1])
    return subprocess.run(['git','-c','commit.gpgsign=false','-C',str(repo),*args],
                          input=data,env=env,check=True,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,timeout=30).stdout.decode().strip()


def materialise(repo,base,changes,proof,author):
    """Build ordinary Git objects in a temporary index, never in the worktree."""
    with tempfile.TemporaryDirectory(prefix='rig-proposal-index-') as tmp:
        index=Path(tmp)/'index'
        git_effect(repo,'read-tree',base,index=index)
        for c in changes:
            oid=git_effect(repo,'hash-object','-w','--stdin',data=c['content'].encode())
            git_effect(repo,'update-index','--add','--cacheinfo','100644,'+oid+','+c['path'],index=index)
        tree=git_effect(repo,'write-tree',index=index)
    commit=git_effect(repo,'commit-tree',tree,'-p',base,'-m','Recover proposal '+proof['proposal_sha256'],
                      author=author)
    require(compile_change(repo,base,commit,[c['path'] for c in changes])['changes']==changes,
            'proposal_materialisation_mismatch')
    return commit


def prepare(root,sid,source,workspace,trees,interpreter,*,review_digest,author_name,author_email,duration=10800,retry_session=None,passing_session=None):
    from engine.session_prepare import preview,write_preview
    from engine.task_claims import inspect_claim
    root=Path(root).resolve(strict=True);source=Path(source).resolve(strict=True)
    proof,changes,old,payload,_=recovery_origin(root,sid,retired=True,retry_session=retry_session,passing_session=passing_session)
    require(digest(proof)==review_digest,'proposal_review_digest_mismatch')
    base=proof['controller_commit']
    require(verify_checkout(source,base) and
            git(root,'rev-parse','--path-format=absolute','--git-common-dir')==
            git(source,'rev-parse','--path-format=absolute','--git-common-dir'),'proposal_new_source_mismatch')
    require(Path(workspace).resolve()==Path(old['workspace_root']),'proposal_workspace_mismatch')
    observed=inspect_claim(root,old['coordination']['remote'],proof['task_id'])
    require(observed and all(observed.get(k)==v for k,v in proof['old_claim'].items()),
            'proposal_remote_claim_changed')
    new='proposal-'+uuid4().hex[:20]
    commit=materialise(root,base,changes,proof,(author_name,author_email))
    b=preview(root,source,workspace,trees,interpreter,milestone=payload['milestone_id'],
              task_ids=[proof['task_id']],routing={},duration=duration,session_id=new,
              author_name=author_name,author_email=author_email,max_context_bytes=40000,
              remote=old['coordination']['remote'],canonical_ref=old['coordination']['canonical_ref'],
              external_commit=commit)
    require(b['parent']['coordination']==old['coordination'] and
            b['parent']['limits']['max_provider_invocations']==0 and not b['provider_approval_previews'],
            'proposal_zero_provider_plan_required')
    ref='refs/heads/rig/recovered-proposal/'+new
    git_effect(root,'update-ref',ref,commit,'0'*len(commit))
    folder=write_preview(b,root)
    return {'status':'preview_written','session_id':new,'preview':str(folder/'preview.json'),
            'session':str(folder/'session.json'),'approval_digest':b['parent_approval']['envelope_fingerprint'],
            'recovered_commit':commit,'recovered_ref':ref,'old_session':proof['old_session'],'task_id':proof['task_id'],
            'provider_invocations':0,'approvals_issued':False}


@contextmanager
def new_lock(db,sid):
    from engine.platform_support import posix_locks
    fcntl=posix_locks()
    fd=os.open(db.parent/f'operator-session-{sid}.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('proposal_new_session_writer_active') from None
        yield
    finally:os.close(fd)


def handover(root,sid,path,owner,confirm_digest,*,retry_session=None,passing_session=None):
    from engine.approvals import ApprovalStore
    from engine.task_claims import inspect_claim,remote_story_status,transfer_claim
    root=Path(root).resolve(strict=True);path=Path(path).absolute()
    identity,records=approval_records(path,owner,root)
    require(identity==confirm_digest,'proposal_new_goal_digest_mismatch')
    b=json.loads(_read(path));parent=b['parent'];new=parent['session_id']
    require(ID.fullmatch(new) and new not in {sid,retry_session,passing_session},'proposal_new_session_invalid')
    db=shared_state_database(root)
    with new_lock(db,new):
        require(approval_records(path,owner,root)==(identity,records) and
                json.loads(_read(path))==b,'proposal_new_goal_changed')
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
            require(not c.execute('SELECT 1 FROM executions WHERE idempotency_key=?',
                                  ('continuation:'+new,)).fetchone(),'proposal_new_session_already_started')
        store=ApprovalStore(db.parent/'approvals.db')
        require(all((stored:=store.lookup(r['approval_ref'])) is not None and
                    all(stored.get(k)==v for k,v in r.items()) for r in records),'proposal_new_goal_not_approved')
        proof,changes,old,_,_=recovery_origin(root,sid,retired=True,retry_session=retry_session,passing_session=passing_session)
        tid=proof['task_id'];claim=proof['old_claim']
        require(parent['task_allowlist']==[tid] and parent['coordination']==old['coordination']
                and parent['workspace_root']==old['workspace_root'] and
                parent['initial_baseline_sha']==parent['controller_commit']==proof['controller_commit']
                and parent['limits']['max_provider_invocations']==0 and not b['provider_approval_previews'],
                'proposal_handover_plan_mismatch')
        external=b['plans'][tid]['input']['coding']['deterministic_edit']
        require(is_external(external) and external['baseline_commit']==proof['controller_commit']
                and external['changes']==changes and
                git(root,'rev-parse',external['origin_commit']+'^')==proof['controller_commit'],
                'proposal_handover_content_mismatch')
        co=parent['coordination'];remote=co['remote']
        require(remote_story_status(root,remote,co['canonical_ref'],tid) in {'proposed','ready','active'},
                'proposal_remote_story_not_eligible')
        observed=inspect_claim(root,remote,tid)
        require(observed is not None,'proposal_remote_claim_missing')
        candidate=Path(proof['candidate']);archive=proof['archive_branch']
        branch=git(candidate,'branch','--show-current')
        if observed.get('session_id')==new:
            require(observed['machine_id']==claim['machine_id'] and
                    observed['feature_branch']==claim['feature_branch'] and
                    observed['base_commit']==proof['controller_commit'] and
                    git(root,'rev-parse',observed['commit']+'^')==claim['commit'] and branch==archive,
                    'proposal_existing_handover_mismatch')
            return {'status':'already_transferred','claim':observed,'provider_invocations':0}
        require(all(observed.get(k)==v for k,v in claim.items()),'proposal_remote_claim_changed')
        if branch!=archive:
            require(branch==claim['feature_branch'],'proposal_archive_branch_mismatch')
            git_effect(candidate,'branch','-m',archive)
        require(git(candidate,'branch','--show-current')==archive and
                not git(root,'branch','--list',claim['feature_branch']),'proposal_feature_branch_not_available')
        result=transfer_claim(root,remote,tid,expected_commit=claim['commit'],machine_id=claim['machine_id'],
                              old_session_id=proof["old_session"],new_session_id=new,feature_branch=claim['feature_branch'])
        require(result['status']=='transferred','proposal_claim_transfer_not_confirmed')
        return {'status':'claim_transferred','claim':result,'archived_branch':archive,
                'provider_invocations':0,'historical_accounting_modified':False}


def main(argv=None):
    from engine.registry import ROOT
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('audit');a.add_argument('old_session');a.add_argument('--retry-session');a.add_argument('--passing-session')
    a=sub.add_parser('prepare');a.add_argument('old_session');a.add_argument('--retry-session');a.add_argument('--passing-session')
    for n in ('source','workspace','trees','interpreter'):a.add_argument('--'+n,type=Path,required=True)
    for n in ('review-digest','author-name','author-email'):a.add_argument('--'+n,required=True)
    a.add_argument('--duration',type=int,default=10800)
    a=sub.add_parser('handover');a.add_argument('old_session');a.add_argument('--retry-session');a.add_argument('--passing-session');a.add_argument('--preview',type=Path,required=True)
    a.add_argument('--approved-by',required=True);a.add_argument('--confirm-digest',required=True)
    a=sub.add_parser('retire-passing');a.add_argument('old_session')
    a.add_argument('--retry-session',required=True);a.add_argument('--passing-session',required=True)
    a.add_argument('--approved-by',required=True);a.add_argument('--review-digest',required=True)
    x=p.parse_args(argv)
    try:
        if x.command=='retire-passing':
            from engine.passing_test_recovery import retire_passing
            result=retire_passing(ROOT,x.old_session,x.retry_session,x.passing_session,x.approved_by,x.review_digest)
        elif x.command=='audit':result=audit(ROOT,x.old_session,retry_session=x.retry_session,passing_session=x.passing_session)
        elif x.command=='prepare':result=prepare(ROOT,x.old_session,x.source,x.workspace,x.trees,x.interpreter,
             review_digest=x.review_digest,author_name=x.author_name,author_email=x.author_email,duration=x.duration,retry_session=x.retry_session,passing_session=x.passing_session)
        else:result=handover(ROOT,x.old_session,x.preview,x.approved_by,x.confirm_digest,retry_session=x.retry_session,passing_session=x.passing_session)
        print(json.dumps(result,indent=2));return 0
    except (ValueError,OSError,RuntimeError,TypeError,KeyError,IndexError,sqlite3.Error,subprocess.SubprocessError) as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r'[a-z0-9_]+',str(exc)) else type(exc).__name__
        print(json.dumps({'status':'blocked','reason_code':code,'provider_invocations':0}));return 2


if __name__=='__main__':raise SystemExit(main())
