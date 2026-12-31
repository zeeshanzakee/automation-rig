"""Compare approved local inventory across hosts without weakening JUnit checks."""
import hashlib
import json
from pathlib import Path
import sys

PREFIX = "tests/test_test_network.py::TestNetworkProfile::test_"
MAC = PREFIX + "actual_sandbox_allows_only_scoped_tcp4_port_reservation"
OTHER = PREFIX + "non_mac_host_rejects_seatbelt_before_launch"


def inventory(nodes, platform=None):
    from engine.ci_parallel import make_plan
    make_plan(nodes, 1)
    expected = MAC if (platform or sys.platform) == "darwin" else OTHER
    if set(nodes).intersection((MAC, OTHER)) != {expected} or any("\n" in n or "\r" in n for n in nodes):
        raise ValueError("wrong platform test")
    normalized = sorted(OTHER if n == MAC else n for n in nodes)
    return hashlib.sha256("\n".join(normalized).encode()).hexdigest()


if __name__ == "__main__":
    nodes = json.loads(Path(sys.argv[1]).read_bytes())
    actual = inventory(nodes)
    print("Test inventory", len(nodes), actual)
    if actual != sys.argv[2]:
        raise SystemExit("Unexpected test inventory. Preserve the collection and review differences.")
