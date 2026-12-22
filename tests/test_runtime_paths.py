from pathlib import Path

import pytest

from engine.runtime_paths import candidate_state_database, candidate_state_root, shared_state_database
from engine.state import ExecutionStateStore


def test_candidate_state_is_outside_worktree_and_separate_from_authoritative(tmp_path, monkeypatch):
    repository = tmp_path / "worktrees" / "rig"
    repository.mkdir(parents=True)
    state_root = tmp_path / "operations" / "automation-rig"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state_root))
    authoritative = shared_state_database(repository)
    candidate = candidate_state_database(repository, "RIG-0008.3-run-1")
    assert authoritative.is_relative_to(state_root)
    assert candidate.is_relative_to(candidate_state_root(repository, "RIG-0008.3-run-1"))
    assert candidate.is_relative_to(state_root / "candidates")
    assert not authoritative.is_relative_to(repository)
    assert not candidate.is_relative_to(repository)
    assert authoritative != candidate


def test_candidate_state_is_restartable_and_not_visible_in_authoritative_store(tmp_path, monkeypatch):
    repository = tmp_path / "worktrees" / "rig"
    repository.mkdir(parents=True)
    state_root = tmp_path / "operations" / "automation-rig"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state_root))
    candidate_database = candidate_state_database(repository, "RIG-0001.45-check")
    candidate_store = ExecutionStateStore(candidate_database)
    execution = candidate_store.begin_execution("isolated-key", {"task_id": "RIG-0001.45"}, {})
    candidate_store.start_step(execution.execution_id, "persist", idempotent=True)

    restored = ExecutionStateStore(candidate_database).get_execution(execution.execution_id)
    authoritative = ExecutionStateStore(shared_state_database(repository))

    assert restored is not None
    assert restored.current_step == "persist"
    assert authoritative.get_execution(execution.execution_id) is None


def test_foundation_events_use_shared_state_outside_worktree(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    repository.mkdir()
    state_root = tmp_path / "operations" / "automation-rig"
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(state_root))

    from engine.foundation import db
    connection = db(repository)
    connection.close()

    assert shared_state_database(repository).is_file()
    assert not (repository / "runtime/state/rig.db").exists()


def test_execution_state_rejects_worktree_local_database_before_creation(tmp_path):
    repository = tmp_path / "repo"
    (repository / ".git").mkdir(parents=True)
    local_database = repository / "runtime" / "state.sqlite"

    with pytest.raises(ValueError, match="execution_state_must_be_outside_worktree"):
        ExecutionStateStore(local_database)

    assert not local_database.exists()


@pytest.mark.parametrize("candidate_id", ["../escape", "/absolute", "", "bad/id", ".."])
def test_candidate_state_rejects_path_injection(tmp_path, monkeypatch, candidate_id):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path / "state"))
    with pytest.raises(ValueError, match="candidate_id_invalid"):
        candidate_state_root(tmp_path / "repo", candidate_id)


def test_state_root_must_not_resolve_inside_worktree(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    repository.mkdir()
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(repository / "runtime"))
    with pytest.raises(ValueError, match="shared_state_must_be_outside_worktree"):
        shared_state_database(repository)


def test_state_root_cannot_use_another_worktree(tmp_path, monkeypatch):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / ".git").write_text("gitdir: elsewhere\n")
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(foreign / "state"))

    with pytest.raises(ValueError, match="shared_state_must_be_outside_worktree"):
        shared_state_database(tmp_path / "repo")


def test_candidate_state_cannot_resolve_to_authoritative_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path / "operations"))
    repo = tmp_path / "repo"
    authority = shared_state_database(repo)
    authority.parent.mkdir(parents=True)
    authority.write_bytes(b"authoritative")
    candidate = candidate_state_database(repo, "assure")
    candidate.parent.mkdir(parents=True)
    candidate.symlink_to(authority)

    with pytest.raises(ValueError, match="state_namespace_symlink"):
        candidate_state_database(repo, "assure")

    assert authority.read_bytes() == b"authoritative"
