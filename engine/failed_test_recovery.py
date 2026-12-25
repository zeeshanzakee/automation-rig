"""Prove an expired zero-provider test failure before fresh Git adoption.

The failed test receipt is never reconciled as passing, replayed or edited.
Only this exact, observed loopback incompatibility is eligible.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import xml.etree.ElementTree as ET

from engine.runtime_paths import shared_state_database
from engine.state import ExecutionStateStore
from engine.test_network import profile
from engine.retained_continuation import zero_handover_accounting


def derive_retry(root, original, changes, original_env, retry_session, *, passing=False):
    from engine.retained_proposal_recovery import require, git, sha, ID, digest, _record
    from engine.external_change import compile_change, is_external, ZERO_BUDGET
    from engine.evidence import _excluded
    from pathlib import PurePosixPath
    require(ID.fullmatch(retry_session) and retry_session!=original['old_session'],
            'retest_session_identity_invalid')
    db=shared_state_database(root);old=_record(db,retry_session);env=old.task['envelope']
    expiry=datetime.fromisoformat(env['expires_at'].replace('Z','+00:00')).timestamp()
    require((passing or expiry<datetime.now(timezone.utc).timestamp()) and old.status=='interrupted'
            and old.current_step is None and not old.task.get('cancel_requested'),
            'retest_expired_quiescent_session_required')
    cp=old.steps[0]['checkpoint'];active=cp.get('active') or {};tid=original['task_id']
    require(env['session_id']==retry_session and env['task_allowlist']==[tid]
            and cp['reason_code']==('bounded_execution_reconciliation_required:' if passing else 'tool_business_outcome_unsuccessful:')+tid
            and not cp['completed'] and active.get('phase')=='selected' and active['task_id']==tid
            and env['coordination']==original_env['coordination']
            and env['workspace_root']==original_env['workspace_root']
            and env['limits']['max_provider_invocations']==0 and not env['limits']['paid_api_fallback'],
            'retest_checkpoint_mismatch')
    claim=active['remote_claim']
    require(claim['session_id']==retry_session and claim['task_id']==tid
            and claim['machine_id']==original['old_claim']['machine_id']
            and claim['feature_branch']==original['old_claim']['feature_branch']
            and git(root,'rev-parse',claim['commit']+'^')==original['old_claim']['commit'],
            'retest_claim_lineage_mismatch')
    key='continuation:'+retry_session;effect=key+':story:'+tid
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row
        rows=list(c.execute('SELECT * FROM executions WHERE substr(idempotency_key,1,?)=?',
                            (len(key)+1,key+':')))
        require(all(row['current_step'] is None and row['status'] in
                    {'completed','interrupted','pending','reconciliation_required'} for row in rows)
                and not c.execute('SELECT 1 FROM ai_execution_leases').fetchone(),
                'retest_old_effect_active')
        records={r['idempotency_key']:ExecutionStateStore._record(r) for r in rows}
        require(not any(k.startswith(effect+':native:'+suffix) for k in records
                        for suffix in ('quality','stage','commit','integration-worktree','merge','postcheck','reconcile','metadata')),
                'retest_origin_already_advanced')
        test=records.get(effect+':native:test');impl=records.get(effect+':native:implement')
        require(test is not None and test.status==('completed' if passing else 'reconciliation_required') and test.steps
                and impl is not None and impl.status=='completed' and impl.steps,
                'retest_receipts_missing')
    require(test.task['workflow']['id']=='skill-testing-execute_retained' and
            impl.task['workflow']['id']=='skill-development-implement',
            'retest_receipt_workflow_mismatch')
    # The existing zero-effect accounting helper also verifies absent provider
    # events and the exact unsettled story reservation.
    from types import SimpleNamespace
    ledger=zero_handover_accounting(SimpleNamespace(database=db),key,effect,expiry,allow_unexpired=passing)
    payload=active['resolved_input'];coding=payload['coding'];external=coding['deterministic_edit']
    base=env['initial_baseline_sha'];candidate=Path(payload['worktree']['target_path'])
    require(is_external(external) and coding['budget']==ZERO_BUDGET and payload['max_ai_invocations']==0
            and external['changes']==changes and external['baseline_commit']==base
            and compile_change(root,base,external['origin_commit'],coding['edit_scope'])==external
            and candidate.resolve(strict=True)==candidate and candidate.is_relative_to(Path(env['worktree_root']))
            and git(candidate,'rev-parse','HEAD')==base and claim['base_commit']==base
            and git(candidate,'rev-parse','--path-format=absolute','--git-common-dir')==
                git(root,'rev-parse','--path-format=absolute','--git-common-dir'),
            'retest_external_proposal_mismatch')
    archive='rig/archive/proposal-'+retry_session+'/'+tid.lower()
    require(git(candidate,'branch','--show-current') in {claim['feature_branch'],archive}
            and not git(candidate,'diff','--cached','--name-only')
            and set(git(candidate,'diff','--name-only','HEAD','--').splitlines())=={c['path'] for c in changes},
            'retest_candidate_scope_changed')
    for change in changes:
        path=candidate/change['path']
        require(path.is_file() and path.resolve(strict=True)==path
                and path.read_bytes()==change['content'].encode(),'retest_candidate_bytes_changed')
    out=impl.steps[-1]['checkpoint']['output']
    require(out['status']=='succeeded' and out['ai_invocations']==0
            and {f['path']:f['sha256'] for f in out['changed_files']}==
                {c['path']:sha(c['content'].encode()) for c in changes},'retest_implementation_receipt_mismatch')
    if passing:
        from engine.passing_test_recovery import passing_proof
        return passing_proof(root, original, env, payload, old, active, records, effect,
                             test, out, claim, candidate, archive, ledger),env,payload
    step=test.steps[-1];tc=step['checkpoint'];inp=tc['input']
    require(step['status']=='reconciliation_required' and
            tc['last_outcome']['error']['business_status']=='failed'
            and tc['last_outcome']['error']['code']=='tool_business_outcome_unsuccessful'
            and inp==test.task['input']
            and inp['workspace_root']==str(candidate) and inp['task_id']==tid
            and profile(tid,inp['test_targets']) is not None
            and re.fullmatch('[a-f0-9]{24}',inp['evidence_label']),
            'retest_failed_test_receipt_mismatch')
    label=inp['evidence_label'];rel=f'rig-build/builds/{tid.split(".")[0]}/evidence/noah-test-run-{tid}-{label}.xml'
    report=candidate/rel
    require(report.is_file() and report.resolve(strict=True)==report and report.stat().st_size<=8_000_000,
            'retest_junit_missing')
    raw=report.read_bytes()
    require(b'<!DOCTYPE' not in raw.upper() and b'<!ENTITY' not in raw.upper(),'retest_junit_invalid')
    failures=[]
    try: document=ET.fromstring(raw)
    except ET.ParseError as exc: raise ValueError('retest_junit_invalid') from exc
    for case in document.iter('testcase'):
        for kind in ('failure','error'):
            for node in case.findall(kind):
                message=node.get('message','')
                match=re.fullmatch(r'PermissionError: \[Errno 1\] Dashboard port allocation permission denied: (\d+)',message)
                require(kind=='failure' and match and int(match[1]) in profile(tid)
                        and 'Operation not permitted' in (node.text or ''),
                        'retest_unrelated_failure')
                failures.append(case.get('name'))
    require(len(failures)==len(set(failures)) and set(failures)=={
        'test_provision','test_dashboard_transport_without_deprecation_warning',
        'test_scope_and_invalid_edit','test_concurrent_project_provisioning_persists_distinct_ports'},
        'retest_failure_set_mismatch')
    require(all(p==rel or _excluded(PurePosixPath(p)) for p in
                git(candidate,'ls-files','--others','--exclude-standard').splitlines()),
            'retest_unrelated_candidate_files')
    proof={**original,'original_session':original['old_session'],'old_session':retry_session,
           'old_execution':old.execution_id,'candidate':str(candidate),'archive_branch':archive,
           'old_claim':{k:claim[k] for k in ('commit','machine_id','session_id','feature_branch')},
           'failed_test_execution':test.execution_id,'failed_junit_sha256':sha(raw),
           'failed_test_names':sorted(failures),'zero_provider_accounting_sha256':ledger,
           'failed_receipt_sha256':digest({'checkpoint':tc,'implementation':out,'claim':claim})}
    return proof,env,payload
