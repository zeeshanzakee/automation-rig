"""CI-only pytest hook. Record actual collection, never run tests or grant authority."""
import json
import os
from pathlib import Path


def pytest_collection_finish(session):
    destination = os.environ.get("RIG_CI_COLLECTION")
    if destination:
        Path(destination).write_text(json.dumps([item.nodeid for item in session.items]), encoding="utf-8")
