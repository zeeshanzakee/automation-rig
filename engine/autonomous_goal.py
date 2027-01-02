"""One to three owner-approved native stories with separate, bounded Solomon reviews.

This is an owner-side controller, not a callable candidate tool. The reviewer
never receives a write, merge, release, grant-management or credential scope.
The existing native lifecycle performs every effect and reconciles its ledger.
"""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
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
                                       persist_decision, write_immutable, encode, decision_namespace)
from engine.retained_continuation import require, digest, completed, git
from engine.runtime_paths import shared_state_database, shared_state_root
from engine.state import ExecutionStateStore
from engine.proposal_retention import private_state_database

VERSION = "solomon-routine-v1"  # Historical singleton identities remain readable.
BATCH = "solomon-routine-v2"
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
                    and (p in {"tests/test_foundation.py", "tests/test_metrics.py", "tests/test_reporting.py", "tests/test_ci_insights.py", "tests/test_monitor_views.py", "tests/test_regression_summary.py"}
                         or p in {"engine/metrics.py", "engine/reporting.py", "engine/ci_insights.py"}
                         or re.fullmatch(r"docs/[A-Za-z0-9_/-]+\.md", p)
                         or re.fullmatch(r"(?:monitoring/frontend|templates/monitoring/base)/[A-Za-z0-9_/-]+\.css", p))
                    and not re.search(r"approval|permission|security|sandbox|isolation|grant|auth|release|budget|gate|workflow|retirement|recovery|structured_host|autonomous|commission", p, re.I)
                    for p in paths))


def policy_ref(sid):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,60}", sid), "session_id_invalid")
    return sid + "-solomon-policy"


def _stories(policy):
    return policy["stories"] if policy.get("policy") == BATCH else [policy]


def _bound(policy, tid):
    stories = _stories(policy)
    tasks = [row["task_id"] for row in stories]
    sid = policy["session_id"]
    prefix = decision_namespace({"session_id":sid, "task_allowlist":tasks}, sid, tid)
    require(len(prefix+"-solomon-provider") <= 100, "delegation_identity_too_long")
    return {**policy, **stories[tasks.index(tid)], "prefix":prefix}


def _frozen(root, p):
    suffix = "-" + p["task_id"] if p["policy"] == BATCH else ""
    return shared_state_root(root)/"plans"/p["session_id"]/("solomon-review"+suffix+".json")


def combined(limits, count):
    """One coding call and one separately reserved review per approved task."""
    require(type(count) is int and 1 <= count <= 3, "delegation_requires_one_to_three_stories")
    require(all(type(limits[k]) is int for k in ("max_provider_invocations", "max_stories",
                "max_duration_seconds", "max_cost_microusd", "max_retries", "max_input_tokens", "max_output_tokens"))
            and limits["max_stories"] == limits["max_provider_invocations"] == count
            and 0 < limits["max_duration_seconds"] <= 172800 and limits["paid_api_fallback"] is False
            and limits["max_cost_microusd"] == limits["max_retries"] == 0
            and min(limits["max_input_tokens"],limits["max_output_tokens"]) > 0,
            "delegation_implementation_budget_invalid")
    return {**limits, "max_provider_invocations":2*count,
            **{k:limits[k]+count*host.BUDGET[k] for k in ("max_input_tokens","max_output_tokens")}}


def _check(p):
    if p["policy"] == VERSION:
        require(routine_scope(p["edit_scope"]), "delegated_scope_requires_human_review")
        return
    rows = p["stories"]
    require(p["policy"] == BATCH and isinstance(rows, list)
            and p["combined_limits"] == combined(p["implementation_limits"], len(rows))
            and p["review_provider"] == "openai" and p["review_model"] == "subscription-default"
            and re.fullmatch("[a-f0-9]{64}", p["review_inventory"]), "solomon_delegation_invalid")
    seen = set()
    for row in rows:
        _bound(p, row["task_id"])
        paths = row["edit_scope"]
        require(set(row) == {"task_id","edit_scope","criteria_digest","preimages"}
                and row["task_id"] != "RIG-0008.6" and routine_scope(paths)
                and set(row["preimages"]) == set(paths)
                and all(re.fullmatch("[a-f0-9]{64}", h) for h in
                        [row["criteria_digest"], *row["preimages"].values()]),
                "delegated_scope_requires_human_review")
        for path in paths:
            require(path.casefold() not in seen, "delegation_overlapping_edit_scope")
            seen.add(path.casefold())


def _preimages(checkout, paths):
    require(set(git(checkout, "ls-files", "--", *paths).splitlines()) == set(paths)
            and all((checkout/f).is_file() and (checkout/f).resolve() == checkout/f for f in paths),
            "delegated_tracked_preimages_required")
    return {f:hashlib.sha256((checkout/f).read_bytes()).hexdigest() for f in paths}


def preview(path, owner, root=ROOT):
    from engine.operational_commission import eligible_tasks
    owner_required(owner)
    goal, _ = approval_records(path, owner, root)
    bundle = json.loads(_read(path))
    env = bundle["parent"]
    sid = env["session_id"]
    policy_ref(sid)
    tasks = env["task_allowlist"]
    limits = combined(env["limits"], len(tasks))
    source = next(c["scope"]["source_root"] for c in env["capabilities"]
                  if c["scope"].get("resource") == "continuation_session")
    checkout = Path(source)
    admitted, deferred, blocked = eligible_tasks(checkout, tuple(env["milestone_allowlist"]), tasks)
    canonical = {row["id"]:row for row in admitted}
    require(not deferred and not blocked and not bundle["readiness_blockers"]
            and not bundle["deferred_dependencies"] and set(canonical) == set(tasks),
            "delegation_independent_ready_stories_required")
    model = host._inventory(root)
    host_id = host._host_identity(root)
    stories = []
    for tid in tasks:
        task = canonical[tid]
        paths = bundle["plans"][tid]["input"]["coding"]["edit_scope"]
        criteria = task["acceptance_criteria"]
        require(not task.get("showcase_execution_hold") and tid != "RIG-0008.6"
                and routine_scope(paths) and paths == task["files_to_modify"]
                and isinstance(criteria, list) and 1 <= len(criteria) <= 5,
                "delegated_scope_requires_human_review")
        # Fail before implementation if either model routing or machine policy
        # cannot support the independent review. No grants or calls here.
        host.review_route(root, model, "solomon-"+digest([sid,tid]), paths)
        host._machine_budget(root, dict(workflow_id="solomon.review", input=dict(task_id=tid),
                            agent_id="solomon", model=model.model, budget=host.BUDGET))
        stories.append(dict(task_id=tid, edit_scope=paths, criteria_digest=digest(criteria),
                            preimages=_preimages(checkout, paths)))
    body = {"policy": BATCH, "session_id": sid, "stories":stories, "owner": owner,
            "goal_digest": goal, "controller_commit": env["controller_commit"],
            "baseline_commit": env["initial_baseline_sha"], "source_root": source,
            "combined_limits":limits, "expires_at": env["expires_at"], "implementation_limits": env["limits"],
            "review_budget": dict(host.BUDGET), "review_host": host_id,
            "review_inventory":digest(host.route_descriptor(model)),
            "review_provider": "openai", "review_model": "subscription-default",
            "stages": list(STAGES), "release_approved": False, "automatic_rework": False}
    _check(body)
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
    _check(p)
    require(p["session_id"] == sid and p["owner"] == rec["approved_by"]
            and digest(p) == rec["fingerprint"] and p["expires_at"] == rec["expires_at"]
            and p["review_budget"] == host.BUDGET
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
            and env["task_allowlist"] == [row["task_id"] for row in _stories(p)]
            and env["limits"] == p["implementation_limits"]
            and (p["policy"] == VERSION or digest(host.route_descriptor(host._inventory(root))) == p["review_inventory"])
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
        p = _bound(p,tid)
        call = plan["payload"]
        if p["policy"] == BATCH:
            require(call["input"]["task_id"] == tid and call["input"]["source_fingerprint"] == plan["revision"]
                    and digest(call["input"]["report"]["acceptance_criteria"]) == p["criteria_digest"]
                    and call["approval_id"] == plan["approval_id"]
                    and call["cancellation_token"] == plan["cancel_token"] == p["prefix"]+"-solomon-cancel"
                    and digest(plan["route"]["selected"]) == p["review_inventory"], "solomon_review_identity_changed")
        require(active_env == env and tid == p["task_id"] and payload["coding"]["edit_scope"] == p["edit_scope"]
                and plan["role"] == "quality" and call["workflow_id"] == "solomon.review"
                and call["agent_id"] == "solomon" and call["operation"] == "interpret"
                and call["provider"] == p["review_provider"] and call["model"] == p["review_model"]
                and call["transport"] == "cli" and call["budget"] == p["review_budget"]
                and call["edit_scope"] == [] and call["context_refs"] == []
                and call["execution_id"] == _review_key(sid, tid, plan["revision"])
                and plan["approval_id"] == p["prefix"]+"-solomon-provider", "solomon_review_scope_changed")
        frozen = host.private_json(_frozen(root,p))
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


def criterion_evidence(review, report):
    """One explicit candidate-bound citation per AC, in canonical order."""
    citations = review["categories"]["coverage"]["evidence"]
    criteria = report["acceptance_criteria"]
    anchors = {c["path"] for c in report["changed_files"]} | {report["test_evidence_sha256"]}
    require(isinstance(criteria, list) and 1 <= len(criteria) == len(citations) <= 5,
            "solomon_criterion_count_mismatch")
    for index, citation in enumerate(citations, 1):
        parts = citation.split("|",2)
        require(len(parts) == 3 and parts[0] == "AC"+str(index) and parts[1] in anchors
                and len(parts[2].strip()) >= 20, "solomon_criterion_evidence_invalid")


class _Receipts:
    """Lookups during approval validation must never initialise or migrate state."""
    def __init__(self, db):
        self.uri = Path(db).resolve(strict=True).as_uri()+"?mode=ro"

    def _read(self, query, value):
        with closing(sqlite3.connect(self.uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(query, (value,)).fetchone()
            return ExecutionStateStore._record(row) if row is not None else None

    def get_execution(self, value):
        return self._read("SELECT * FROM executions WHERE execution_id=?", value)

    def get_execution_by_key(self, value):
        return self._read("SELECT * FROM executions WHERE idempotency_key=?", value)


def _review_receipt(db, p, execution_id):
    require(private_state_database(db), "private_state_database_required")
    state = _Receipts(db)
    p = _bound(p, p["task_id"])
    rec = state.get_execution(execution_id)
    require(rec is not None and rec.status == "completed" and rec.current_step is None
            and rec.task.get("runtime_skill_owner") == "quality"
            and rec.task.get("runtime_parent_workflow_id") == "solomon.review", "solomon_receipt_missing")
    payload = rec.task["input"]; inp = payload["input"]
    require(inp["task_id"] == p["task_id"] and payload["approval_id"] == p["prefix"]+"-solomon-provider"
            and payload["execution_id"] == _review_key(p["session_id"], p["task_id"], inp["source_fingerprint"])
            and payload["budget"] == p["review_budget"] and payload["provider"] == p["review_provider"]
            and payload["model"] == p["review_model"] and payload["transport"] == "cli"
            and payload["agent_id"] == "solomon" and payload["operation"] == "interpret"
            and payload["edit_scope"] == [] and payload["context_refs"] == []
            and all(c["path"] in p["edit_scope"] for c in inp["report"]["changed_files"]), "solomon_receipt_scope_changed")
    actual, out = completed(state, payload["execution_id"], "skill-quality-interpret_review")
    require(actual.execution_id == execution_id, "solomon_receipt_identity_changed")
    assessment = judgments(out, payload)
    if p["policy"] == BATCH:
        require(payload["cancellation_token"] == p["prefix"]+"-solomon-cancel"
                and payload["workflow_id"] == "solomon.review" and payload["workspace_id"] == "rig-build"
                and payload["task_id"] == payload["execution_id"].removesuffix(":interpret")
                and payload["fallback_reason"] is None and inp["report"]["changed_files"]
                and digest(inp["report"]["acceptance_criteria"]) == p["criteria_digest"],
                "solomon_review_binding_changed")
        criterion_evidence(out["output"], inp["report"])
    settled_review(db, p, payload, out)
    return payload, assessment


def settled_review(db, p, payload, out):
    """Confirm the actual independent provider attempt in both durable ledgers."""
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


def validate_delegated_record(store, value, db):
    try:
        sid = value["delegation_ref"].removesuffix("-solomon-policy")
        require(value["delegation_ref"] == policy_ref(sid), "delegation_ref_invalid")
        policy = _policy(store, sid, live=False)
        p, stage = next((bound, s) for row in _stories(policy)
                        for bound in [_bound(policy,row["task_id"])] for s in STAGES
                        if value["approval_ref"] == bound["prefix"]+"-"+s)
        if p["policy"] == BATCH and stage != "quality":
            previous = store.lookup(p["prefix"]+"-"+STAGES[STAGES.index(stage)-1])
            require(previous and previous["approval_kind"] == "delegated_quality"
                    and previous["delegation_ref"] == value["delegation_ref"]
                    and previous["review_execution_id"] == value["review_execution_id"],
                    "solomon_previous_decision_missing")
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
                f'rig-build/builds/{p["task_id"].split(".")[0]}/evidence/{p["prefix"]}-independent-review.json'}, "delegated_acceptance_scope_invalid")
        return True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, StopIteration, AttributeError, sqlite3.Error):
        return False


def _review(root, sid):
    p, _ = _session(root, sid)
    _, _, cp, tid, _, _, _, _ = checkpoint(root,sid)
    p = _bound(p,tid)
    if p["policy"] == BATCH:
        # The active baseline advances to the last integrated worktree.
        require(_preimages(Path(cp["source_root"]),p["edit_scope"]) == p["preimages"],
                "solomon_approved_preimage_changed")
    path = _frozen(root,p)
    plan = host.preview_review(sid, p["prefix"]+"-solomon-provider", p["prefix"]+"-solomon-cancel", root=root)
    # Freeze exactly one call per story. A revised candidate needs new authority.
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


def _endorse(root, sid, expected_tid, stage):
    with locked(root, sid):
        p, _ = _session(root, sid)
        store, _, _, tid, payload, _, _, _ = checkpoint(root, sid)
        p = _bound(p,expected_tid)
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
            previous = approvals.lookup(p["prefix"]+"-quality")
            require(previous and previous["approval_kind"] == "delegated_quality"
                    and previous["delegation_ref"] == policy_ref(sid), "solomon_endorsement_missing")
            rid = previous["review_execution_id"]
            _review_receipt(shared_state_database(root), p, rid)
            from engine.evidence import source_fingerprint
            require(source_fingerprint(Path(payload["worktree"]["target_path"]))["digest"] == previous["source_fingerprint"], "solomon_candidate_changed_after_review")
            if stage == "acceptance":
                merge = approvals.lookup(p["prefix"]+"-merge")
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
        tasks = [row["task_id"] for row in _stories(p)]
        seen = set()
        for _ in range(1 + len(tasks)*len(STAGES)):
            p, env = _session(root,sid)
            result = run_session(env,Path(p["source_root"]),approval_ref=sid+"-owner",root=root)
            if result.get("status") != "blocked":
                return result
            reason = result.get("reason_code","")
            code, _, tid = reason.partition(":")
            stage = BLOCKS.get(code) if tid in tasks else None
            if stage is None:
                return result
            require(result.get("operator_parent_cleanup", {}).get("status") == "released", "native_authority_cleanup_unverified")
            require((tid,stage) not in seen, "solomon_repeated_stage")
            seen.add((tid,stage))
            _endorse(root,sid,tid,stage)
        raise ValueError("autonomous_stage_limit_reached")


def evidence(root, sid):
    """Reconcile one complete three-story run without writing or invoking providers."""
    from engine.native_delivery import sequence_review, status
    db = shared_state_database(root)
    require(private_state_database(db) and private_state_database(db.parent/"approvals.db"),
            "private_state_database_required")
    approvals = ApprovalStore(db.parent/"approvals.db", read_only=True)
    policy = _policy(approvals, sid, live=False)
    require(policy["policy"] == BATCH and len(policy["stories"]) == 3,
            "three_delegated_stories_required")
    view = status(root,sid,detailed=True)
    sequence = sequence_review(view)
    tasks = [r["task_id"] for r in policy["stories"]]
    require(view["tasks"] == tasks and view["limits"] == policy["implementation_limits"]
            and sequence["status"] == "review_required" and view["provider_invocations"] == len(tasks),
            "native_sequence_unconfirmed")
    actual = view["actual_tokens"]
    fields = ("input_tokens","output_tokens")
    require(isinstance(actual,dict) and all(type(actual.get(k)) is int
            and 0 <= actual[k] <= view["limits"]["max_"+k] for k in fields),
            "implementation_usage_unconfirmed")
    actual = {k:actual[k] for k in fields}
    reviews = []
    state = _Receipts(db)
    for tid in view["completed"]:
        p = _bound(policy, tid)
        records = [approvals.lookup(p["prefix"]+"-"+stage) for stage in STAGES]
        require(all(row and row["approval_kind"] == "delegated_quality"
                    and row["delegation_ref"] == policy_ref(sid) for row in records)
                and len({row["review_execution_id"] for row in records}) == 1,
                "solomon_decisions_unconfirmed:"+tid)
        rid = records[0]["review_execution_id"]
        call, _ = _review_receipt(db,p,rid)
        frozen = host.private_json(_frozen(root,p))
        require(frozen["payload"] == call and frozen["session_id"] == sid
                and frozen["revision"] == call["input"]["source_fingerprint"]
                and digest(frozen["route"]["selected"]) == policy["review_inventory"],
                "solomon_frozen_receipt_changed:"+tid)
        review, out = completed(state,call["execution_id"],"skill-quality-interpret_review")
        stamps = [datetime.fromisoformat(r["created_at"]) for r in records]
        stages = {r["stage"]:r for r in view["receipts"] if r["task_id"] == tid}
        require(stages["implement"].get("reported_provider_invocations") == 1
                and datetime.fromisoformat(stages["test"]["updated_at"]) <= datetime.fromisoformat(review.created_at)
                <= datetime.fromisoformat(review.updated_at) <= stamps[0]
                <= datetime.fromisoformat(stages["quality"]["created_at"])
                and datetime.fromisoformat(stages["commit"]["updated_at"]) <= stamps[1]
                <= datetime.fromisoformat(stages["merge"]["created_at"])
                and datetime.fromisoformat(stages["postcheck"]["updated_at"]) <= stamps[2]
                <= datetime.fromisoformat(stages["reconcile"]["created_at"]),
                "solomon_decision_order_unconfirmed:"+tid)
        usage = {k:out["usage"][k] for k in fields}
        for k in fields:
            actual[k] += usage[k]
        reviews.append(dict(task_id=tid, review_execution_id=rid, usage=usage,
                            candidate_fingerprint=records[0]["source_fingerprint"],
                            acceptance_fingerprint=records[2]["source_fingerprint"],
                            criteria_digest=p["criteria_digest"],
                            criteria_count=len(call["input"]["report"]["acceptance_criteria"]),
                            decisions=[r["approval_ref"] for r in records]))
    require(len({r["review_execution_id"] for r in reviews}) == len(tasks)
            and all(actual[k] <= policy["combined_limits"]["max_"+k] for k in fields),
            "solomon_combined_usage_invalid")
    return dict(status="three_delegated_reviews_reconciled",sequence=sequence,reviews=reviews,
                combined_actual=actual,combined_limits=policy["combined_limits"],
                provider_invocations=view["provider_invocations"]+len(reviews),
                release_approved=False, remote_claims_verified=False)


def eligible(root=ROOT):
    """Read-only candidate summary; never choose or execute a story."""
    from engine.backlog import flatten_items
    from engine.planning import load_planning_baseline, evaluate_definition_of_ready
    base = load_planning_baseline(root)
    entries = []
    for task in flatten_items(base.backlog):
        if (task.get("status") not in {"proposed","ready"} or task.get("dispatchable") is not True
                or task.get("showcase_execution_hold") or task["id"] == "RIG-0008.6"
                or not 1 <= len(task.get("acceptance_criteria",[])) <= 5
                or not routine_scope(task.get("files_to_modify", []))):
            continue
        paths = task["files_to_modify"]
        if not all((root/p).is_file() and not (root/p).is_symlink() for p in paths):
            continue
        ready = evaluate_definition_of_ready(base, task["id"], root)
        entries.append({"task_id":task["id"],"title":task["title"],"milestone":task.get("milestone_ref"),
                        "edit_scope":paths, "lifecycle":ready.status, "dor_passed":ready.dor_passed,
                        "ready":ready.dor_passed and ready.dispatchable,
                        "requires_refinement":ready.status=="proposed" and ready.dor_passed,
                        "blockers":list(ready.blockers)})
    return {"status":"candidate_report","candidates":entries,"provider_invocations":0,
            "native_acceptance":"pending"}


def main():
    a=argparse.ArgumentParser(description=__doc__); sub=a.add_subparsers(dest="action",required=True)
    for command in ("preview","approve","start"):
        c=sub.add_parser(command); c.add_argument("file",type=Path); c.add_argument("--owner",required=True)
        if command=="approve": c.add_argument("--confirm",required=True)
    sub.add_parser("eligible")
    c=sub.add_parser("evidence");c.add_argument("session")
    c=sub.add_parser("run");c.add_argument("session")
    c=sub.add_parser("revoke");c.add_argument("session");c.add_argument("--owner",required=True)
    args=a.parse_args()
    try:
        if args.action=="eligible": result=eligible()
        elif args.action=="evidence": result=evidence(ROOT,args.session)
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
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, StopIteration, sqlite3.Error, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc,ValueError) and re.fullmatch(r"[a-zA-Z0-9_:.,-]{1,180}", str(exc)) else "autonomous_controller_failed"
        print(json.dumps({"status":"blocked","reason_code":reason}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
