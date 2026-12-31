"""Host-side capability for confining a candidate process and its descendants."""

from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import json
import ipaddress
import math
import os
from pathlib import Path
import platform
import select
import socket
import socketserver
import stat
import tempfile
import threading
import time
from typing import Iterator, Protocol


CODEX_PROVIDER_DESTINATIONS = (("auth.openai.com", 443), ("chatgpt.com", 443))


class CandidateIsolation(Protocol):
    def prepare(
        self, command: list[str], cwd: Path, *, deadline_monotonic: float,
    ) -> AbstractContextManager[tuple[list[str], dict[str, str]]]:
        """Return the enforced argv and clean environment for this invocation."""
        ...


class ProviderConnectProxy:
    """Invocation-local TLS tunnel restricted to official Codex service hosts.

    The proxy runs in the trusted parent, outside the candidate's Seatbelt
    profile. It never terminates TLS or logs request headers or tunnel bytes.
    The child can reach only this ephemeral loopback listener; its profile
    denies every other network destination.
    """

    HOSTS = frozenset(host for host, _port in CODEX_PROVIDER_DESTINATIONS)
    PORT = 443
    MAX_HEADER_BYTES = 8192
    MAX_CONNECTIONS = 16

    def __init__(self, *, deadline_monotonic: float) -> None:
        # The trusted process runner supplies the same absolute monotonic
        # deadline that governs the child. A fresh CONNECT must never reset it.
        if (isinstance(deadline_monotonic, bool) or not isinstance(deadline_monotonic, (int, float))
                or not math.isfinite(deadline_monotonic) or deadline_monotonic <= time.monotonic()):
            raise ValueError("provider_deadline_invalid")
        self._deadline = deadline_monotonic
        self._stop = threading.Event()
        self._active: set[socket.socket] = set()
        self._lock = threading.Lock()
        owner = self

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = False
            daemon_threads = True
            request_queue_size = owner.MAX_CONNECTIONS

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                owner._handle(self.request)

        self._server = Server(("127.0.0.1", 0), Handler)
        self._server.timeout = 0.25
        self._thread: threading.Thread | None = None
        self._accepted = 0

    def __enter__(self) -> str:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._server.shutdown()
        with self._lock:
            active = tuple(self._active)
        for connection in active:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def _track(self, connection: socket.socket, add: bool) -> None:
        with self._lock:
            if add:
                self._active.add(connection)
            else:
                self._active.discard(connection)

    @classmethod
    def _authority(cls, request: bytes) -> str | None:
        try:
            lines = request.decode("ascii").split("\r\n")
        except UnicodeDecodeError:
            return None
        first = lines[0].split(" ")
        if len(first) != 3 or first[0] != "CONNECT" or first[2] != "HTTP/1.1":
            return None
        authority = first[1]
        if authority.count(":") != 1:
            return None
        host, port = authority.rsplit(":", 1)
        if host != host.lower() or host not in cls.HOSTS or port != str(cls.PORT):
            return None
        for line in lines[1:]:
            if not line:
                continue
            if line[:1] in {" ", "\t"} or ":" not in line:
                return None
            name, value = line.split(":", 1)
            if name.lower() == "transfer-encoding" or (
                    name.lower() == "content-length" and value.strip() not in {"", "0"}):
                return None
            if name.lower() == "host" and value.strip().lower() != authority:
                return None
        return host

    def _connect(self, host: str) -> socket.socket:
        try:
            results = socket.getaddrinfo(host, ProviderConnectProxy.PORT, type=socket.SOCK_STREAM)
        except OSError:
            raise OSError("provider_destination_unavailable") from None
        for family, kind, proto, _canon, address in results:
            upstream = None
            try:
                remaining = self._deadline - time.monotonic()
                if self._stop.is_set() or remaining <= 0:
                    break
                ip = ipaddress.ip_address(address[0])
                if not ip.is_global:
                    continue
                upstream = socket.socket(family, kind, proto)
                upstream.settimeout(min(5.0, remaining))
                upstream.connect(address)
                if self._stop.is_set() or time.monotonic() >= self._deadline:
                    raise OSError("provider_deadline_elapsed")
                return upstream
            except (OSError, ValueError):
                if upstream is not None:
                    upstream.close()
                continue
        raise OSError("provider_destination_unavailable")

    def _handle(self, client: socket.socket) -> None:
        self._track(client, True)
        upstream: socket.socket | None = None
        try:
            request = bytearray()
            while not request.endswith(b"\r\n\r\n") and len(request) <= self.MAX_HEADER_BYTES:
                remaining = self._deadline - time.monotonic()
                if self._stop.is_set() or remaining <= 0:
                    return
                client.settimeout(min(3.0, remaining))
                piece = client.recv(1)
                if not piece:
                    return
                request.extend(piece)
            if len(request) > self.MAX_HEADER_BYTES:
                client.sendall(b"HTTP/1.1 431 Request Header Fields Too Large\r\nConnection: close\r\n\r\n")
                return
            host = self._authority(bytes(request))
            with self._lock:
                if (host is not None and not self._stop.is_set()
                        and time.monotonic() < self._deadline and self._accepted < self.MAX_CONNECTIONS):
                    self._accepted += 1
                    accepted = True
                else:
                    accepted = False
            if not accepted:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            upstream = self._connect(host)
            self._track(upstream, True)
            remaining = self._deadline - time.monotonic()
            if self._stop.is_set() or remaining <= 0:
                return
            client.settimeout(remaining)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self._relay(client, upstream)
        except (OSError, ValueError):
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
        finally:
            for connection in (client, upstream):
                if connection is not None:
                    self._track(connection, False)
                    try:
                        connection.close()
                    except OSError:
                        pass

    def _relay(self, client: socket.socket, upstream: socket.socket) -> None:
        peers = {client: upstream, upstream: client}
        open_sockets = set(peers)
        while open_sockets and not self._stop.is_set():
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                return
            readable, _, _ = select.select(tuple(open_sockets), (), (), min(0.25, remaining))
            for source in readable:
                remaining = self._deadline - time.monotonic()
                if self._stop.is_set() or remaining <= 0:
                    return
                try:
                    source.settimeout(remaining)
                    data = source.recv(16384)
                except OSError:
                    data = b""
                target = peers[source]
                if not data:
                    open_sockets.discard(source)
                    try:
                        target.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                try:
                    remaining = self._deadline - time.monotonic()
                    if self._stop.is_set() or remaining <= 0:
                        return
                    target.settimeout(remaining)
                    target.sendall(data)
                except OSError:
                    open_sockets.clear()


def _private_auth_home(value: Path) -> Path:
    if not value.is_absolute() or value.is_symlink():
        raise ValueError("candidate_authentication_scope_invalid")
    try:
        resolved = value.resolve(strict=True)
        home_stat = resolved.stat()
        auth = resolved / "auth.json"
        auth_stat = auth.lstat()
    except (OSError, RuntimeError, ValueError):
        raise ValueError("candidate_authentication_unavailable") from None
    if (resolved != value or not resolved.is_dir() or home_stat.st_uid != os.geteuid()
            or home_stat.st_mode & 0o077 or auth.is_symlink()
            or not stat.S_ISREG(auth_stat.st_mode) or auth_stat.st_nlink != 1
            or auth_stat.st_uid != os.geteuid()
            or auth_stat.st_mode & 0o077):
        raise ValueError("candidate_authentication_scope_invalid")
    return resolved


def _operator_auth_roots(home: Path) -> tuple[Path, ...]:
    return tuple(home / relative for relative in (
        ".codex", ".ssh", ".aws", ".azure", ".kube", ".docker",
        ".config/gcloud", ".config/gh", "Library/Keychains",
        ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ))


def provider_auth_home_ready(value: str | Path | None) -> Path | None:
    """Return a private dedicated Codex home without reading credential bytes."""
    from engine.platform_support import native_effects_supported
    if not native_effects_supported():
        return None
    if not isinstance(value, (str, Path)) or not str(value):
        return None
    try:
        dedicated = _private_auth_home(Path(value).expanduser())
        configured = os.environ.get("CODEX_HOME")
        operator_home = Path(os.environ.get("HOME", str(Path.home()))).expanduser()
        operator_codex = Path(configured).expanduser() if configured else operator_home / ".codex"
        if operator_codex.exists():
            operator_codex = operator_codex.resolve(strict=True)
        else:
            operator_codex = operator_codex.absolute()
        protected_auth = (*_operator_auth_roots(operator_home), operator_codex)
        if any(dedicated == path or dedicated.is_relative_to(path) or path.is_relative_to(dedicated)
               for path in protected_auth):
            return None
        return dedicated
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _provider_path_permissions_safe(path: Path) -> bool:
    """Allow only the two operator-owned Homebrew admin directories."""
    import grp
    import stat

    info = path.stat()
    if not info.st_mode & 0o022:
        return True
    if (path not in {Path("/opt/homebrew/Cellar"), Path("/opt/homebrew/lib")}
            or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o002
            or info.st_uid != os.getuid()):
        return False
    try:
        return info.st_gid == grp.getgrnam("admin").gr_gid
    except KeyError:
        return False


def _provider_launcher(command: list[str], protected: set[Path], candidate: Path) -> list[str]:
    """Resolve the npm Codex Node interpreter without inheriting host PATH."""
    if not command or not Path(command[0]).is_absolute():
        return command
    executable = Path(command[0]).resolve(strict=True)
    with executable.open("rb") as stream:
        shebang = stream.readline(256).rstrip(b"\r\n")
    if shebang != b"#!/usr/bin/env node":
        return command
    # Explicit host configuration; never search candidate directories or PATH.
    from engine.machine_policy import NODE, ROOT, host_reference
    configured = host_reference(ROOT,NODE)
    if not configured or not Path(configured).is_absolute():
        raise ValueError("candidate_node_executable_unavailable")
    try:
        node = Path(configured).resolve(strict=True)
        if (not node.is_file() or not os.access(node, os.X_OK)
                or any(node.is_relative_to(root) or executable.is_relative_to(root)
                       for root in (*protected, candidate))
                or any(not _provider_path_permissions_safe(p) for p in (node, *node.parents, executable, *executable.parents))):
            raise ValueError("candidate_node_executable_invalid")
    except OSError:
        raise ValueError("candidate_node_executable_unavailable") from None
    return [str(node), str(executable), *command[1:]]


def check_protected_roots(stable, extra, *, candidate=None, authentication_home=None):
    """Pure location validation shared by preview, provider admission and sandbox."""
    home = Path(os.environ.get("HOME") or Path.home()).resolve(strict=True)
    protected = {Path(stable).resolve(), *(Path(p).resolve() for p in extra),
                 *(p.resolve() for p in _operator_auth_roots(home))}
    if os.environ.get("CODEX_HOME"):
        protected.add(Path(os.environ["CODEX_HOME"]).expanduser().resolve())
    def overlaps(a, b):
        return a.is_relative_to(b) or b.is_relative_to(a)
    auth = Path(authentication_home).resolve() if authentication_home else None
    if auth and any(overlaps(auth, p) for p in protected):
        raise ValueError("candidate_authentication_scope_invalid")
    if candidate is not None:
        path = Path(candidate).resolve()
        if (auth and overlaps(path, auth)) or any(overlaps(path, p) for p in protected):
            raise ValueError("candidate_isolation_scope_invalid")
    return protected


@dataclass(frozen=True)
class MacOSCandidateIsolation:
    """Stable-owned profile with a scratch root and exact candidate/auth paths."""

    candidate_root: Path
    stable_root: Path
    protected_roots: tuple[Path, ...]
    writable_outputs: tuple[Path, ...] = ()
    authentication_home: Path | None = None
    provider_egress: bool = False
    local_tcp4_bind_ports: tuple[int, ...] = ()

    @contextmanager
    def prepare(self, command: list[str], cwd: Path, *, deadline_monotonic: float) -> Iterator[tuple[list[str], dict[str, str]]]:
        launcher = Path("/usr/bin/sandbox-exec")
        if platform.system() != "Darwin" or not launcher.is_file() or launcher.is_symlink():
            raise ValueError("candidate_isolation_unavailable")
        candidate = self.candidate_root.resolve(strict=True)
        stable = self.stable_root.resolve(strict=True)
        authentication_home = _private_auth_home(self.authentication_home) if self.authentication_home else None
        protected = check_protected_roots(stable, self.protected_roots, candidate=candidate,
                                          authentication_home=authentication_home)
        from engine.test_network import bind_rules
        if self.local_tcp4_bind_ports and (self.provider_egress or self.authentication_home is not None):
            raise ValueError('test_network_provider_combination_denied')
        network_rules = bind_rules(self.local_tcp4_bind_ports)
        if self.provider_egress and authentication_home is None:
            raise ValueError("candidate_authentication_unavailable")
        if not cwd.resolve(strict=True).is_relative_to(candidate):
            raise ValueError("candidate_isolation_scope_invalid")

        if self.provider_egress:
            command = _provider_launcher(command, protected, candidate)

        outputs = []
        for path in self.writable_outputs:
            if (not path.is_absolute() or path.resolve() != path or path.exists()
                    or not path.parent.is_dir() or not path.is_relative_to(candidate)
                    or any(path.is_relative_to(root) for root in protected)
                    or ".git" in path.relative_to(candidate).parts):
                raise ValueError("candidate_output_scope_invalid")
            outputs.append(path)

        with tempfile.TemporaryDirectory(prefix="rig-candidate-") as directory:
            scratch = Path(directory).resolve(strict=True)
            if (scratch.is_relative_to(candidate)
                    or any(scratch.is_relative_to(path) for path in protected)):
                raise ValueError("candidate_scratch_scope_invalid")

            def predicate(kind: str, path: Path) -> str:
                return f"({kind} {json.dumps(str(path), ensure_ascii=False)})"

            # pytest opens the null device itself for output capture.
            allowed = " ".join([predicate("subpath", scratch), predicate("literal", Path("/dev/null")),
                                *(predicate("literal", p) for p in outputs),
                                *([predicate("subpath", authentication_home)] if authentication_home else [])])
            restrictions = [
                "(version 1)", "(allow default)",
                f"(deny file-write* (require-not (require-any {allowed})))",
            ]
            proxy = ProviderConnectProxy(deadline_monotonic=deadline_monotonic) if self.provider_egress else None
            proxy_context = proxy if proxy is not None else _NullContext()
            with proxy_context as proxy_url:
                if proxy_url:
                    restrictions.append(
                        f"(deny network* (require-not (require-all "
                        f"(remote ip \"localhost:{int(proxy_url.rsplit(':', 1)[1])}\"))))"
                    )
                else:
                    restrictions.extend(network_rules)
                # Protect host-owned trees even if a write allowance overlaps.
                restrictions.extend(
                    f"(deny file-write* {predicate('subpath', path)})"
                    for path in sorted(protected)
                )
                for path in sorted(protected - {stable}):
                    restrictions.append(f"(deny file-read-data {predicate('subpath', path)})")
                restrictions.extend([
                    f"(deny file-read-data {predicate('subpath', stable / 'rig-build/permissions')})",
                    f"(deny file-read-data {predicate('subpath', stable / 'rig-build/builds')})",
                ])
                env = {
                    "PATH": "/usr/bin:/bin",
                    "HOME": str(scratch), "TMPDIR": str(scratch),
                    "AUTOMATION_RIG_STATE_DIR": str(scratch / "state"),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
                if authentication_home is not None:
                    # Dedicated provider CODEX_HOME is intentionally separate
                    # from the operator's normal Codex session. The official
                    # CLI may refresh credentials in this private context.
                    env["CODEX_HOME"] = str(authentication_home)
                if proxy_url:
                    env.update({"HTTPS_PROXY": proxy_url, "HTTP_PROXY": proxy_url, "NO_PROXY": ""})
                yield [str(launcher), "-p", "\n".join(restrictions), *command], env


class _NullContext:
    def __enter__(self):
        return None

    def __exit__(self, *_exc: object) -> None:
        return None
