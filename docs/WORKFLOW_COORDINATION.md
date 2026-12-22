# Wave 4 — shared workflow coordination and permission lifecycle

This extends the existing workflow runner, execution state, runtime and grant
store. No new engines, agent privileges, provider requests or active skills are
introduced. David remains the delivery/selection owner; Adam remains intake.
Native engineering-story/continuation adapters retain their existing task
authority, per-session serialization, remote claim and Git gates.

## Execution and coordination

- The existing `runtime-<sha256(key)>.lock` is now used by direct registered
  workflows as well as the host runtime. A second writer is rejected before
  dispatch even if it uses another store object for the same DB. Cooperative
  pause, cancel and read-only status remain available.
- The existing execution SQLite DB now tracks `workflow_admissions` in a
  transaction. With no explicit reviewed policy, declarative workflow
  admission is exclusive **within that shared DB**. The trusted host may
  provide `WorkflowAdmission(canonical_workspace_root, max_parallel)`,
  1–8; roots must be disjoint (including ancestor/descendant), and the
  lowest participating finite limit governs admission. This is an admission
  primitive, not a scheduler; steps remain ordered and sequential.
- The host must first verify that all actual effect scopes are limited to the
  reviewed workspace and use existing granular effect-time permission checks.
  The policy is not accepted from request/agent/workflow JSON. It grants no
  permissions. Sessions requiring shared resources should use exclusive mode.
  Registered child skills inherit the parent's slot and take their own exact
  writer; independently invoked skills obtain their own slot.
- Process death releases the OS lock, not the durable reservation. Re-adopt
  only the exact key, request fingerprint and scope under that lock. Recovery
  uses pinned workflow/registry identities and the persisted step's existing
  classification; never replay an ambiguous non-idempotent effect. A normally
  returned result releases the slot; an exceptional interruption retains it.
  Never delete state/lock files to bypass recovery. Incompatible/stale identity
  requires reviewed operator reconciliation, not a timed takeover. Commission
  stale-reservation reporting/repair and cross-machine admission coordination
  against actual Git claim/effect scopes before wider deployment.
- `equals` and `not_equals` are finite typed JSON comparisons (no evaluation
  of expressions); use a declared dependency and mapped output. Explicit skip
  skips dependent branches transitively and is retained on resume. Default
  predicate false blocks. Existing `no_work` handling remains separate.
- Default failure policy remains fail fast. A reviewed
  `failure_policy: continue_independent` only continues after a registered
  deterministic tool with declared empty effects fails. It persists the
  failure and skips dependent branches; independent work can finish, but
  the workflow remains blocked with a prerequisite repair/refinement route.
  There is no automatic retry of a persisted failed branch, approval bypass,
  self-generated escalation, or continuation after ambiguous effects.
- Common skills require explicit `agent_id` in a workflow step. The exact
  active canonical role/skill and manifest bytes are pinned; the trusted
  permission callback must be for that role if it carries a host principal.
  The existing callback is reused, not replaced by a child-generated grant.
  Cross-role host dispatch must use the reviewed per-role permission adapter;
  a single operator callback is not a license to impersonate all agents.
  Historical direct skill executions without the new owner/manifest metadata
  cannot silently replay under the new identity. Preserve and reconcile them.

## Permission lifecycle

Existing provisioning, scope matching, independent approval and effect-time
checks remain authoritative. Ordinary session release remains temporary and
resumable under the same still-valid approved envelope. Renewal is a newly
reviewed exact envelope (e.g. later expiry) with a fresh exact approval;
no implicit renewal, scope widening, or changed approval behind an immutable
receipt.

Permanent revocation is a trusted operator-host operation, not a dispatched
agent tool. Use the existing approval store to record an independent
`permission_grant` decision for principal `operator_runtime`, action
`filesystem.write`, exact resource
`{"resource":"runtime_grant_revocation","envelope_digest":<digest>,"path":<runtime_inventory>}`,
fingerprint equal to the original envelope digest, same source/target
fingerprints, and valid expiry. Then call
`engine.grants.revoke_operating_envelope(digest, approval_ref=..., approval_store=...)`.
It writes immutable revocation evidence first, removes only exact allows,
keeps original denies until expiry (so revocation does not widen other
authority), and refuses reinstallation of the revoked digest. Grant matching
checks the marker at use even for a cached or restored inventory. No new
runtime grants are installed. Previously committed effects are not undone.

## Intended availability (post-Wave-6 commissioning)

| Role | Shared use in its existing flow |
|---|---|
| Adam / Mary / Aharon | Bounded intake, requirements and architecture branches; read-only scopes first |
| David | Reviewed workspace admission, dependency routing, recovery, exact claim lifecycle |
| Idris / Noah | Isolated worktree/test scopes; no ambiguous write replay |
| Solomon / Moshe | Independent gates remain fail closed; no promotion from a skipped/failed gate |
| Khwarizmi | Scoped deterministic retrieval and independent read-only branches |

All nine roles use the same mechanism when active; no role or skill status
changes are implied. Live parallel orchestration, host admission provisioning,
cross-machine contention and stale-claim reconciliation E2E, role-specific
grant commissioning, native task acceptance and Windows testing remain
tracked in RIG-0005.26 and their existing canonical stories. Wave 6 covers
platform compatibility; this implementation presently uses existing POSIX
file locking, not a claim of Windows support.
