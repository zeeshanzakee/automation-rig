from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sqlite3

from engine.ai_gateway import AIGateway
from engine.budgets import DurableBudgetStore
from engine.state import ExecutionStateStore
from engine.usage import UsageLedger


INPUT_SCHEMA = {"type": "object", "properties": {"prompt": {"type": "string"}},
                "required": ["prompt"], "additionalProperties": False}
OUTPUT_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}},
                 "required": ["answer"], "additionalProperties": False}


class MockAdapter:
    def __init__(self, response=None, error=None):
        self.response = response or {"output": {"answer": "ok"},
                                     "usage": {"input_tokens": 3, "output_tokens": 2}}
        self.error = error
        self.calls = []
        self.count_calls = []

    def count_input_tokens(self, payload, **kwargs):
        self.count_calls.append((payload, kwargs))
        return 3

    def invoke(self, payload, **kwargs):
        self.calls.append((payload, kwargs))
        if self.error:
            raise self.error
        return deepcopy(self.response)


def request(**overrides):
    value = {
        "execution_id": "exec-1", "provider": "mock", "model": "model-1",
        "workflow_id": "david.plan", "workspace_id": "rig-build", "task_id": "RIG-8.1",
        "reason": "Bounded task implementation", "approval_id": "approval-1", "cancellation_token": "cancel-1",
        "edit_scope": ["engine/sample.py"], "context_refs": [{"ref": "task:RIG-8.1", "resource_scope": "backlog:RIG-8.1"}],
        "input": {"prompt": "implement the task"},
        "budget": {"max_invocations": 2, "max_input_tokens": 100, "max_output_tokens": 50,
                    "timeout_seconds": 10, "max_retries": 0},
    }
    value.update(overrides)
    return value


def make_gateway(adapter=None, *, capabilities=None, permissions=None, approved=True, usage=None):
    adapter = adapter or MockAdapter()
    calls = []
    def authorize(permission, scope):
        calls.append((permission, scope))
        return permissions is None or permission in permissions
    def record(event):
        calls.append(("usage", dict(event)))
        return True if usage is None else usage(event)
    gateway = AIGateway(
        capabilities=capabilities or {"mock": {"enabled": True, "models": {
            "model-1": {"max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
                        "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": adapter}, permission_check=authorize,
        approval_check=lambda approval_id, scope: approved and approval_id == "approval-1",
        usage_recorder=record,
    )
    return gateway, adapter, calls


def test_missing_reason_is_rejected_before_provider_call():
    gateway, adapter, _ = make_gateway()
    result = gateway.invoke(request(reason=""))
    assert (result.status, result.reason_code) == ("rejected", "reason_required")
    assert adapter.calls == []


def test_unknown_provider_is_denied():
    gateway, adapter, _ = make_gateway()
    result = gateway.invoke(request(provider="unregistered"))
    assert (result.status, result.reason_code) == ("denied", "provider_unavailable")
    assert adapter.calls == []


def test_unknown_provider_usage_is_null_and_stops_followup_dispatch():
    gateway, adapter, _ = make_gateway(MockAdapter({"output": {"answer": "ok"}, "usage": {}}))
    result = gateway.invoke(request())
    assert (result.status, result.reason_code) == ("failed", "usage_reconciliation_required")
    assert result.usage["input_tokens"] is None and result.usage["output_tokens"] is None
    assert adapter.calls
    assert gateway.invoke(request()).reason_code == "budget_reconciliation_required"


def test_invocation_budget_is_exhausted_and_cannot_be_increased():
    gateway, adapter, _ = make_gateway()
    bounded = request(budget={"max_invocations": 1, "max_input_tokens": 100, "max_output_tokens": 50,
                              "timeout_seconds": 10, "max_retries": 0})
    assert gateway.invoke(bounded).status == "succeeded"
    exhausted = gateway.invoke(bounded)
    assert (exhausted.status, exhausted.reason_code) == ("denied", "invocation_budget_exhausted")
    expanded = deepcopy(bounded)
    expanded["budget"]["max_invocations"] = 2
    assert gateway.invoke(expanded).reason_code == "budget_mutation"
    assert len(adapter.calls) == 1


def test_success_requires_both_ai_permissions_and_scoped_approval():
    gateway, adapter, calls = make_gateway(permissions={"ai.execute_coding", "ai.invoke"})
    result = gateway.invoke(request())
    assert result.status == "succeeded"
    assert {permission for permission, _ in calls if permission != "usage"} == {"ai.execute_coding", "ai.invoke"}
    assert all(scope["workspace_id"] == "rig-build" and scope["edit_scope"] == ("engine/sample.py",)
               for permission, scope in calls if permission != "usage")
    assert adapter.calls[0][1]["idempotency_key"] == "exec-1:1"


def test_missing_either_ai_permission_denies_before_provider_call():
    for grants in ({"ai.execute_coding"}, {"ai.invoke"}, set()):
        gateway, adapter, _ = make_gateway(permissions=grants)
        result = gateway.invoke(request())
        assert (result.status, result.reason_code) == ("denied", "permission_denied")
        assert adapter.calls == []


def test_missing_approval_denies_before_provider_call():
    gateway, adapter, _ = make_gateway(approved=False)
    assert gateway.invoke(request()).reason_code == "approval_required"
    assert adapter.calls == []


def test_input_and_output_contracts_are_enforced():
    gateway, adapter, _ = make_gateway()
    assert gateway.invoke(request(input={"unexpected": True})).reason_code == "input_contract_failed"
    assert adapter.calls == []
    malformed = MockAdapter({"output": {"not_answer": True}, "usage": {}})
    gateway, malformed, _ = make_gateway(malformed)
    assert gateway.invoke(request()).reason_code == "output_contract_failed"


def test_provider_failure_is_structured_and_consumes_invocation():
    gateway, adapter, _ = make_gateway(MockAdapter(error=TimeoutError("provider timed out")))
    bounded = request(budget={"max_invocations": 1, "max_input_tokens": 100, "max_output_tokens": 50,
                              "timeout_seconds": 10, "max_retries": 0})
    result = gateway.invoke(bounded)
    assert (result.status, result.reason_code, result.invocation_count) == ("failed", "provider_outcome_unknown", 1)
    assert gateway.invoke(bounded).reason_code == "budget_reconciliation_required"
    assert len(adapter.calls) == 1


def test_usage_attempt_is_recorded_before_provider_call_and_unknown_stays_null():
    order = []
    adapter = MockAdapter({"output": {"answer": "ok"}, "usage": None})
    gateway = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True,
        usage_recorder=lambda event: order.append((event["status"], len(adapter.calls), event["input_tokens"])) or True,
    )
    result = gateway.invoke(request())
    assert result.reason_code == "usage_reconciliation_required"
    assert result.usage["input_tokens"] is None and result.usage["output_tokens"] is None
    assert order == [("started", 0, None), ("failed", 1, None)]


def test_provider_capability_budgets_and_usage_recorder_fail_closed():
    gateway, adapter, _ = make_gateway()
    too_long = request(budget={"max_invocations": 2, "max_input_tokens": 100, "max_output_tokens": 50,
                               "timeout_seconds": 40, "max_retries": 0})
    assert gateway.invoke(too_long).reason_code == "timeout_exceeds_capability"
    gateway, adapter, _ = make_gateway(usage=lambda _event: False)
    result = gateway.invoke(request())
    assert (result.status, result.reason_code) == ("failed", "usage_record_failed")
    assert adapter.calls == []


def test_ambiguous_timeout_is_not_retried_and_blocks_further_dispatch():
    class RetryAdapter(MockAdapter):
        def invoke(self, payload, **kwargs):
            self.calls.append((payload, kwargs))
            raise TimeoutError("transient provider timeout")

    adapter = RetryAdapter()
    gateway, _, calls = make_gateway(adapter)
    bounded = request(budget={"max_invocations": 2, "max_input_tokens": 100, "max_output_tokens": 50,
                              "timeout_seconds": 10, "max_retries": 1})
    result = gateway.invoke(bounded)
    assert (result.status, result.reason_code, result.invocation_count) == ("failed", "provider_outcome_unknown", 1)
    assert len(adapter.calls) == 1
    assert gateway.invoke(bounded).reason_code == "budget_reconciliation_required"
    starts = [entry for entry in calls if entry[0] == "usage" and entry[1]["status"] == "started"]
    assert len(starts) == 1
    assert [entry[1]["attempt_id"] for entry in starts] == ["exec-1:1"]


def test_usage_ledger_deduplicates_and_rejects_conflicting_replay(tmp_path):
    ledger = UsageLedger(tmp_path / "runtime/state/rig.db")
    event = {"attempt_id": "exec-a:1", "execution_id": "exec-a", "provider": "mock",
             "model": "m1", "task_id": "RIG-1", "workflow_id": "workflow",
             "workspace_id": "rig-build", "status": "started"}
    first = ledger.record(event)
    second = ledger.record(event)
    assert first["status"] == "recorded"
    assert second == {**first, "status": "deduplicated"}
    changed = {**event, "provider": "other"}
    try:
        ledger.record(changed)
    except ValueError as exc:
        assert str(exc) == "usage_event_conflict"
    else:
        raise AssertionError("same attempt/status with different payload must be rejected")


def test_usage_ledger_is_central_only_and_never_invents_subscription_cost(tmp_path):
    database = tmp_path / "runtime/state/rig.db"
    ledger = UsageLedger(database)
    event = {"attempt_id": "exec-sub:1", "execution_id": "exec-sub", "provider": "mock",
             "model": "m1", "task_id": "RIG-1", "workflow_id": "workflow",
             "workspace_id": "rig-build", "status": "succeeded", "billing_type": "subscription",
             "input_tokens": None, "output_tokens": 7, "cost_amount": "12.50", "cost_currency": "USD",
             "reason_fingerprint": "a" * 64, "input": {"prompt": "secret text"}}
    ledger.record(event)
    ledger.record({**event, "status": "started"})
    central = tmp_path / "central/events.jsonl"
    assert ExecutionStateStore(database).recover_events(central) == 2
    records = [json.loads(line) for line in central.read_text().splitlines()]
    assert all(record["visibility"] == "central" for record in records)
    payload = records[0]["payload"]
    assert payload["billing_type"] == "subscription"
    assert payload["cost_amount"] is None and payload["cost_currency"] is None
    assert payload["input_tokens"] is None and payload["output_tokens"] == 7
    assert "secret text" not in central.read_text()
    assert "reason" not in payload and "input" not in payload


def test_gateway_usage_callback_records_attempt_without_raw_reason_or_prompt(tmp_path):
    ledger = UsageLedger(tmp_path / "runtime/state/rig.db")
    adapter = MockAdapter()
    gateway = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "billing_type": "metered", "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=ledger,
    )
    result = gateway.invoke(request(reason="secret rationale", input={"prompt": "secret prompt"}))
    assert result.status == "succeeded"
    rows = []
    with __import__("sqlite3").connect(tmp_path / "runtime/state/rig.db") as connection:
        rows = connection.execute("SELECT event_json FROM event_outbox ORDER BY sequence").fetchall()
    text = "\n".join(row[0] for row in rows)
    assert "secret rationale" not in text and "secret prompt" not in text
    assert "reason_fingerprint" in text and "attempt_id" in text


def test_gateway_retries_are_persisted_as_distinct_central_attempts(tmp_path):
    class RetryAdapter(MockAdapter):
        def invoke(self, payload, **kwargs):
            self.calls.append((payload, kwargs))
            raise TimeoutError("temporary")

    database = tmp_path / "runtime/state/rig.db"
    ledger = UsageLedger(database)
    gateway = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "billing_type": "unknown", "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": RetryAdapter()}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=ledger,
    )
    bounded = request(budget={"max_invocations": 2, "max_input_tokens": 100, "max_output_tokens": 50,
                              "timeout_seconds": 10, "max_retries": 1})
    result = gateway.invoke(bounded)
    assert (result.status, result.reason_code) == ("failed", "provider_outcome_unknown")
    central = tmp_path / "central/usage.jsonl"
    assert ExecutionStateStore(database).recover_events(central) == 2
    events = [json.loads(line) for line in central.read_text().splitlines()]
    payloads = [event["payload"] for event in events]
    assert [(p["attempt_id"], p["status"]) for p in payloads] == [
        ("exec-1:1", "started"), ("exec-1:1", "failed"),
    ]
    assert all(event["visibility"] == "central" for event in events)


def test_cancellation_and_input_token_budget_deny_before_provider_call():
    adapter = MockAdapter()
    gateway, _, _ = make_gateway(adapter)
    cancelled_gateway = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        cancellation_check=lambda _token: True,
    )
    assert cancelled_gateway.invoke(request()).reason_code == "cancelled"
    assert adapter.calls == []
    over_budget = request(budget={"max_invocations": 2, "max_input_tokens": 201, "max_output_tokens": 50,
                                  "timeout_seconds": 10, "max_retries": 0})
    assert gateway.invoke(over_budget).reason_code == "input_budget_exceeds_capability"
    assert adapter.calls == []


def test_aggregate_input_budget_counts_each_generation_attempt():
    gateway, adapter, _ = make_gateway()
    bounded = request(budget={"max_invocations": 2, "max_input_tokens": 5, "max_output_tokens": 50,
                              "timeout_seconds": 10, "max_retries": 1})
    assert gateway.invoke(bounded).status == "succeeded"
    second = gateway.invoke(bounded)
    assert (second.status, second.reason_code) == ("denied", "aggregate_input_budget_exhausted")
    assert len(adapter.count_calls) == 2
    assert len(adapter.calls) == 1


def test_output_cap_uses_remaining_aggregate_budget():
    gateway, adapter, _ = make_gateway()
    bounded = request(budget={"max_invocations": 2, "max_input_tokens": 100, "max_output_tokens": 3,
                              "timeout_seconds": 10, "max_retries": 1})
    assert gateway.invoke(bounded).status == "succeeded"
    assert adapter.calls[0][1]["max_output_tokens"] == 3
    result = gateway.invoke(bounded)
    assert adapter.calls[1][1]["max_output_tokens"] == 1
    assert (result.status, result.reason_code) == ("failed", "output_budget_exceeded")
    assert gateway.invoke(bounded).reason_code == "budget_reconciliation_required"


def test_subscription_cli_uses_local_context_limit_and_keeps_unknown_usage_unknown(tmp_path):
    adapter = MockAdapter({"output": {"answer": "ok"}, "usage": {}})
    gateway, adapter, _ = make_gateway(adapter)
    gateway._capabilities["mock"]["models"]["model-1"].update(
        billing_type="subscription", max_context_bytes=4096)
    store = DurableBudgetStore(tmp_path / "cli.sqlite", "test-gateway")
    gateway._durable_budget_store = store
    cli_request = request(transport="cli", budget={"max_invocations": 1, "max_input_tokens": 100,
        "max_output_tokens": 20, "timeout_seconds": 5, "max_retries": 0,
        "max_local_context_bytes": 2048})

    result = gateway.invoke(cli_request)

    assert result.status == "succeeded"
    assert result.usage["billing_type"] == "subscription"
    assert result.usage["input_tokens"] is None and result.usage["output_tokens"] is None
    assert adapter.count_calls == []
    with store._connect() as connection:
        row = connection.execute("select generation_attempts,input_reserved,output_spent,in_flight,blocked from ai_budget_executions").fetchone()
    assert tuple(row) == (1, 0, 0, 0, 0)
    assert gateway.invoke(cli_request).reason_code == "invocation_budget_exhausted"


def test_subscription_cli_context_and_required_permissions_deny_before_adapter():
    cli_request = request(transport="cli", budget={"max_invocations": 1, "max_input_tokens": 100,
        "max_output_tokens": 20, "timeout_seconds": 5, "max_retries": 0,
        "max_local_context_bytes": 2048})
    for permissions in ({"ai.execute_coding", "ai.invoke"},
                        {"ai.execute_coding", "ai.invoke", "process.execute"},
                        {"ai.execute_coding", "ai.invoke", "network.external"}):
        adapter = MockAdapter()
        gateway, adapter, _ = make_gateway(adapter, permissions=permissions)
        gateway._capabilities["mock"]["models"]["model-1"].update(
            billing_type="subscription", max_context_bytes=4096)
        result = gateway.invoke(cli_request)
        assert (result.status, result.reason_code) == ("denied", "permission_denied")
        assert adapter.calls == []

    gateway, adapter, _ = make_gateway(MockAdapter())
    gateway._capabilities["mock"]["models"]["model-1"].update(
        billing_type="subscription", max_context_bytes=4096)
    cli_request["budget"]["max_local_context_bytes"] = 1
    result = gateway.invoke(cli_request)
    assert (result.status, result.reason_code) == ("denied", "cli_local_context_limit_exceeded")
    assert adapter.calls == []


def test_subscription_cli_output_target_is_not_a_hard_provider_token_cap():
    adapter = MockAdapter({"output": {"answer": "ok"},
                           "usage": {"input_tokens": 7, "output_tokens": 5}})
    gateway, _adapter, _ = make_gateway(adapter)
    gateway._capabilities["mock"]["models"]["model-1"].update(
        billing_type="subscription", max_context_bytes=4096)
    cli_request = request(transport="cli", budget={"max_invocations": 1, "max_input_tokens": 1,
        "max_output_tokens": 1, "timeout_seconds": 5, "max_retries": 0,
        "max_local_context_bytes": 2048})

    result = gateway.invoke(cli_request)

    assert result.status == "succeeded"
    assert result.usage["input_tokens"] == 7 and result.usage["output_tokens"] == 5


def test_subscription_cli_missing_provider_approval_prevents_adapter_call():
    adapter = MockAdapter()
    gateway, adapter, _ = make_gateway(adapter, approved=False)
    gateway._capabilities["mock"]["models"]["model-1"].update(
        billing_type="subscription", max_context_bytes=4096)
    cli_request = request(transport="cli", budget={"max_invocations": 1, "max_input_tokens": 100,
        "max_output_tokens": 20, "timeout_seconds": 5, "max_retries": 0,
        "max_local_context_bytes": 2048})

    result = gateway.invoke(cli_request)

    assert (result.status, result.reason_code) == ("denied", "approval_required")
    assert adapter.calls == []


def test_gateway_persists_budget_across_gateway_recreation(tmp_path):
    database = tmp_path / "central/state/rig.db"
    budget = request()["budget"]
    first_adapter = MockAdapter()
    first = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": first_adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        durable_budget_store=DurableBudgetStore(database, "gateway-1"),
    )
    assert first.invoke(request()).status == "succeeded"

    second_adapter = MockAdapter()
    second = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": second_adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        durable_budget_store=DurableBudgetStore(database, "gateway-2"),
    )
    assert second.invoke(request()).status == "succeeded"
    assert second_adapter.calls[0][1]["max_output_tokens"] == 48
    with sqlite3.connect(database) as connection:
        events = [json.loads(row[0]) for row in connection.execute(
            "SELECT event_json FROM event_outbox ORDER BY sequence").fetchall()]
    assert any(event["event_type"] == "ai.generation_budget_reserved" for event in events)
    assert all(event["correlation_id"] == "exec-1" for event in events if "execution_id" in event)


def test_gateway_durable_restart_blocks_unknown_provider_outcome(tmp_path):
    database = tmp_path / "central/state/rig.db"
    first = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": MockAdapter(error=TimeoutError("ambiguous"))},
        permission_check=lambda _p, _s: True, approval_check=lambda _a, _s: True,
        usage_recorder=lambda _e: True, durable_budget_store=DurableBudgetStore(database, "gateway-1"),
    )
    assert first.invoke(request()).reason_code == "provider_outcome_unknown"
    second_adapter = MockAdapter()
    second = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": second_adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        durable_budget_store=DurableBudgetStore(database, "gateway-2"),
    )
    assert second.invoke(request()).reason_code == "budget_reconciliation_required"
    assert second_adapter.calls == []


def test_gateway_durable_unknown_preflight_count_blocks_restart(tmp_path):
    database = tmp_path / "central/state/rig.db"
    first_adapter = MockAdapter()
    first_adapter.count_input_tokens = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("unknown count"))
    first = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": first_adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        durable_budget_store=DurableBudgetStore(database, "gateway-count-1"),
    )
    assert first.invoke(request()).reason_code == "input_token_count_unavailable"
    second_adapter = MockAdapter()
    second = AIGateway(
        capabilities={"mock": {"enabled": True, "models": {"model-1": {
            "max_timeout_seconds": 30, "max_input_tokens": 200, "max_output_tokens": 100,
            "input_schema": INPUT_SCHEMA, "output_schema": OUTPUT_SCHEMA}}}},
        adapters={"mock": second_adapter}, permission_check=lambda _p, _s: True,
        approval_check=lambda _a, _s: True, usage_recorder=lambda _e: True,
        durable_budget_store=DurableBudgetStore(database, "gateway-count-2"),
    )
    assert second.invoke(request()).reason_code == "budget_reconciliation_required"
    assert second_adapter.count_calls == [] and second_adapter.calls == []


def test_cli_gateway_retains_only_known_failure_codes_and_blocks_replay():
    from providers.codex_cli import CLIExecutionError
    for error, expected in [
        (CLIExecutionError('cli_process_permission_revoked'), 'cli_process_permission_revoked'),
        (CLIExecutionError('cli_provider_turn_failed'), 'cli_provider_turn_failed'),
        (TimeoutError('cli_execution_outcome_unknown'), 'cli_execution_outcome_unknown'),
        (CLIExecutionError('cli_timeout_after_provider_error_event'), 'cli_timeout_after_provider_error_event'),
        (CLIExecutionError('cli_timeout_after_provider_turn_failed'), 'cli_timeout_after_provider_turn_failed'),
        (CLIExecutionError('private synthetic provider error'), 'provider_outcome_unknown'),
        (RuntimeError('cli_process_permission_revoked'), 'provider_outcome_unknown'),
    ]:
        gateway, adapter, calls = make_gateway(MockAdapter(error=error))
        gateway._capabilities['mock']['models']['model-1'].update(
            billing_type='subscription', max_context_bytes=4096)
        bounded = request(transport='cli', budget={'max_invocations': 1, 'max_input_tokens': 100,
            'max_output_tokens': 20, 'timeout_seconds': 5, 'max_retries': 0,
            'max_local_context_bytes': 2048})
        result = gateway.invoke(bounded)
        assert (result.status, result.reason_code, result.invocation_count) == ('failed', expected, 1)
        assert gateway.invoke(bounded).reason_code == 'budget_reconciliation_required'
        assert len(adapter.calls) == 1
        failed = [e for k, e in calls if k == 'usage' and e['status'] == 'failed']
        assert len(failed) == 1 and failed[0]['input_tokens'] is None and failed[0]['output_tokens'] is None
        assert 'private synthetic' not in json.dumps(result.as_dict()) + json.dumps(failed)


def test_coding_cli_stdin_and_output_schema_share_one_cap(tmp_path):
    """Schema bytes and prompt each fit, yet their sum must be denied before launch."""
    import json
    adapter=MockAdapter()
    schema_bytes=len(json.dumps(OUTPUT_SCHEMA,separators=(",",":")).encode("utf-8"))
    adapter.local_prompt_bytes=lambda _:2049-schema_bytes
    gateway,adapter,_=make_gateway(adapter)
    gateway._capabilities["mock"]["models"]["model-1"].update(billing_type="subscription",max_context_bytes=4096)
    gateway._durable_budget_store=DurableBudgetStore(tmp_path/"cli.sqlite","fixture")
    payload=request(transport="cli",budget={"max_invocations":1,"max_input_tokens":100,
                    "max_output_tokens":20,"timeout_seconds":5,"max_retries":0,"max_local_context_bytes":2048})
    result=gateway.invoke(payload)
    assert result.reason_code=="cli_local_context_limit_exceeded"
    assert adapter.calls==[] and adapter.count_calls==[]
