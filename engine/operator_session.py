"""Local owner interface to the registered continuation runtime.

Only a trusted host operator runs this module. It never creates independent
quality, merge, acceptance or release approvals. Exact provider-use approvals
require explicit human confirmation. No agent tool binds to it.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker
from engine.registry import ROOT
from engine.grants import (GrantStoreError, LazyGrantStore, envelope_fingerprint,
                           provision_operating_envelope, release_operating_envelope)
from engine.runtime_paths import runtime_grant_path, shared_state_root, shared_state_database
from engine.approvals import ApprovalStore
from engine.state import ExecutionStateStore


def validate_envelope(value, root=ROOT):
    root=Path(root).resolve()
    schema=json.loads((root/'contracts/operating-envelope.v1.schema.json').read_text())
    if not Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(value):
        raise ValueError('operating_envelope_invalid')
    from engine.machine_policy import verify_binding
    verify_binding(root,value)
    return value


def load_envelope(path, root=ROOT):
    return validate_envelope(json.loads(Path(path).read_text()),root)


def approval_preview(envelope, root=ROOT):
    return {'envelope_fingerprint':envelope_fingerprint(envelope),
            'resource':{'resource':'runtime_grants','session_id':envelope['session_id'],
                        'path':str(runtime_grant_path(root))},
            'approval_mode':envelope.get('approval_mode','per_capability'),
            'capability_count':len(envelope['capabilities']), 'envelope':envelope}


def approve_envelope(envelope, *, approval_ref, approved_by, confirm_digest, root=ROOT):
    """Record only explicit human authority for this exact operational envelope."""
    validate_envelope(envelope,root)
    preview=approval_preview(envelope,root)
    if confirm_digest!=preview['envelope_fingerprint']:
        raise ValueError('reviewed_envelope_identity_mismatch')
    if envelope.get('approval_mode')!='envelope':
        raise ValueError('single_approval_mode_required')
    if not approved_by or approved_by=='operator_runtime':
        raise ValueError('human_operator_required')
    now=datetime.now(timezone.utc)
    if datetime.fromisoformat(envelope['expires_at'].replace('Z','+00:00'))<=now:
        raise ValueError('operating_envelope_expired')
    parent=shared_state_database(root).parent
    parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    store=ApprovalStore(parent/'approvals.db')
    return store.record({'approval_ref':approval_ref,'approval_kind':'permission_grant',
        'principal':'operator_runtime','action':'filesystem.write','resource':preview['resource'],
        'fingerprint':preview['envelope_fingerprint'],'source_fingerprint':envelope['source_fingerprint'],
        'target_fingerprint':envelope['target_fingerprint'],'approved_by':approved_by,
        'rationale':'Owner explicitly reviewed the complete finite operating envelope.',
        'created_at':now.isoformat(),'expires_at':envelope['expires_at']}).to_dict()


def run_session(envelope, source_root, *, approval_ref, root=ROOT):
    """Provision, invoke native continuation and revoke parent grants on return.

    Child authority and decisions remain the native controller's responsibility.
    Direct native invocations must not run concurrently with this owner wrapper.
    """
    from engine.platform_support import posix_locks, NativePlatformUnavailable
    try:
        fcntl = posix_locks()
    except NativePlatformUnavailable:
        return {'status':'blocked','reason_code':'platform_native_effects_unavailable'}
    import os
    from engine.regression import trusted_approval_store
    from engine.self_build import continue_backlog
    root=Path(root).resolve()
    if envelope.get('authority_role','session')!='session':
        raise ValueError('session_envelope_required')
    source_root=Path(source_root).resolve(strict=True)
    db=shared_state_database(root)
    from engine.session_retirement import retirement
    if db.is_file() and retirement(db,envelope['session_id']):
        return {'status':'blocked','reason_code':'session_retired'}
    state=ExecutionStateStore(db)
    approvals=trusted_approval_store(root)
    if approvals is None:raise ValueError('approval_store_unavailable')
    lock=db.parent/f'operator-session-{envelope["session_id"]}.lock'
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return {'status':'blocked','reason_code':'operator_session_writer_active'}
        if retirement(db,envelope['session_id']):return {'status':'blocked','reason_code':'session_retired'}
        receipt=provision_operating_envelope(envelope,approval_ref=approval_ref,approval_store=approvals,repo_root=root)
        result=None
        try:
            result=continue_backlog(envelope,source_root,state_store=state,repo_root=root)
        finally:
            if not isinstance(result,dict) or result.get('reason_code')!='session_writer_active':
                cleanup=release_operating_envelope(receipt['envelope_fingerprint'],receipt['grant_ids'],repo_root=root)
            else:
                cleanup={'status':'not_released','reason_code':'native_writer_active'}
        result['operator_parent_cleanup']=cleanup
        record=state.get_execution_by_key('continuation:'+envelope['session_id'])
        if record and record.steps:
            active=record.steps[0].get('checkpoint',{}).get('active') or {}
            if active.get('receipt') and active.get('phase') not in {'selected','reconciled'}:
                result['operator_warning']='inspect_native_child_receipt_before_resuming'
        return result
    finally:os.close(fd)


def session_status(session_id, root=ROOT):
    """Read the owner-visible native checkpoint without re-provisioning authority."""
    if not shared_state_database(root).is_file():return {'status':'not_found'}
    record=ExecutionStateStore(shared_state_database(root)).get_execution_by_key('continuation:'+session_id)
    if record is None:return {'status':'not_found'}
    cp=record.steps[0].get('checkpoint',{}) if record.steps else {}
    active=cp.get('active') or {}
    from engine.session_retirement import retirement
    retired=retirement(shared_state_database(root),session_id)
    return {'status':'retired' if retired else record.status,'historical_status':record.status,'retirement':retired,'execution_id':record.execution_id,'completed':cp.get('completed',[]),
            'active_task_id':active.get('task_id'),'phase':active.get('phase'),'reason_code':cp.get('reason_code'),
            'excluded':cp.get('excluded',{}),'waiting_dependencies':cp.get('waiting_dependencies',{}),'priority_revision':cp.get('priority_revision'),
            'priority_warning':cp.get('priority_warning'),'active_remote_claim':active.get('remote_claim'),
            'retained_remote_claims':cp.get('retained_remote_claims',{}),
            'failure':(active.get('runtime_result') or {}).get('failure')}


def control_session(session_id, operation, root=ROOT):
    from engine.cli import _permission_check
    from engine.runtime import operate
    state=ExecutionStateStore(shared_state_database(root))
    record=state.get_execution_by_key('continuation:'+session_id)
    if record is None:return {'status':'not_found'}
    fingerprint=envelope_fingerprint(record.task['envelope'])
    check=_permission_check(LazyGrantStore(root),'operator_runtime','registered_workflow_runtime','rig-build',
                            approval_fingerprint=fingerprint,repo_root=root)
    return operate({'operation':operation,'execution_id':record.execution_id,'approval_fingerprint':fingerprint},
                   state_store=state,permission_check=check,repo_root=root)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('preview').add_argument('envelope',type=Path)
    approve=sub.add_parser('approve');approve.add_argument('envelope',type=Path)
    approve.add_argument('--approval-ref',required=True);approve.add_argument('--approved-by',required=True)
    approve.add_argument('--confirm-digest',required=True)
    goal=sub.add_parser('approve-goal');goal.add_argument('preview',type=Path)
    goal.add_argument('--approved-by',required=True);goal.add_argument('--confirm-digest',required=True)
    sub.add_parser('retire-preview').add_argument('session_id')
    retire=sub.add_parser('retire');retire.add_argument('session_id')
    retire.add_argument('--execution-id',required=True);retire.add_argument('--approved-by',required=True)
    for command in ('run','resume'):
        p=sub.add_parser(command);p.add_argument('envelope',type=Path)
        p.add_argument('--source-root',type=Path,required=True);p.add_argument('--approval-ref',required=True)
    for command in ('status','pause','cancel'):
        sub.add_parser(command).add_argument('session_id')
    args=parser.parse_args(argv)
    try:
        if args.command=='preview':result=approval_preview(load_envelope(args.envelope))
        elif args.command=='approve':result=approve_envelope(load_envelope(args.envelope),approval_ref=args.approval_ref,
             approved_by=args.approved_by,confirm_digest=args.confirm_digest)
        elif args.command in {'retire-preview','retire'}:
            from engine.session_retirement import preview_retirement, retire
            db=shared_state_database(ROOT)
            result=preview_retirement(db,args.session_id) if args.command=='retire-preview' else retire(db,args.session_id,args.execution_id,args.approved_by)
        elif args.command=='approve-goal':
            from engine.goal_authority import approve_goal
            result=approve_goal(args.preview,args.approved_by,args.confirm_digest,ROOT)
        elif args.command in {'run','resume'}:result=run_session(load_envelope(args.envelope),args.source_root,approval_ref=args.approval_ref)
        elif args.command=='status':result=session_status(args.session_id)
        else:result=control_session(args.session_id,args.command)
        print(json.dumps(result,indent=2))
        return 2 if result.get('status') in {'blocked','failed','denied','rejected','not_found'} else 0
    except (ValueError,OSError,RuntimeError,KeyError,TypeError) as exc:
        print(json.dumps({'status':'blocked','reason_code':exc.code if isinstance(exc,GrantStoreError) else str(exc) if isinstance(exc,ValueError) else type(exc).__name__}),file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
