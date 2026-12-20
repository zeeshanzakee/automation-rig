"""Durable fail-closed AI budget reservations and single-task execution lease."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from contextvars import ContextVar
from typing import Any

from engine.events import enqueue_event, ensure_outbox


class BudgetStoreError(RuntimeError):
    pass


# Trusted host context only; never populated by a tool's input payload.
session_budget_context = ContextVar('session_budget_context', default=None)


class DurableBudgetStore:
    """SQLite reservation ledger shared by all gateway processes.

    A crashed process leaves its lease and any in-flight attempt in place. The
    store deliberately blocks reuse until an operator reconciles that exposure.
    """

    def __init__(self, database: str | Path, gateway_id: str):
        if not isinstance(gateway_id, str) or not gateway_id:
            raise ValueError("gateway_id_required")
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.gateway_id = gateway_id
        with closing(self._connect()) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS ai_budget_executions (
                    execution_id TEXT PRIMARY KEY, budget_json TEXT NOT NULL,
                    gateway_id TEXT NOT NULL, started_at REAL NOT NULL,
                    generation_attempts INTEGER NOT NULL DEFAULT 0,
                    token_count_requests INTEGER NOT NULL DEFAULT 0,
                    network_requests INTEGER NOT NULL DEFAULT 0,
                    input_reserved INTEGER NOT NULL DEFAULT 0,
                    output_spent INTEGER NOT NULL DEFAULT 0,
                    in_flight INTEGER NOT NULL DEFAULT 0,
                    blocked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS ai_execution_leases (
                    lease_key TEXT PRIMARY KEY, execution_id TEXT NOT NULL,
                    gateway_id TEXT NOT NULL, acquired_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ai_budget_reconciliations (
                    execution_id TEXT NOT NULL, approval_ref TEXT NOT NULL,
                    actual_input_tokens INTEGER NOT NULL, actual_output_tokens INTEGER NOT NULL,
                    reconciled_at REAL NOT NULL
                );
            """)
            ensure_outbox(connection)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _budget_key(budget: dict[str, Any]) -> str:
        return json.dumps(budget, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def begin(self, execution_id: str, budget: dict[str, Any]) -> dict[str, Any]:
        budget_json = self._budget_key(budget)
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?", (execution_id,)).fetchone()
            if row is None:
                connection.execute("INSERT INTO ai_budget_executions(execution_id,budget_json,gateway_id,started_at) VALUES(?,?,?,?)",
                                   (execution_id, budget_json, self.gateway_id, time.time()))
            else:
                if row["budget_json"] != budget_json:
                    connection.rollback()
                    raise BudgetStoreError("budget_mutation")
                if row["blocked"] or row["in_flight"]:
                    connection.rollback()
                    raise BudgetStoreError("budget_reconciliation_required")
                # A new gateway may resume only a fully settled execution.
                if row["gateway_id"] != self.gateway_id:
                    connection.execute("UPDATE ai_budget_executions SET gateway_id=? WHERE execution_id=?",
                                       (self.gateway_id, execution_id))
            row = connection.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?", (execution_id,)).fetchone()
            connection.commit()
            return dict(row)

    def acquire_lease(self, execution_id: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_execution_leases WHERE lease_key='coding_task'").fetchone()
            if row is not None:
                connection.rollback()
                raise BudgetStoreError("concurrency_limit")
            connection.execute("INSERT INTO ai_execution_leases VALUES('coding_task',?,?,?)",
                               (execution_id, self.gateway_id, time.time()))
            enqueue_event(connection, "ai.execution_lease_acquired", "rig-build",
                          {"execution_id": execution_id, "actor_id": self.gateway_id,
                           "lease": "coding_task", "concurrency_limit": 1})
            connection.commit()

    def release_lease(self, execution_id: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            removed = connection.execute("DELETE FROM ai_execution_leases WHERE lease_key='coding_task' AND execution_id=? AND gateway_id=?",
                                         (execution_id, self.gateway_id)).rowcount
            if removed:
                enqueue_event(connection, "ai.execution_lease_released", "rig-build",
                              {"execution_id": execution_id, "actor_id": self.gateway_id, "lease": "coding_task"})
            connection.commit()

    def reserve_token_count(self, execution_id: str, budget: dict[str, Any]) -> bool:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?", (execution_id,)).fetchone()
            if row is None or row["blocked"] or row["in_flight"]:
                connection.rollback()
                return False
            if (time.time() - row["started_at"] >= budget["timeout_seconds"]
                    or row["token_count_requests"] >= budget["max_invocations"]
                    or row["network_requests"] + 1 > budget["max_invocations"] * 2):
                connection.rollback()
                return False
            connection.execute("UPDATE ai_budget_executions SET token_count_requests=token_count_requests+1,network_requests=network_requests+1 WHERE execution_id=?",
                               (execution_id,))
            enqueue_event(connection, "ai.budget_token_count_reserved", "rig-build",
                          {"execution_id": execution_id, "token_count_request": row["token_count_requests"] + 1,
                           "network_requests": row["network_requests"] + 1})
            connection.commit()
            return True

    def reserve_generation(self, execution_id: str, input_tokens: int, budget: dict[str, Any],
                           model_output_limit: int) -> int | None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?", (execution_id,)).fetchone()
            if row is None or row["blocked"] or row["in_flight"]:
                connection.rollback()
                return None
            if (time.time() - row["started_at"] >= budget["timeout_seconds"]
                    or row["generation_attempts"] >= budget["max_invocations"]
                    or row["input_reserved"] + input_tokens > budget["max_input_tokens"]
                    or row["network_requests"] + 1 > budget["max_invocations"] * 2):
                connection.rollback()
                return None
            output_cap = min(model_output_limit, budget["max_output_tokens"] - row["output_spent"])
            if output_cap <= 0:
                connection.rollback()
                return None
            connection.execute("""UPDATE ai_budget_executions SET generation_attempts=generation_attempts+1,
                network_requests=network_requests+1,input_reserved=input_reserved+?,in_flight=1 WHERE execution_id=?""",
                               (input_tokens, execution_id))
            enqueue_event(connection, "ai.generation_budget_reserved", "rig-build",
                          {"execution_id": execution_id, "attempt": row["generation_attempts"] + 1,
                           "input_tokens_reserved": input_tokens, "output_tokens_cap": output_cap,
                           "network_requests": row["network_requests"] + 1})
            connection.commit()
            return output_cap

    def settle(self, execution_id: str, output_tokens: int) -> bool:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT output_spent,budget_json,in_flight,blocked FROM ai_budget_executions WHERE execution_id=?",
                                     (execution_id,)).fetchone()
            if row is None or not row["in_flight"] or row["blocked"]:
                connection.rollback()
                return False
            budget = json.loads(row["budget_json"])
            total = row["output_spent"] + output_tokens
            if total > budget["max_output_tokens"]:
                connection.execute("UPDATE ai_budget_executions SET blocked=1,in_flight=0 WHERE execution_id=?", (execution_id,))
                connection.commit()
                return False
            connection.execute("UPDATE ai_budget_executions SET output_spent=?,in_flight=0 WHERE execution_id=?",
                               (total, execution_id))
            enqueue_event(connection, "ai.generation_settled", "rig-build",
                          {"execution_id": execution_id, "output_tokens": output_tokens,
                           "aggregate_output_tokens": total})
            connection.commit()
            return True

    def settle_subscription(self, execution_id: str, *, input_tokens: int | None,
                            output_tokens: int | None) -> bool:
        """Settle one bounded CLI launch without inventing token totals or caps."""
        if any(value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0)
               for value in (input_tokens, output_tokens)):
            return False
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT in_flight,blocked FROM ai_budget_executions WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
            if row is None or not row["in_flight"] or row["blocked"]:
                connection.rollback()
                return False
            connection.execute("UPDATE ai_budget_executions SET in_flight=0 WHERE execution_id=?",
                               (execution_id,))
            enqueue_event(connection, "ai.subscription_generation_settled", "rig-build",
                          {"execution_id": execution_id, "billing_type": "subscription",
                           "input_tokens": input_tokens, "output_tokens": output_tokens,
                           "usage_unknown": input_tokens is None or output_tokens is None})
            connection.commit()
            return True

    def block(self, execution_id: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE ai_budget_executions SET blocked=1 WHERE execution_id=?", (execution_id,))
            enqueue_event(connection, "ai.budget_reconciliation_required", "rig-build",
                          {"execution_id": execution_id})
            connection.commit()

    def reconcile(self, execution_id: str, *, approval_ref: str, actual_input_tokens: int,
                  actual_output_tokens: int) -> bool:
        """Apply human-supplied usage reconciliation; this does not clear a live lease."""
        if not approval_ref or min(actual_input_tokens, actual_output_tokens) < 0:
            raise ValueError("reconciliation_evidence_invalid")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            lease = connection.execute("SELECT 1 FROM ai_execution_leases WHERE execution_id=?", (execution_id,)).fetchone()
            row = connection.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?", (execution_id,)).fetchone()
            if lease is not None or row is None:
                connection.rollback()
                return False
            budget = json.loads(row["budget_json"])
            if actual_input_tokens > budget["max_input_tokens"] or actual_output_tokens > budget["max_output_tokens"]:
                connection.rollback()
                return False
            connection.execute("UPDATE ai_budget_executions SET input_reserved=?,output_spent=?,in_flight=0,blocked=0 WHERE execution_id=?",
                               (actual_input_tokens, actual_output_tokens, execution_id))
            connection.execute("INSERT INTO ai_budget_reconciliations VALUES(?,?,?,?,?)",
                               (execution_id, approval_ref, actual_input_tokens, actual_output_tokens, time.time()))
            enqueue_event(connection, "ai.budget_reconciled", "rig-build",
                          {"execution_id": execution_id, "approval_ref": approval_ref,
                           "actual_input_tokens": actual_input_tokens, "actual_output_tokens": actual_output_tokens})
            connection.commit()
            return True

    def reconcile_stale_lease(self, execution_id: str, *, approval_ref: str) -> bool:
        """Clear a crash-stale lease only with a recorded human approval reference."""
        if not isinstance(approval_ref, str) or not approval_ref.strip():
            raise ValueError("reconciliation_approval_required")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT execution_id FROM ai_execution_leases WHERE lease_key='coding_task'").fetchone()
            if row is None or row["execution_id"] != execution_id:
                connection.rollback()
                return False
            connection.execute("DELETE FROM ai_execution_leases WHERE lease_key='coding_task'")
            connection.execute("UPDATE ai_budget_executions SET blocked=1,in_flight=0 WHERE execution_id=?", (execution_id,))
            connection.execute("INSERT INTO ai_budget_reconciliations VALUES(?,?,?,?,?)",
                               (execution_id, approval_ref, 0, 0, time.time()))
            enqueue_event(connection, "ai.execution_lease_reconciled", "rig-build",
                          {"execution_id": execution_id, "approval_ref": approval_ref,
                           "action": "stale_lease_cleared"})
            connection.commit()
            return True

    def begin_session(self, session_id: str, limits: dict, expires_at: float) -> dict:
        """Bind cumulative limits once; never reset a resumed session's clock."""
        if (not isinstance(session_id,str) or not session_id or type(expires_at) not in (int,float)
                or not __import__('math').isfinite(expires_at)):
            raise BudgetStoreError('session_identity_invalid')
        required={'max_stories','max_duration_seconds','max_provider_invocations','max_input_tokens','max_output_tokens','max_cost_microusd'}
        if set(limits)!=required or any(type(v) is not int or v<0 for v in limits.values()) or limits['max_stories']==0 or limits['max_duration_seconds']==0:
            raise BudgetStoreError('session_limits_invalid')
        encoded=self._budget_key(limits)
        with closing(self._connect()) as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS continuation_budgets (
              session_id TEXT PRIMARY KEY, limits_json TEXT NOT NULL, expires_at REAL NOT NULL,
              started_at REAL NOT NULL, stories INTEGER NOT NULL DEFAULT 0,
              invocations INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
              output_tokens INTEGER NOT NULL DEFAULT 0, cost_microusd INTEGER NOT NULL DEFAULT 0,
              unknown INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS continuation_reservations (
              session_id TEXT NOT NULL, effect_key TEXT NOT NULL, reservation_json TEXT NOT NULL,
              settled INTEGER NOT NULL DEFAULT 0, actual_json TEXT,
              PRIMARY KEY(session_id,effect_key));''')
            c.execute('BEGIN IMMEDIATE')
            c.execute('INSERT OR IGNORE INTO continuation_budgets(session_id,limits_json,expires_at,started_at) VALUES(?,?,?,?)',
                      (session_id,encoded,expires_at,time.time()))
            row=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(session_id,)).fetchone()
            if row['limits_json']!=encoded or row['expires_at']!=expires_at:
                c.rollback();raise BudgetStoreError('session_budget_mutation')
            result=self._session_usage_view(c,row)
            c.commit();return result

    def session_snapshot(self, session_id: str) -> dict:
        with closing(self._connect()) as c:
            row=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(session_id,)).fetchone()
            if row is None:raise BudgetStoreError('session_budget_missing')
            return self._session_usage_view(c,row)

    @classmethod
    def inspect_session(cls, database: str | Path, session_id: str) -> dict:
        """Owner-side read-only projection, including historical settled rows."""
        with closing(sqlite3.connect(Path(database).resolve(strict=True).as_uri()+'?mode=ro',uri=True)) as c:
            c.row_factory=sqlite3.Row
            row=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(session_id,)).fetchone()
            if row is None:raise BudgetStoreError('session_budget_missing')
            return cls._session_usage_view(c,row)

    @staticmethod
    def _session_usage_view(c, row):
        """Project immutable reservations/settlements without rewriting hitherto recorded exposure."""
        result=dict(row)
        fields=('input_tokens','output_tokens','cost_microusd')
        actual={k:0 for k in fields}; excess={k:0 for k in fields}
        missing=set(); pending=[]; overruns=[]; unknown=[]
        for effect in c.execute('SELECT * FROM continuation_reservations WHERE session_id=? ORDER BY effect_key',(row['session_id'],)):
            reserved=json.loads(effect['reservation_json'])
            if not reserved['invocations']:
                continue
            key=effect['effect_key']
            if not effect['settled']:
                pending.append(key); missing.update(fields); continue
            reported=json.loads(effect['actual_json'])
            known=not reported.get('ambiguous',True)
            values={k:reported.get(k) for k in fields}
            if reported.get('billing_type')=='subscription' and reported.get('metered_exposure_microusd')==0:
                values['cost_microusd']=0  # metered exposure, NOT subscription monetary cost
            for k,value in values.items():
                if type(value) is not int or value<0:
                    missing.add(k);known=False;continue
                actual[k]+=value
                excess[k]+=max(0,value-reserved[k])
            if not known:
                unknown.append(key)
            breach={k:values[k]-reserved[k] for k in fields if type(values[k]) is int and values[k]>reserved[k]}
            if known and breach:overruns.append({'effect_key':key,'excess':breach})
        # Existing sessions may have used unknown=1 for a known overrun. Keep
        # the stored flag/settlements intact; distinguish their evidence here.
        state=('unknown' if unknown or (row['unknown'] and not overruns)
               else 'known_overrun' if overruns else 'pending' if pending else 'settled')
        result.update(accounting_state=state,known_overruns=overruns,unknown_provider_effects=unknown,
                      pending_provider_effects=pending,
                      actual_reported={k:(None if k in missing else actual[k]) for k in ('input_tokens','output_tokens')},
                      actual_metered_exposure_microusd=None if 'cost_microusd' in missing else actual['cost_microusd'],
                      reserved_exposure={k:row[k] for k in fields},
                      charged_exposure={k:row[k]+excess[k] for k in fields})
        return result

    @staticmethod
    def _session_check(row):
        if row is None:raise BudgetStoreError('session_budget_missing')
        limits=json.loads(row['limits_json'])
        state=row.get('accounting_state') if isinstance(row,dict) else None
        if state=='known_overrun':raise BudgetStoreError('session_known_budget_overrun')
        if state=='unknown' or (state is None and row['unknown']):raise BudgetStoreError('session_accounting_reconciliation_required')
        if time.time()>=min(row['expires_at'],row['started_at']+limits['max_duration_seconds']):
            raise BudgetStoreError('session_expired')
        return limits

    def reserve_session_effect(self, session_id: str, effect_key: str, *, stories=0,
            invocations=0, input_tokens=0, output_tokens=0, cost_microusd=0) -> dict:
        """Atomically reserve worst-case exposure before dispatch, once per key.

        Reservations remain charged across restart and failed effects. They are
        conservative upper bounds, not invented actual provider usage.
        """
        values=dict(stories=stories,invocations=invocations,input_tokens=input_tokens,output_tokens=output_tokens,cost_microusd=cost_microusd)
        if not isinstance(effect_key,str) or not effect_key or any(type(v) is not int or v<0 for v in values.values()):
            raise BudgetStoreError('session_reservation_invalid')
        encoded=self._budget_key(values)
        with closing(self._connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM continuation_budgets WHERE session_id=?',(session_id,)).fetchone()
            if row is None:raise BudgetStoreError('session_budget_missing')
            view=self._session_usage_view(c,row)
            limits=self._session_check(view)
            old=c.execute('SELECT * FROM continuation_reservations WHERE session_id=? AND effect_key=?',(session_id,effect_key)).fetchone()
            if old:
                if old['reservation_json']!=encoded:raise BudgetStoreError('session_reservation_mutation')
                c.commit();return {**dict(old),'reused':True}
            for column,value in values.items():
                limit='max_provider_invocations' if column=='invocations' else 'max_'+column
                if view['charged_exposure'].get(column,row[column])+value>limits[limit]:raise BudgetStoreError('session_budget_exhausted:'+column)
            c.execute('INSERT INTO continuation_reservations(session_id,effect_key,reservation_json) VALUES(?,?,?)',(session_id,effect_key,encoded))
            c.execute('''UPDATE continuation_budgets SET stories=stories+?,invocations=invocations+?,input_tokens=input_tokens+?,
                      output_tokens=output_tokens+?,cost_microusd=cost_microusd+? WHERE session_id=?''',(*values.values(),session_id))
            enqueue_event(c,'continuation.budget_reserved','rig-build',{'session_id':session_id,'effect_key':effect_key,**values})
            c.commit();return {'session_id':session_id,'effect_key':effect_key,'reservation_json':encoded,'settled':0,'actual_json':None,'reused':False}

    def settle_session_effect(self, session_id: str, effect_key: str, *, input_tokens, output_tokens, cost_microusd, ambiguous=False,
            subscription_no_metered_charge=False):
        """Retain actual usage; distinguish proven subscription-only exposure.

        The trusted gateway may identify a successful subscription-only CLI
        effect. Actual subscription monetary cost remains null; the metered
        exposure is zero. Unknown token totals and known overages still block separately.
        """
        actual={'input_tokens':input_tokens,'output_tokens':output_tokens,'cost_microusd':cost_microusd,'ambiguous':ambiguous}
        if (type(ambiguous) is not bool or type(subscription_no_metered_charge) is not bool
                or any(v is not None and (type(v) is not int or v<0) for v in [input_tokens,output_tokens,cost_microusd])):
            raise BudgetStoreError('session_usage_invalid')
        if subscription_no_metered_charge:
            if ambiguous or cost_microusd is not None or not effect_key.startswith('provider:'):
                raise BudgetStoreError('subscription_settlement_invalid')
            actual.update(billing_type='subscription',metered_exposure_microusd=0)
        encoded=self._budget_key(actual)
        with closing(self._connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            old=c.execute('SELECT * FROM continuation_reservations WHERE session_id=? AND effect_key=?',(session_id,effect_key)).fetchone()
            if old is None:raise BudgetStoreError('session_reservation_missing')
            if old['settled']:
                if old['actual_json']!=encoded:raise BudgetStoreError('session_usage_mutation')
                c.commit();return
            reserved=json.loads(old['reservation_json'])
            if subscription_no_metered_charge and (reserved['invocations'] != 1 or reserved['cost_microusd'] != 0):
                raise BudgetStoreError('subscription_settlement_invalid')
            unknown=(ambiguous or input_tokens is None or output_tokens is None
                     or (cost_microusd is None and not subscription_no_metered_charge))
            overflow=any(actual[k] is not None and actual[k]>reserved[k] for k in ['input_tokens','output_tokens','cost_microusd'])
            c.execute('UPDATE continuation_reservations SET settled=1,actual_json=? WHERE session_id=? AND effect_key=?',(encoded,session_id,effect_key))
            if unknown:c.execute('UPDATE continuation_budgets SET unknown=1 WHERE session_id=?',(session_id,))
            enqueue_event(c,'continuation.usage_settled','rig-build',{'session_id':session_id,'effect_key':effect_key,**actual,'exceeded_reservation':overflow})
            c.commit()
