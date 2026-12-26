# External DevOps successor — implementation increment (16 December 2026)

System-owner direction supersedes the requirement to reapprove ordinary edits. This patch is externally engineered against `1bbd41e4abf2d2d8a0e324e94a27ba7d0efdce4e`. RIG-0020.5 remains proposed; no historical evidence is rewritten and no production authority is implied.

## Opt-in compatibility

Fresh operating envelopes may specify:

- `controller_commit`: the clean **committed** successor controller Git SHA; also set `initial_baseline_sha` to the isolated source SHA. Child envelopes use the same controller and initial baseline. The existing `source_fingerprint`/`target_fingerprint` fields remain compatibility identifiers for approvals and historical contracts. Git mode replaces repeated whole-source SHA-256 checks at the native continuation and registered story boundaries with Git HEAD, diff, index and untracked-file checks. Native lifecycle-only backlog metadata can change in the authoritative integration worktree. Normal feature worktree edits are not checked against that clean baseline. Registered commit receipts continue to govern integrated lineage.
- `live_priority_ref`: an explicitly owner-controlled local branch ref, e.g. `refs/heads/main`. Run the controller from a **separate** clean checkout. The owner commits priority/group changes to `rig-build/backlog.json` on the canonical branch; David reads that committed revision at the next selection, without rebuilding the parent grant. No second backlog is created. Only priority/group of existing eligible IDs is projected; readiness, dependency, scope and session allowlist remain authoritative in the registered source. Missing/invalid ref falls back to source order with a visible warning. Pending items, not active steps, are reordered. Canonical ref advancement does not alter the running checkout. The owner ref must never be candidate-controlled.
- `execution_plan_mode: owner_managed`: existing protected plan descriptors may refer to private operator-owned files under the external `plans` directory (0600 file; directories not group/world writable). SHA-256 descriptor is retained for legacy schema compatibility and audit, but no longer blocks owner changes before selection. The selected plan is persisted at dispatch; edits do not alter an active story. Native engineering input/child envelope contracts, exact child approvals, allowed scope and limits are still checked. Invalid pending plans can be excluded without terminating unrelated selection when independent continuation is enabled. Do not place plans in a candidate worktree.
- `approval_mode: envelope`: one owner approval of the exact finite envelope instead of individual capability approvals. Capabilities remain explicitly enumerated, and each installed grant must match its recorded approved envelope receipt. The permission evaluator still checks exact selectors, active tool declarations, expiry, denies and approval at use. Child envelopes require their own explicit approval, and separate provider, independent quality, merge and release approvals are unchanged. A change to priorities or pending owner-managed plan data does not change the parent envelope. Changing the authority itself still requires an amended/new envelope. Legacy envelopes behave as before.

## Local owner interface

From a committed successor controller using its supported Python environment:

```
python -m engine.operator_session preview /absolute/protected/session.json
python -m engine.operator_session approve /absolute/protected/session.json --approval-ref OWNER-REF --approved-by OWNER --confirm-digest REVIEWED-DIGEST
python -m engine.operator_session run /absolute/protected/session.json --approval-ref OWNER-REF --source-root /absolute/isolated/source
python -m engine.operator_session status SESSION-ID
python -m engine.operator_session pause SESSION-ID
python -m engine.operator_session cancel SESSION-ID
python -m engine.operator_session resume /absolute/protected/session.json --approval-ref OWNER-REF --source-root /absolute/isolated/source
```

Approve only after inspecting the exact finite capability inventory. Preview/approve does not provision runtime grants. The wrapper uses the registered native coordinator, not a parallel execution engine. It releases the parent grants on ordinary return and exception. Native child grant cleanup is still subject to native recovery; a process kill/power loss may leave grants until expiry or explicit reconciliation. Do not mix direct native invocations with the wrapper. Status reads the owner-visible durable checkpoint even after parent grants are released. Pause/cancel use registered native controls and require the corresponding active grants. This is not a plan generator and does not manufacture missing independent/provider approvals. Existing owner authority can be used only within its recorded limits and expiry.

## Outstanding acceptance and limitations

- Real macOS registered authenticated Codex execution, provider budget reconciliation, full native regression, and independent engineering/security review are still required. No actual provider invocation is made by installation or these tests.
- The Git mode still validates an immutable running controller commit and integration lineage at registered effect boundaries; it does not hot-swap a running controller or automatically adopt arbitrary code commits. Controller upgrade/recovery across versions remains outstanding. Git checks are not a substitute for isolation, secret protection, code review or tested integration.
- Existing evidence fingerprints, actual provider approval binding, protected merge/quality gates and historical contracts remain. Approval records remain auditable; the routine per-tool approval duplication is eliminated only for opted-in envelopes.
- Owner priority changes to tasks outside a finite allowlist do not expand authority. New task ingestion, automatic plan generation, resource/authority amendment during a session, recovery after owner/agent process termination and concurrent integration reconciliation require further work. An excluded task may need a fresh session after its blocker is resolved.
- Prior Homebrew admin-group trust exception and new-file publication race/empty-directory handling still need independent security review. No claim of fixing these issues is made here.
- No protected branch merge, stable promotion, grant issuance or independent verdict is performed by installing the patch.

### Bounded independent quality rework (commissioning)

A live pre-quality pause is not a successful independent assessment. The
owner-side `engine.quality_rework prepare` command proves the original
registered implementation and Noah receipt, exact candidate bytes, current
quality preparation, released envelopes and settled subscription accounting.
It includes the reviewed rejection and original scoped diff in a fresh
controller-bound plan. The rejected candidate is not edited or staged.
Only tracked existing source files with unchanged scoped baseline blobs are
supported in this commissioning lane. The new plan permits one additional
subscription call, zero retries, and no paid API fallback.

`engine.quality_rework authorise` requires exact new goal digest confirmation.
It records a separate retirement receipt (no historical row rewrites), then
CAS-transfers the claim to a session-specific implementation branch; the
original claim commit is the new claim's direct parent. If the CAS fails, no
provider call is permitted. Re-running the same authorisation can complete a
previously interrupted transfer; a different successor is denied. The normal
operator session runs the registered lifecycle, including fresh tests, quality,
integration and whole-task acceptance. No prior passing test is treated as
evidence for corrected bytes. Independent endorsement and release remain
separate owner decisions. This is one corrective attempt, not general
unattended quality retry or in-place authority amendment.

Traceability: RIG-0007.35 / RIG-0020.5, observed RIG-0020.11 native reference
trial. Native Mac acceptance remains pending until an actual corrective
session completes; portable fixtures are not live-provider evidence.

A settled corrective overrun is recoverable through
`engine.rework_overrun_recovery prepare` and `authorise`. This exact lane
reuses retained proposal reconstruction and external-Git zero-provider
adoption. It proves the original independent rejection, provider settlement,
released grants, quiescence, old claim and exact retained pre/postimages; it
does not require the old clock to expire. Both historical candidate branches
remain unchanged, and the successor receives its own implementation and
integration branches. The owner reviews the recovered Git diff and confirms
the ordinary frozen zero-provider goal; fresh Noah and Solomon evidence is
required. General early retirement remains unavailable. The provider budget
calibration gap is still open under RIG-0007.35: local UTF-8 estimates do not
include measured CLI overhead and do not guarantee provider token limits.
