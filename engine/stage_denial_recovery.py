"""Retire a verified zero-provider, pre-dispatch Git-stage denial.

No historical execution, approval, audit or Git index is rewritten. New
controller/session authority and a new independent endorsement remain required.
"""
import json
import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path

from engine.retained_continuation import require,digest,git,completed,historical
from engine.runtime_paths import shared_state_database,runtime_grant_path
from engine.session_retirement import retirement
from engine.state import ExecutionStateStore


def stage_proof(root,store,env,active,effect,last,candidate,tests,effects,new_key):
    from engine.approvals import ApprovalStore
    from engine.grants import envelope_fingerprint
    from tools.quality.evaluate_rules import assessment_fingerprint
    tid=active['task_id'];path=Path(candidate['worktree_path']);payload=active['resolved_input']
    stage=store.get_execution_by_key(effect+':native:stage')
    require(stage is not None and stage.status=='reconciliation_required' and stage.current_step is None
            and stage.task.get('workflow',{}).get('id')=='skill-development-prepare_changeset'
            and len(stage.steps)==1 and last.get('detail',{}).get('execution_id')==stage.execution_id,
            'stage_denial_receipt_invalid')
    outcome=stage.steps[0]['checkpoint']['last_outcome'];evidence=outcome['evidence']
    require(outcome['status']=='denied' and outcome['error']['code']=='permission_denied'
            and evidence['binding']=='tools.git.stage:run' and evidence['output_sha256'] is None
            and evidence['permission_decisions']==[{'decision':'deny','permission':'git.stage','reason_code':'trusted_runtime_write_denied'}],
            'stage_denial_not_pre_dispatch')
    actual=stage.task['input']
    require(actual=={'workspace_id':'rig-build','workspace_root':env['workspace_root'],
                     'repository_path':str(path),'expected_repository_id':candidate['repository_id'],
                     'expected_branch':candidate['branch'],'allowed_paths':sorted(payload['coding']['edit_scope'])},
            'stage_denial_scope_changed')
    quality_keys=[k for k in effects if k.startswith('quality:')]
    require(len(quality_keys)==1 and set(effects)<={'bounded','assessment-preparation','stage',quality_keys[0]},
            'stage_denial_additional_effects')
    _,prep=completed(store,effect+':native:assessment-preparation','skill-quality-prepare_review')
    qrec,qout=completed(store,effect+':native:'+quality_keys[0],'skill-quality-evaluate_gate')
    q=qrec.task['input']['request'];fp=last['source_fingerprint']
    ref=tests['record_ref']
    require(quality_keys[0]=='quality:'+hashlib.sha256(json.dumps(q,sort_keys=True).encode()).hexdigest()
            and prep['status']=='prepared' and prep['report']['source_fingerprint']==fp
            and qout['status']=='passed' and qout['reason_code']=='all_mandatory_checks_passed'
            and qout['evaluation']['status']=='passed' and q['task_id']==tid and q['source_root']==str(path)
            and q['source_fingerprint']==q['current_source_fingerprint']==fp
            and any(c['category']=='tests' and c['evidence_ref']==ref and c['status']=='passed' for c in q['checks']),
            'stage_denial_quality_receipt_invalid')
    artifacts={}
    for c in q['checks']:
        f=path/c['evidence_ref']
        require(f.is_relative_to(path) and f.resolve(strict=True)==f and 'evidence' in f.relative_to(path).parts,
                'stage_denial_evidence_path_invalid')
        artifacts[c['evidence_ref']]=f.read_bytes()
    approval=ApprovalStore(Path(store.database).parent/'approvals.db').lookup(q['assessment_approval_ref'])
    require(approval is not None and approval['action']=='quality.assess' and approval['principal']=='quality'
            and approval['resource']=={'resource':'quality_assessment','task_id':tid}
            and approval['source_fingerprint']==approval['target_fingerprint']==fp
            and approval['fingerprint']==assessment_fingerprint(q,artifacts)
            and q['assessment_approval_ref']==env['session_id']+'-quality',
            'stage_denial_quality_approval_invalid')
    # No index writes took place in the denied session. Only subsequent exact
    # registered stage/commit receipts can account for later staged state.
    cached=git(path,'diff','--cached','--name-only')
    if cached:
        require(new_key is not None,'stage_denial_index_not_empty')
        _,out=completed(store,new_key+':stage','skill-development-prepare_changeset')
        from engine.evidence import source_fingerprint
        require(out['status']=='staged' and set(cached.splitlines())==set(out['staged_paths'])
                and not git(path,'diff','--name-only','--',*out['staged_paths'])
                and source_fingerprint(path,paths=out['staged_paths'])==out['source_fingerprint'],
                'stage_denial_successor_index_unproven')
    releases=released_envelopes(root, (env,active['plan']['task_envelope']))
    return {'stage_execution_id':stage.execution_id,'stage_input':actual,'denial':outcome,
            'quality_execution_id':qrec.execution_id,'quality_output':qout,'quality_approval':dict(approval),
            'released':releases}


def released_envelopes(root, envelopes):
    from engine.grants import envelope_fingerprint
    inventory=runtime_grant_path(root)
    require(inventory.is_file() and inventory.resolve(strict=True)==inventory,'stage_denial_grants_missing')
    grants=json.loads(inventory.read_text())['grants']
    releases=[]
    for envelope in envelopes:
        fingerprint=envelope_fingerprint(envelope);prefix='envelope-'+fingerprint+'-'
        receipt=inventory.parent/'history'/('released-'+fingerprint+'.json')
        require(receipt.is_file() and receipt.resolve(strict=True)==receipt,'stage_denial_release_missing')
        release=json.loads(receipt.read_text())
        require(release['envelope_fingerprint']==fingerprint
                and set(release['released_grant_ids'])=={prefix+str(i) for i,c in enumerate(envelope['capabilities']) if c.get('activation','session')==envelope.get('authority_role','session')}
                and not any(g['grant_id'].startswith(prefix) for g in grants),'stage_denial_grants_still_installed')
        releases.append(release)
    return releases

def audit(root,sid):
    store=ExecutionStateStore(shared_state_database(root))
    proof,env,payload,candidate,tests,claim,targets=historical(root,store,sid,stage_review=True)
    return {'status':'stage_denial_retirement_review_required','proof':proof,'review_digest':digest(proof),
            'candidate':candidate['worktree_path'],'quality_approval_preserved':True,'provider_invocations':0,
            'retirement':retirement(store.database,sid)}


def retire(root,sid,owner,confirmed):
    from engine.quality_commission import locked,owner_required
    from engine.proposal_retention import private_state_database
    from engine.git_source_identity import verify_checkout
    owner_required(owner);db=shared_state_database(root)
    require(private_state_database(db) and verify_checkout(root,git(root,'rev-parse','HEAD')),
            'stage_denial_private_clean_controller_required')
    with locked(root,sid):
        review=audit(root,sid)
        require(review['review_digest']==confirmed,'stage_denial_review_digest_mismatch')
        prior=retirement(db,sid)
        if prior:
            require(prior.get('review_digest')==confirmed,'stage_denial_retirement_mismatch')
            return prior
        receipt={'status':'retired','kind':'pre_dispatch_stage_denial_zero_provider','session_id':sid,
                 'execution_id':review['proof']['old_execution_id'],'review_digest':confirmed,'retired_by':owner,
                 'retired_at':datetime.now(timezone.utc).isoformat(),'provider_invocations':0,
                 'historical_records_modified':False,'claim_mutation':False}
        with closing(sqlite3.connect(db,timeout=10)) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
            c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(sid,json.dumps(receipt,sort_keys=True)))
        return receipt


if __name__=='__main__':
    import argparse,sys
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    a=sub.add_parser('audit');a.add_argument('session_id')
    r=sub.add_parser('retire');r.add_argument('session_id');r.add_argument('--approved-by',required=True);r.add_argument('--confirm-digest',required=True)
    args=parser.parse_args();root=Path(__file__).resolve().parents[1]
    try:
        result=audit(root,args.session_id) if args.command=='audit' else retire(root,args.session_id,args.approved_by,args.confirm_digest)
        print(json.dumps(result,indent=2))
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,sqlite3.Error) as exc:
        print(json.dumps({'status':'blocked','reason_code':str(exc),'provider_invocations':0}));sys.exit(2)
