"""Adam's optional offline intent suggestions. No model-selected actions."""
from __future__ import annotations

from hashlib import sha256
import json
import math
import time

from engine import adam_rag
from engine.ai_gateway import GatewayResult
from engine.registry import ROOT
from engine.retained_continuation import require
from tools.request.match_rules import _RULES, run

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
VERSION = "local-intent-v1"
PROMPTS = tuple(sorted(_RULES))
REASON = "Exact rule unmatched. Suggest one intent for operator confirmation."
ACTIONS = ("ai.invoke", "process.execute", "telemetry.publish", "approval.read")


def descriptor():
    """Read installation metadata only. No provisioning, network or encoding."""
    try:
        private, model = adam_rag.paths()
        marker = private / "ready.json"
        if (marker.is_symlink() or not marker.is_file() or not (private / "venv/bin/python").is_file()
                or not model.is_dir() or marker.stat().st_size > 4096):
            return None
        ready = json.loads(marker.read_bytes())
        if ready.get("packages") != adam_rag.PACKAGES or not isinstance(ready.get("fingerprint"), str):
            return None
        return dict(version=VERSION, model=MODEL, installed=ready["fingerprint"], operation="interpret",
                    min_similarity=0.60, min_margin=0.10, max_bytes=480, max_seconds=90)
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        return None


def rank(vectors):
    if len(vectors) != len(PROMPTS)+1:
        raise ValueError("invalid_intent_vectors")
    for row in vectors:
        if (len(row) != 384 or any(type(v) is not float or not math.isfinite(v) for v in row)
                or abs(1 - math.fsum(v*v for v in row)) > .01):
            raise ValueError("invalid_intent_vectors")
    by_intent = {}
    for text, vec in zip(PROMPTS, vectors[1:]):
        score = math.fsum(x*y for x, y in zip(vectors[0], vec))
        intent = _RULES[text]
        by_intent[intent] = max(by_intent.get(intent, -1.), score)
    ordered = sorted(by_intent, key=lambda k: (-by_intent[k], k))
    first, second = ordered[:2]
    return first if by_intent[first] >= .60 and by_intent[first]-by_intent[second] >= .10 else None


def encode(inputs, seconds, descriptor):
    private, model = adam_rag.paths()
    deadline = time.monotonic()+seconds
    marker = private/"ready.json"
    require(not marker.is_symlink() and adam_rag.fingerprint(model) == descriptor["installed"],
            "local_model_changed")
    remaining = deadline-time.monotonic()
    require(remaining > 0, "local_timeout")
    return adam_rag.worker("intent", model, inputs, timeout=remaining)


def invoke(gateway, *, text, task_id, workspace, session, route, seconds):
    """One approved chat turn, reserved by the host before entry. Fixed offline adapter."""
    if (not route or route != descriptor() or not isinstance(text,str)
            or run({"text":text},{})["status"] != "unmatched" or not 1 <= seconds <= 90
            or len(text.encode()) > route["max_bytes"]):
        return GatewayResult("denied",reason_code="local_intent_unavailable")
    scope = dict(resource="local_intent", model=MODEL, session=session, task=task_id,
                 workspace_id=workspace, operation=VERSION)
    def authorised():
        return (gateway._approval_check(session, scope) is True and not gateway._cancellation_check(session)
                and all(gateway._permission_check(p,scope) is True for p in ACTIONS))
    if not authorised():
        return GatewayResult("denied", reason_code="local_intent_denied")
    execution = task_id + ":minilm"
    event = dict(execution_id=execution, attempt_id=execution+":1", task_id=task_id, provider="local",
                 model=MODEL, transport="cli", billing_type="unknown", workspace_id=workspace, agent_id="adam",
                 workflow_id="adam.intake", operation="interpret", network_requests=0,
                 reason_fingerprint=sha256(REASON.encode()).hexdigest())
    start = time.monotonic()
    if gateway._usage_recorder(dict(event,status="started")) is not True:
        return GatewayResult("denied",reason_code="usage_unavailable")
    success = attempted = False
    intent = tokens = None
    try:
        require(authorised(),"revoked")
        attempted = True
        remaining = seconds - (time.monotonic()-start)
        require(remaining > 0,"local_timeout")
        vectors, tokens = encode([text,*PROMPTS], remaining, route)
        require(type(tokens) is int and 0 < tokens <= 1024,"invalid_local_tokens")
        intent = rank(vectors)
        success = authorised() and time.monotonic()-start <= seconds
    except Exception:
        # The attempt still consumes the turn. Never retry or fall back.
        tokens = None
    event.update(status="succeeded" if success else "failed", duration_ms=int((time.monotonic()-start)*1000),
                 input_tokens=tokens, output_tokens=0 if tokens is not None else None)
    if gateway._usage_recorder(event) is not True:
        success = False
    return GatewayResult("succeeded" if success else "failed", output={"intent":intent} if success else None,
                         reason_code=None if success else "local_intent_failed", execution_id=execution,
                         invocation_count=int(attempted))


def turn(root, ticket, index, folder, message, recheck):
    from engine import adam_chat as chat
    from engine.ai_gateway import AIGateway
    from engine.runtime_paths import shared_state_database
    from engine.usage import UsageLedger
    text = message.removeprefix("/intent ").strip()
    require(chat.safe(text) and 0 < len(text.encode()) <= 480, "invalid_local_intent")
    rule = run({"text":text},{})
    require(rule["status"] != "rejected", "invalid_local_intent")
    sid = ticket["session_id"]
    task = f"{sid}-{index:02d}"
    wid = ticket["workspace"]
    match = rule["intent"]
    calls = 0
    approved = ticket.get("local_intent")
    require(recheck(), "local_intent_revoked")
    if not match:
        require(approved and approved == descriptor(), "local_intent_unavailable")
        require(chat.permitted(root,ticket,{"resource":"vector_collection","scope":wid}).allowed,
                "local_intent_denied")
    folder.mkdir(mode=0o700)
    try:
        if not match:
            def allowed(perm, scope):
                if (perm not in ACTIONS or not chat.live(root, ticket)
                        or not chat.permitted(root,ticket,{"resource":"vector_collection","scope":wid}).allowed):
                    return False
                sets=chat.host.LazyGrantStore(root).grant_sets_for(
                    principal="intake", workflow=chat.FLOW, workspace=wid, permission=perm, scope=scope)
                return not any(r["effect"] == "deny" for rows in sets.values() for r in rows)
            gateway = AIGateway(capabilities={}, adapters={}, permission_check=allowed,
                approval_check=lambda session,scope: session==sid and recheck() and ticket == chat.current_ticket(root,ticket),
                usage_recorder=UsageLedger(shared_state_database(root)),
                cancellation_check=lambda _: not chat.live(root,ticket))
            remaining = (chat.host.datetime.fromisoformat(ticket["expires_at"])-chat.n.now()).total_seconds()
            from engine.machine_policy import resolve, timeout
            settings = resolve(root)
            maximum = timeout(settings,"adam",MODEL,task) if settings else approved["max_seconds"]
            require(ticket["budget"]["max_input_tokens"] >= 1024 and
                    (not settings or settings["settings"]["max_input_tokens"] >= 1024), "local_budget_unavailable")
            result = gateway.invoke_local_intent(text=text, task_id=task, workspace=wid, session=sid,
                route=approved, seconds=min(int(remaining), maximum, ticket["budget"]["timeout_seconds"],90))
            require(result.status=="succeeded", "local_intent_failed")
            calls = result.invocation_count
            match = result.output["intent"]
        recheck()
        reply = ("Suggested intent is " + match.replace("_"," ") + ". Confirm it in a structured request."
                 if match else "I could not distinguish a single intent. Please specify the action and target.")
        entry = dict(id=task, speaker="Adam", message=message, date=chat.n.now().isoformat(), reply=reply,
                     brief="", summary="Local intent review", citations=[], remember=False, local_only=True,
                     retrieval="local_semantic" if calls else "exact", rule_id=rule["rule_id"],
                     suggested_intent=match, dispatch_authorised=False, sources=[], requested_model=MODEL if calls else None)
        chat.n._save(folder/"result.json",entry)
        return dict(status="answered",turn=index,entry=entry,provider_invocations=calls)
    except Exception:
        chat.n._save(folder/"failed",{"automatic_retry":False})
        raise
