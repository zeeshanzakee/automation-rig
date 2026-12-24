"""CI-only pytest hooks: exact collection and non-authoritative live counters."""
import json
import os
from pathlib import Path

_progress=None
_expected=0
_finished=0
_failed=0
_current_failed=False

def _write():
    if _progress:
        tmp=_progress.with_suffix(".tmp")
        tmp.write_text(json.dumps({"collected":_expected,"finished":_finished,"failed_cases":_failed}),encoding="utf-8")
        os.replace(tmp,_progress)

def pytest_collection_finish(session):
    global _progress,_expected,_finished,_failed,_current_failed
    destination = os.environ.get("RIG_CI_COLLECTION")
    if destination:
        Path(destination).write_text(json.dumps([item.nodeid for item in session.items]), encoding="utf-8")
    dest=os.environ.get("RIG_CI_PROGRESS")
    _progress=Path(dest) if dest else None
    _expected=len(session.items);_finished=0;_failed=0;_current_failed=False
    _write()

def pytest_runtest_logreport(report):
    global _current_failed
    if report.failed:_current_failed=True

def pytest_runtest_logfinish(nodeid,location):
    global _finished,_failed,_current_failed
    _finished+=1
    _failed+=int(_current_failed)
    _current_failed=False
    _write()
