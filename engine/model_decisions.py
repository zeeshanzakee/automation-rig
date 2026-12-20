"""Durable owner decision queue for model retry recommendations.

This does not create an AI gateway approval, change an active execution plan, or
retry an ambiguous effect. The native coordinator must reconcile the previous
attempt and obtain applicable authority before dispatching another invocation.
"""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from engine.events import enqueue_event

PENDING={'request_model_upgrade','request_provider_change','request_budget_extension'}

class ModelDecisionStore:
    def __init__(self,database):
        self.database=Path(database)
        self.database.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with closing(self._connect()) as db,db:
            db.execute('''CREATE TABLE IF NOT EXISTS model_route_decisions (
                decision_id TEXT PRIMARY KEY, attempt_id TEXT UNIQUE NOT NULL,
                request_json TEXT NOT NULL, status TEXT NOT NULL,
                resolution_json TEXT, created_at TEXT NOT NULL)''')
    def _connect(self):
        db=sqlite3.connect(self.database,timeout=10);db.row_factory=sqlite3.Row;return db
    def request(self,decision,*,attempt_id,machine_id,evidence_ref):
        if decision.get('decision') not in PENDING or decision.get('approval_required') is not True:raise ValueError('approval_recommendation_required')
        # Deliberate whitelist: no raw prompts, code, credentials or free-form logs.
        selected=decision.get('selected') or {}
        row={k:decision[k] for k in ('task_id','agent_id','operation','policy_version','complexity_score','complexity_tier','attempt','decision','reason_codes')}
        row.update(attempt_id=attempt_id,machine_id=machine_id,evidence_ref=evidence_ref,
                   selected={k:selected[k] for k in ('profile','provider','model','transport','billing','max_input_tokens','max_output_tokens','max_seconds') if k in selected})
        if not all(isinstance(x,str) and 0<len(x)<=512 for x in (attempt_id,machine_id,evidence_ref)):raise ValueError('invalid_decision_identity')
        payload=json.dumps(row,sort_keys=True,separators=(',',':'))
        with closing(self._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT * FROM model_route_decisions WHERE attempt_id=?',(attempt_id,)).fetchone()
            if current:
                if current['request_json']!=payload:raise ValueError('routing_decision_identity_conflict')
                return current['decision_id']
            identity=uuid.uuid4().hex
            db.execute('INSERT INTO model_route_decisions VALUES (?,?,?,?,?,?)',(identity,attempt_id,payload,'awaiting_model_decision',None,datetime.now(timezone.utc).isoformat()))
            enqueue_event(db,'ai.model_decision_requested','rig-build',{**row,'decision_id':identity,'workspace_id':'rig-build','actor_id':row['agent_id']})
            return identity
    def resolve(self,decision_id,*,action,operator):
        if action not in {'approve','reject','defer'} or not isinstance(operator,str) or not operator.strip() or len(operator)>200:raise ValueError('invalid_owner_decision')
        with closing(self._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT * FROM model_route_decisions WHERE decision_id=?',(decision_id,)).fetchone()
            if not current or current['status']!='awaiting_model_decision':raise ValueError('decision_not_pending')
            request=json.loads(current['request_json'])
            resolution={'action':action,'operator':operator,'resolved_at':datetime.now(timezone.utc).isoformat(),'provider_authority_issued':False}
            db.execute('UPDATE model_route_decisions SET status=?, resolution_json=? WHERE decision_id=?',({'approve':'approved','reject':'rejected','defer':'deferred'}[action],json.dumps(resolution),decision_id))
            enqueue_event(db,'ai.model_decision_resolved','rig-build',{'decision_id':decision_id,'task_id':request['task_id'],
                          'workspace_id':'rig-build','actor_id':request['agent_id'],'attempt_id':current['attempt_id'],**resolution})
            return resolution
    def list(self):
        with closing(self._connect()) as db:
            return [{'decision_id':r['decision_id'],'status':r['status'],'request':json.loads(r['request_json']),
                     'resolution':json.loads(r['resolution_json']) if r['resolution_json'] else None} for r in db.execute('SELECT * FROM model_route_decisions ORDER BY created_at, decision_id')]


def main(argv=None):
    import argparse
    from engine.runtime_paths import shared_state_database
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('list')
    r=sub.add_parser('request');r.add_argument('decision',type=Path);r.add_argument('--attempt-id',required=True);r.add_argument('--machine-id',required=True);r.add_argument('--evidence-ref',required=True)
    r=sub.add_parser('resolve');r.add_argument('decision_id');r.add_argument('--action',choices=['approve','reject','defer'],required=True);r.add_argument('--operator',required=True)
    a=p.parse_args(argv);db=shared_state_database(Path(__file__).resolve().parents[1])
    if a.command=='list' and not db.exists():print('[]');return 0
    try:
        store=ModelDecisionStore(db)
        if a.command=='list':result=store.list()
        elif a.command=='request':result={'decision_id':store.request(json.loads(a.decision.read_text()),attempt_id=a.attempt_id,machine_id=a.machine_id,evidence_ref=a.evidence_ref)}
        else:result=store.resolve(a.decision_id,action=a.action,operator=a.operator)
        print(json.dumps(result,indent=2));return 0
    except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
        print(json.dumps({'status':'blocked','reason':type(exc).__name__}));return 2

if __name__=='__main__':raise SystemExit(main())
