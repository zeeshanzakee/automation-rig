"""One owner-approved native story with a separate, bounded Solomon review.

This is an owner-side controller, not a callable candidate tool. The reviewer
never receives a write, merge, release, grant-management or credential scope.
The existing native lifecycle performs every effect and reconciles its ledger.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
from contextlib import closing
from contextlib import contextmanager

from jsonschema import Draft202012Validator
from engine import structured_host as host
from engine.approvals import ApprovalStore
from engine.foundation import ROOT
from engine.goal_authority import approval_records, approve_goal, _read
from engine.git_source_identity import verify_checkout
from engine.grants import LazyGrantStore
from engine.operator_session import run_session, approval_preview, session_status
from engine.quality_commission import (checkpoint, locked, owner_required, build,
                                       persist_decision, write_immutable, encode)
from engine.retained_continuation import require, digest, completed
from engine.runtime_paths import shared_state_database, shared_state_root
from engine.state import ExecutionStateStore
from engine.proposal_retention import private_state_database

VERSION = "solomon-routine-v1"
STAGES = ("quality", "merge", "acceptance")
BLOCKS = dict(zip(("independent_quality_approval_required", "exact_merge_approval_required",
                   "independent_whole_task_acceptance_required"), STAGES))


def now():
    return datetime.now(timezone.utc)


def current(record):
    try:
        return datetime.fromisoformat(record["created_at"]) <= now() < datetime.fromisoformat(record["expires_at"])
    except (TypeError, ValueError, KeyError):
        return False


def routine_scope(paths):
    # Initial delegated lane: existing routine tests, reporting/metrics logic,
    # documentation and static presentation styles only. Control-plane/security changes require
    # separate human judgment; no directory or wildcard delegation.
    return (isinstance(paths, list) and 0 < len(paths) <= 4 and len(set(paths)) == len(paths)
            and all(isinstance(p, str) and PurePosixPath(p).as_posix() == p
                    and re.fullmatch(r"[A-Za-z0-9_./-]+", p) and ".." not in PurePosixPath(p).parts
                    and (p in {"tests/test_foundation.py", "tests/test_metrics.py", "tests/test_reporting.py", "tests/test_ci_insights.py", "tests/test_monitor_views.py"}
                         or p in {"engine/metrics.py", "engine/reporting.py", "engine/ci_insights.py"}
                         or re.fullmatch(r"docs/[A-Za-z0-9_/-]+\.md", p)
                         or re.fullmatch(r"(?:monitoring/frontend|templates/monitoring/base)/[A-Za-z0-9_/-]+\.css", p))
                    and not re.search(r"approval|permission|security|sandbox|isolation|grant|auth|release|budget|gate|workflow|retirement|recovery|structured_host|autonomous|commission", p, re.I)
                    for p in paths))


def policy_ref(sid):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,60}", sid), "session_id_invalid")
    return sid + "-solomon-policy"


def preview(path, owner, root=ROOT):
    owner_required(owner)
    goal, _ = approval_records(path, owner, root)
    bundle = json.loads(_read(path))
    env = bundle["parent"]; sid = env["session_id"]
    require(len(env["task_allowlist"]) == 1, "delegation_one_story_required")
    tid = env["task_allowlist"][0]
    coding = bundle["plans"][tid]["input"]["coding"]
    paths = coding["edit_scope"]
    require(routine_scope(paths), "delegated_scope_requires_human_review")
    require(env["limits"]["max_duration_seconds"] <= 172800, "delegation_duration_exceeded")
    require(env["limits"]["max_provider_invocations"] <= 1, "delegation_implementation_budget_invalid")
    require(all((root/p).is_file() and not (root/p).is_symlink() for p in paths), "delegated_tracked_preimages_required")
    # Never start implementation if the independent reviewer is unavailable.
    host._inventory(root)
    host_id = host._host_identity(root)
    source = next(c["scope"]["source_root"] for c in env["capabilities"]
                  if c["scope"].get("resource") == "continuation_session")
    body = {"policy": VERSION, "session_id": sid, "task_id": tid, "owner": owner,
            "goal_digest": goal, "controller_commit": env["controller_commit"],
            "baseline_commit": env["initial_baseline_sha"], "source_root": source,
            "edit_scope": paths, "expires_at": env["expires_at"], "implementation_limits": env["limits"],
            "review_budget": dict(host.BUDGET), "review_host": host_id,
            "review_provider": "openai", "review_model": "subscription-default",
            "stages": list(STAGES), "release_approved": False, "automatic_rework": False}
    return {**body, "approval_digest": digest(body)}


def _store(root):
    db = shared_state_database(root)
    require(private_state_database(db.parent / "approvals.db"), "private_approval_database_required")
    return ApprovalStore(db.parent / "approvals.db")


def _record_policy(view, env):
    body = {k: v for k, v in view.items() if k != "approval_digest"}
    return {"approval_ref": policy_ref(view["session_id"]), "approval_kind": "quality_delegation",
            "principal": "quality", "action": "quality.delegate", "approved_by": view["owner"],
            "resource": {"resource": "solomon_delegation", "policy_json": json.dumps(body, sort_keys=True, separators=(",", ":"))},
            "fingerprint": view["approval_digest"], "source_fingerprint": env["source_fingerprint"],
            "target_fingerprint": env["target_fingerprint"], "expires_at": view["expires_at"],
            "rationale": "Owner authorised bounded independent Solomon review and evidence-bound routine integration, not release."}


def _policy(store, sid, *, live=True):
    rec = store.lookup(policy_ref(sid))
    require(rec and rec["approval_kind"] == "quality_delegation" and rec["action"] == "quality.delegate"
            and rec["principal"] == "quality" and rec["resource"]["resource"] == "solomon_delegation",
            "solomon_delegation_missing")
    p = json.loads(rec["resource"]["policy_json"])
    owner_required(rec["approved_by"])
    require(p["policy"] == VERSION and p["session_id"] == sid and p["owner"] == rec["approved_by"]
            and digest(p) == rec["fingerprint"] and p["expires_at"] == rec["expires_at"]
            and routine_scope(p["edit_scope"]) and p["review_budget"] == host.BUDGET
            and p["stages"] == list(STAGES) and p["release_approved"] is False and p["automatic_rework"] is False,
            "solomon_delegation_invalid")
    parent = store.lookup(sid + "-owner")
    require(parent and parent["approval_kind"] == "permission_grant" and parent["principal"] == "operator_runtime"
            and parent["fingerprint"] == p["goal_digest"] and parent["approved_by"] == p["owner"]
            and parent["expires_at"] == rec["expires_at"] and parent["source_fingerprint"] == rec["source_fingerprint"]
            and parent["target_fingerprint"] == rec["target_fingerprint"], "solomon_parent_authority_changed")
    if live:
        require(current(rec) and current(parent) and store.lookup(sid + "-solomon-stop") is None,
                "solomon_delegation_expired_or_revoked")
    return p


def approve(path, owner, confirmation, root=ROOT):
    view = preview(path, owner, root)
    require(view["approval_digest"] == confirmation, "autonomous_goal_digest_mismatch")
    env = json.loads(_read(path))["parent"]
    approve_goal(path, owner, view["goal_digest"], root)
    record = _record_policy(view, env)
    store = _store(root)
    old = store.lookup(record["approval_ref"])
    if old:
        require(all(old.get(k) == v for k, v in record.items()), "solomon_delegation_conflict")
    else:
        require(store.record({**record, "created_at": now().isoformat()}).status == "stored", "solomon_delegation_write_failed")
    return view


def revoke(root, sid, owner):
    store = _store(root); p = _policy(store, sid, live=False)
    require(owner == p["owner"], "delegation_owner_mismatch")
    rec = store.lookup(policy_ref(sid))
    result = store.record({**rec, "approval_ref": sid+"-solomon-stop",
                           "resource": {"resource": "solomon_revocation"},
                           "created_at": now().isoformat(), "rationale": "Owner revoked delegated review authority."})
    require(result.status == "stored" or store.lookup(sid+"-solomon-stop"), "revocation_failed")
    return {"status": "delegation_revoked", "session_id": sid, "provider_invocations": 0}


def _session(root, sid):
    store = _store(root); p = _policy(store, sid)
    folder = shared_state_root(root)/"plans"/sid
    env = json.loads(_read(folder/"session.json"))
    require(approval_preview(env, root)["envelope_fingerprint"] == p["goal_digest"]
            and env["controller_commit"] == p["controller_commit"]
            and env["task_allowlist"] == [p["task_id"]]
            and verify_checkout(root, p["controller_commit"])
            and host._host_identity(root) == p["review_host"], "autonomous_goal_identity_changed")
    return p, env


def _review_key(sid, tid, revision):
    return "solomon-" + host.digest({"session_id":sid,"task_id":tid,"source":revision}) + ":interpret"


def review_authorised(root, plan):
    try:
        sid = plan["session_id"]
        p, env = _session(root, sid)
        _, active_env, _, tid, payload, _, _, _ = checkpoint(root, sid)
        call = plan["payload"]
        require(active_env == env and tid == p["task_id"] and payload["coding"]["edit_scope"] == p["edit_scope"]
                and plan["role"] == "quality" and call["workflow_id"] == "solomon.review"
                and call["agent_id"] == "solomon" and call["operation"] == "interpret"
                and call["provider"] == p["review_provider"] and call["model"] == p["review_model"]
                and call["transport"] == "cli" and call["budget"] == p["review_budget"]
                and call["edit_scope"] == [] and call["context_refs"] == []
                and call["execution_id"] == _review_key(sid, tid, plan["revision"])
                and plan["approval_id"] == sid+"-solomon-provider", "solomon_review_scope_changed")
        frozen = host.private_json(shared_state_root(root)/"plans"/sid/"solomon-review.json")
        return frozen == plan
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def review_grant_store(root, plan):
    class ReviewGrants:
        def __init__(self):
            self.underlying = LazyGrantStore(root)
        def grant_sets_for(self, **selectors):
            sets = self.underlying.grant_sets_for(**selectors)
            if not review_authorised(root, plan):
                # No fallback to independently installed grants for this delegated request.
                return {layer: [] for layer in sets}
            if selectors not in [{k: r[k] for k in ("principal","workflow","workspace","permission","scope")}
                                 for r in plan["required_grants"]]:
                return {layer: [] for layer in sets}
            p = _policy(_store(root), plan["session_id"])
            grant = {**selectors, "effect":"allow", "validity":{"expires_at":p["expires_at"]}}
            # Existing explicit denials remain in every layer; normal evaluator
            # makes the final decision against registered tool permissions.
            return {layer: [*rows, grant] for layer, rows in sets.items()}
    return ReviewGrants()


def judgments(output, payload):
    require(output.get("status") == "succeeded" and output.get("invocation_count") == 1
            and output.get("execution_id") == payload["execution_id"], "solomon_review_not_successful")
    usage = output.get("usage") or {}
    require(all(type(usage.get(k)) is int and 0 <= usage[k] <= payload["budget"]["max_"+k]
                for k in ("input_tokens","output_tokens")) and usage["input_tokens"] > 0,
            "solomon_review_usage_unsettled_or_overrun")
    review = output["output"]
    require(Draft202012Validator(host._contracts(ROOT,"quality")[1]).is_valid(review), "solomon_review_contract_invalid")
    report = payload["input"]["report"]
    anchors = [c["path"] for c in report["changed_files"]] + [report["test_evidence_sha256"]]
    result = {}
    for cat, item in review["categories"].items():
        require(item["status"] == "supported", "solomon_review_finding_or_insufficient_evidence:"+cat)
        require(len(item["rationale"].strip()) >= 20 and any(a in e for a in anchors for e in item["evidence"]),
                "solomon_review_evidence_not_bound:"+cat)
        result[cat] = {"status":"passed","rationale":item["rationale"],"reviewed_evidence":"; ".join(item["evidence"])}
    return result


def _review_receipt(db, p, execution_id):
    require(private_state_database(db), "private_state_database_required")
    state = ExecutionStateStore(db)
    rec = state.get_execution(execution_id)
    require(rec is not None and rec.status == "completed" and rec.current_step is None
            and rec.task.get("runtime_skill_owner") == "quality"
            and rec.task.get("runtime_parent_workflow_id") == "solomon.review", "solomon_receipt_missing")
    payload = rec.task["input"]; inp = payload["input"]
    require(inp["task_id"] == p["task_id"] and payload["approval_id"] == p["session_id"]+"-solomon-provider"
            and payload["execution_id"] == _review_key(p["session_id"], p["task_id"], inp["source_fingerprint"])
            and payload["budget"] == p["review_budget"] and payload["provider"] == p["review_provider"]
            and payload["model"] == p["review_model"] and payload["transport"] == "cli"
            and payload["agent_id"] == "solomon" and payload["operation"] == "interpret"
            and payload["edit_scope"] == [] and payload["context_refs"] == []
            and all(c["path"] in p["edit_scope"] for c in inp["report"]["changed_files"]), "solomon_receipt_scope_changed")
    actual, out = completed(state, payload["execution_id"], "skill-quality-interpret_review")
    require(actual.execution_id == execution_id, "solomon_receipt_identity_changed")
    assessment = judgments(out, payload)
    # Confirm the actual independent provider attempt in both durable ledgers.
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        budget = conn.execute("SELECT * FROM ai_budget_executions WHERE execution_id=?",
                              (payload["execution_id"],)).fetchone()
        require(budget is not None and budget["generation_attempts"] == 1 and budget["network_requests"] == 1
                and budget["in_flight"] == 0 and budget["blocked"] == 0
                and json.loads(budget["budget_json"]) == p["review_budget"], "solomon_durable_budget_unsettled")
        key = payload["execution_id"]+":1"
        usage = [json.loads(r[0]) for r in conn.execute(
            "SELECT payload_json FROM usage_event_keys WHERE event_key IN (?,?)", (key+":started",key+":succeeded"))]
        require({u["status"] for u in usage} == {"started","succeeded"}, "solomon_usage_receipt_missing")
        settled = next(u for u in usage if u["status"] == "succeeded")
        require(settled["execution_id"] == payload["execution_id"]
                and settled["provider"] == p["review_provider"] and settled["model"] == p["review_model"]
                and settled["billing_type"] == "subscription" and settled["transport"] == "cli"
                and all(settled[k] == out["usage"][k] for k in ("input_tokens","output_tokens")),
                "solomon_usage_receipt_changed")
    return payload, assessment


def validate_delegated_record(store, value, db):
    try:
        sid = value["delegation_ref"].removesuffix("-solomon-policy")
        require(value["delegation_ref"] == policy_ref(sid), "delegation_ref_invalid")
        stage = next(s for s in STAGES if value["approval_ref"] == sid+"-"+s)
        p = _policy(store, sid, live=False)
        require(store.lookup(sid+"-solomon-stop") is None, "solomon_delegation_revoked")
        require(value["approved_by"] == "Solomon" and value["principal"] == "quality" and value["action"] == "quality.assess"
                and value["approval_kind"] == "delegated_quality" and value["expires_at"] == p["expires_at"]
                and value["source_fingerprint"] == value["target_fingerprint"], "delegated_record_scope_invalid")
        payload, _ = _review_receipt(db, p, value["review_execution_id"])
        if stage != "acceptance":
            require(value["source_fingerprint"] == payload["input"]["source_fingerprint"]
                    and value["resource"] == {"resource":"quality_assessment","task_id":p["task_id"]}, "delegated_candidate_changed")
        else:
            require(value["resource"] == {"resource":"independent_assessment","evidence_ref":
                f'rig-build/builds/{p["task_id"].split(".")[0]}/evidence/{sid}-independent-review.json'}, "delegated_acceptance_scope_invalid")
        return True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, StopIteration, AttributeError, sqlite3.Error):
        return False


def _review(root, sid):
    p, _ = _session(root, sid)
    path = shared_state_root(root)/"plans"/sid/"solomon-review.json"
    plan = host.preview_review(sid, sid+"-solomon-provider", sid+"-solomon-cancel", root=root)
    # A single immutable call identity for the complete goal, even if source changes.
    write_immutable(path, encode(plan))
    require(host.private_json(path) == plan, "solomon_review_plan_changed")
    state = ExecutionStateStore(shared_state_database(root))
    old = state.get_execution_by_key(plan["payload"]["execution_id"])
    if old is None:
        result = host.execute(plan, root=root, delegated=True)
        require(result["status"] == "success", "solomon_review_execution_blocked")
        old = state.get_execution_by_key(plan["payload"]["execution_id"])
    require(old is not None, "solomon_review_receipt_missing")
    payload, assessment = _review_receipt(shared_state_database(root), p, old.execution_id)
    require(payload == plan["payload"], "solomon_review_receipt_changed")
    return old.execution_id, assessment


def _endorse(root, sid, stage):
    with locked(root, sid):
        p, _ = _session(root, sid)
        store, _, _, tid, payload, _, _, _ = checkpoint(root, sid)
        require(tid == p["task_id"] and payload["coding"]["edit_scope"] == p["edit_scope"], "delegation_task_changed")
        approvals = _store(root)
        if stage == "quality":
            rid, assessment = _review(root, sid)
            view = build(root, sid, stage, p["owner"], assessment)
            view["artifact"].update(actor="Solomon", review_kind="delegated_semantic_category_assessment",
                                    delegation_ref=policy_ref(sid), review_execution_id=rid)
            from tools.quality.evaluate_rules import assessment_fingerprint
            from engine.quality_commission import safe_file
            candidate = Path(payload["worktree"]["target_path"])
            view["approval"]["fingerprint"] = assessment_fingerprint(view["request"], {
                view["request"]["checks"][0]["evidence_ref"]:
                    safe_file(candidate,view["request"]["checks"][0]["evidence_ref"]).read_bytes(),
                view["artifact_ref"]:encode(view["artifact"])})
        else:
            previous = approvals.lookup(sid+"-quality")
            require(previous and previous["approval_kind"] == "delegated_quality"
                    and previous["delegation_ref"] == policy_ref(sid), "solomon_endorsement_missing")
            rid = previous["review_execution_id"]
            _review_receipt(shared_state_database(root), p, rid)
            from engine.evidence import source_fingerprint
            require(source_fingerprint(Path(payload["worktree"]["target_path"]))["digest"] == previous["source_fingerprint"], "solomon_candidate_changed_after_review")
            if stage == "acceptance":
                merge = approvals.lookup(sid+"-merge")
                require(merge and merge.get("review_execution_id") == rid, "solomon_merge_endorsement_missing")
                # Native builder validates integrated Noah evidence and the actual
                # reviewed scope; additionally require identical edited postimages.
                view = build(root,sid,stage,p["owner"],rationale="Delegated Solomon candidate review and current native post-integration tests passed.")
                candidate = Path(payload["worktree"]["target_path"])
                integrated = Path(view["integrated"])
                require(all((candidate/f).is_file() and (integrated/f).is_file()
                            and (candidate/f).read_bytes() == (integrated/f).read_bytes() for f in p["edit_scope"]),
                        "solomon_integrated_scope_changed")
            else:
                view = build(root,sid,stage,p["owner"])
        view["approval"].update(approved_by="Solomon",approval_kind="delegated_quality",
                                delegation_ref=policy_ref(sid),review_execution_id=rid,
                                rationale="Delegated independent Solomon review and exact native "+stage+" evidence.")
        _session(root, sid)
        return persist_decision(root,sid,stage,view)


@contextmanager
def _driver_lock(root,sid):
    from engine.platform_support import posix_locks
    lock=shared_state_database(root).parent/("autonomous-"+sid+".lock")
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        posix_locks().flock(fd,posix_locks().LOCK_EX|posix_locks().LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(root,sid):
    policy_ref(sid)
    with _driver_lock(root,sid):
        p, env = _session(root,sid)
        prior = session_status(sid,root)
        if prior["status"] == "completed":
            return prior
        for _ in range(4):
            p, env = _session(root,sid)
            result = run_session(env,Path(p["source_root"]),approval_ref=sid+"-owner",root=root)
            if result.get("status") != "blocked":
                return result
            reason = result.get("reason_code","")
            stage = BLOCKS.get(reason.removesuffix(":"+p["task_id"])) if reason.endswith(":"+p["task_id"]) else None
            if stage is None:
                return result
            require(result.get("operator_parent_cleanup", {}).get("status") == "released", "native_authority_cleanup_unverified")
            _endorse(root,sid,stage)
        raise ValueError("autonomous_stage_limit_reached")


def eligible(root=ROOT):
    """Read-only candidate summary; never choose or execute a story."""
    from engine.backlog import flatten_items
    from engine.planning import load_planning_baseline, evaluate_definition_of_ready
    base = load_planning_baseline(root)
    entries = []
    for task in flatten_items(base.backlog):
        if (task.get("status") not in {"proposed","ready"} or task.get("dispatchable") is not True
                or not routine_scope(task.get("files_to_modify", []))):
            continue
        paths = task["files_to_modify"]
        if not all((root/p).is_file() and not (root/p).is_symlink() for p in paths):
            continue
        ready = evaluate_definition_of_ready(base, task["id"], root)
        entries.append({"task_id":task["id"],"title":task["title"],"milestone":task.get("milestone_ref"),
                        "edit_scope":paths,"ready":ready.dor_passed and ready.dispatchable,
                        "blockers":list(ready.blockers)})
    return {"status":"candidate_report","candidates":entries,"provider_invocations":0,
            "native_acceptance":"pending"}


def main():
    a=argparse.ArgumentParser(description=__doc__); sub=a.add_subparsers(dest="action",required=True)
    for command in ("preview","approve","start"):
        c=sub.add_parser(command); c.add_argument("file",type=Path); c.add_argument("--owner",required=True)
        if command=="approve": c.add_argument("--confirm",required=True)
    sub.add_parser("eligible")
    c=sub.add_parser("run");c.add_argument("session")
    c=sub.add_parser("revoke");c.add_argument("session");c.add_argument("--owner",required=True)
    args=a.parse_args()
    try:
        if args.action=="eligible": result=eligible()
        elif args.action=="preview": result=preview(args.file,args.owner)
        elif args.action=="approve": result=approve(args.file,args.owner,args.confirm)
        elif args.action=="start":
            view=preview(args.file,args.owner)
            print(json.dumps(view,indent=2),flush=True)
            try:
                with open("/dev/tty","r") as tty:
                    print("Approve this exact bounded goal and Solomon delegation? Type APPROVE: ",end="",flush=True)
                    confirmed=tty.readline().strip()
            except OSError:
                confirmed=""
            require(confirmed=="APPROVE","autonomous_goal_not_approved")
            approve(args.file,args.owner,view["approval_digest"])
            result=run(ROOT,view["session_id"])
        elif args.action=="revoke": result=revoke(ROOT,args.session,args.owner)
        else: result=run(ROOT,args.session)
        print(json.dumps(result,indent=2))
        return int(result.get("status")=="blocked")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status":"blocked","reason_code":str(exc) if isinstance(exc,ValueError) else "autonomous_controller_failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
