from __future__ import annotations

import asyncio
import json
from pathlib import Path
import socket
import threading
import time
from urllib.request import urlopen

from fastapi.testclient import TestClient
import pytest
import uvicorn

from engine.foundation import emit
from engine.monitor import _event_stream, create_app
from engine.state import ExecutionStateStore
from engine.runtime_paths import shared_state_database

@pytest.fixture(autouse=True)
def isolated_event_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.with_name(tmp_path.name + "-operational-fixture")))



ROOT = Path(__file__).resolve().parents[1]


def _project(root: Path, project_id: str, name: str, *, rig_build: bool = False) -> Path:
    path = root / "rig-build" if rig_build else root / "projects" / project_id
    (path / "requirements").mkdir(parents=True, exist_ok=True)
    (path / "monitoring/frontend").mkdir(parents=True, exist_ok=True)
    (path / "project.json").write_text(json.dumps({
        "id": project_id,
        "name": name,
        "type": "rig_development" if rig_build else "project",
        "port": 8000 if rig_build else 8001,
    }))
    (path / "backlog.json").write_text(json.dumps({
        "items": [{"id": f"{project_id}-task", "title": f"{name} task", "status": "ready", "private_detail": "must-not-project"}]
    }))
    (path / "monitoring/frontend/index.html").write_text(f"<html>{project_id} dashboard</html>")
    return path


class _OnePageRequest:
    def __init__(self, last_event_id: str):
        self.headers = {"last-event-id": last_event_id}
        self.calls = 0

    async def is_disconnected(self):
        self.calls += 1
        return self.calls > 1


async def _scoped_sse(root: Path, scope: str, cursor: str = "0") -> list[str]:
    return [
        message async for message in _event_stream(
            _OnePageRequest(cursor), root, scope, {}, poll_interval=0, heartbeat_seconds=0
        )
    ]


def test_central_usage_is_absent_from_scoped_storage_api_and_sse(tmp_path):
    workspace = _project(tmp_path, "alpha", "Alpha", rig_build=True)
    _project(tmp_path, "beta", "Beta")
    store = ExecutionStateStore(shared_state_database(tmp_path))
    store.record_event(
        "usage.token_accounting",
        {"input_tokens": 19, "output_tokens": 7, "cost_usd": 0.04, "provider": "central-secret"},
        project_id="alpha",
    )
    emit(tmp_path, "alpha", "backlog.updated", {"status": "changed"}, visibility="workspace")

    client = TestClient(create_app(tmp_path, scope="alpha"))
    snapshot = client.get("/api/snapshot").json()
    stream = asyncio.run(_scoped_sse(tmp_path, "alpha"))
    serialized = json.dumps(snapshot) + "".join(stream)

    assert [project["manifest"]["id"] for project in snapshot["projects"]] == ["alpha"]
    assert "central-secret" not in serialized
    assert "input_tokens" not in serialized
    assert "cost_usd" not in serialized
    assert not (workspace / ".rig/projection.json").exists()
    assert not (workspace / "runtime/events.jsonl").exists()
    assert len(stream) == 1 and "backlog.updated" in stream[0]


def test_unrelated_project_is_absent_from_scoped_api_and_sse(tmp_path):
    _project(tmp_path, "alpha", "Alpha", rig_build=True)
    _project(tmp_path, "beta", "Beta")
    emit(tmp_path, "alpha", "backlog.updated", {"status": "alpha-only"}, visibility="workspace")
    emit(tmp_path, "beta", "backlog.updated", {"status": "beta-secret"}, visibility="workspace")

    client = TestClient(create_app(tmp_path, scope="alpha"))
    snapshot = client.get("/api/snapshot").json()
    stream = asyncio.run(_scoped_sse(tmp_path, "alpha"))
    serialized = json.dumps(snapshot) + "".join(stream)

    assert [project["manifest"]["id"] for project in snapshot["projects"]] == ["alpha"]
    assert [event["project_id"] for event in snapshot["events"]] == ["alpha"]
    assert "beta-secret" not in serialized
    assert "beta-task" not in serialized
    assert "private_detail" not in serialized


def test_scoped_dashboards_launch_independently_and_execution_survives_stop(tmp_path):
    alpha = _project(tmp_path, "alpha", "Alpha", rig_build=True)
    beta = _project(tmp_path, "beta", "Beta")
    state = ExecutionStateStore(shared_state_database(tmp_path))
    created = state.begin_execution("dashboard-independent", {"task_id": "RIG-0003.4"}, {"tools": "v1"})

    with TestClient(create_app(tmp_path, scope="alpha")) as alpha_dashboard:
        assert "alpha dashboard" in alpha_dashboard.get("/").text
        assert [p["manifest"]["id"] for p in alpha_dashboard.get("/api/snapshot").json()["projects"]] == ["alpha"]
    with TestClient(create_app(tmp_path, scope="beta")) as beta_dashboard:
        assert "beta dashboard" in beta_dashboard.get("/").text
        assert [p["manifest"]["id"] for p in beta_dashboard.get("/api/snapshot").json()["projects"]] == ["beta"]

    # Closing both dashboard clients does not stop or own the execution engine.
    state.start_step(created.execution_id, "after-dashboard-stop", idempotent=True)
    saved = state.get_execution(created.execution_id)
    assert saved is not None
    assert saved.current_step == "after-dashboard-stop"

    launcher = (ROOT / "templates/monitoring/base/start.py").read_text()
    assert "host='127.0.0.1'" in launcher
    assert "cfg['scope']" in launcher and "cfg['port']" in launcher
    assert alpha.exists() and beta.exists()


@pytest.mark.integration
def test_stopping_loopback_dashboard_does_not_stop_execution(tmp_path):
    _project(tmp_path, "alpha", "Alpha", rig_build=True)
    state = ExecutionStateStore(shared_state_database(tmp_path))
    created = state.begin_execution("stop-dashboard", {"task_id": "RIG-0003.4"}, {"tools": "v1"})
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(
        create_app(tmp_path, scope="alpha"),
        host="127.0.0.1",
        port=port,
        log_level="critical",
        lifespan="off",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/snapshot", timeout=3) as response:
            snapshot = json.loads(response.read())
        assert [project["manifest"]["id"] for project in snapshot["projects"]] == ["alpha"]
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    assert not thread.is_alive()

    state.start_step(created.execution_id, "after-server-stop", idempotent=True)
    saved = state.get_execution(created.execution_id)
    assert saved is not None and saved.current_step == "after-server-stop"
