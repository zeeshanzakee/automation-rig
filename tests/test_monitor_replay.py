from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from engine.events import read_event_page
from engine.foundation import emit
from engine.monitor import _event_stream, create_app
from engine.state import ExecutionStateStore
from engine.runtime_paths import shared_state_database

@pytest.fixture(autouse=True)
def isolated_event_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.with_name(tmp_path.name + "-operational-fixture")))



def _workspace(root: Path, project_id: str = "demo") -> None:
    project = root / "rig-build"
    (project / "requirements").mkdir(parents=True, exist_ok=True)
    (project / "monitoring/frontend").mkdir(parents=True, exist_ok=True)
    (project / "project.json").write_text(json.dumps({
        "id": project_id,
        "name": "Demo",
        "type": "rig_development",
        "port": 8000,
    }))
    (project / "backlog.json").write_text('{"items":[]}')
    (project / "monitoring/frontend/index.html").write_text("<html>monitor</html>")


class _DisconnectAfterOnePage:
    def __init__(self, last_event_id: str | None):
        self.headers = {} if last_event_id is None else {"last-event-id": last_event_id}
        self.calls = 0

    async def is_disconnected(self):
        self.calls += 1
        return self.calls > 1


async def _collect_stream(root: Path, scope: str | None, last_event_id: str | None) -> list[str]:
    request = _DisconnectAfterOnePage(last_event_id)
    valid = {}
    return [chunk async for chunk in _event_stream(request, root, scope, valid, poll_interval=0)]


def test_idle_stream_emits_heartbeat(tmp_path):
    _workspace(tmp_path)
    request = _DisconnectAfterOnePage("0")
    chunks = asyncio.run(_collect_with_heartbeat(request, tmp_path))
    assert chunks == [": heartbeat\n\n"]


async def _collect_with_heartbeat(request, root: Path) -> list[str]:
    return [
        chunk
        async for chunk in _event_stream(
            request, root, "demo", {}, poll_interval=0, heartbeat_seconds=0
        )
    ]


def test_event_between_snapshot_and_stream_is_replayed_after_watermark(tmp_path):
    _workspace(tmp_path)
    app = create_app(tmp_path, scope="demo")
    snapshot = TestClient(app).get("/api/snapshot").json()
    assert snapshot["watermark"] == 0

    emit(tmp_path, "demo", "backlog.updated", {"status": "changed"}, visibility="workspace")
    chunks = asyncio.run(_collect_stream(tmp_path, "demo", str(snapshot["watermark"])))

    assert len(chunks) == 1
    assert "id: 1\nevent: backlog.updated" in chunks[0]
    assert '"status":"changed"' in chunks[0]


def test_last_event_id_replays_each_logical_event_once(tmp_path):
    _workspace(tmp_path)
    event = emit(tmp_path, "demo", "backlog.updated", {"status": "changed"}, visibility="workspace")
    page, scanned, oldest, watermark = read_event_page(tmp_path, 0, scope="demo", limit=10)
    replay = asyncio.run(_collect_stream(tmp_path, "demo", str(event["sequence"])))

    assert len(page) == 1
    assert page[0]["event_id"] == event["event_id"]
    assert scanned == 1 and oldest == 1 and watermark == 1
    assert replay == []


def test_expired_cursor_requests_snapshot_resync(tmp_path):
    _workspace(tmp_path)
    emit(tmp_path, "demo", "backlog.updated", {"status": "one"}, visibility="workspace")
    emit(tmp_path, "demo", "backlog.updated", {"status": "two"}, visibility="workspace")
    database = shared_state_database(tmp_path)
    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM events WHERE seq=1")

    chunks = asyncio.run(_collect_stream(tmp_path, "demo", "0"))

    assert chunks[0].startswith("id: 2\nevent: resync\n")
    assert '"reason":"cursor_expired"' in chunks[0]
    assert '"watermark":2' in chunks[0]


def test_scoped_snapshot_and_replay_exclude_other_projects_and_central_usage(tmp_path):
    _workspace(tmp_path, "alpha")
    emit(tmp_path, "alpha", "backlog.updated", {"status": "allowed", "token_count": 10}, visibility="workspace")
    emit(tmp_path, "beta", "backlog.updated", {"status": "other"}, visibility="workspace")
    store = ExecutionStateStore(shared_state_database(tmp_path))
    store.record_event("usage.token_accounting", {"input_tokens": 9}, project_id="alpha")

    snapshot = TestClient(create_app(tmp_path, scope="alpha")).get("/api/snapshot").json()
    events, _scanned, _oldest, _watermark = read_event_page(tmp_path, 0, scope="alpha", limit=10)
    chunks = asyncio.run(_collect_stream(tmp_path, "alpha", "0"))

    assert [event["project_id"] for event in snapshot["events"]] == ["alpha"]
    assert snapshot["events"][0]["payload"] == {"status": "allowed"}
    assert [event["project_id"] for event in events] == ["alpha"]
    assert len(chunks) == 1
    assert "other" not in chunks[0]
    assert "input_tokens" not in chunks[0]
    assert "token_count" not in chunks[0]


def test_outbox_and_legacy_events_share_watermark_sequence(tmp_path):
    _workspace(tmp_path)
    database = shared_state_database(tmp_path)
    store = ExecutionStateStore(database)
    store.begin_execution("monitor-sequence", {"task_id": "RIG-0003.2"}, {"tools": "v1"})
    legacy = emit(tmp_path, "demo", "backlog.updated", {"status": "changed"}, visibility="workspace")

    events, _scanned, _oldest, watermark = read_event_page(tmp_path, 0, limit=10)

    assert [event["sequence"] for event in events] == [1, 2]
    assert legacy["sequence"] == watermark == 2
    assert events[0]["visibility"] == "central"
    assert events[1]["visibility"] == "workspace"
