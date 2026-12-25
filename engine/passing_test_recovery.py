"""Early, owner-reviewed retirement of a quiescent zero-provider node-ID failure.

Historical execution, accounting and Noah evidence remain unchanged. A fresh
Git adoption on the corrected controller must pass all ordinary gates again.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3

from engine.runtime_paths import shared_state_database, runtime_grant_path
from engine.session_retirement import retirement


def passing_proof(root, previous, env, payload, old, active, records, effect,
                  test, implementation, claim, candidate, archive, ledger):
    from engine.retained_proposal_recovery import require, digest, sha, git
    from engine.evidence import source_fingerprint, _excluded
    from engine.regression import validate_candidate_test_run, _passing_nodes, canonical_test_node
    from engine.backlog import flatten_items
    from engine.grants import envelope_fingerprint

    tid=previous['task_id'];sid=env['session_id']
    native=records.get(effect);bounded=records.get(effect+':native:bounded')
    require(native is not None and native.status=='interrupted' and native.steps
            and native.task.get('workflow',{}).get('id')=='engineering_story'
            and native.task['input']==payload and bounded is not None and bounded.status=='pending',
            'passing_recovery_native_boundary_invalid')
    last=native.steps[0]['checkpoint']['last_native_result']
    require(last.get('status')=='blocked' and last.get('reason_code')=='bounded_execution_reconciliation_required'
            and last.get('detail')=='candidate_test_gate:mandatory_test_nodes_missing'
            and last.get('execution_id')==bounded.execution_id and last.get('task_id')==tid
            and last.get('ai_invocations')==0 and last.get('integration_performed') is False
            and last.get('lifecycle_changed') is False,
            'passing_recovery_reason_mismatch')
    child=active['plan']['task_envelope']
    def external_only(e):
        return (all(e['limits'].get(k)==0 for k in ('max_provider_invocations','max_input_tokens',
                                                    'max_output_tokens','max_cost_microusd'))
                and e['limits'].get('paid_api_fallback') is False
                and all(not c['permission'].startswith('ai.')
                        and (c['scope'].get('tool_id')!='ai.execute_coding_task'
                             or c['permission'] in {'filesystem.read','filesystem.write','filesystem.create'})
                        for c in e['capabilities']))
    require(external_only(env) and external_only(child)
            and child['task_allowlist']==[tid] and child['controller_commit']==env['controller_commit']
            and all(s['status']=='completed' for s in test.steps),
            'passing_recovery_authority_invalid')
    out=test.steps[-1]['checkpoint']['output'];record=out['evidence_record'];ref=out['record_ref']
    evidence=candidate/ref
    require(out['status']=='passed' and test.task['input']['workspace_root']==str(candidate)
            and test.task['input']['task_id']==tid and record['actor']=='Noah'
            and evidence.is_relative_to(candidate) and evidence.resolve(strict=True)==evidence
            and json.loads(evidence.read_text())==record,
            'passing_recovery_test_receipt_invalid')
    source=source_fingerprint(candidate)
    require(validate_candidate_test_run(candidate,root,tid,record,source=source)['status']=='eligible',
            'passing_recovery_corrected_gate_not_passed')
    # Also prove the precise old mismatch, from the pinned policy, not the
    # current policy or basename guesses. Both catalogues are tracked.
    base=env['controller_commit']
    def policy(rel):
        return json.loads(git(root,'show',base+':'+rel))
    task=next(t for t in flatten_items(policy('rig-build/backlog.json')) if t['id']==tid)
    specs=policy('rig-build/requirements/test_specifications.json')['items']
    required={case['pytest_node_id'] for spec in specs if spec['id'] in task['test_refs']
              for case in spec['cases']}
    junit=(candidate/record['junit_xml']['path']).read_bytes()
    passed=_passing_nodes(junit)
    missing=required-passed
    require(bool(missing) and all(canonical_test_node(n) in passed and canonical_test_node(n)!=n for n in missing),
            'passing_recovery_not_identity_only')
    require(all(_excluded(PurePosixPath(p)) for p in
                git(candidate,'ls-files','--others','--exclude-standard').splitlines()),
            'passing_recovery_unrelated_candidate_files')
    # Stop() and the operator wrapper must have actually released both exact
    # envelopes. The private inventory is scoped to this controller checkout.
    inventory=runtime_grant_path(root)
    require(inventory.is_file() and inventory.resolve(strict=True)==inventory,
            'passing_recovery_grant_inventory_missing')
    grants=json.loads(inventory.read_text())['grants']
    fingerprints=[envelope_fingerprint(e) for e in (env,child)]
    for envelope,fingerprint in zip((env,child),fingerprints):
        prefix='envelope-'+fingerprint+'-'
        receipt=inventory.parent/'history'/('released-'+fingerprint+'.json')
        require(receipt.is_file() and receipt.resolve(strict=True)==receipt,
                'passing_recovery_grant_release_missing')
        release=json.loads(receipt.read_text())
        require(release['envelope_fingerprint']==fingerprint
                and set(release['released_grant_ids'])=={prefix+str(i) for i,c in enumerate(envelope['capabilities']) if c.get('activation','session')==envelope.get('authority_role','session')}
                and not any(g['grant_id'].startswith(prefix) for g in grants),
                'passing_recovery_grants_still_installed')
    return {**previous,'previous_recovery_session':previous['old_session'],
            'previous_recovery_proof_sha256':digest(previous),'old_session':sid,
            'old_execution':old.execution_id,'candidate':str(candidate),'archive_branch':archive,
            'old_claim':{k:claim[k] for k in ('commit','machine_id','session_id','feature_branch')},
            'passing_test_execution':test.execution_id,'bounded_execution':bounded.execution_id,
            'passing_test_evidence_ref':ref,'passing_test_evidence_sha256':sha(evidence.read_bytes()),
            'passing_junit_sha256':sha(junit),'passing_source_sha256':source['digest'],
            'normalised_missing_nodes':sorted(missing),'passing_count':len(passed),
            'passing_zero_provider_accounting_sha256':ledger,
            'passing_receipt_sha256':digest({'native':last,'test':out,'implementation':implementation,
                                             'claim':claim,'parent':env,'child':child})}


def retire_passing(root, original_session, retry_session, passing_session, owner, review_digest):
    from engine.retained_proposal_recovery import recovery_origin, require, digest, ID
    from engine.platform_support import posix_locks
    require(ID.fullmatch(passing_session) and owner and owner not in
            {'operator_runtime','development','delivery','testing','quality'}, 'human_owner_required')
    db=shared_state_database(root)
    key='continuation:'+passing_session
    fcntl=posix_locks();fds=[]
    try:
        for lock in (db.parent/f'operator-session-{passing_session}.lock',
                     db.parent/('continuation-'+hashlib.sha256(key.encode()).hexdigest()+'.lock')):
            fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);fds.append(fd)
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise ValueError('session_writer_active') from exc
        proof,*_=recovery_origin(root,original_session,retry_session=retry_session,passing_session=passing_session)
        require(digest(proof)==review_digest,'proposal_review_digest_mismatch')
        prior=retirement(db,passing_session)
        if prior:
            require(prior.get('review_digest')==review_digest,'passing_recovery_retirement_mismatch')
            return prior
        receipt={'status':'retired','kind':'passing_test_zero_provider','session_id':passing_session,
                 'execution_id':proof['old_execution'],'review_digest':review_digest,'retired_by':owner,
                 'retired_at':datetime.now(timezone.utc).isoformat(),'provider_invocations':0,
                 'historical_records_modified':False,'claim_mutation':False}
        with closing(sqlite3.connect(db,timeout=10)) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
            c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(passing_session,json.dumps(receipt,sort_keys=True)))
        return receipt
    finally:
        for fd in reversed(fds):os.close(fd)
