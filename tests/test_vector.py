from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import engine.vector as vector


def _config_root(tmp_path: Path, monkeypatch, config: dict) -> Path:
    root = tmp_path / "workspace"
    config_dir = root / "knowledge" / "vector"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text(json.dumps(config))
    monkeypatch.setattr(vector, "ROOT", root)
    return root


def _free_loopback_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class _RecordingCollection:
    def __init__(self, name, calls, metadata=None):
        self.name = name
        self.calls = calls
        self.metadata = metadata

    def upsert(self, **kwargs):
        self.calls.append((self.name, "upsert", kwargs))

    def query(self, **kwargs):
        self.calls.append((self.name, "query", kwargs))
        return {"ids": [["fixture"]]}


class _RecordingClient:
    def __init__(self):
        self.calls = []
        self.collections = {}

    def get_or_create_collection(self, name, metadata=None):
        self.calls.append((name, "open", None))
        if name not in self.collections:
            self.collections[name] = _RecordingCollection(name, self.calls, metadata)
        return self.collections[name]


def test_cross_project_query_is_denied_before_client_access(monkeypatch):
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    access = vector.VectorAccessContext(project_id="rig-test-alpha")

    with pytest.raises(PermissionError, match="vector_project_scope_denied"):
        vector.search("rig-test-beta", "fixture query", access_context=access)

    assert client.calls == []


def test_authorized_project_can_index_and_query_own_collection(tmp_path, monkeypatch):
    root = _embedding_root(tmp_path, monkeypatch)
    _prepare_fixture_model(root)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: lambda _texts: [[0.1, 0.2, 0.3]])
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    access = vector.VectorAccessContext(project_id="rig-test-alpha")

    vector.index("rig-test-alpha", "fixture-id", "fixture document", access_context=access)
    result = vector.search("rig-test-alpha", "fixture query", access_context=access)

    assert result == {"ids": [["fixture"]]}
    assert [call[:2] for call in client.calls] == [
        ("project_rig-test-alpha", "open"),
        ("project_rig-test-alpha", "upsert"),
        ("project_rig-test-alpha", "open"),
        ("project_rig-test-alpha", "query"),
    ]


def test_explicit_shared_scope_grant_allows_target_collection(tmp_path, monkeypatch):
    root = _embedding_root(tmp_path, monkeypatch)
    _prepare_fixture_model(root)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: lambda _texts: [[0.1, 0.2, 0.3]])
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    access = vector.VectorAccessContext(
        project_id="rig-test-alpha", shared_scopes=("rig-test-beta",)
    )

    vector.search("rig-test-beta", "fixture query", access_context=access)

    assert [call[:2] for call in client.calls] == [
        ("project_rig-test-beta", "open"),
        ("project_rig-test-beta", "query"),
    ]


def test_missing_vector_access_context_fails_closed_without_client(monkeypatch):
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)

    with pytest.raises(PermissionError, match="vector_access_context_required"):
        vector.search("rig-test-alpha", "fixture query", access_context=None)

    assert client.calls == []


def _embedding_root(tmp_path, monkeypatch, *, model_path="runtime/vector/models/model", dimension=3):
    root = _config_root(tmp_path, monkeypatch, {"mode": "http", "host": "127.0.0.1", "port": 8000})
    config_path = root / "knowledge/vector/embedding_config.json"
    config_path.write_text(json.dumps({
        "adapter": "sentence_transformers_local", "model_id": "fixture-model", "version": "v1",
        "model_path": model_path, "dimension": dimension, "remote_fallback": False,
    }))
    return root


def _prepare_fixture_model(root):
    model_dir = root / "runtime/vector/models/model"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.bin").write_bytes(b"fixture model bytes")


def test_missing_local_embedding_model_reports_degraded_and_does_not_contact_chroma(tmp_path, monkeypatch):
    _embedding_root(tmp_path, monkeypatch)
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: pytest.fail("missing model must fail before loader"))

    assert vector.embedding_health() == {"status": "degraded", "reason_code": "embedding_model_unavailable"}
    with pytest.raises(vector.EmbeddingUnavailable, match="embedding_model_unavailable"):
        vector.index("rig-test-alpha", "fixture-id", "document",
                     access_context=vector.VectorAccessContext(project_id="rig-test-alpha"))
    assert client.calls == []


def test_wrong_embedding_dimension_is_rejected_before_chroma_write(tmp_path, monkeypatch):
    root = _embedding_root(tmp_path, monkeypatch)
    model_dir = root / "runtime/vector/models/model"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.bin").write_bytes(b"fixture model bytes")
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: lambda _texts: [[0.1, 0.2]])

    with pytest.raises(vector.EmbeddingRejected, match="embedding_dimension_or_value_invalid"):
        vector.index("rig-test-alpha", "fixture-id", "document",
                     access_context=vector.VectorAccessContext(project_id="rig-test-alpha"))
    assert client.calls == []


def test_same_embedding_fingerprint_persists_consistent_collection_metadata(tmp_path, monkeypatch):
    root = _embedding_root(tmp_path, monkeypatch)
    model_dir = root / "runtime/vector/models/model"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.bin").write_bytes(b"fixture model bytes")
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: lambda _texts: [[0.1, 0.2, 0.3]])
    access = vector.VectorAccessContext(project_id="rig-test-alpha")

    vector.index("rig-test-alpha", "fixture-one", "first", access_context=access)
    first_metadata = dict(client.collections["project_rig-test-alpha"].metadata)
    vector.index("rig-test-alpha", "fixture-two", "second", access_context=access)
    second_metadata = dict(client.collections["project_rig-test-alpha"].metadata)

    assert first_metadata == second_metadata
    assert first_metadata["rig_embedding_model_fingerprint"]
    assert first_metadata["rig_embedding_dimension"] == 3
    assert [call[1] for call in client.calls].count("upsert") == 2


def test_changed_embedding_fingerprint_is_rejected_before_write(tmp_path, monkeypatch):
    root = _embedding_root(tmp_path, monkeypatch)
    model_dir = root / "runtime/vector/models/model"
    model_dir.mkdir(parents=True)
    model_file = model_dir / "weights.bin"
    model_file.write_bytes(b"first model version")
    client = _RecordingClient()
    monkeypatch.setattr(vector, "client", lambda: client)
    monkeypatch.setattr(vector, "_load_local_embedder", lambda _config: lambda _texts: [[0.1, 0.2, 0.3]])
    access = vector.VectorAccessContext(project_id="rig-test-alpha")
    vector.index("rig-test-alpha", "fixture-one", "first", access_context=access)
    upserts_before = [call for call in client.calls if call[1] == "upsert"]

    model_file.write_bytes(b"different model version")
    with pytest.raises(vector.EmbeddingRejected, match="embedding_model_fingerprint_mismatch"):
        vector.index("rig-test-alpha", "fixture-two", "second", access_context=access)

    assert [call for call in client.calls if call[1] == "upsert"] == upserts_before


@pytest.mark.integration
def test_http_health_uses_configured_endpoint_and_real_chroma_client(tmp_path, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            responses = {
                "/api/v2/auth/identity": {"user_id": "test-user"},
                "/api/v2/tenants/default_tenant": {"name": "default_tenant"},
                "/api/v2/tenants/default_tenant/databases/default_database": {
                    "id": "test-database", "name": "default_database", "tenant": "default_tenant"
                },
                "/api/v2/heartbeat": {"nanosecond heartbeat": 123456789},
            }
            payload = responses.get(self.path)
            self.send_response(200 if payload is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload or {"error": "not found"}).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _config_root(tmp_path, monkeypatch, {"mode": "http", "host": "127.0.0.1", "port": port})
    try:
        result = vector.health()
        assert result["status"] == "reachable"
        assert result["mode"] == "http"
        assert result["host"] == "127.0.0.1"
        assert result["port"] == port
        assert result["client_version"]
        assert result["heartbeat"] == 123456789
        assert result["endpoint_evidence"] == {"endpoint": f"http://127.0.0.1:{port}", "status": "reachable"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_refused_http_endpoint_reports_degraded(tmp_path, monkeypatch):
    port = _free_loopback_port()
    _config_root(tmp_path, monkeypatch, {"mode": "http", "host": "127.0.0.1", "port": port})
    result = vector.health()
    assert result["status"] == "degraded"
    assert result["endpoint_evidence"] == {"endpoint": f"http://127.0.0.1:{port}", "status": "refused"}
    assert result["reason_code"] == "endpoint_refused"


def test_missing_chroma_client_reports_unavailable(tmp_path, monkeypatch):
    _config_root(tmp_path, monkeypatch, {"mode": "http", "host": "127.0.0.1", "port": 8000})

    def missing_client():
        raise ModuleNotFoundError("chromadb")

    monkeypatch.setattr(vector, "_load_chromadb", missing_client)
    result = vector.health()
    assert result["status"] == "unavailable"
    assert result["reason_code"] == "chromadb_client_unavailable"
    assert result["endpoint_evidence"] == {"endpoint": "http://127.0.0.1:8000", "status": "not_checked"}


@pytest.mark.integration
def test_embedded_mode_fails_closed_when_only_http_client_is_installed(tmp_path, monkeypatch):
    root = _config_root(tmp_path, monkeypatch, {"mode": "embedded", "path": "runtime/vector/test-store"})
    result = vector.health()
    assert result["status"] == "unavailable"
    assert result["reason_code"] == "chromadb_embedded_client_unavailable"
    assert not (root / "runtime/vector/test-store").exists()
