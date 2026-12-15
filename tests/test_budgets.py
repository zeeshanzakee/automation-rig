from engine.budgets import BudgetStoreError, DurableBudgetStore


BUDGET = {"max_invocations": 2, "max_input_tokens": 6, "max_output_tokens": 5,
          "timeout_seconds": 600, "max_retries": 1}


def test_reservations_survive_gateway_recreation_and_enforce_aggregate_caps(tmp_path):
    path = tmp_path / "shared/state/rig.db"
    first = DurableBudgetStore(path, "gateway-a")
    first.acquire_lease("execution-1")
    snapshot = first.begin("execution-1", BUDGET)
    assert snapshot["generation_attempts"] == 0
    assert first.reserve_token_count("execution-1", BUDGET)
    assert first.reserve_generation("execution-1", 3, BUDGET, 10) == 5
    assert first.settle("execution-1", 3)
    first.release_lease("execution-1")

    second = DurableBudgetStore(path, "gateway-b")
    second.acquire_lease("execution-1")
    snapshot = second.begin("execution-1", BUDGET)
    assert (snapshot["generation_attempts"], snapshot["input_reserved"], snapshot["output_spent"]) == (1, 3, 3)
    assert second.reserve_token_count("execution-1", BUDGET)
    assert second.reserve_generation("execution-1", 4, BUDGET, 10) is None
    second.release_lease("execution-1")


def test_lease_serializes_processes_and_stale_lease_requires_approval(tmp_path):
    path = tmp_path / "shared/state/rig.db"
    first = DurableBudgetStore(path, "gateway-a")
    first.acquire_lease("execution-1")
    second = DurableBudgetStore(path, "gateway-b")
    try:
        second.acquire_lease("execution-2")
    except BudgetStoreError as error:
        assert str(error) == "concurrency_limit"
    else:
        raise AssertionError("second concurrent coding lease must be denied")
    assert first.begin("execution-1", BUDGET)
    assert first.reconcile_stale_lease("execution-1", approval_ref="human-review-1")
    try:
        second.begin("execution-1", BUDGET)
    except BudgetStoreError as error:
        assert str(error) == "budget_reconciliation_required"
    else:
        raise AssertionError("reconciled ambiguity remains blocked until usage is reconciled")
    assert second.reconcile("execution-1", approval_ref="human-review-2", actual_input_tokens=2, actual_output_tokens=1)


def test_budget_mutation_and_unknown_restart_state_fail_closed(tmp_path):
    path = tmp_path / "shared/state/rig.db"
    first = DurableBudgetStore(path, "gateway-a")
    first.acquire_lease("execution-1")
    first.begin("execution-1", BUDGET)
    first.reserve_token_count("execution-1", BUDGET)
    first.reserve_generation("execution-1", 2, BUDGET, 10)
    first.release_lease("execution-1")  # simulates process crash during generation
    second = DurableBudgetStore(path, "gateway-b")
    second.acquire_lease("execution-1")
    try:
        second.begin("execution-1", BUDGET)
    except BudgetStoreError as error:
        assert str(error) == "budget_reconciliation_required"
    else:
        raise AssertionError("unknown generation outcome must block after restart")
    finally:
        second.release_lease("execution-1")

    third = DurableBudgetStore(path, "gateway-c")
    third.acquire_lease("execution-2")
    changed = {**BUDGET, "max_output_tokens": 9}
    try:
        third.begin("execution-1", changed)
    except BudgetStoreError as error:
        assert str(error) == "budget_mutation"
    else:
        raise AssertionError("budget cannot be expanded after reservation")
    third.release_lease("execution-2")

