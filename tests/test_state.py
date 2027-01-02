import json
import os
from pathlib import Path
import stat

import pytest

from jsonschema import Draft202012Validator, FormatChecker

from engine.state import CoordinationError, ExecutionStateStore
from engine.cli import build_execution_status, main, pause_build_execution
from engine.permissions import PermissionDecision


def _assert_contract(record):
    schema = json.loads(open("contracts/execution.v1.schema.json").read())
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(record.to_dict()))
    assert errors == []


def test_duplicate_idempotency_key_returns_same_execution(tmp_path):
    database = tmp_path / "state.sqlite"
    store = ExecutionStateStore(database)
    first = store.begin_execution("request-123", {"task_id": "RIG-0005.1"}, {"tools": "abc123"})
    second = store.begin_execution("request-123", {"task_id": "RIG-0005.1"}, {"tools": "abc123"})

    assert second.execution_id == first.execution_id
    assert second.idempotency_key == first.idempotency_key
    _assert_contract(first)


def test_execution_and_checkpoint_restore_after_store_restart(tmp_path):
    database = tmp_path / "state.sqlite"
    store = ExecutionStateStore(database)
    created = store.begin_execution("request-456", {"task_id": "RIG-0005.1"}, {"tools": "abc123"})
    store.start_step(created.execution_id, "persist", idempotent=True)
    store.save_checkpoint(created.execution_id, {"offset": 4})

    restored = ExecutionStateStore(database).get_execution(created.execution_id)

    assert restored is not None
    assert restored.execution_id == created.execution_id
    assert restored.registry_versions == {"tools": "abc123"}
    assert restored.current_step == "persist"
    assert restored.steps == [{"step_id": "persist", "status": "running", "idempotent": True, "checkpoint": {"offset": 4}}]
    _assert_contract(restored)


def test_interrupted_non_idempotent_step_requires_reconciliation(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution("request-789", {"task_id": "RIG-0005.1"}, {"tools": "abc123"})
    store.start_step(execution.execution_id, "write_external", idempotent=False)

    interrupted = store.interrupt_step(execution.execution_id)

    assert interrupted.status == "reconciliation_required"
    assert interrupted.steps[0]["status"] == "reconciliation_required"
    _assert_contract(interrupted)

    try:
        store.start_step(execution.execution_id, "write_external", idempotent=False)
    except ValueError as error:
        assert str(error) == "execution_cannot_start_another_step"
    else:
        raise AssertionError("reconciliation-required execution must not restart")

    assert store.get_execution(execution.execution_id).status == "reconciliation_required"


def test_pause_is_durable_and_can_only_be_cleared_while_idle(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution("pause-idle", {"task_id": "RIG-0005.13"}, {"tools": "v1"})

    paused = store.request_pause(execution.execution_id)
    restored = ExecutionStateStore(tmp_path / "state.sqlite").get_execution(execution.execution_id)

    assert paused.status == "interrupted"
    assert paused.task["pause_requested"] is True
    assert restored.task["pause_requested"] is True
    resumed = store.clear_pause_request(execution.execution_id)
    assert resumed.status == "interrupted"
    assert "pause_requested" not in resumed.task


def test_pause_during_active_step_is_cooperative_and_cancel_wins(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution("pause-active", {"task_id": "RIG-0005.13"}, {"tools": "v1"})
    store.start_step(execution.execution_id, "registered-effect", idempotent=False)

    paused = store.request_pause(execution.execution_id)
    assert paused.status == "running"
    assert paused.current_step == "registered-effect"
    assert paused.task["pause_requested"] is True
    try:
        store.clear_pause_request(execution.execution_id)
    except ValueError as error:
        assert str(error) == "execution_not_paused"
    else:
        raise AssertionError("a pause cannot clear while an effect is running")

    cancelled = store.request_cancellation(execution.execution_id)
    assert cancelled.task["cancel_requested"] is True
    try:
        store.clear_pause_request(execution.execution_id)
    except ValueError as error:
        assert str(error) == "cancellation_requested"
    else:
        raise AssertionError("cancellation must not be cleared by pause resume")


def test_pause_api_requires_exact_permission_before_mutation(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution("pause-auth", {"workflow": {"id": "improve_rig"}}, {"tools": "v1"})

    denied = pause_build_execution(
        execution.execution_id, state_store=store,
        authorize=lambda *_: PermissionDecision(False, "grant_missing"),
    )
    assert denied["status"] == "denied"
    assert store.get_execution(execution.execution_id).task.get("pause_requested") is None

    seen = []
    allowed = pause_build_execution(
        execution.execution_id, state_store=store,
        authorize=lambda permission, scope: seen.append((permission, scope)) or PermissionDecision(True, "allowed"),
    )
    assert allowed["status"] == "paused"
    assert seen == [("process.cancel", {"execution_id": execution.execution_id, "workflow_id": "improve_rig"})]
    assert store.get_execution(execution.execution_id).task["pause_requested"] is True


def test_execution_status_is_redacted_and_read_only(tmp_path):
    store = ExecutionStateStore(tmp_path / "state.sqlite")
    execution = store.begin_execution(
        "status-read", {"workflow": {"id": "improve_rig"}, "input": {"prompt": "secret prompt"}},
        {"tools": "v1"},
    )
    before = store.get_execution(execution.execution_id)
    result = build_execution_status(
        execution.execution_id, state_store=store,
        authorize=lambda permission, scope: PermissionDecision(
            permission == "monitoring.read" and scope["execution_id"] == execution.execution_id,
            "allowed" if permission == "monitoring.read" else "grant_missing",
        ),
    )
    after = store.get_execution(execution.execution_id)

    assert result["status"] == "success"
    assert "secret prompt" not in json.dumps(result)
    assert result["execution"]["status"] == before.status == after.status
    assert result["execution"]["updated_at"] == before.updated_at == after.updated_at


def test_cli_control_commands_remain_denied_without_registered_runtime(capsys):
    assert main(["build", "pause", "--execution-id", "execution-example"]) == 2
    pause = json.loads(capsys.readouterr().out)
    assert pause["status"] == "denied"
    assert pause["error"]["required_permission"] == "process.cancel"

    assert main(["build", "status", "--execution-id", "execution-example"]) == 2
    status = json.loads(capsys.readouterr().out)
    assert status["status"] == "denied"
    assert status["error"]["required_permission"] == "monitoring.read"


def _detached(metadata):
    # Model lstat racing an unlink, independent of the host filesystem's timing.
    fields = list(metadata)
    fields[stat.ST_NLINK] = 0
    return os.stat_result(fields)


def test_ledger_rechecks_disappearing_sidecar(tmp_path, monkeypatch):
    store = ExecutionStateStore(tmp_path / "ledger.sqlite")
    saved = store.begin_execution("resume", {"task": "resume"}, {})
    db = store.database
    original = Path.lstat
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(db) + suffix)
        seen = []

        def observe(path):
            seen.append(path)
            if path == sidecar and seen.count(path) == 1:
                return _detached(original(db))
            return original(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "lstat", observe)
            if os.name == "posix":
                assert store.get_execution_by_key("resume") == saved
                assert seen.count(db) == seen.count(sidecar) == 2
                assert Path(str(db) + "-wal") in seen[seen.index(sidecar) + 1:]
            else:
                with pytest.raises(CoordinationError, match="runtime_ledger_denied"):
                    store.preflight_ledger("checkpoint")
                assert seen.count(sidecar) == 1


def test_ledger_rejects_unstable_or_unsafe_paths(tmp_path, monkeypatch):
    store = ExecutionStateStore(tmp_path / "ledger.sqlite")
    db = store.database
    journal = Path(str(db) + "-journal")
    original = Path.lstat
    info = original(db)
    for fault in ("detached_database", "persistent", "missing_database", "linked", "symlink",
                  "unsafe_mode", "foreign_owner", "io_error", "later_wal"):
        seen = []

        def observe(path):
            seen.append(path)
            if path == db:
                if fault == "detached_database":
                    return _detached(info)
                if fault == "missing_database" and seen.count(db) == 2:
                    raise FileNotFoundError
            if fault == "later_wal" and path == Path(str(db) + "-wal"):
                raise PermissionError
            if path != journal or (fault == "later_wal" and seen.count(journal) == 2):
                return original(path)
            if seen.count(path) == 1 or fault == "persistent":
                return _detached(info)
            fields = list(info)
            if fault == "linked":
                fields[stat.ST_NLINK] = 2
            elif fault == "symlink":
                fields[stat.ST_MODE] = stat.S_IFLNK | 0o600
            elif fault == "unsafe_mode":
                fields[stat.ST_MODE] |= 0o022
            elif fault == "foreign_owner":
                fields[stat.ST_UID] += 1
            elif fault == "io_error":
                raise PermissionError
            return os.stat_result(fields)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "lstat", observe)
            with pytest.raises(CoordinationError, match="^runtime_ledger_denied$"):
                store.preflight_ledger("execution_writer")
        assert seen.count(db) == (1 if fault == "detached_database" or os.name != "posix" else 2), fault
        assert seen.count(journal) <= 2
