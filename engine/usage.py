"""Central, idempotent accounting for AI provider attempts.

Records are stored in the shared SQLite event outbox with central visibility.
The API accepts usage metadata only; prompt contents and other free text are
discarded. Unknown token or cost values remain null.
"""

from __future__ import annotations

from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping

from engine.events import enqueue_event, ensure_outbox


_EVENT_TYPE = "usage.token_accounting"
_BILLING_TYPES = {"metered", "subscription", "unknown"}
_OUTCOMES = {"started", "succeeded", "failed"}
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _tokens(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _cost(value: object, currency: object, billing_type: str) -> tuple[str | None, str | None]:
    if billing_type != "metered":
        return None, None
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        return None, None
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        return None, None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None, None
    if not amount.is_finite() or amount < 0:
        return None, None
    return format(amount, "f"), currency


class UsageLedger:
    """Append central usage events once per attempt and event state.

    ``database`` must be the shared runtime state database selected by the
    caller. This class never selects a workspace-local ledger or a provider.
    """

    def __init__(self, database: str | Path):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=10)) as connection:
            ensure_outbox(connection)
            connection.execute(
                """CREATE TABLE IF NOT EXISTS usage_event_keys (
                    event_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    event_id TEXT NOT NULL
                )"""
            )
            connection.commit()

    @staticmethod
    def _payload(value: object) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ValueError("usage_event_must_be_object")
        required = ("attempt_id", "execution_id", "provider", "model", "task_id",
                    "workflow_id", "workspace_id", "status")
        if any(not isinstance(value.get(key), str) or not value[key].strip() for key in required):
            raise ValueError("usage_event_identity_invalid")
        billing_type = value.get("billing_type", "unknown")
        if billing_type not in _BILLING_TYPES:
            raise ValueError("usage_billing_type_invalid")
        if value["status"] not in _OUTCOMES:
            raise ValueError("usage_outcome_invalid")
        payload = {
            "attempt_id": value["attempt_id"],
            "execution_id": value["execution_id"],
            "provider": value["provider"],
            "model": value["model"],
            "transport": value.get("transport", "api") if value.get("transport", "api") in {"api", "cli"} else "unknown",
            "fallback_reason": value.get("fallback_reason") if isinstance(value.get("fallback_reason"), str) else None,
            "task_id": value["task_id"],
            "workflow_id": value["workflow_id"],
            "workspace_id": value["workspace_id"],
            "status": value["status"],
            "billing_type": billing_type,
            "input_tokens": _tokens(value.get("input_tokens")),
            "cached_tokens": _tokens(value.get("cached_tokens")),
            "output_tokens": _tokens(value.get("output_tokens")),
            "reasoning_tokens": _tokens(value.get("reasoning_tokens")),
            "duration_ms": _tokens(value.get("duration_ms")),
            "network_requests": _tokens(value.get("network_requests")),
        }
        cost_amount, cost_currency = _cost(value.get("cost_amount"), value.get("cost_currency"), billing_type)
        payload["cost_amount"] = cost_amount
        payload["cost_currency"] = cost_currency
        reason_fingerprint = value.get("reason_fingerprint")
        if isinstance(reason_fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", reason_fingerprint):
            payload["reason_fingerprint"] = reason_fingerprint
        # Local measurements are not provider actuals or billing inputs.
        if value.get("operation") in ("execute_coding_task", "interpret", "generate_structured"):
            payload["operation"] = value["operation"]
        if value.get("agent_id") in ("adam", "mary", "aharon", "david", "idris", "noah", "solomon", "moshe", "khwarizmi","sarratum"):
            payload["agent_id"] = value["agent_id"]
        digest = value.get("payload_sha256")
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            payload["payload_sha256"] = digest
        for field in ("local_payload_bytes", "local_schema_bytes", "local_prompt_bytes"):
            if _tokens(value.get(field)) is not None:
                payload[field] = value[field]
        if value.get("local_estimate_method") == "canonical_json_utf8_bytes_div4_ceil":
            size = payload.get("local_payload_bytes")
            if size is not None and _tokens(value.get("local_token_estimate")) == (size + 3) // 4:
                payload["local_token_estimate"] = value["local_token_estimate"]
                payload["local_estimate_method"] = value["local_estimate_method"]
        return payload

    def record(self, value: object) -> dict[str, Any]:
        """Write a central outbox event; replay of the same event is harmless."""
        payload = self._payload(value)
        event_key = f"{payload['attempt_id']}:{payload['status']}"
        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        connection = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN IMMEDIATE")
            ensure_outbox(connection)
            existing = connection.execute(
                "SELECT payload_json,event_id FROM usage_event_keys WHERE event_key=?", (event_key,)
            ).fetchone()
            if existing is not None:
                if existing["payload_json"] != payload_json:
                    connection.rollback()
                    raise ValueError("usage_event_conflict")
                connection.commit()
                return {"status": "deduplicated", "event_id": existing["event_id"], "event_key": event_key}
            event = enqueue_event(connection, _EVENT_TYPE, "rig-build", payload)
            connection.execute(
                "INSERT INTO usage_event_keys(event_key,payload_json,event_id) VALUES(?,?,?)",
                (event_key, payload_json, event["event_id"]),
            )
            connection.commit()
            return {"status": "recorded", "event_id": event["event_id"], "event_key": event_key}
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def __call__(self, value: Mapping[str, Any]) -> bool:
        """Gateway-compatible callback; both new and duplicate writes succeed."""
        return self.record(value).get("status") in {"recorded", "deduplicated"}
