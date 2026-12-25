"""Trusted, finite test-network profiles. No candidate-supplied addresses or ports."""
import json

# The initial profile permits finite IPv4 TCP port reservation only.
# Seatbelt cannot distinguish loopback from wildcard local addresses at bind.
# Listening, connecting, UDP and IPv6 binding remain denied.
_PROFILES = {
    'RIG-0007.9': (('tests/test_foundation.py',), tuple(range(9000, 9101)) + (9300, 9301)),
}


def profile(task_id, targets=None):
    value = _PROFILES.get(task_id)
    if value is None:
        return None
    expected, ports = value
    if targets is not None and tuple(sorted(targets)) != expected:
        raise ValueError('test_network_targets_changed')
    return ports


def scope(task_id, path, targets=None):
    ports = profile(task_id, targets)
    if ports is None:
        return None
    return {'resource': 'test_local_tcp4_bind', 'workspace_id': 'rig-build',
            'task_id': task_id, 'path': str(path), 'profile': 'local_tcp4_bind.v2',
            'host': 'machine_local_or_wildcard', 'protocol': 'tcp4', 'ports': json.dumps(list(ports), separators=(',', ':'))}


def bind_rules(ports):
    if (not isinstance(ports, tuple) or len(ports) > 128 or
            len(set(ports)) != len(ports) or any(type(p) is not int or not 1024 <= p <= 65535 for p in ports)):
        raise ValueError('test_network_ports_invalid')
    # A wildcard here explicitly describes the actual macOS bind semantics.
    # Only IPv4 TCP may bind; the explicit inbound/outbound denies also
    # forbid listen, accept, connect and data transfer.
    rules = ['(deny network*)']
    if ports:
        rules.extend(f'(allow network-bind (local tcp4 "*:{p}"))' for p in ports)
        rules.extend(['(deny network-inbound)', '(deny network-outbound)'])
    return rules
