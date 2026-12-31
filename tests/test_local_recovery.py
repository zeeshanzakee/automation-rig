"""RIG-0011.2 and RIG-0005.41. Synthetic Equipment Desk health and data recovery."""
from __future__ import annotations

import json
import os
import tempfile

import pytest

from engine import local_recovery as recovery


pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.name != 'posix', reason='private POSIX trial')]


def test_two_generations_restore_rollback_and_restart_preserve_operator_state(tmp_path, monkeypatch):
    # The same project name already exists in the caller's state. No worker
    # may open this file or import authority from this state directory.
    live = tmp_path.resolve() / 'operator'
    db = live / 'local-apps' / recovery.WORKSPACE / 'records.sqlite3'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'unchanged operator state')
    monkeypatch.setenv('AUTOMATION_RIG_STATE_DIR', str(live))
    private = tmp_path.resolve() / 'temporary'
    private.mkdir(mode=0o700)
    monkeypatch.setattr(tempfile, 'tempdir', str(private))
    result = recovery.drill()
    assert result['status'] == 'recovery_drill_passed'
    assert result['evidence'] == 'synthetic_private_trial'
    assert result['revision'] != result['prior_revision']
    assert result['generations'] == 2 and result['records'] == 2
    assert all(len(result[key]) == 64 for key in ('snapshot', 'restored', 'revision', 'prior_revision'))
    assert result['migration_failure'] == result['failed_health'] == 'rolled_back'
    assert result['changed_artifact'] == result['authority_missing'] == result['duplicate_booking'] == 'denied'
    assert result['damaged_copy'] == 'detected'
    assert result['restored_health'] == result['restart_health'] == result['rollback_on_copy'] == 'passed'
    assert result['historical_records'] == 'preserved' and result['original_unchanged']
    assert not result['release_approved'] and not result['grants_issued'] and not result['provider_invocations']
    assert os.environ['AUTOMATION_RIG_STATE_DIR'] == str(live)
    assert db.read_bytes() == b'unchanged operator state'
    assert [p for p in live.rglob('*') if p.is_file()] == [db]
    assert not list(private.glob('rig-recovery-*'))
    assert all(v not in json.dumps(result) for v in (str(live), 'Trial A', 'Keep this note', '_csrf'))


def test_changed_snapshot_cannot_be_recovered_or_replace_original(tmp_path):
    directory = tmp_path.resolve() / 'rig-recovery-test'
    directory.mkdir(mode=0o700)
    seed = recovery._phase(directory)
    source = directory / 'state' / 'local-apps' / recovery.WORKSPACE / 'records.sqlite3'
    protected = source.parent / 'recovery'
    backup = protected / ('backup-' + seed['backup'] + '.sqlite3')
    assert all(not p.stat().st_mode & 0o077 for p in directory.rglob('*'))
    with backup.open('ab') as stream:
        stream.write(b'changed')
    with pytest.raises(ValueError, match='source_or_backup_changed'):
        recovery._phase(directory, seed)
    assert recovery.snapshots._sha(source) == seed['original']
    assert not list(protected.glob('restored-*'))


def test_separate_worker_refuses_shared_or_linked_root(tmp_path):
    target = tmp_path.resolve() / 'rig-recovery-real'
    target.mkdir(mode=0o700)
    link = target.with_name('rig-recovery-link')
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='private_trial_required'):
        recovery._phase(link)
    assert not list(target.iterdir())


def test_failed_expected_check_cannot_be_reported_as_passed():
    with pytest.raises(ValueError, match='unexpected_success_migration_failure'):
        with recovery._expect('migration_failure'):
            pass
    with pytest.raises(ValueError, match='other_failure'):
        with recovery._expect('migration_failure'):
            raise ValueError('other_failure')
