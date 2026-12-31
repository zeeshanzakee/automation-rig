"""Read-only owner summary of one advisory session. No prompt, ticket or credential export."""
from contextlib import closing
from datetime import date
import argparse
import json
import re
import sqlite3

from engine.conversation import ROLES
from engine.observability import _usage_rows, _attempts, _aggregate
from engine.proposal_retention import private_state_database
from engine.registry import ROOT
from engine.runtime_paths import shared_state_database


def report(root, sid):
    if not isinstance(sid, str) or not re.fullmatch(r'adam-[0-9a-f]{20}', sid):
        raise ValueError('invalid_chat_session')
    path = shared_state_database(root)
    unavailable = dict(status='unavailable', attempts=None, grants_issued=False)
    if (not path.is_file() or not private_state_database(path)
            or path.resolve() != path or path.stat().st_nlink != 1):
        return unavailable
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        data = _attempts(_usage_rows(db, tables))
    selected = {}
    slots, workspaces = set(), set()
    roles = {role.lower() for role in ROLES}
    for key, events in data.items():
        values = [value for _, value in events.values()]
        if not any(str(p.get('task_id')).startswith(sid+'-') for p in values):
            continue
        for entry in values:
            tid = entry.get('task_id')
            if (not isinstance(tid,str) or not re.fullmatch(sid+r'-(?:0[1-9]|1[0-2])',tid)
                    or entry.get('workflow_id') != 'adam.intake'
                    or entry.get('agent_id') not in roles or not entry.get('workspace_id')):
                raise ValueError('untrusted_chat_observation')
            workspaces.add(entry['workspace_id'])
        if values[0]['task_id'] in slots or len(workspaces) != 1:
            raise ValueError('ambiguous_chat_observation')
        slots.add(values[0]['task_id'])
        selected[key] = events
    if not selected:
        return unavailable
    counts, daily, conflicts = _aggregate(selected, date.min, date.max)
    if conflicts:
        raise ValueError('conflicting_chat_events')
    complete = all('started' in events and len(events) == 2 for events in selected.values())
    return dict(status='paired' if complete else 'incomplete', attempts=counts['attempts'],
                overall=counts, daily=daily, grants_issued=False,
                scope='Recorded attempts only. A reservation without telemetry is not a free turn.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('session')
    try:
        result = report(ROOT, p.parse_args().session)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        result = dict(status='blocked', attempts=None, grants_issued=False)
    print(json.dumps(result, indent=2))
    return 0 if result['status']=='paired' else 2


if __name__ == '__main__':
    raise SystemExit(main())
