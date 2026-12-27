# Bounded Solomon-led native goal (initial commissioning)

This controller adds an opt-in, one-story autonomous quality lane, not a
replacement for the canonical backlog or native engineering workflow. It is
not a live acceptance claim. The existing owner-run workflow remains available.
The first lane permits only explicit existing routine test, reporting/metrics,
documentation and CSS paths; control-plane, authentication, schema, permission,
provider, release and security-sensitive changes continue to require the
existing independent human path. No directory/wildcard grants are added.

## Operator workflow

1. Run the local regression and commit the controller patch on clean local
   main. Prepare an eligible, finite native story using the normal
   `engine.operational_commission prepare` command and an isolated source
   worktree. The current commissioning accepts one story, up to 172800 seconds.
   The owner must already have explicitly enabled the authorised Luna
   subscription CLI `interpret` capability in the private machine inventory.
   Dedicated private Codex authentication and native macOS isolation remain
   required.
2. Run `python -m engine.autonomous_goal preview "$PREVIEW" --owner "Your Name"`.
   Review the exact task, source, edit scope, budget, expiry and delegation.
   If the scope is outside the initial routine lane it is rejected before
   implementation. No work is automatically substituted.
3. Run `python -m engine.autonomous_goal start "$PREVIEW" --owner "Your Name"`.
   Read the full policy printed by the command; type APPROVE once.
   This records both the usual exact native goal and a separate owner-approved
   policy. The additional review budget is one subscription CLI invocation
   (16384 input tokens, 2048 output tokens, 120 seconds, no retry/paid fallback).
   It is **in addition** to the native coding budget.
   For noninteractive approval, use `approve --confirm <reviewed policy digest>`
   followed by `run <session-id>`. The native plan digest is not the delegated
   policy digest.
4. At Solomon's native preparation checkpoint, the controller constructs a
   single immutable review plan, derives only its five exact registered
   structured-call grants in memory from the owner record, retains explicit
   denials, and invokes the independent quality skill. Durable workflow and
   provider usage receipts must be complete, in budget and exact. Each required
   category must be supported by substantive evidence tied to the supplied
   diff or Noah test evidence. Findings and insufficiencies are blockers.
5. The controller records separately typed delegated quality, exact merge and
   postcheck acceptance decisions, never human decisions in the agent's name.
   Native registered quality, staging, Git merge, Noah postchecks, lifecycle
   and claim rules remain authoritative. Postcheck requires unchanged reviewed
   edited postimages. No direct promotion of local main or release is granted.
6. Resume an interruption with `python -m engine.autonomous_goal run <session-id>`.
   The unchanged review identity is never re-invoked once recorded; failed,
   unknown, overrun or changed review evidence blocks. To revoke future
   delegated authority, use `python -m engine.autonomous_goal revoke <session-id>
   --owner "Your Name"`. Revocation prevents new delegated effects and
   use of derived approvals; it does not erase records or retroactively
   cancel separately authorised native effects already in flight.

## Boundaries and remaining work

This initial capability intentionally does not auto-repair a rejected change,
auto-renew expired authority, approve security-critical implementation,
select replacement work, push local main, or promote a release. General
project-native development, full semantic validation of Mary and Solomon,
automatic rework authority and higher-risk independent review remain pending.
The setup does not claim a comprehensive security or architecture scan.
Regression tests use a synthetic provider; a real native macOS E2E run is
required before declaring this lane operational. Do not replay a completed or
retained story merely to demonstrate the lane. The baseline may have no
currently admissible routine-scope story; readiness remains authoritative.
