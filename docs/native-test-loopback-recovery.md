# Native task-scoped integration testing and recovery

The controller's default candidate sandbox remains network-denied. The initial
trusted test-network profile is only RIG-0007.9, with exactly
`tests/test_foundation.py` and IPv4 TCP **bind** on ports 9000–9100 and
9300–9301. It is a separately reviewed `network.local` permission included
in the signed registered-operation envelope, checked at dispatch and launch.
Seatbelt cannot restrict a bind to 127.0.0.1: local/wildcard reservation on
the same approved ports is expressly disclosed in the version 2 scope.
No listening, accepting traffic, outbound connection, UDP or IPv6 bind,
provider authentication, or other task/test target is authorised.
This can temporarily reserve an approved port on every local interface;
it is not loopback-only isolation. Require explicit owner review of the
revised scope; the prior scope and approval are not interchangeable. Future network-dependent test suites need a
separately reviewed finite profile; candidate code cannot supply one.

Before merging, run the real sandbox test on macOS:
```sh
.venv/bin/python -m unittest discover -s tests -p test_test_network.py -v
```
Both tests must pass, with no skip. A failure means stop, not relax isolation.
The offline Git fixture exercises the exact repeated recovery protocol:
```sh
.venv/bin/python -m unittest discover -s tests -p 'test_retained_proposal*.py' -v
.venv/bin/python -m unittest discover -s tests -p test_retained_continuation.py -v
```

## Reusing a failed adopted proposal

The new controller cannot replay a historical non-idempotent testing step or
change its failed receipt into a pass. The previous session must expire and
be quiescent. The operator audits the original retired, known-overrun proposal
plus the failed zero-provider successor using `--retry-session`:

```sh
.venv/bin/python -m engine.retained_proposal_recovery audit ORIGINAL_SESSION --retry-session FAILED_SESSION
```

The audit proves the original edit contract, immutable provider accounting,
zero-provider successor accounting, claim ancestry, exact candidate postimages,
failed testing receipt and the specific four-denial JUnit signature. Any other
failure or change blocks recovery. Use the new review digest to prepare in a
fresh source worktree at current main and a fresh candidate parent; pass the
same `--retry-session FAILED_SESSION` for both prepare and handover. The usual
exact goal approval is still required. Transfer the claim once via compare and
swap; archive the previous candidate with its unchanged failed evidence.
The replacement plan carries zero provider calls/tokens/cost and no provider
approvals. Run its new session via the ordinary operator runner. Quality,
merge, acceptance and release gates remain independent. No database edits,
provider retry, or failure suppression are involved.
