import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from engine.permissions import PermissionDecision
from engine.preflight import check_local_http_heartbeat, probe_loopback_port


def _allow(request):
    assert request["permission"] == "network.local"
    assert request["scope"]["resource"] == "local_socket"
    return PermissionDecision(True, "allowed")


class _SocketFailure:
    def __init__(self, error):
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def settimeout(self, timeout):
        self.timeout = timeout

    def bind(self, address):
        raise self.error

    def connect(self, address):
        raise self.error


@pytest.mark.parametrize(
    ("error_number", "expected_status", "expected_reason"),
    [
        (errno.EPERM, "blocked_environment", "socket_permission_denied"),
        (errno.EACCES, "blocked_environment", "socket_permission_denied"),
        (errno.EADDRINUSE, "occupied", "address_in_use"),
    ],
    ids=["EPERM", "EACCES", "EADDRINUSE"],
)
@pytest.mark.unit
def test_bind_errno_classification(tmp_path, monkeypatch, error_number, expected_status, expected_reason):
    monkeypatch.setattr("engine.preflight.socket.socket", lambda *args, **kwargs: _SocketFailure(OSError(error_number, "probe error")))

    result = probe_loopback_port("127.0.0.1", 43210, operation="bind", permission_check=_allow)

    assert (result.status, result.reason_code) == (expected_status, expected_reason)


@pytest.mark.unit
def test_connection_refused_is_failed(tmp_path, monkeypatch):
    monkeypatch.setattr("engine.preflight.socket.socket", lambda *args, **kwargs: _SocketFailure(ConnectionRefusedError(errno.ECONNREFUSED, "refused")))

    result = probe_loopback_port("127.0.0.1", 43210, operation="connect", permission_check=_allow)

    assert (result.status, result.reason_code) == ("failed", "connection_refused")


@pytest.mark.integration
def test_local_http_heartbeat_is_reachable_without_redirect_following():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/health"
    try:
        result = check_local_http_heartbeat(
            endpoint,
            allowed_endpoints=[endpoint],
            permission_check=_allow,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert (result.status, result.reason_code, result.http_status) == ("reachable", "heartbeat_reachable", 200)


@pytest.mark.integration
def test_redirect_is_failed_and_not_followed():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://203.0.113.10:8080/outside")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/health"
    try:
        result = check_local_http_heartbeat(endpoint, allowed_endpoints=[endpoint], permission_check=_allow)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert (result.status, result.reason_code, result.http_status) == ("failed", "redirect_not_followed", 302)


@pytest.mark.unit
def test_irrelevant_service_is_not_applicable_without_socket_or_permission(tmp_path, monkeypatch):
    monkeypatch.setattr("engine.preflight.socket.socket", lambda *args, **kwargs: pytest.fail("socket must not open"))

    result = probe_loopback_port(
        "127.0.0.1",
        43210,
        operation="bind",
        permission_check=None,
        applicable=False,
    )

    assert (result.status, result.reason_code) == ("not_applicable", "service_not_required")


@pytest.mark.unit
def test_missing_permission_and_external_endpoint_fail_closed(monkeypatch):
    monkeypatch.setattr("engine.preflight.socket.socket", lambda *args, **kwargs: pytest.fail("socket must not open"))
    denied = probe_loopback_port("127.0.0.1", 43210, operation="bind", permission_check=None)
    external = check_local_http_heartbeat(
        "http://example.com:80/health",
        allowed_endpoints=["http://example.com:80/health"],
        permission_check=_allow,
    )
    invalid_operation = probe_loopback_port("127.0.0.1", 43210, operation=[], permission_check=_allow)
    malformed_path = check_local_http_heartbeat(
        "http://127.0.0.1:8080/health\r\nHost:evil",
        allowed_endpoints=["http://127.0.0.1:8080/health\r\nHost:evil"],
        permission_check=_allow,
    )

    assert (denied.status, denied.reason_code) == ("blocked_environment", "permission_unavailable")
    assert (external.status, external.reason_code) == ("unknown", "invalid_endpoint")
    assert (invalid_operation.status, invalid_operation.reason_code) == ("unknown", "invalid_input")
    assert (malformed_path.status, malformed_path.reason_code) == ("unknown", "invalid_endpoint")


@pytest.mark.unit
def test_explicit_network_permission_deny_prevents_socket_access(monkeypatch):
    monkeypatch.setattr("engine.preflight.socket.socket", lambda *args, **kwargs: pytest.fail("socket must not open"))

    result = probe_loopback_port(
        "127.0.0.1",
        43210,
        operation="bind",
        permission_check=lambda _: PermissionDecision(False, "explicit_deny"),
    )

    assert (result.status, result.reason_code, result.detail) == (
        "blocked_environment",
        "permission_denied",
        "explicit_deny",
    )


@pytest.mark.unit
def test_endpoint_scope_denial_does_not_connect(monkeypatch):
    monkeypatch.setattr("engine.preflight.http.client.HTTPConnection", lambda *args, **kwargs: pytest.fail("connection must not be created"))
    endpoint = "http://127.0.0.1:8080/health"

    result = check_local_http_heartbeat(
        endpoint,
        allowed_endpoints=["http://127.0.0.1:8081/health"],
        permission_check=_allow,
    )

    assert (result.status, result.reason_code) == ("blocked_environment", "endpoint_scope_denied")
