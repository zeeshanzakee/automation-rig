"""Private, append-only native CLI proposal evidence. Not application authority."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
from contextlib import closing

from jsonschema import Draft202012Validator


def retain_proposal(database: Path, *, session_id: str, execution_id: str, attempt_id: str,
                    candidate: Path, task_id: str, approval_id: str, budget: dict,
                    prompt: dict, output: dict, usage: dict, schema: dict) -> str:
    """Retain the exact validated proposal before the CLI's temporary cleanup.

    This host-owned audit write conveys no permission to apply or replay. The
    CLI process never receives a writable path into this state directory.
    """
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,254}',attempt_id) or not attempt_id.startswith(execution_id+':'):
        raise ValueError('proposal_attempt_invalid')
    if prompt.get('proposal_contract_version')!=2 or not Draft202012Validator(schema).is_valid(output):
        raise ValueError('proposal_contract_invalid')
    scope={f['path']:f for f in prompt['proposal_contract']['files']}
    changes=output['changes'];seen=set()
    for change in changes:
        path=change['path'];expected=scope.get(path)
        field={'create':'content','anchored_edits':'edits','append':'append'}.get(expected.get('operation') if expected else None)
        if (expected is None or path in seen or change['previous_sha256']!=expected['previous_sha256']
                or field is None or field not in change):raise ValueError('proposal_scope_invalid')
        seen.add(path)
    record={'version':1,'status':'retained_unapproved','session_id':session_id,'execution_id':execution_id,
            'attempt_id':attempt_id,'task_id':task_id,'approval_id':approval_id,'candidate':str(candidate),
            'baseline_commit':prompt['source_context']['commit'],'proposal_contract_version':2,
            'edit_scope':list(scope.values()),'budget':budget,'usage':usage,'proposal':output}
    raw=json.dumps(record,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')
    from engine.publish_preflight import SECRET
    if len(raw)>1100000 or SECRET.search(raw):raise ValueError('proposal_retention_content_invalid')
    digest=hashlib.sha256(raw).hexdigest()
    # Use the already-authorised local state DB (telemetry.publish scope),
    # not an additional filesystem permission or candidate-side data store.
    if not private_state_database(database):raise ValueError('proposal_retention_database_not_private')
    with closing(sqlite3.connect(database,timeout=10)) as connection, connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS retained_provider_proposals (
            attempt_id TEXT PRIMARY KEY, record_json TEXT NOT NULL, record_sha256 TEXT NOT NULL)""")
        connection.execute('INSERT INTO retained_provider_proposals VALUES(?,?,?)',
                           (attempt_id,raw.decode('utf-8'),digest))
    # Deliberately no outbox/dashboard event containing proposal bytes.
    return attempt_id


def private_state_database(database: Path) -> bool:
    """Require an existing owner-owned DB under a private owner directory,
    or an owner-only regular DB. No permission mutation by the provider tool."""
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return False
    try:
        info=database.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid():return False
        if not info.st_mode&0o077:return True
        for directory in (database.parent,database.parent.parent):
            info=directory.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_uid==os.geteuid() and not info.st_mode&0o077:return True
        return False
    except OSError:return False
