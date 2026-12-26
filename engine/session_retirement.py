"""Retire an expired known-overrun session without mutating its history.

Retirement does not release/transfer claims, accept artifacts or permit replay.
Only a local owner can append a retirement receipt after confirming its ID.
"""
from contextlib import closing
from datetime import datetime, timezone
from engine.platform_support import posix_locks
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from engine.budgets import DurableBudgetStore
from engine.proposal_retention import private_state_database
from engine.state import ExecutionStateStore


def _require(value, reason):
    if not value:
        raise ValueError(reason)


def retirement(database, session_id):
    with closing(sqlite3.connect(Path(database).resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='continuation_retirements'").fetchone():
            return None
        row=c.execute('SELECT receipt_json FROM continuation_retirements WHERE session_id=?',(session_id,)).fetchone()
        return json.loads(row[0]) if row else None


def preview_retirement(database, session_id, *, allow_unexpired=False):
    _require(re.fullmatch(r'[A-Za-z0-9_-]{1,60}',session_id), 'invalid_session_id')
    _require(private_state_database(Path(database)), 'private_state_database_required')
    previous=retirement(database,session_id)
    if previous:
        return previous
    key='continuation:'+session_id
    with closing(sqlite3.connect(Path(database).resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row
        row=c.execute('SELECT * FROM executions WHERE idempotency_key=?',(key,)).fetchone()
        _require(row is not None and row['status']=='interrupted' and row['current_step'] is None,
                 'interrupted_session_required')
        run=ExecutionStateStore._record(row)
        cp=run.steps[0]['checkpoint'];active=cp.get('active') or {}
        expiry=datetime.fromisoformat(run.task['envelope']['expires_at'].replace('Z','+00:00')).timestamp()
        _require(allow_unexpired or expiry<datetime.now(timezone.utc).timestamp(), 'expired_session_required')
        budget_row=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(key,)).fetchone()
        _require(budget_row is not None and budget_row['expires_at']==expiry,'session_budget_identity_mismatch')
        view=DurableBudgetStore._session_usage_view(c,budget_row)
        _require(view['accounting_state']=='known_overrun' and not view['pending_provider_effects']
                 and not view['unknown_provider_effects'],'known_settled_overrun_required')
        effects=[r['effect_key'] for r in c.execute('SELECT * FROM continuation_reservations WHERE session_id=?',(key,))
                 if json.loads(r['reservation_json'])['invocations']]
        _require(len(effects)==view['invocations'] and all(e.startswith('provider:') for e in effects),
                 'provider_reservation_identity_mismatch')
        provider_ids=[e.removeprefix('provider:') for e in effects]
        _require(not c.execute('SELECT 1 FROM ai_execution_leases').fetchone(),'provider_lease_active')
        usage={eid:[] for eid in provider_ids}
        for row in c.execute('SELECT payload_json FROM usage_event_keys'):
            event=json.loads(row[0])
            if event.get('execution_id') in usage:usage[event['execution_id']].append(event)
        for execution_id in provider_ids:
            entry=c.execute('SELECT * FROM ai_budget_executions WHERE execution_id=?',(execution_id,)).fetchone()
            _require(entry is not None and entry['in_flight']==0 and entry['generation_attempts']==1,
                     'provider_not_quiescent')
            events=usage[execution_id]
            _require(len(events)==2 and {e['status'] for e in events}=={'started','succeeded'}
                     and all(e['attempt_id']==execution_id+':1' and e['transport']=='cli'
                             and e['billing_type']=='subscription' for e in events),'provider_usage_not_confirmed')
            actual=json.loads(c.execute('SELECT actual_json FROM continuation_reservations WHERE session_id=? AND effect_key=?',
                                         (key,'provider:'+execution_id)).fetchone()[0])
            final=next(e for e in events if e['status']=='succeeded')
            _require(all(final.get(k)==actual.get(k) and type(final.get(k)) is int
                         for k in ('input_tokens','output_tokens')), 'provider_usage_mismatch')
        return {'status':'retirement_review_required','session_id':session_id,'execution_id':run.execution_id,
                'reason_code':cp.get('reason_code'),'active_task_id':active.get('task_id'),
                'expires_at':run.task['envelope']['expires_at'],'accounting_state':view['accounting_state'],
                'actual_reported':view['actual_reported'],'known_overruns':view['known_overruns'],
                'reserved_exposure':view['reserved_exposure'],'provider_execution_ids':provider_ids,
                'retained_claim':active.get('remote_claim'),'other_retained_claims':cp.get('retained_remote_claims',{}),
                'retained_candidate':(active.get('plan') or {}).get('input',{}).get('worktree',{}).get('target_path'),
                'claim_mutation':False,'provider_replay':False,'historical_records_modified':False}


def retire(database, session_id, execution_id, owner):
    fcntl = posix_locks()
    database=Path(database).resolve(strict=True)
    _require(re.fullmatch(r'[A-Za-z0-9_-]{1,60}',session_id),'invalid_session_id')
    _require(owner and owner not in {'operator_runtime','development','delivery','testing','quality'},
             'human_owner_required')
    key='continuation:'+session_id
    locks=[database.parent/f'operator-session-{session_id}.lock',
           database.parent/('continuation-'+hashlib.sha256(key.encode()).hexdigest()+'.lock')]
    fds=[]
    try:
        for lock in locks:
            fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);fds.append(fd)
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise ValueError('session_writer_active') from exc
        review=preview_retirement(database,session_id)
        _require(review['execution_id']==execution_id,'reviewed_execution_identity_mismatch')
        if review['status']=='retired':return review
        receipt={**review,'status':'retired','retired_by':owner,'retired_at':datetime.now(timezone.utc).isoformat()}
        with closing(sqlite3.connect(database,timeout=10)) as c, c:
            c.execute('CREATE TABLE IF NOT EXISTS continuation_retirements(session_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)')
            c.execute('INSERT INTO continuation_retirements VALUES(?,?)',(session_id,json.dumps(receipt,sort_keys=True)))
        return receipt
    finally:
        for fd in reversed(fds):os.close(fd)
