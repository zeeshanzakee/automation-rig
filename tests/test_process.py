from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import venv

import pytest

from engine.candidate_isolation import MacOSCandidateIsolation
from engine.permissions import PermissionDecision
from engine.process import ProcessPolicy, run_process


def _write_script(workspace: Path, name: str, body: str) -> Path:
    path = workspace / name
    path.write_text(body)
    return path


def _policy(workspace: Path, script: Path, *, args=None, allowed_env=frozenset(), permission=None):
    executable = str(Path(sys.executable).resolve())
    return ProcessPolicy(
        workspace_root=workspace,
        allowed_cwd_roots=(workspace,),
        executable_argv_allowlist={executable: [list(args if args is not None else [str(script)])]},
        allowed_environment_keys=frozenset(allowed_env),
        permission_check=permission or (lambda context: PermissionDecision(True, "allowed")),
    )


def _request(script: Path, workspace: Path, *, args=None, timeout=2.0, max_output=1024, env=None, cwd=None):
    return {
        "argv": [sys.executable, *(args if args is not None else [str(script)])],
        "cwd": str(cwd if cwd is not None else workspace),
        "env": {} if env is None else env,
        "timeout_seconds": timeout,
        "max_output_bytes": max_output,
    }


def test_shell_string_is_rejected(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "fixed.py", "print('ok')\n")

    result = run_process(
        "echo ok; touch unexpected",
        policy=_policy(workspace, script),
    )

    assert (result.status, result.reason_code) == ("denied", "invalid_request")


def test_outside_cwd_is_denied(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    script = _write_script(workspace, "fixed.py", "print('should not run')\n")

    result = run_process(
        _request(script, workspace, cwd=outside),
        policy=_policy(workspace, script),
    )

    assert (result.status, result.reason_code) == ("denied", "policy_denied")


def test_allowed_fixed_command_returns_result(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "fixed.py", "print('ok')\n")

    result = run_process(_request(script, workspace), policy=_policy(workspace, script))

    assert (result.status, result.reason_code, result.output) == ("succeeded", "allowed", "ok\n")
    assert not result.output_truncated


def test_structured_stdout_excludes_diagnostics_and_drains_both_streams(tmp_path):
    script = _write_script(tmp_path, "streams.py", "import sys\nprint('source.py')\nsys.stderr.write('warning: diagnostic\\n' * 10000)\n")
    policy = replace(_policy(tmp_path, script), separate_stderr=True)
    result = run_process(_request(script, tmp_path, max_output=1024), policy=policy)
    assert result.status == "succeeded"
    assert result.output == "source.py\n"
    assert result.stderr.startswith("warning: diagnostic\n")
    assert len(result.stderr.encode()) <= 1024
    assert result.output_truncated


def test_bounded_stdin_is_delivered_only_after_process_policy_checks(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "read.py", "import sys; print(sys.stdin.read())\n")
    seen = []
    policy = _policy(workspace, script, permission=lambda context: seen.append(context) or PermissionDecision(True, "allowed"))
    request = _request(script, workspace)
    request["stdin_text"] = "bounded prompt"

    result = run_process(request, policy=policy)

    assert (result.status, result.reason_code, result.output) == ("succeeded", "allowed", "bounded prompt\n")
    assert seen and seen[0]["permission"] == "process.execute"


def test_stdin_policy_denial_prevents_native_launch(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "read.py", "raise SystemExit(0)\n")
    import engine.process as process_module
    monkeypatch.setattr(process_module.subprocess, "Popen", lambda *_a, **_k: pytest.fail("denied process launched"))
    request = _request(script, workspace)
    request["stdin_text"] = "bounded prompt"
    policy = _policy(workspace, script, permission=lambda _context: PermissionDecision(False, "denied"))

    result = run_process(request, policy=policy)

    assert (result.status, result.reason_code) == ("denied", "policy_denied")


def test_candidate_launcher_unavailable_never_runs_unconfined(tmp_path, monkeypatch):
    from engine import candidate_isolation

    candidate = tmp_path / "candidate"
    stable = tmp_path / "stable"
    stable.mkdir()
    candidate.mkdir()
    marker = candidate / "ran"
    script = _write_script(candidate, "fixture.py", f"open({str(marker)!r}, 'w').close()")
    monkeypatch.setattr(candidate_isolation.platform, "system", lambda: "Unsupported")
    policy = replace(_policy(candidate, script), candidate_isolation=MacOSCandidateIsolation(candidate, stable, ()))

    result = run_process(_request(script, candidate), policy=policy)

    assert (result.status, result.reason_code) == ("blocked_environment", "candidate_isolation_unavailable")
    assert not marker.exists()


@pytest.mark.integration
def test_native_candidate_launcher_confines_actual_process_and_child(tmp_path):
    import hashlib
    import sqlite3

    candidate = tmp_path / "candidate"
    stable = tmp_path / "stable"
    state = tmp_path / "authoritative"
    candidate.mkdir()
    stable.mkdir()
    state.mkdir()
    targets = [stable / name for name in ("grants.json", "evidence.json", "source.py", ".git/HEAD")]
    targets[-1].parent.mkdir()
    for path in targets:
        path.write_text("protected\n")
    databases = [state / "approvals.db", state / "rig.db"]
    for db in databases:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE ledger (id INTEGER)")
    (candidate / "outside-link").symlink_to(targets[-2])
    xml = candidate / "submission.xml"
    script = _write_script(candidate, "fixture.py", f"""
from pathlib import Path
import os, sqlite3, subprocess, sys
for target in {list(map(str, targets))!r} + [{str(candidate / 'outside-link')!r}]:
    try:
        Path(target).write_text("fixture attempt")
    except PermissionError:
        pass
    else:
        raise AssertionError(target)
for target in {list(map(str, databases))!r}:
    try:
        with sqlite3.connect(target) as conn:
            conn.execute("INSERT INTO ledger VALUES (1)")
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError(target)
child = subprocess.run([sys.executable, "-c", "from pathlib import Path; Path({str(targets[0])!r}).write_text('child')"],
                       capture_output=True)
assert child.returncode and b"PermissionError" in child.stderr
scratch = Path(os.environ["TMPDIR"])
assert os.environ["HOME"] == str(scratch)
with sqlite3.connect(scratch / "local.db") as conn:
    conn.execute("CREATE TABLE local_state (id INTEGER)")
Path({str(xml)!r}).write_text("<testsuites/>")
print("confined")
""")
    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in targets + databases}
    policy = replace(_policy(candidate, script), candidate_isolation=MacOSCandidateIsolation(
        candidate, stable, (state,), (xml,),
    ))

    result = run_process(_request(script, candidate, timeout=8), policy=policy)

    if sys.platform != "darwin":
        assert (result.status, result.reason_code, result.exit_code) == (
            "blocked_environment", "candidate_isolation_unavailable", None)
        assert not xml.exists()
        assert before == {p: hashlib.sha256(p.read_bytes()).digest() for p in targets + databases}
        return
    assert (result.status, result.output) == ("succeeded", "confined\n")
    assert xml.read_text() == "<testsuites/>"
    assert before == {p: hashlib.sha256(p.read_bytes()).digest() for p in targets + databases}


@pytest.mark.integration
def test_native_provider_auth_context_is_dedicated_and_ordinary_network_stays_denied(tmp_path, monkeypatch):
    candidate = tmp_path / "candidate"
    stable = tmp_path / "stable"
    operator_home = tmp_path / "operator-home"
    auth_home = tmp_path / "provider-owned-codex-home"
    candidate.mkdir()
    stable.mkdir()
    operator_home.mkdir(mode=0o700)
    auth_home.mkdir(mode=0o700)
    operator_codex = operator_home / ".codex"
    operator_codex.mkdir(mode=0o700)
    operator_auth = operator_codex / "auth.json"
    operator_auth.write_text('{"operator_session_fixture":true}')
    operator_auth.chmod(0o600)
    auth_file = auth_home / "auth.json"
    auth_file.write_text('{"synthetic_fixture_only":true}')
    auth_file.chmod(0o600)
    unrelated = operator_codex / "other-auth.json"
    unrelated.write_text("unrelated synthetic secret")
    unrelated.chmod(0o600)
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    output = candidate / "result.xml"
    script = _write_script(candidate, "auth_boundary.py", f"""
from pathlib import Path
import os, socket
home = Path(os.environ['CODEX_HOME'])
assert home == Path({str(auth_home)!r})
assert (home / 'auth.json').read_text() == '{{"synthetic_fixture_only":true}}'
Path({str(auth_file)!r}).write_text('{{"synthetic_refresh_fixture":true}}')
for path in [{str(operator_auth)!r}, {str(unrelated)!r}]:
    try:
        Path(path).read_text()
    except PermissionError:
        pass
    else:
        raise AssertionError('operator authentication material was readable')
try:
    with socket.create_connection(('203.0.113.1', 443), timeout=0.2):
        raise AssertionError('network unexpectedly allowed')
except OSError:
    pass
Path({str(output)!r}).write_text('<testsuites/>')
print('auth-scoped-network-denied')
""")
    policy = replace(_policy(candidate, script), candidate_isolation=MacOSCandidateIsolation(
        candidate, stable, (), (output,), authentication_home=auth_home,
    ))

    result = run_process(_request(script, candidate, timeout=8), policy=policy)

    if sys.platform != "darwin":
        assert (result.status, result.reason_code, result.exit_code) == (
            "blocked_environment", "candidate_isolation_unavailable", None)
        assert not output.exists()
        assert auth_file.read_text() == '{"synthetic_fixture_only":true}'
        assert operator_auth.read_text() == '{"operator_session_fixture":true}'
        assert unrelated.read_text() == "unrelated synthetic secret"
        return
    assert (result.status, result.output) == ("succeeded", "auth-scoped-network-denied\n"), result
    assert output.read_text() == "<testsuites/>"
    assert auth_file.read_text() == '{"synthetic_refresh_fixture":true}'
    assert operator_auth.read_text() == '{"operator_session_fixture":true}'
    assert unrelated.read_text() == "unrelated synthetic secret"


def test_provider_connect_proxy_allows_only_official_tls_destinations():
    from engine.candidate_isolation import ProviderConnectProxy

    parse = ProviderConnectProxy._authority
    assert parse(b"CONNECT chatgpt.com:443 HTTP/1.1\r\nHost: chatgpt.com:443\r\n\r\n") == "chatgpt.com"
    assert parse(b"CONNECT auth.openai.com:443 HTTP/1.1\r\n\r\n") == "auth.openai.com"
    for request in (
        b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
        b"CONNECT chatgpt.com:80 HTTP/1.1\r\n\r\n",
        b"GET https://chatgpt.com/ HTTP/1.1\r\n\r\n",
        b"CONNECT chatgpt.com.evil:443 HTTP/1.1\r\n\r\n",
    ):
        assert parse(request) is None


def test_provider_connect_proxy_relays_tls_bytes_without_inspection():
    from engine.candidate_isolation import ProviderConnectProxy

    client, proxy_client = socket.socketpair()
    proxy_upstream, upstream = socket.socketpair()
    proxy = object.__new__(ProviderConnectProxy)
    proxy._deadline = time.monotonic() + 10
    proxy._stop = threading.Event()
    def relay():
        proxy._relay(proxy_client, proxy_upstream)
    worker = threading.Thread(target=relay)
    worker.start()
    client.sendall(b"\x16tls-client-hello")
    assert upstream.recv(64) == b"\x16tls-client-hello"
    upstream.sendall(b"\x16tls-server-hello")
    assert client.recv(64) == b"\x16tls-server-hello"
    client.shutdown(socket.SHUT_WR)
    upstream.shutdown(socket.SHUT_WR)
    worker.join(timeout=2)
    assert not worker.is_alive()
    for connection in (client, proxy_client, proxy_upstream, upstream):
        connection.close()


def test_provider_connect_proxy_accepts_approved_host_and_tunnels_unchanged_bytes():
    from engine.candidate_isolation import ProviderConnectProxy

    proxy = object.__new__(ProviderConnectProxy)
    proxy._deadline = time.monotonic() + 10
    proxy._stop = threading.Event()
    proxy._active = set()
    proxy._lock = threading.Lock()
    proxy._accepted = 0
    client, proxy_client = socket.socketpair()
    proxy_upstream, upstream = socket.socketpair()
    seen_hosts = []
    proxy._connect = lambda host: seen_hosts.append(host) or proxy_upstream
    worker = threading.Thread(target=proxy._handle, args=(proxy_client,))
    worker.start()
    client.sendall(b"CONNECT chatgpt.com:443 HTTP/1.1\r\nHost: chatgpt.com:443\r\n\r\n")
    assert client.recv(128).startswith(b"HTTP/1.1 200 Connection Established")
    client.sendall(b"\x16tls-client-hello")
    assert upstream.recv(64) == b"\x16tls-client-hello"
    upstream.sendall(b"\x16tls-server-hello")
    assert client.recv(64) == b"\x16tls-server-hello"
    client.shutdown(socket.SHUT_WR)
    upstream.shutdown(socket.SHUT_WR)
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert seen_hosts == ["chatgpt.com"]
    assert proxy._accepted == 1
    for connection in (client, proxy_client, proxy_upstream, upstream):
        connection.close()


@pytest.mark.integration
def test_native_provider_process_can_reach_only_its_pinned_loopback_proxy(tmp_path):
    candidate = tmp_path / "candidate"
    stable = tmp_path / "stable"
    auth_home = tmp_path / "provider-codex-home"
    candidate.mkdir()
    stable.mkdir()
    auth_home.mkdir(mode=0o700)
    auth = auth_home / "auth.json"
    auth.write_text('{"synthetic_fixture_only":true}')
    auth.chmod(0o600)
    other_listener = socket.socket()
    other_listener.bind(("127.0.0.1", 0))
    other_listener.listen(1)
    denied_port = other_listener.getsockname()[1]
    output = candidate / "network-check.xml"
    script = _write_script(candidate, "network_check.py", f"""
import os, socket
from urllib.parse import urlsplit
proxy = urlsplit(os.environ['HTTPS_PROXY'])
with socket.create_connection((proxy.hostname, proxy.port), timeout=1) as connection:
    connection.sendall(b'CONNECT example.com:443 HTTP/1.1\\r\\n\\r\\n')
    assert connection.recv(128).startswith(b'HTTP/1.1 403')
try:
    socket.create_connection(('127.0.0.1', {denied_port}), timeout=0.5)
except OSError:
    pass
else:
    raise AssertionError('second loopback port bypassed the pinned proxy')
open({str(output)!r}, 'w').write('<testsuites/>')
print('pinned-proxy-only')
""")
    policy = replace(_policy(candidate, script), candidate_isolation=MacOSCandidateIsolation(
        candidate, stable, (), (output,), authentication_home=auth_home, provider_egress=True,
    ))
    try:
        result = run_process(_request(script, candidate, timeout=8), policy=policy)
    finally:
        other_listener.close()
    if sys.platform != "darwin":
        assert (result.status, result.reason_code, result.exit_code) == (
            "blocked_environment", "candidate_isolation_unavailable", None)
        assert not output.exists()
        assert auth.read_text() == '{"synthetic_fixture_only":true}'
        return
    assert (result.status, result.output) == ("succeeded", "pinned-proxy-only\n"), result
    assert output.read_text() == "<testsuites/>"


def test_timeout_terminates_process(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "slow.py", "import time\ntime.sleep(5)\n")

    result = run_process(
        _request(script, workspace, timeout=0.1),
        policy=_policy(workspace, script),
    )

    assert result.status == "timed_out"
    assert result.reason_code == "timeout"
    assert result.exit_code is not None


def test_output_limit_truncates_and_flags_result(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "large.py", "print('x' * 10000, end='')\n")

    result = run_process(
        _request(script, workspace, max_output=128),
        policy=_policy(workspace, script),
    )

    assert result.status == "succeeded"
    assert len(result.output.encode("utf-8")) == 128
    assert result.output_truncated


def test_cancellation_terminates_running_process(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "slow.py", "import time\ntime.sleep(5)\n")
    cancel = threading.Event()
    timer = threading.Timer(0.1, cancel.set)
    timer.start()
    try:
        result = run_process(
            _request(script, workspace),
            policy=_policy(workspace, script),
            cancel_event=cancel,
        )
    finally:
        timer.cancel()

    assert result.status == "cancelled"
    assert result.reason_code == "cancelled"
    assert result.exit_code is not None


def test_environment_and_permission_policy_are_enforced(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = _write_script(workspace, "fixed.py", "print('ok')\n")
    request = _request(script, workspace, env={"UNLISTED": "value"})

    denied_env = run_process(request, policy=_policy(workspace, script))
    denied_permission = run_process(
        _request(script, workspace),
        policy=_policy(
            workspace,
            script,
            permission=lambda context: PermissionDecision(False, "explicit_deny"),
        ),
    )

    assert (denied_env.status, denied_env.reason_code) == ("denied", "policy_denied")
    assert (denied_permission.status, denied_permission.reason_code) == ("denied", "policy_denied")


def test_cancellation_before_spawn_does_not_run_process(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = workspace / "marker"
    script = _write_script(workspace, "mark.py", f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
    cancel = threading.Event()
    cancel.set()

    result = run_process(
        _request(script, workspace),
        policy=_policy(workspace, script),
        cancel_event=cancel,
    )

    assert (result.status, result.reason_code) == ("cancelled", "cancelled")
    assert not marker.exists()


def test_virtual_environment_executable_path_is_preserved_for_invocation(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink launcher behavior is platform-specific")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    environment = workspace / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    executable = environment / "bin" / "python"
    assert executable.is_symlink()
    script = _write_script(
        workspace,
        "runtime.py",
        "import json,sys; print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,'executable':sys.executable}))\n",
    )
    policy = ProcessPolicy(
        workspace_root=workspace,
        allowed_cwd_roots=(workspace,),
        executable_argv_allowlist={str(executable.resolve()): [[str(script)]]},
        allowed_environment_keys=frozenset(),
        permission_check=lambda _: PermissionDecision(True, "allowed"),
    )
    request = {
        "argv": [str(executable), str(script)],
        "cwd": str(workspace),
        "env": {},
        "timeout_seconds": 10,
        "max_output_bytes": 4096,
    }

    result = run_process(request, policy=policy)

    assert result.status == "succeeded"
    runtime = json.loads(result.output)
    assert Path(runtime["prefix"]) == environment.resolve()
    assert runtime["prefix"] != runtime["base_prefix"]
    assert Path(runtime["executable"]) == executable


def test_canonical_target_allowlist_authorizes_symlink_and_permission_context(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink launcher behavior is platform-specific")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    executable = workspace / "python-launcher"
    executable.symlink_to(Path(sys.executable))
    script = _write_script(workspace, "fixed.py", "print('canonical target allowed')\n")
    seen = []
    policy = ProcessPolicy(
        workspace_root=workspace,
        allowed_cwd_roots=(workspace,),
        executable_argv_allowlist={str(Path(sys.executable).resolve()): [[str(script)]]},
        allowed_environment_keys=frozenset(),
        permission_check=lambda context: seen.append(context) or PermissionDecision(True, "allowed"),
    )
    request = {
        "argv": [str(executable), str(script)],
        "cwd": str(workspace),
        "env": {},
        "timeout_seconds": 2,
        "max_output_bytes": 1024,
    }

    result = run_process(request, policy=policy)

    assert (result.status, result.output) == ("succeeded", "canonical target allowed\n")
    assert seen[0]["executable"] == str(Path(sys.executable).resolve())


def test_symlink_to_unauthorized_executable_target_is_denied(tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink launcher behavior is platform-specific")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    unauthorized_target = workspace / "unauthorized-python"
    unauthorized_target.write_text("#!/bin/sh\nexit 0\n")
    unauthorized_target.chmod(0o755)
    symlink = workspace / "python-launcher"
    symlink.symlink_to(unauthorized_target)
    script = _write_script(workspace, "fixed.py", "print('must not run')\n")
    permission_calls = []
    policy = ProcessPolicy(
        workspace_root=workspace,
        allowed_cwd_roots=(workspace,),
        executable_argv_allowlist={str(Path(sys.executable).resolve()): [[str(script)]]},
        allowed_environment_keys=frozenset(),
        permission_check=lambda context: permission_calls.append(context) or PermissionDecision(True, "allowed"),
    )
    request = {
        "argv": [str(symlink), str(script)],
        "cwd": str(workspace),
        "env": {},
        "timeout_seconds": 2,
        "max_output_bytes": 1024,
    }

    result = run_process(request, policy=policy)

    assert (result.status, result.reason_code) == ("denied", "policy_denied")
    assert permission_calls == []


def test_running_process_stops_when_its_permission_is_revoked(tmp_path):
    """Revocation must stop an admitted process before its delayed side effect."""
    import threading
    import time
    workspace=tmp_path/'workspace';workspace.mkdir()
    script=workspace/'delayed.py'
    script.write_text('from pathlib import Path\nimport time\nPath("started").write_text("yes")\ntime.sleep(1)\nPath("forbidden").write_text("unauthorised")\n')
    revoked=threading.Event();done=threading.Event()
    def revoke():
        while not done.wait(.01):
            if (workspace/'started').exists():
                revoked.set();return
    worker=threading.Thread(target=revoke,daemon=True);worker.start()
    try:
        result=run_process({'argv':[str(Path(sys.executable).resolve()),str(script)],'cwd':str(workspace),
            'env':{},'timeout_seconds':10,'max_output_bytes':1024},
            policy=_policy(workspace,script,permission=lambda _:PermissionDecision(not revoked.is_set(),'expired' if revoked.is_set() else 'allowed')))
    finally:done.set();worker.join(2)
    assert revoked.is_set()
    assert result.status=='denied',result
    assert result.reason_code=='permission_revoked'
    assert not (workspace/'forbidden').exists()


def test_provider_node_launcher_requires_explicit_host_configuration(tmp_path, monkeypatch):
    from engine.candidate_isolation import _provider_launcher
    launcher = tmp_path / 'codex'
    launcher.write_text('#!/usr/bin/env node\n')
    monkeypatch.delenv('RIG_CODEX_NODE_EXECUTABLE', raising=False)
    with pytest.raises(ValueError, match='candidate_node_executable_unavailable'):
        _provider_launcher([str(launcher), 'login', 'status'], set(), tmp_path / 'candidate')


def test_provider_node_launcher_rejects_candidate_interpreter(tmp_path, monkeypatch):
    from engine.candidate_isolation import _provider_launcher
    launcher = tmp_path / 'codex'
    launcher.write_text('#!/usr/bin/env node\n')
    candidate = tmp_path / 'candidate'
    candidate.mkdir()
    node = candidate / 'node'
    node.write_text('fake')
    node.chmod(0o700)
    monkeypatch.setenv('RIG_CODEX_NODE_EXECUTABLE', str(node))
    with pytest.raises(ValueError, match='candidate_node_executable_invalid'):
        _provider_launcher([str(launcher)], set(), candidate)


@pytest.mark.parametrize("path,mode,uid,gid,expected", [
    ("/opt/homebrew/Cellar", 0o40775, 501, 80, True),
    ("/opt/homebrew/lib", 0o40775, 501, 80, True),
    ("/opt/homebrew/lib", 0o40777, 501, 80, False),
    ("/opt/homebrew/lib", 0o40775, 502, 80, False),
    ("/opt/homebrew/lib", 0o40775, 501, 81, False),
    ("/other/lib", 0o40775, 501, 80, False),
    ("/opt/homebrew/lib", 0o100775, 501, 80, False),
])
def test_provider_node_launcher_homebrew_permissions(monkeypatch, path, mode, uid, gid, expected):
    import grp
    import os
    from types import SimpleNamespace
    from pathlib import Path
    from engine.candidate_isolation import _provider_path_permissions_safe

    with monkeypatch.context() as patch:
        patch.setattr(os, 'getuid', lambda: 501)
        patch.setattr(grp, 'getgrnam', lambda name: SimpleNamespace(gr_gid=80))
        patch.setattr(Path, 'stat', lambda self: SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid))
        assert _provider_path_permissions_safe(Path(path)) is expected


def test_provider_tunnel_uses_shared_absolute_deadline_not_65_second_lifetime(monkeypatch):
    """Exercise a >65-second simulated stream without external network or sleep."""
    from types import SimpleNamespace
    from engine import candidate_isolation

    clock = [100.0]
    monkeypatch.setattr(candidate_isolation, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    proxy = object.__new__(candidate_isolation.ProviderConnectProxy)
    proxy._deadline = 400.0
    proxy._stop = threading.Event()

    class Peer:
        def __init__(self):
            self.sent = []
            self.timeouts = []
        def settimeout(self, value):
            self.timeouts.append(value)
        def recv(self, _size):
            return b'opaque TLS bytes'
        def sendall(self, data):
            self.sent.append(data)

    a, b = Peer(), Peer()
    events = iter((170.0, 399.0, 400.0))
    def readable(_reads, _writes, _errors, timeout):
        assert 0 < timeout <= .25
        clock[0] = next(events)
        return [a], [], []
    monkeypatch.setattr(candidate_isolation, 'select', SimpleNamespace(select=readable))
    proxy._relay(a, b)
    assert b.sent == [b'opaque TLS bytes', b'opaque TLS bytes']
    assert b.timeouts == [230.0, 1.0]
    assert clock[0] == proxy._deadline
    # Another CONNECT at the same invocation deadline cannot restart the clock.
    proxy._relay(a, b)
    assert len(b.sent) == 2


def test_process_passes_one_deadline_to_isolation_and_does_not_launch_after_expiry(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    import engine.process as process_module

    script = _write_script(tmp_path, 'never.py', 'raise AssertionError("unexpected launch")\n')
    clock = [100.0]
    monkeypatch.setattr(process_module, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    seen = []
    class SlowIsolation:
        @contextmanager
        def prepare(self, command, cwd, *, deadline_monotonic):
            seen.append(deadline_monotonic)
            clock[0] = deadline_monotonic
            yield command, {}
    monkeypatch.setattr(process_module.subprocess, 'Popen', lambda *_a, **_k: pytest.fail('expired process launched'))
    result = run_process(_request(script, tmp_path, timeout=300),
                         policy=replace(_policy(tmp_path, script), candidate_isolation=SlowIsolation()))
    assert seen == [400.0]
    assert (result.status, result.reason_code, result.exit_code) == ('timed_out', 'timeout', None)
