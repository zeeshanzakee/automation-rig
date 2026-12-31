"""Provider-free Equipment Desk recovery drill in a fresh private directory.

Every phase starts a new Python process. Only the packaged records engine and
an in-process HTTP transport are exercised. No operator data, grants, listeners,
project repositories or application pointers are supplied to the drill.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile

import httpx

from engine import local_backup as snapshots, local_blueprint, local_domain, local_mac
from engine import local_records as records
from engine.registry import ROOT
from engine.retained_continuation import require

WORKSPACE = 'recovery-desk'
BRIEF = 'Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip.'
DAY = '2026-05-10'
FIRST = dict(equipment='CAMERA-2', borrower='Trial A', day=DAY, start='10:00', end='11:00')
SECOND = dict(FIRST, equipment='KIT-5', borrower='Trial B', notes='Keep this note through rollback')
TABLES = ('entries', 'changes', 'releases', 'app_views', 'app_keys', 'booking_slots')


def _package(brief):
    compiled = local_blueprint.compile_spec(local_domain.interpret(brief), {}, records.digest(brief))
    return dict(workspace=WORKSPACE, **compiled)


def _copy(source, target):
    """Copy a closed, quiescent drill file to an exclusive scratch location."""
    require(not any(Path(str(source) + suffix).exists() for suffix in ('-journal', '-wal', '-shm')),
            'drill_source_busy')
    with source.open('rb') as original, target.open('xb') as out:
        shutil.copyfileobj(original, out)
    require(snapshots._sha(source) == snapshots._sha(target), 'drill_copy_mismatch')
    return target


@contextmanager
def _expect(code):
    try:
        yield
    except ValueError as exc:
        if str(exc) == code:
            return
        raise
    raise ValueError('unexpected_success_' + code)


async def _request(path, revision, *, create=None):
    """Run the actual authenticated app with no socket and no external client."""
    password = secrets.token_urlsafe(32)
    origin = 'http://127.0.0.1:9488'
    app = records.server(path, 9488, password, WORKSPACE)
    async with httpx.AsyncClient(base_url=origin, trust_env=False,
                                 transport=httpx.ASGITransport(app=app)) as client:
        require((await client.get('/api/records')).status_code == 401, 'unprotected_records')
        client.auth = ('owner', password)
        schema = await client.get('/api/schema')
        require(schema.status_code == 200 and schema.json()['revision'] == revision, 'schema_revision_changed')
        page = await client.get('/?day=' + DAY)
        token = re.search(r'name="_csrf" value="([^"]+)"', page.text)
        require(page.status_code == 200 and token, 'agenda_unavailable')
        form = dict(create or FIRST, _csrf=token[1], _rev=revision)
        if 'notes' in schema.json()['app']['fields']:
            form.setdefault('notes', '')
        reply = await client.post('/save', data=form, headers={'Origin': origin})
        if create:
            require(reply.status_code == 303, 'booking_not_saved')
            return
        require(reply.status_code == 409, 'restored_slot_not_protected')
        require(page.text.count('class="booking"') == 2 and 'KIT-5' in page.text
                and 'CAMERA-2' in page.text, 'agenda_changed')
        listing = (await client.get('/api/records')).json()
        require(listing['revision'] == revision and [r['id'] for r in listing['items']] == [2, 1],
                'restored_listing_changed')
        for key, expected in enumerate((FIRST, SECOND), 1):
            record = await client.get('/api/records/' + str(key))
            require(record.status_code == 200 and record.json()['values'] == expected,
                    'historical_record_changed')
            slip = await client.get('/record/' + str(key))
            require(slip.status_code == 200 and 'Booking slip' in slip.text
                    and expected['equipment'] in slip.text and expected['borrower'] in slip.text,
                    'historical_slip_changed')


def _same(left, right):
    with records.database(left) as before, records.database(right) as after:
        require(records.current(before) == records.current(after), 'active_revision_changed')
        for table in TABLES:
            require(records.same_rows(before, after, 'SELECT * FROM ' + table + ' ORDER BY rowid'),
                    'restored_table_changed_' + table)
        require(records.same_rows(before, after, 'SELECT type,name,sql FROM sqlite_master ORDER BY type,name'),
                'restored_schema_changed')
        revision = records.current(after)[1]
        records.health(after, revision)
        require(after.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'integrity_check_failed')
        for rev, in after.execute('SELECT id FROM releases'):
            package = records.bundle(after, rev)
            require(package['workspace'] == WORKSPACE, 'wrong_workspace')
            local_blueprint.verify_output(package['app'], package['files'])


def _failures(directory, source, current):
    """Use SQLite faults only in independent volatile copies of the test data."""
    amendment = _package(BRIEF.replace('midnight', 'forest') + ' Include optional notes.')
    changed = {**amendment, 'files': {**amendment['files'], 'app/runtime/form.html': '0' * 40}}
    with _expect('derived_artifact_changed'):
        local_blueprint.verify_output(changed['app'], changed['files'])
    declined = _copy(source, directory / 'declined.db')
    with _expect('authority_changed'):
        records.activate(declined, current, amendment, 'denied', lambda: False)
    _same(source, declined)
    faults = [
        ('migration', 'migration_rejected_record_2',
         "BEFORE INSERT ON app_views WHEN NEW.entry=2 BEGIN SELECT RAISE(ABORT,'fixture fault'); END"),
        ('health', 'incomplete_schedule',
         'AFTER INSERT ON changes BEGIN DELETE FROM booking_slots WHERE rev=NEW.id AND entry=1; END'),
    ]
    for name, expected, fault in faults:
        copy = _copy(source, directory / (name + '.db'))
        with records.database(copy, write=True) as db:
            db.execute('CREATE TRIGGER simulate_failure ' + fault)
        # Activation must roll back both schema/data and the release pointer.
        before = snapshots._sha(copy)
        with _expect(expected):
            records.activate(copy, current, amendment, name, lambda: True)
        require(snapshots._sha(copy) == before, 'failed_activation_changed_database')
        with records.database(copy, write=True) as db:
            db.execute('DROP TRIGGER simulate_failure')
        _same(source, copy)
    damaged = _copy(source, directory / 'damaged.db')
    with records.database(damaged, write=True) as db:
        db.execute('DELETE FROM booking_slots WHERE rev=? AND entry=1', (current[1],))
    with records.database(damaged) as db, _expect('incomplete_schedule'):
        records.health(db, current[1])


def _seed(directory, source):
    first = _package(BRIEF)
    amended = _package(BRIEF + ' Include optional notes.')
    for package in (first, amended):
        local_blueprint.verify_output(package['app'], package['files'])
    # These callbacks model decisions on disposable records only. No authority
    # is imported or returned and the real release workflow is never invoked.
    a = records.activate(source, [0, None], first, 'fixture-create', lambda: True)
    asyncio.run(_request(source, a['revision'], create=FIRST))
    b = records.activate(source, [1, a['revision']], amended, 'fixture-amend', lambda: True)
    asyncio.run(_request(source, b['revision'], create=SECOND))
    original = snapshots._sha(source)
    backup = snapshots.backup(ROOT, WORKSPACE)
    require(backup['records'] == 2 and backup['revision'] == b['revision']
            and backup['generation'] == 2, 'unexpected_snapshot_identity')
    _failures(directory, source, [2, b['revision']])
    require(snapshots._sha(source) == original, 'original_changed')
    return dict(original=original, backup=backup['sha256'], prior=a['revision'], revision=b['revision'])


def _check(directory, source, seed, restored=None):
    saved = source.parent / 'recovery' / ('backup-' + seed['backup'] + '.sqlite3')
    require(snapshots._sha(source) == seed['original'] and snapshots._sha(saved) == seed['backup'],
            'source_or_backup_changed')
    restart = restored is not None
    if not restart:
        restored = snapshots.restore_copy(ROOT, WORKSPACE, seed['backup'])['sha256']
    path = saved.parent / ('restored-' + restored + '.sqlite3')
    require(not path.samefile(saved) and not path.samefile(source) and not saved.samefile(source),
            'distinct_restored_database_required')
    require(snapshots._sha(path) == restored, 'restored_file_changed')
    _same(source, path)
    asyncio.run(_request(path, seed['revision']))
    copy = directory / 'rollback.db'
    if not restart:
        _copy(path, copy)
        with records.database(copy) as db:
            prior = records.bundle(db, seed['prior'])
        rollback = records.activate(copy, [2, seed['revision']], prior, 'fixture-rollback',
                                    lambda: True, rollback=True)
        require(rollback['revision'] == seed['prior'] and rollback['generation'] == 3,
                'rollback_target_mismatch')
    with records.database(copy) as db, records.database(source) as original:
        require(records.current(db) == (3, seed['prior']), 'rollback_not_durable')
        records.health(db, seed['prior'])
        require(records.same_rows(db, original, 'SELECT * FROM entries ORDER BY id'),
                'rollback_changed_records')
    asyncio.run(_request(copy, seed['prior']))
    require(snapshots._sha(source) == seed['original'] and snapshots._sha(saved) == seed['backup']
            and snapshots._sha(path) == restored, 'drill_changed_protected_files')
    return restored


def _worker(pipe, directory, seed, restored):
    try:
        os.umask(0o077)
        require(directory.resolve(strict=True) == directory and directory.name.startswith('rig-recovery-')
                and directory.stat().st_uid == os.geteuid() and not directory.stat().st_mode & 0o077,
                'private_trial_required')
        os.environ['AUTOMATION_RIG_STATE_DIR'] = str(directory / 'state')
        source = local_mac.location(ROOT, WORKSPACE)
        require(source.is_relative_to(directory) and source.resolve() == source, 'trial_path_invalid')
        value = _seed(directory, source) if seed is None else _check(directory, source, seed, restored)
        pipe.send((True, value))
    except Exception as exc:
        code = str(exc) if isinstance(exc, ValueError) and re.fullmatch('[a-z0-9_]{1,80}', str(exc)) else type(exc).__name__
        pipe.send((False, code))
    finally:
        pipe.close()


def _phase(directory, seed=None, restored=None):
    ctx = multiprocessing.get_context('spawn')
    receive, send = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_worker, args=(send, directory, seed, restored))
    child.start()
    send.close()
    try:
        require(receive.poll(60), 'trial_timeout')
        ok, value = receive.recv()
        child.join(10)
        require(child.exitcode == 0, 'trial_worker_failed')
        if not ok:
            raise ValueError(value)
        return value
    finally:
        receive.close()
        if child.is_alive():
            child.kill()
            child.join()
        child.close()


def drill():
    require(os.name == 'posix', 'private_posix_trial_required')
    with tempfile.TemporaryDirectory(prefix='rig-recovery-') as folder:
        directory = Path(folder).resolve(strict=True)
        seed = _phase(directory)
        restored = _phase(directory, seed)
        require(_phase(directory, seed, restored) == restored, 'restart_mismatch')
    return dict(status='recovery_drill_passed', profile='equipment-v1', evidence='synthetic_private_trial',
                schema_version=1, original=seed['original'],
                snapshot=seed['backup'], restored=restored, revision=seed['revision'], prior_revision=seed['prior'],
                generations=2, records=2, changed_artifact='denied', authority_missing='denied',
                migration_failure='rolled_back', failed_health='rolled_back', damaged_copy='detected',
                restored_health='passed', restart_health='passed', historical_records='preserved',
                duplicate_booking='denied', rollback_on_copy='passed', original_unchanged=True,
                provider_invocations=0, grants_issued=False, release_approved=False)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        result = drill()
    except (OSError, ValueError, RuntimeError, EOFError) as exc:
        print(json.dumps(dict(status='blocked', reason=str(exc) if isinstance(exc, ValueError) else type(exc).__name__)))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
