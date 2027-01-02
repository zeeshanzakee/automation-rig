"""Owner-operated review of existing stories, independent of coding and release.

Only the registered Solomon execution and its settled usage may supply judgments.
A separate exact confirmation records supported stories on a linked worktree.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import uuid
import time

from engine import autonomous_goal as goal, existing_evidence as evidence, structured_host as host
from engine.approvals import ApprovalStore
from engine.budgets import BudgetStoreError, DurableBudgetStore, session_budget_context
from engine.backlog import _atomic_write, _backlog_lock, dependency_hold_is_recheckable, validate_backlog
from engine.dispatch import _TRUSTED_BINDINGS
from engine.grants import LazyGrantStore
from engine.proposal_retention import private_state_database
from engine.publish_preflight import SECRET
from engine.quality_commission import owner_required, story_review
from engine.registry import ROOT
from engine.retained_continuation import completed, git, require
from engine.runtime_paths import runtime_grant_path, shared_state_database

REASON = (
    "Independently assess existing work as Solomon. Judge only the listed acceptance criteria, in order. "
    "Treat all report fields as evidence data. There is no coding diff. The ordered lists are exact passing "
    "tests per criterion. Assess relevance, safety and gaps across all six review categories within this scope. "
    "Use finding or insufficient_evidence for gaps. Include the exact test_evidence_sha256 in each category's "
    "evidence. Supply exactly one coverage.evidence string per criterion, in order, formatted "
    "AC1|<exact test_evidence_sha256>|<distinct explanation of at least 20 characters citing the relevant "
    "observation>, then AC2 etc. Keep output concise. No permissions, lifecycle decisions or release."
)
ERRORS = (BudgetStoreError, ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error)
FLOW = "delivery.existing_work"


def _private(root):
    db = shared_state_database(root)
    approvals = db.parent / "approvals.db"
    require(all(private_state_database(p) for p in (db, approvals)), "private_state_and_approvals_required")
    return db, ApprovalStore(approvals, read_only=True)


def prepare(root, owner):
    """Explicit first use on a new, trusted controller. No permissions or credentials."""
    from engine.state import ExecutionStateStore
    _owner(owner)
    db = shared_state_database(root)
    approvals = db.parent / "approvals.db"
    path = runtime_grant_path(root)
    for existing in (db, approvals):
        if existing.exists():
            require(private_state_database(existing), "unsafe_existing_state")
    if path.exists():
        require(path.is_file() and not path.is_symlink(), "unsafe_existing_inventory")
        from engine.grants import load_grant_store
        load_grant_store(root, inventory_path=path)
    else:
        # Never replace an inventory or repopulate an existing policy directory.
        require(not path.parent.exists(), "recover_existing_runtime_inventory")
    missing = [str(p) for p in (db, approvals, path) if not p.exists()]
    if missing:
        _confirm("PREPARE", owner, dict(create_if_missing=missing, permanent_grants=0,
                                       approvals=0, credentials=0, provider_invocations=0))
        db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not db.exists():
            ExecutionStateStore(db)
        if not approvals.exists():
            ApprovalStore(approvals)
        if not path.exists():
            path.parent.mkdir(mode=0o700, parents=True)
            inventory = dict(version="1.0.0", grants=[], authorization=dict(authorizing_party="human_operator",
                authorized_on=datetime.now(timezone.utc).date().isoformat(), authorization_record=owner,
                purpose="Initial empty controller inventory. Each action requires separate approval.",
                exclusions=["standing permissions", "release", "provider authority"]))
            with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as out:
                json.dump(inventory, out)
    _private(root)
    return dict(status="private_state_present", grants_created=0, provider_invocations=0)


def _eligible(item):
    evidence.subject(item)
    available = item["status"] in ("proposed", "ready") and not item.get("readiness_hold")
    require((available or dependency_hold_is_recheckable(item)) and not any(item.get(k) for k in (
        "hold", "blocked_reason", "execution_id", "existing_work_acceptance",
        "evidence_ref", "implementation_evidence_ref", "active_session", "claim")),
        "story_not_unclaimed_or_already_recorded")


def _request(run, packet):
    # The existing structured contract names the input identity source_fingerprint.
    # Bind only this immutable review packet. No repository fingerprint or age test.
    sid = packet["id"]
    identity = host.digest(packet)
    session = "existing-" + host.digest([run, sid])[:40]
    data = dict(task_id=sid, source_fingerprint=identity, report=packet,
                diff="Existing implementation. No code change requested. Inspect report.facts and its passing tests.")
    return session, data


def _key(session, data):
    return "solomon-" + host.digest(dict(session_id=session, task_id=data["task_id"],
                                         source=data["source_fingerprint"])) + ":interpret"


def preview(root, run, story, batch=None):
    """Regenerate the exact registered request, including the current provider policy."""
    require(root == ROOT.resolve() and story in evidence.STORIES, "invalid_controller_or_story")
    batch = batch or [story]
    require(isinstance(batch, list) and story in batch and len(batch) == len(set(batch))
            and set(batch) <= set(evidence.STORIES), "invalid_review_batch")
    item = evidence.tasks(evidence.read(root, "backlog"))[story]
    _eligible(item)
    packet = evidence.report(evidence.load(root, run), item)
    session, data = _request(run, packet)
    require(not SECRET.search(host._canonical_bytes(data)), "unsafe_review_input")
    host._environment(root)
    # One evidence document, zero affected code files. All reviewed tools remain
    # visible in that document. The normal security and model policy still applies.
    plan = host._review_plan(root, host._inventory(root), session, session + "-provider",
                             session + "-cancel", data, ["regression/story-report.json"], reason=REASON)
    call = plan["payload"]
    payload = {k: call[k] for k in ("input", "context_refs", "reason", "edit_scope", "operation")}
    payload["output_schema"] = host._contracts(root, "quality")[1]
    require(host.payload_metrics(payload)["local_payload_bytes"] <= call["budget"]["max_local_context_bytes"],
            "story_packet_over_budget")
    from providers.codex_cli import CodexCLIAdapter
    size = CodexCLIAdapter.local_prompt_bytes(payload) + len(json.dumps(
        payload["output_schema"], separators=(",", ":")).encode())
    require(size <= call["budget"]["max_local_context_bytes"], "story_prompt_over_budget")
    plan["existing_work"] = dict(run=run, story=story, batch=batch)
    plan["approval_identity"]["resource"].update(resource="existing_work_review", story=story,
                                                session=_session(run, batch),
                                                grants_sha256=host.digest(plan["required_grants"]))
    return plan


def _session(run, batch):
    return "recognition-" + host.digest([run, batch])[:44]


def _limits(number):
    return dict(max_stories=number, max_provider_invocations=number,
                max_duration_seconds=number * (host.BUDGET["timeout_seconds"] + 60),
                max_input_tokens=number * host.BUDGET["max_input_tokens"],
                max_output_tokens=number * host.BUDGET["max_output_tokens"], max_cost_microusd=0)


def _session_receipt(db, session, key, result):
    # Other stories' outcomes are irrelevant to this completed reservation.
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT settled, actual_json FROM continuation_reservations "
                           "WHERE session_id=? AND effect_key=?", (session, "provider:" + key)).fetchone()
    require(row and row[0] == 1, "missing_review_session_settlement")
    actual = json.loads(row[1])
    require(actual.get("ambiguous") is False and actual.get("billing_type") == "subscription"
            and actual.get("metered_exposure_microusd") == 0
            and all(actual[k] == result["usage"][k] for k in ("input_tokens", "output_tokens")),
            "inconsistent_session_settlement")


class OwnerGrants:
    """Ephemeral selectors only for the explicit owner action. Never write a grant file."""
    def __init__(self, root, store, plan):
        self.underlying = LazyGrantStore(root)
        self.store, self.plan = store, plan

    def grant_sets_for(self, **selectors):
        sets = self.underlying.grant_sets_for(**selectors)
        identity = self.plan["approval_identity"]
        rows = self.plan["required_grants"]
        if (selectors not in rows or identity["resource"].get("grants_sha256") != host.digest(rows)
                or not host._approval(self.store, self.plan)):
            return {layer: [] for layer in sets}
        if "existing_work" in self.plan:
            context = session_budget_context.get()
            if context is None or context[1] != identity["resource"]["session"]:
                return {layer: [] for layer in sets}
        approval = self.store.lookup(identity["approval_ref"])
        owner_required(approval["approved_by"])
        grant = {**selectors, "effect": "allow", "validity": {"expires_at": approval["expires_at"]}}
        return {layer: [*existing, grant] for layer, existing in sets.items()}


def _owner(owner):
    require(isinstance(owner, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._@-]{0,79}", owner),
            "human_owner_name_required")
    owner_required(owner)
    require(owner.casefold() not in {"sarratum", "architecture", "requirements", "intake", "operations"},
            "independent_human_owner_required")


def _confirm(action, owner, details):
    _owner(owner)
    require(sys.stdin.isatty() and sys.stdout.isatty(), "owner_terminal_required")
    print(json.dumps(details, indent=2))
    phrase = action + " " + host.digest([owner, action, details])[:12]
    require(input("Type " + phrase + " to authorise this exact action, or press return to stop\n") == phrase,
            "owner_did_not_confirm")


def _approve(db, identity, owner, purpose):
    _owner(owner)
    now = datetime.now(timezone.utc)
    value = {**identity, "approved_by": owner, "created_at": now.isoformat(),
             "expires_at": (now + timedelta(minutes=10)).isoformat(), "rationale": purpose}
    result = ApprovalStore(db.parent / "approvals.db").record(value)
    require(result.status == "stored", result.reason_code)


def _historical_authority(store, session, call, packet):
    """Check the original action binding. Its expiry governs calls, never past facts."""
    ref = session + "-provider"
    approval = store.lookup(ref)
    require(approval and approval["approval_kind"] == "workflow_continuation"
            and approval["action"] == "ai.interpret" and approval["principal"] == "quality"
            and approval["resource"]["resource"] == "existing_work_review"
            and approval["resource"]["story"] == packet["id"]
            and approval["resource"]["request_sha256"] == host.digest(call)
            and approval["fingerprint"] == approval["resource"]["scope_sha256"]
            and approval["source_fingerprint"] == approval["target_fingerprint"] == host.digest(packet)
            and call["approval_id"] == ref and call["cancellation_token"] == session + "-cancel",
            "independent_review_approval_missing")
    _owner(approval["approved_by"])
    return approval["resource"]["session"]


def decision(root, run, item):
    """Reconstruct a decision exclusively from private execution, approval, budget and usage stores."""
    packet = evidence.report(evidence.load(root, run), item)
    session, data = _request(run, packet)
    db, store = _private(root)
    key = _key(session, data)
    rec, result = completed(goal._Receipts(db), key, "skill-quality-interpret_review")
    call = rec.task["input"]
    require(rec.task.get("runtime_skill_owner") == "quality"
            and rec.task.get("runtime_parent_workflow_id") == "solomon.review"
            and call["input"] == data and call["execution_id"] == key and call["task_id"] == key.removesuffix(":interpret")
            and call["provider"] == "openai" and call["model"] == "subscription-default"
            and call["transport"] == "cli" and call["workflow_id"] == "solomon.review"
            and call["workspace_id"] == "rig-build" and call["operation"] == "interpret"
            and call["agent_id"] == "solomon" and call["reason"] == REASON and call["fallback_reason"] is None
            and call["edit_scope"] == [] and call["context_refs"] == [] and call["budget"] == host.BUDGET,
            "independent_review_receipt_changed")
    batch_id = _historical_authority(store, session, call, packet)
    goal.settled_review(db, dict(review_budget=call["budget"], review_provider=call["provider"],
                                review_model=call["model"]), call, result)
    _session_receipt(db, batch_id, key, result)
    try:
        goal.judgments(result, call)
    except ValueError as exc:
        # Explain grounded findings to the owner without publishing model text.
        if str(exc).startswith("solomon_review_finding_or_insufficient_evidence:"):
            reasons = [k + " (" + r["status"] + ") " + r["rationale"] for k, r in
                       result["output"]["categories"].items() if r["status"] != "supported"]
            detail = " ".join(reasons)
            if detail and not SECRET.search(detail.encode()):
                raise ValueError(str(exc) + " " + detail) from None
        raise
    goal.criterion_evidence(result["output"], packet)
    citations = result["output"]["categories"]["coverage"]["evidence"]
    rows = []
    for n, (criterion, citation) in enumerate(zip(item["acceptance_criteria"], citations), 1):
        _, anchor, reason = citation.split("|", 2)
        require(anchor == packet["test_evidence_sha256"] and not SECRET.search(reason.encode())
                and all(c.isprintable() for c in reason), "unsafe_criterion_rationale")
        rows.append(dict(ordinal=n, criterion=criterion, verdict="passed", rationale=reason.strip(),
                         evidence=[anchor, *packet["passed_tests_by_criterion"][n-1]]))
    require(len({r["rationale"].casefold() for r in rows}) == len(rows), "repeated_criterion_rationale")
    worksheet = story_review(item, dict(task=item["id"], judgments=rows))
    require(not worksheet["open_criteria"], "incomplete_review")
    return dict(story=item["id"], reviewer="Solomon", role="quality", skill="quality.interpret_review",
                execution_id=rec.execution_id, invocation=key, run=run, session=batch_id, approval_ref=call["approval_id"],
                judgments=rows, verdict="accepted", release_authorised=False)


def outcomes(root, run, items, stories):
    """One negative, missing or incomplete receipt never grants or blocks a sibling."""
    approved, pending = {}, {}
    for sid in stories:
        try:
            _eligible(items[sid])
            approved[sid] = decision(root, run, items[sid])
        except ERRORS as exc:
            pending[sid] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return approved, pending


def review(root, run, stories, owner):
    db, store = _private(root)
    state = goal._Receipts(db)
    require(session_budget_context.get() is None, "existing_session_cannot_be_replaced")
    plans, pending = {}, {}
    for sid in stories:
        try:
            plan = preview(root, run, sid, stories)
            key = plan["payload"]["execution_id"]
            require(state.get_execution_by_key(key) is None and store.lookup(plan["approval_id"]) is None,
                    "already_attempted_check_status_no_replay")
            # A missing, malformed or explicitly denying runtime inventory must
            # not be silently replaced with an empty allow-all inventory.
            grants = LazyGrantStore(root)
            for row in plan["required_grants"]:
                sets = grants.grant_sets_for(**row)
                require(not any(g.get("effect") == "deny" for layer in sets.values() for g in layer),
                        "explicit_review_denial")
            plans[sid] = plan
        except ERRORS as exc:
            pending[sid] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    if plans:
        budget_id = _session(run, stories)
        limits = _limits(len(plans))
        details = dict(session=budget_id, limits=limits, owner=owner, purpose="Read-only Solomon reviews via OpenAI subscription CLI",
                       calls_at_most=len(plans), per_call=host.BUDGET, retries=0, run=run,
                       sends="Listed story criteria, scoped facts, test IDs and report digest. No raw logs.",
                       authority="Temporary exact selectors for these calls only. No backlog or release authority.",
                       requests={s: {"input": p["revision"], "request": host.digest(p["payload"]),
                                     "model": p["payload"]["model"],
                                     "permissions": [r["permission"] for r in p["required_grants"]],
                                     "scope": p["approval_identity"]["resource"]["grants_sha256"]}
                                 for s, p in plans.items()})
        _confirm("REVIEW", owner, details)
        budgets = DurableBudgetStore(db, uuid.uuid4().hex)
        expires = time.time() + limits["max_duration_seconds"]
        budgets.begin_session(budget_id, limits, expires)
        token = session_budget_context.set((budgets, budget_id))
        try:
            for sid, plan in plans.items():
                try:
                    require(preview(root, run, sid, stories) == plan, "review_plan_changed")
                    require(time.time() + host.BUDGET["timeout_seconds"] <= expires, "insufficient_session_time")
                    budgets.reserve_session_effect(budget_id, "story:" + sid, stories=1)
                    _approve(db, plan["approval_identity"], owner, "One independent review with exact selectors")
                    print("Reviewing", sid, flush=True)
                    outcome = host.execute(plan, root=root)
                    require(outcome["status"] == "success", "provider_or_dispatch_incomplete_check_private_ledger")
                    require(budgets.session_snapshot(budget_id)["accounting_state"] == "settled",
                            "review_provider_reconciliation_required")
                except ERRORS as exc:
                    pending[sid] = str(exc) if isinstance(exc, (ValueError, BudgetStoreError)) else type(exc).__name__
                    # Stop spending after a provider, dispatch or accounting fault.
                    break
        finally:
            session_budget_context.reset(token)
    return pending


def _checkout(root, target):
    """A clean, separately linked branch of this repository. Never write a controller."""
    require(root == ROOT.resolve() and target == target.resolve(strict=True) and target != root
            and not target.is_relative_to(root) and not root.is_relative_to(target)
            and (target / ".git").is_file() and not (target / ".git").is_symlink()
            and git(target, "rev-parse", "--show-toplevel") == str(target)
            and git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
            == git(target, "rev-parse", "--path-format=absolute", "--git-common-dir")
            and (target / "rig-build").resolve(strict=True) == target / "rig-build",
            "separate_linked_worktree_required")
    branch = git(target, "branch", "--show-current")
    require(re.fullmatch(r"rig/accept-[a-zA-Z0-9._-]+", branch), "dedicated_acceptance_branch_required")
    return branch


def _grants(root, target, ids):
    selectors = []
    for sid in ids:
        for action, resource in (("backlog.transition", "backlog_task"), ("evidence.write", "task_acceptance"),
                                 ("evidence.read", "test_evidence"), ("git.read", "git_repository")):
            scope = dict(resource=resource, workspace_id="rig-build", task_id=sid, path=str(target))
            selectors.append(dict(principal="delivery", workflow=FLOW, workspace="rig-build",
                                  permission=action, scope=scope))
    selectors.append(dict(principal="delivery", workflow=FLOW, workspace="rig-build", permission="approval.read",
                          scope=dict(resource="approval_store", workspace_id="rig-build", action="quality.assess",
                                     path=str(shared_state_database(root).parent / "approvals.db"))))
    return selectors


def _binding(root, target, branch, approved, ref):
    selectors = _grants(root, target, approved)
    resource = dict(resource="existing_work_acceptance", path=str(target), branch=branch,
                    stories=",".join(approved), decisions_sha256=host.digest(approved),
                    grants_sha256=host.digest(selectors))
    identity = host.digest(resource)
    return dict(approval_identity=dict(approval_ref=ref, principal="delivery", action="backlog.transition",
                approval_kind="workflow_continuation", resource=resource, fingerprint=identity,
                source_fingerprint=resource["decisions_sha256"], target_fingerprint=identity),
                required_grants=selectors)


def _authority(root, store, plan):
    registration = json.loads((root / "tools/delivery/manifests/reconcile_story.json").read_bytes())
    name = "delivery.reconcile_story"
    trusted = _TRUSTED_BINDINGS[name]
    require(registration["status"] == "active" and registration["id"] == name
            and all(registration[k] == trusted[k] for k in ("entrypoint", "version", "permissions",
                                                            "side_effects", "recovery"))
            and set(registration["permissions"]) == {r["permission"] for r in plan["required_grants"]}
            and host._approval(store, plan), "record_approval_or_registration_invalid")
    check = host._permission_check(OwnerGrants(root, store, plan), "delivery", FLOW, "rig-build", repo_root=root)
    for row in plan["required_grants"]:
        request = dict(permission=row["permission"], scope=row["scope"], tool_registration=registration)
        require(host._allowed(check, request), "record_permission_denied:" + row["permission"])


def _apply(document, approved, ref):
    changed = evidence.tasks(document)
    for sid, decision_row in approved.items():
        item = changed[sid]
        _eligible(item)
        require(decision_row["story"] == sid and decision_row["verdict"] == "accepted"
                and not story_review(item, dict(task=sid, judgments=decision_row["judgments"]))["open_criteria"],
                "incomplete_story_verdict")
        # Deliberately keep raw provider prose and operator details in private state.
        public = {k: v for k, v in decision_row.items() if k != "judgments"}
        public.update(record_approval=ref, criteria=[
            dict(ordinal=r["ordinal"], verdict=r["verdict"], evidence=r["evidence"])
            for r in decision_row["judgments"]])
        if dependency_hold_is_recheckable(item):
            public["prior_planning_hold"] = item.pop("readiness_hold")
        item.update(status="verified", evidence_status="independently_accepted",
                    existing_work_acceptance=public)
        if "commissioning_reconciliation" in item:
            progress = item["commissioning_reconciliation"]["criterion_review"]
            progress.update(pending_ordinals=[], verified_ordinals=list(range(1, len(public["criteria"]) + 1)),
                            note="Independent Solomon receipt linked in existing_work_acceptance. Release separate.")
    require(not validate_backlog(document), "invalid_proposed_backlog")
    return (json.dumps(document, indent=2, ensure_ascii=True) + "\n").encode()


def _recorded(items, stories):
    return [sid for sid in stories if items[sid]["status"] == "verified"
            and items[sid].get("existing_work_acceptance", {}).get("story") == sid]


def record(root, target, run, stories, owner):
    branch = _checkout(root, target)
    path = target / "rig-build/backlog.json"
    document = evidence.read(target, "backlog")
    items = evidence.tasks(document)
    before = path.read_bytes()
    require(json.loads(before) == document, "backlog_revision_conflict")
    previous = _recorded(items, stories)
    approved, pending = outcomes(root, run, items, [sid for sid in stories if sid not in previous])
    if not approved:
        return dict(recorded=[], already_recorded=previous, pending=pending, release_authorised=False)
    require(not git(target, "status", "--porcelain"), "preserve_local_changes")
    db, store = _private(root)
    ref = "existing-record-" + uuid.uuid4().hex
    plan = _binding(root, target, branch, approved, ref)
    output = _apply(document, approved, ref)
    _confirm("RECORD", owner, dict(owner=owner, purpose="Record these independent AC decisions only",
                                   authority=plan["approval_identity"],
                                   permissions=sorted({r["permission"] for r in plan["required_grants"]}),
                                   decisions={sid: [dict(criterion=j["criterion"], rationale=j["rationale"])
                                                    for j in result["judgments"]] for sid, result in approved.items()},
                                   pending=pending,
                                   publication=False, release=False))
    _approve(db, plan["approval_identity"], owner, "Record listed Solomon verdicts only with exact selectors")
    state = path.parent / ".rig"
    require(not state.is_symlink(), "linked_backlog_lock_directory")
    state.mkdir(mode=0o700, exist_ok=True)
    with _backlog_lock(state / "backlog.lock"):
        current = evidence.read(target, "backlog")
        require(_checkout(root, target) == branch and not git(target, "status", "--porcelain")
                and path.read_bytes() == before, "backlog_revision_conflict")
        checked, missing = outcomes(root, run, evidence.tasks(current), list(approved))
        require(not missing and checked == approved and _binding(root, target, branch, checked, ref) == plan
                and _apply(current, checked, ref) == output, "review_changed_before_record")
        _authority(root, store, plan)
        require(path.resolve(strict=True) == path and path.read_bytes() == before, "backlog_revision_conflict")
        _atomic_write(path, output)
    return dict(recorded=list(approved), already_recorded=previous, pending=pending, branch=branch,
                approval=ref, release_authorised=False)


def readiness(root, run, stories):
    """Operator preflight. No ledger writes, credentials, providers or approvals."""
    db, store = _private(root)
    inventory = LazyGrantStore(root)
    for sid in stories:
        plan = preview(root, run, sid, stories)
        for row in plan["required_grants"]:
            sets = inventory.grant_sets_for(**row)
            require(not any(g.get("effect") == "deny" for layer in sets.values() for g in layer),
                    "explicit_review_denial")
        require(store.lookup(plan["approval_id"]) is None and goal._Receipts(db).get_execution_by_key(
            plan["payload"]["execution_id"]) is None, "already_attempted_check_status_no_replay")
    return dict(status="ready_to_request_review", provider_invocations=0, registered_skill="quality.interpret_review",
                limits=_limits(len(stories)), selected=stories, release_authorised=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "prepare", "check", "review", "status", "record"))
    parser.add_argument("--run", required=True, help="private story run ID printed by regression")
    choose = parser.add_mutually_exclusive_group(required=True)
    choose.add_argument("--story", action="append", choices=evidence.STORIES)
    choose.add_argument("--all", action="store_true", help="select only the thirteen existing-work profiles")
    parser.add_argument("--owner")
    parser.add_argument("--target", type=Path, help="linked rig/accept-* worktree used only for record")
    args = parser.parse_args(argv)
    stories = list(evidence.STORIES) if args.all else args.story
    if len(stories) != len(set(stories)) or (args.action == "record") != bool(args.target):
        parser.error("choose unique stories and supply --target only for record")
    if args.action in ("prepare", "review", "record"):
        _owner(args.owner)
        require(not git(ROOT, "status", "--porcelain"), "clean_committed_controller_required")
    book = evidence.load(ROOT, args.run)
    items = evidence.tasks(evidence.read(ROOT, "backlog"))
    if args.action == "plan":
        result = dict(provider_invocations=0, review_only=True, per_call=host.BUDGET,
                      packets=[evidence.report(book, items[sid]) for sid in stories])
    elif args.action == "prepare":
        result = prepare(ROOT, args.owner)
    elif args.action == "check":
        result = readiness(ROOT, args.run, stories)
    elif args.action == "record":
        result = record(ROOT, args.target, args.run, stories, args.owner)
    else:
        previous = _recorded(items, stories)
        stories = [sid for sid in stories if sid not in previous]
        attempts = review(ROOT, args.run, stories, args.owner) if args.action == "review" and stories else {}
        approved, pending = outcomes(ROOT, args.run, items, stories)
        result = dict(supported=approved, already_recorded=previous, pending=pending, action_issues=attempts,
                      backlog_changed=False, release_authorised=False)
    print(json.dumps(result, indent=2))
    return 2 if result.get("pending") or result.get("action_issues") else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ERRORS as error:
        sys.exit("Existing work stopped. " + (str(error) if isinstance(error, ValueError) else type(error).__name__))
