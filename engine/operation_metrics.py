"""Read-only central operation metrics over retained local observations."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from engine.events import _VALIDATOR
from engine.observability import _attempts, _usage_rows, _utc
from engine.proposal_retention import private_state_database
from engine.runtime_paths import shared_state_database

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 100_000
KINDS = ("deterministic","external","embedding","generative")


def _ratio(n, d):
    return {"numerator":n,"denominator":d,"value":n/d if d else None}


def operation_mix(rows):
    """Each row is one evidenced terminal leaf attempt, keyed by execution and step."""
    totals = Counter()
    groups = defaultdict(set)
    invalid = 0
    for (execution, _), kind in rows.items():
        groups[execution].add(kind)
        if kind in KINDS:
            totals[kind] += 1
        else:
            invalid += 1
    eligible = sum(totals.values())
    return {"eligible":eligible, "unclassified":invalid,
            "classes":{key:totals[key] for key in KINDS},
            "non_generative":eligible-totals["generative"],
            "embedding_without_generation_workflows":sum(
                "embedding" in kinds and kinds <= {"embedding","deterministic","external"}
                for kinds in groups.values()),
            "deterministic_ratio":_ratio(totals["deterministic"],eligible)}


def _events(db):
    created, first, starts, completed, decisions = {}, {}, Counter(), {}, {}
    last_start = {}
    cursor = 0
    query = """SELECT o.sequence,o.event_id,o.event_json,e.body
               FROM event_outbox o LEFT JOIN events e ON e.seq=o.sequence
               ORDER BY o.sequence LIMIT ?"""
    for index, row in enumerate(db.execute(query,(LIMIT+1,))):
        event = json.loads(row["event_json"])
        if (index>=LIMIT or event!=json.loads(row["body"]) or not _VALIDATOR.is_valid(event)
                or event["sequence"]!=row["sequence"] or event["event_id"]!=row["event_id"]):
            raise ValueError("event_identity_invalid")
        cursor = row["sequence"]
        if event.get("visibility")!="central" or event["project_id"]!="rig-build":
            continue
        kind, data = event["event_type"], event["payload"]
        if kind=="ai.model_decision_requested":
            if data["decision_id"] in decisions:
                raise ValueError("duplicate_model_decision")
            decisions[data["decision_id"]]=data
            continue
        if kind not in {"execution.created","execution.step_started","execution.step_completed"}:
            continue
        execution = data["execution_id"]
        if event.get("execution_id")!=execution:
            raise ValueError("execution_mismatch")
        stamp = _utc(event["timestamp"])
        if kind=="execution.created":
            if execution in created:
                raise ValueError("duplicate_execution")
            created[execution]=stamp
        else:
            key = (execution,data["step_id"])
            if kind=="execution.step_started":
                if key in completed:
                    raise ValueError("restarted_completed_step")
                starts[key]+=1
                last_start[key]=stamp
                first.setdefault(execution,stamp)
            elif key in completed:
                raise ValueError("duplicate_completion")
            elif key in last_start and last_start[key]<=stamp:
                completed[key]=stamp
            else:
                raise ValueError("completion_without_matching_start")
    return cursor, created, first, starts, completed, decisions


def _classify(step, pins, cp, manifests):
    binding = step["tool"]
    tool = binding["id"]
    if tool not in manifests:
        return None
    manifest, digest = manifests[tool]
    evidence = cp.get("dispatch_evidence") or {}
    if (manifest["status"]!="active" or binding["version"]!=manifest["version"]
            or pins.get("tool:"+tool)!=manifest["version"] or pins.get("manifest:"+tool)!=digest
            or evidence.get("binding")!=manifest["entrypoint"]
            or evidence.get("tool_version")!=manifest["version"]
            or not re.fullmatch("[a-f0-9]{64}", evidence.get("output_sha256") or "")):
        return None
    if not step.get("output_mapping"):
        raw=json.dumps(cp.get("output"),sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False)
        if sha256(raw.encode("utf-8")).hexdigest()!=evidence["output_sha256"]:
            return None
    category = manifest["execution_type"]
    if category=="ai_assisted":
        output=cp.get("output") or {}
        count=output.get("invocation_count",output.get("ai_invocations"))
        # Deterministic external edits can share a coding binding. A registration
        # without a positive invocation count cannot establish generation.
        return "generative" if type(count) is int and count>0 else None
    return category if category in KINDS else None


def _claims(task, steps, pins, key):
    """The final held/excluded state per coordinated session and task."""
    env=task.get("envelope") or {}
    scope=env.get("coordination") or {}
    sid=env.get("session_id")
    counts=Counter()
    if (not scope or pins.get("continuation")!="1.0.0" or key!="continuation:"+str(sid)
            or len(steps)!=1 or steps[0]["step_id"]!="session"):
        return counts
    cp=steps[0]["checkpoint"]
    retained=dict(cp.get("retained_remote_claims",{}))
    active=cp.get("active") or {}
    if active.get("remote_claim"):
        retained[active["task_id"]]=active["remote_claim"]
    for tid in set(env["task_allowlist"]):
        claim=retained.get(tid)
        collision=cp.get("excluded",{}).get(tid)=="remote_task_already_claimed"
        if claim:
            valid=(not collision and claim.get("status")=="acquired" and claim.get("session_id")==sid
                   and claim.get("task_id")==tid and claim.get("machine_id")==scope["machine_id"]
                   and re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}",claim.get("commit","")))
            counts["held" if valid else "ambiguous"]+=1
        elif collision:
            counts["competing"]+=1
        elif cp.get("reason_code")=="remote_task_claim_unavailable:"+tid:
            counts["unavailable"]+=1
    return counts


def _model(attempts, requests):
    paired, retries = {}, Counter()
    identity=("execution_id","task_id","agent_id","workspace_id","workflow_id","operation","provider","model","transport")
    for attempt, records in attempts.items():
        if set(records) not in ({"started","succeeded"},{"started","failed"}):
            continue
        start, initial=records["started"]
        end, payload=records.get("succeeded",records.get("failed"))
        if start<=end and all(initial.get(k)==payload.get(k) for k in identity):
            paired[attempt]=(start,end,payload)
    for attempt,(start,end,payload) in paired.items():
        prefix=payload["execution_id"]+":"
        suffix=attempt.removeprefix(prefix)
        if not attempt.startswith(prefix) or not re.fullmatch("[1-9][0-9]{0,7}",suffix) or int(suffix)<2:
            continue
        prior=paired.get(prefix+str(int(suffix)-1))
        if (prior and prior[1]<=start and prior[2]["status"]=="failed"
                and all(prior[2].get(k)==payload.get(k) for k in identity)):
            retries[payload["status"]]+=1
    escalations=set()
    for row in requests:
        aid=row["attempt_id"]
        if (aid in paired and row["decision"] in {"request_model_upgrade","request_provider_change"}
                and paired[aid][2].get("agent_id")==row["agent_id"]
                and paired[aid][2]["task_id"]==row["task_id"]
                and paired[aid][2]["workspace_id"]=="rig-build"):
            escalations.add(aid)
    return {"paired_attempts":len(paired),"unpaired_or_conflicting":len(attempts)-len(paired),
            "retry_success":_ratio(retries["succeeded"],sum(retries.values())),
            "retry_failed":retries["failed"],"matched_escalation_requests":len(escalations),
            "escalation_request_fraction":_ratio(len(escalations),len(paired)),
            "actual_escalation_rate":None,
            "gap":"A decision request or approval does not prove a changed route ran."}


def report(root=ROOT):
    database=shared_state_database(root)
    rows, waits, claims, attempts, requests = {}, [], Counter(), {}, []
    watermark=missing_start=0
    present=database.is_file()
    if present:
        if (not private_state_database(database) or database.stat().st_nlink!=1
                or database.resolve()!=database):
            raise ValueError("private_database_required")
        manifests={}
        from engine.dispatch import _TRUSTED_BINDINGS
        for path in sorted(ROOT.glob("tools/*/manifests/*.json")):
            if path.resolve()!=path:
                raise ValueError("invalid_manifest_path")
            data=path.read_bytes()
            spec=json.loads(data)
            trusted=_TRUSTED_BINDINGS.get(spec["id"])
            if (trusted and spec["version"]==trusted["version"] and spec["entrypoint"]==trusted["entrypoint"]
                    and spec["execution_type"]==trusted.get("execution_type","deterministic")):
                manifests[spec["id"]]=(spec,sha256(data).hexdigest())
        with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "event_outbox" not in tables:
                raise ValueError("no_verified_events")
            watermark, created, first, starts, completed, decisions = _events(db)
            attempts=_attempts(_usage_rows(db,tables))
            if "model_route_decisions" in tables:
                for item in db.execute("SELECT decision_id,attempt_id,request_json FROM model_route_decisions"):
                    request=json.loads(item["request_json"])
                    expected={**request,"decision_id":item["decision_id"],"workspace_id":"rig-build",
                              "actor_id":request["agent_id"]}
                    if decisions.get(item["decision_id"])!=expected or item["attempt_id"]!=request["attempt_id"]:
                        raise ValueError("model_decision_mismatch")
                    requests.append(request)
            query="SELECT execution_id,idempotency_key,task_json,steps_json,registry_versions_json FROM executions"
            for index, row in enumerate(db.execute(query+" LIMIT ?",(LIMIT+1,)) if "executions" in tables else ()):
                if index>=LIMIT:
                    raise ValueError("execution_limit_exceeded")
                eid=row["execution_id"]
                task, steps, pins=(json.loads(row[k]) for k in ("task_json","steps_json","registry_versions_json"))
                flow=task.get("workflow")
                if not isinstance(flow,dict):
                    continue
                if flow.get("id")=="continue_backlog":
                    claims.update(_claims(task,steps,pins,row["idempotency_key"]))
                bindings={s["id"]:s for s in flow.get("steps",[]) if "tool" in s}
                if not bindings:
                    continue
                if eid in created and eid in first and created[eid]<=first[eid]:
                    waits.append((first[eid]-created[eid]).total_seconds()*1000)
                else:
                    missing_start+=1
                for step in steps:
                    key=(eid,step["step_id"])
                    cp=step.get("checkpoint") or {}
                    if step["status"]!="completed" or key[1] not in bindings or not cp.get("attempts"):
                        continue
                    if key in rows:
                        raise ValueError("duplicate_step")
                    valid=(key in completed and eid in first and eid in created
                           and created[eid]<=first[eid]<=completed[key]
                           and type(cp["attempts"]) is int and starts[key]==cp["attempts"])
                    rows[key]=_classify(bindings[key[1]],pins,cp,manifests) if valid else None
    return {"status":"observed" if present else "database_unavailable","through_sequence":watermark,
            "operations":operation_mix(rows), "model":_model(attempts,requests),
            "claim_collision":{**_ratio(claims["competing"],claims["held"]+claims["competing"]),
                               "ambiguous":claims["ambiguous"],"unavailable":claims["unavailable"]},
            "queue_wait":{"samples":len(waits),"missing":missing_start,
                          "mean_ms":round(sum(waits)/len(waits),3) if waits else None,
                          "basis":"execution.created to first execution.step_started for tool workflows"},
            "authority_issued":False,"provider_invocations":0}


def main():
    try:
        print(json.dumps(report(),indent=2,sort_keys=True))
        return 0
    except (sqlite3.Error,ValueError,TypeError,AttributeError,KeyError,OSError,RuntimeError,OverflowError):
        print(json.dumps({"status":"unavailable","reason":"private_or_correlated_records_required"}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
