"""Read-only, central-only projections of existing durable operational records.

This is not evidence acceptance, a billing calculator, or another event store.
Usage is attributed to the UTC day of a terminal record, otherwise of start.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
from pathlib import Path
import sqlite3
from typing import Any

from jsonschema import Draft202012Validator

from engine.runtime_paths import shared_state_database
from engine.usage import UsageLedger

_AGENTS = frozenset({"adam", "mary", "aharon", "david", "idris", "noah", "solomon", "moshe", "khwarizmi","sarratum"})
_STATUSES = ("pending", "running", "completed", "interrupted", "reconciliation_required")
_METRICS = ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens", "duration_ms")
_LIMIT = 100_000
_SCHEMA = Draft202012Validator(json.loads(
    (Path(__file__).resolve().parents[1] / "contracts/central-observability.v1.schema.json").read_text(encoding="utf-8")))


def _utc(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("observability_timestamp_invalid")
    return result.astimezone(timezone.utc)


def _empty() -> dict:
    return {
        "attempts": 0, "succeeded": 0, "failed": 0, "incomplete": 0,
        "unpaired_terminal": 0, "subscription_attempts": 0, "unknown_cost_attempts": 0,
        "metrics": {m: {"known_total": None, "known_attempts": 0, "unknown_attempts": 0} for m in _METRICS},
        "cost_by_currency": {},
    }


def _accumulate(target: dict, payload: dict, *, unpaired: bool) -> None:
    target["attempts"] += 1
    status = payload["status"]
    target[status if status != "started" else "incomplete"] += 1
    target["unpaired_terminal"] += int(unpaired)
    target["subscription_attempts"] += int(payload["billing_type"] == "subscription")
    terminal = status != "started"
    for name in _METRICS:
        metric = target["metrics"][name]
        value = payload[name] if terminal else None
        if value is None:
            metric["unknown_attempts"] += 1
        else:
            metric["known_attempts"] += 1
            metric["known_total"] = (metric["known_total"] or 0) + value
    amount, currency = payload["cost_amount"], payload["cost_currency"]
    if not terminal or amount is None or currency is None:
        target["unknown_cost_attempts"] += 1
        return
    # Preserve exact decimal arithmetic and bound attacker-controlled/legacy
    # precision. A value outside the reporting contract is unknown, not zero.
    try:
        decimal = Decimal(amount)
        if (len(amount) > 64 or not decimal.is_finite() or decimal < 0
                or decimal.as_tuple().exponent < -18 or decimal.adjusted() > 36):
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        target["unknown_cost_attempts"] += 1
        return
    entry = target["cost_by_currency"].setdefault(currency, {"known_amount": "0", "known_attempts": 0})
    with localcontext() as context:
        context.prec = 80
        entry["known_amount"] = format(Decimal(entry["known_amount"]) + (decimal or Decimal(0)), "f")
    entry["known_attempts"] += 1


def _evidence_inventory(root: Path) -> dict:
    """Declared catalogue coverage only; never reclassify evidence as current."""
    path = root / "rig-build" / "backlog.json"
    if not path.is_file():
        return {"status": "unavailable", "leaf_tasks": 0, "declared_verified": 0,
                "with_evidence_reference": 0, "verified_without_reference": 0}
    if path.resolve(strict=True) != path:
        raise ValueError("observability_backlog_path_invalid")
    from engine.backlog import flatten_items
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("items"), list):
        raise ValueError("observability_backlog_invalid")
    items = flatten_items(document)
    identities = [item.get("id") for item in items]
    if any(not isinstance(value, str) or not value for value in identities) or len(set(identities)) != len(identities):
        raise ValueError("observability_backlog_invalid")
    leaves = [item for item in items if not item.get("subtasks")]
    linked = lambda item: bool(item.get("evidence_ref") or item.get("implementation_evidence_ref"))
    verified = [item for item in leaves if item.get("status") == "verified"]
    return {"status": "declared_only", "leaf_tasks": len(leaves), "declared_verified": len(verified),
            "with_evidence_reference": sum(linked(item) for item in leaves),
            "verified_without_reference": sum(not linked(item) for item in verified)}


def _usage_rows(db: sqlite3.Connection, tables: set[str]) -> list:
    if "usage_event_keys" not in tables:
        return []
    if not {"event_outbox", "events"} <= tables:
        raise ValueError("observability_usage_store_incomplete")
    rows = db.execute("""
        SELECT k.event_key,k.payload_json,k.event_id,o.sequence,o.event_json,e.body
        FROM usage_event_keys k LEFT JOIN event_outbox o ON o.event_id=k.event_id
        LEFT JOIN events e ON e.seq=o.sequence
        ORDER BY o.sequence,k.event_key LIMIT ?
    """, (_LIMIT + 1,)).fetchall()
    if len(rows) > _LIMIT:
        raise ValueError("observability_usage_limit_exceeded")
    return rows


def _attempts(rows: list) -> dict[str, dict]:
    attempts: dict[str, dict] = defaultdict(dict)
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
            event = json.loads(row["event_json"])
            stored = json.loads(row["body"])
            if (event != stored or event["event_id"] != row["event_id"]
                    or event["sequence"] != row["sequence"] or event["payload"] != payload
                    or event["visibility"] != "central" or event["project_id"] != "rig-build"
                    or event["event_type"] != "usage.token_accounting"
                    or row["event_key"] != f"{payload['attempt_id']}:{payload['status']}"):
                raise ValueError()
            normalized = UsageLedger._payload(payload)
            timestamp = _utc(event["timestamp"])
            attempt = attempts[normalized["attempt_id"]]
            if normalized["status"] in attempt:
                raise ValueError()
            attempt[normalized["status"]] = (timestamp, normalized)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ValueError("observability_usage_identity_invalid") from None
    return attempts


def _aggregate(attempts: dict, first, last) -> tuple[dict, list, int]:
    overall = _empty()
    groups: dict[str, dict] = {}
    conflicts = 0
    identity = ("execution_id", "provider", "model", "task_id", "workflow_id", "workspace_id",
                "transport", "operation", "agent_id")
    for records in attempts.values():
        start = records.get("started")
        terminals = [records[s] for s in ("succeeded", "failed") if s in records]
        selected = terminals[0] if len(terminals) == 1 else start
        latest = max(value[0] for value in records.values())
        if not first <= latest.date() <= last:
            continue
        # A changed attempt identity or incompatible terminal outcomes cannot
        # be silently double-counted or treated as a successful attempt.
        if len(terminals) > 1 or (start and terminals and (
                terminals[0][0] < start[0] or any(start[1].get(key) != terminals[0][1].get(key) for key in identity))):
            conflicts += 1
            continue
        if selected is None:
            raise ValueError("observability_usage_identity_invalid")
        timestamp, payload = selected
        day = timestamp.date().isoformat()
        agent = payload.get("agent_id")
        agent = agent if agent in _AGENTS else "unattributed"
        daily = groups.setdefault(day, {"day_utc": day, "overall": _empty(), "agents": {}})
        group = daily["agents"].setdefault(agent, _empty())
        for target in (overall, daily["overall"], group):
            _accumulate(target, payload, unpaired=bool(terminals and not start))
    return overall, [groups[d] for d in sorted(groups)], conflicts


def central_observability(root: str | Path, *, days: int = 31) -> dict[str, Any]:
    """Query the existing shared database read-only under a consistent cursor."""
    if type(days) is not int or not 1 <= days <= 31:
        raise ValueError("observability_days_invalid")
    root = Path(root).resolve(strict=True)
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    database = shared_state_database(root)
    watermark = 0
    execution_counts = dict.fromkeys(_STATUSES, 0)
    execution_status = "unavailable"
    attempts = {}
    state = "unavailable"
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "events" in tables:
                watermark = int(db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0])
            if "usage_event_keys" in tables:
                attempts = _attempts(_usage_rows(db, tables))
                state = "available"
            if "executions" in tables:
                for status, count in db.execute("SELECT status,COUNT(*) FROM executions GROUP BY status"):
                    if status not in execution_counts:
                        raise ValueError("observability_execution_status_invalid")
                    execution_counts[status] = count
                execution_status = "available"
            db.rollback()
    overall, daily, conflicts = _aggregate(attempts, first, today)
    result = {"schema_version": 1, "usage_status": state, "from_utc": first.isoformat(), "through_utc": today.isoformat(),
              "event_watermark": watermark, "overall": overall, "daily": daily, "conflicting_attempts": conflicts,
              "execution_status": execution_status, "execution_counts": execution_counts,
              "evidence_inventory": _evidence_inventory(root)}
    if not _SCHEMA.is_valid(result):
        raise ValueError("observability_contract_invalid")
    return result


def story_usage(root: Path, story: str) -> dict:
    """Owner-only drilldown. No models, payloads, arbitrary identifiers or ledger paths."""
    from engine.delivery_intelligence import safe_json
    from engine.backlog import flatten_items
    import re
    root = root.resolve(strict=True)
    source = safe_json(root / "rig-build/backlog.json", root)
    if (not isinstance(story, str) or not re.fullmatch(r"RIG-\d{4}\.\d{1,5}", story)
            or not source or sum(i["id"] == story for i in flatten_items(source)) != 1):
        raise ValueError("unknown_story")
    database = shared_state_database(root)
    absent = dict(story=story, status="unavailable")
    if not database.is_file() or database.resolve() != database:
        return absent
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "usage_event_keys" not in tables:
                return absent
            attempts = _attempts(_usage_rows(db, tables))
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return absent
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=30)
    selected = {k: v for k, v in attempts.items() if all(
        p.get("workspace_id") == "rig-build" and p.get("task_id") == story for _, p in v.values())}
    other_identity = sum(k not in selected and any(
        first <= t.date() <= today and p.get("workspace_id") == "rig-build" and p.get("task_id") == story
        for t, p in v.values()) for k, v in attempts.items())
    overall, daily, conflicts = _aggregate(selected, first, today)
    return dict(story=story, status="observed" if daily else "no_matching_attempts",
                from_utc=first.isoformat(), through_utc=today.isoformat(), overall=overall, daily=daily,
                conflicting_attempts=conflicts + other_identity)
