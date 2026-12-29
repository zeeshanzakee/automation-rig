"""Exact task-bound TCP4 port reservation authority and actual macOS sandbox enforcement."""
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from engine.candidate_isolation import MacOSCandidateIsolation
from engine.test_network import bind_rules, profile, scope


class TestNetworkProfile(unittest.TestCase):
    def test_profile_is_finite_and_exact(self):
        ports = profile('RIG-0007.9', ['tests/test_foundation.py'])
        self.assertEqual(ports, tuple(range(9000, 9101)) + (9300, 9301))
        self.assertIsNone(profile('RIG-0003.3'))
        self.assertIsNone(scope('RIG-0003.3', '/candidate'))
        with self.assertRaises(ValueError):
            profile('RIG-0007.9', ['tests/test_foundation.py', 'tests/test_process.py'])
        rules = bind_rules(ports)
        self.assertEqual(rules[0], '(deny network*)')
        self.assertEqual(rules[1:-2], [f'(allow network-bind (local tcp4 "*:{p}"))' for p in ports])
        self.assertEqual(rules[-2:], ['(deny network-inbound)', '(deny network-outbound)'])
        approved = scope('RIG-0007.9', '/candidate')
        self.assertEqual(approved['profile'], 'local_tcp4_bind.v2')
        self.assertEqual(approved['host'], 'machine_local_or_wildcard')
        self.assertEqual(approved['protocol'], 'tcp4')
        self.assertEqual(bind_rules(()), ['(deny network*)'])
        for invalid in ((0,), (65536,), (True,), (9000, 9000), ['9000']):
            with self.assertRaises(ValueError):
                bind_rules(invalid)

    if sys.platform != "darwin":
        def test_non_mac_host_rejects_seatbelt_before_launch(self):
            here = Path.cwd()
            isolated = MacOSCandidateIsolation(here, here, (), local_tcp4_bind_ports=(9300,))
            with self.assertRaisesRegex(ValueError, "^candidate_isolation_unavailable$"):
                with isolated.prepare([sys.executable, "-V"], here, deadline_monotonic=time.monotonic()+10):
                    self.fail("Seatbelt must not run on an unsupported host")
    else:
        def test_actual_sandbox_allows_only_scoped_tcp4_port_reservation(self):
            with tempfile.TemporaryDirectory() as td, socket.socket() as server:
                top = Path(td).resolve()
                stable, candidate = top/'stable', top/'candidate'
                stable.mkdir(); candidate.mkdir()
                server.bind(('127.0.0.1', 0)); server.listen()
                listener_port = server.getsockname()[1]
                with socket.socket() as a, socket.socket() as b:
                    a.bind(('127.0.0.1', 0)); b.bind(('127.0.0.1', 0))
                    allowed, forbidden = a.getsockname()[1], b.getsockname()[1]
                code = f"""
import socket, errno
def denied(label, fn):
    try:
        fn()
    except OSError as exc:
        assert exc.errno in (errno.EPERM, errno.EACCES), (label, exc)
    else:
        raise AssertionError(label + ': unauthorised networking succeeded')
with socket.socket() as s:
    s.bind(('127.0.0.1', {allowed}))
    denied('loopback listen', lambda: s.listen(1))
with socket.socket() as s:
    denied('unapproved TCP4 port', lambda: s.bind(('127.0.0.1', {forbidden})))
with socket.socket() as s:
    # On Seatbelt wildcard reservation is possible; accepting traffic is not.
    s.bind(('0.0.0.0', {allowed}))
    denied('wildcard listen', lambda: s.listen(1))
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    denied('UDP bind on allowed port', lambda: s.bind(('127.0.0.1', {allowed})))
    denied('UDP send', lambda: s.sendto(b'probe', ('127.0.0.1', {listener_port})))
with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
    denied('IPv6 bind on allowed port', lambda: s.bind(('::1', {allowed})))
with socket.socket() as s:
    s.settimeout(2)
    denied('connect to permitted local TCP port', lambda: s.connect(('127.0.0.1', {listener_port})))
print('scoped_bind_verified')
"""
                isolated = MacOSCandidateIsolation(candidate, stable, (), local_tcp4_bind_ports=(allowed, listener_port))
                with isolated.prepare([sys.executable, '-I', '-c', code], candidate,
                                      deadline_monotonic=time.monotonic()+20) as (argv, env):
                    result = subprocess.run(argv, cwd=candidate, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('scoped_bind_verified', result.stdout)
