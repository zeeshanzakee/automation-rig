from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
import pytest

from engine import events
from engine.state import ExecutionStateStore


ROOT = Path(__file__).resolve().parents[1]


def _read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _assert_event_contract(event: dict) -> None:
    schema = json.loads((ROOT / "contracts/event.v1.schema.json").read_text())
    assert list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(event)) == []


def test_committed_state_event_is_published_during_recovery(tmp_path):
    database = tmp_path / "state.sqlite"
    central_ledger = tmp_path / "central" / "events.jsonl"
    created = ExecutionStateStore(database).begin_execution(
        "recovery-case", {"task_id": "RIG-0003.1"}, {"tools": "v1"}
    )

    # A fresh store models restart after SQLite committed and before delivery.
    recovered = ExecutionStateStore(database)
    assert recovered.recover_events(central_ledger) == 1
    event, = _read_events(central_ledger)

    assert event["event_type"] == "execution.created"
    assert event["payload"] == {"execution_id": created.execution_id, "status": "pending"}
    assert event["visibility"] == "central"
    _assert_event_contract(event)


def test_append_before_ack_recovery_does_not_duplicate_logical_event(tmp_path, monkeypatch):
    database = tmp_path / "state.sqlite"
    central_ledger = tmp_path / "central" / "events.jsonl"
    store = ExecutionStateStore(database)
    store.begin_execution("append-crash", {"task_id": "RIG-0003.1"}, {"tools": "v1"})

    def crash_after_append(*_args, **_kwargs):
        raise RuntimeError("simulated_crash_after_append")

    monkeypatch.setattr(events, "_acknowledge", crash_after_append)
    with pytest.raises(RuntimeError, match="simulated_crash_after_append"):
        store.recover_events(central_ledger)

    monkeypatch.undo()
    assert len(_read_events(central_ledger)) == 1
    assert store.recover_events(central_ledger) == 1
    records = _read_events(central_ledger)
    assert len(records) == 1
    assert records[0]["event_id"]
    assert records[0]["sequence"] == 1


def test_token_usage_payload_is_central_only(tmp_path):
    database = tmp_path / "state.sqlite"
    central_ledger = tmp_path / "central" / "events.jsonl"
    store = ExecutionStateStore(database)
    store.record_event(
        "usage.token_accounting",
        {"input_tokens": 21, "output_tokens": 5},
        project_id="rig-build",
    )

    assert store.recover_events(central_ledger) == 1
    event, = _read_events(central_ledger)

    assert event["visibility"] == "central"
    assert event["payload"] == {"input_tokens": 21, "output_tokens": 5}
    assert not (tmp_path / "workspace" / "events.jsonl").exists()
    _assert_event_contract(event)


def test_event_identity_and_sequence_are_stable_across_recovery(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    central_ledger = tmp_path / "events.jsonl"
    store.record_event("test.one", {"ordinal": 1})
    store.record_event("test.two", {"ordinal": 2})

    assert store.recover_events(central_ledger) == 2
    first = _read_events(central_ledger)
    assert [event["sequence"] for event in first] == [1, 2]
    assert len({event["event_id"] for event in first}) == 2

    assert store.recover_events(central_ledger) == 2
    assert _read_events(central_ledger) == first


def test_execution_lifecycle_events_commit_with_state_transitions(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    created = store.begin_execution("lifecycle", {"task_id": "RIG-0003.1"}, {"tools": "v1"})
    store.start_step(created.execution_id, "work", idempotent=True)
    store.save_checkpoint(created.execution_id, {"offset": 1})
    store.complete_step(created.execution_id, "work", {"offset": 2})
    store.complete_execution(created.execution_id)

    with store._connection() as connection:
        rows = connection.execute(
            "SELECT event_json FROM event_outbox ORDER BY sequence"
        ).fetchall()
    events_in_db = [json.loads(row["event_json"]) for row in rows]

    assert [event["event_type"] for event in events_in_db] == [
        "execution.created",
        "execution.step_started",
        "execution.checkpoint_saved",
        "execution.step_completed",
        "execution.completed",
    ]
    assert [event["sequence"] for event in events_in_db] == [1, 2, 3, 4, 5]
    assert all(event["visibility"] == "central" for event in events_in_db)


def test_event_envelope_carries_structured_correlation_without_changing_payload(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    record = store.begin_execution("correlation", {"task_id": "RIG-0008.3"}, {"tools": "v1"})
    ledger = tmp_path / "events.jsonl"
    store.recover_events(ledger)
    event, = _read_events(ledger)
    assert event["event_schema_version"] == "1.0.0"
    assert event["correlation_id"] == record.execution_id
    assert event["execution_id"] == record.execution_id
    assert event["payload"] == {"execution_id": record.execution_id, "status": "pending"}
    _assert_event_contract(event)
