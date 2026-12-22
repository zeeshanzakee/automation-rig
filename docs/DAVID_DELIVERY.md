# David commissioning – RIG-0005.38

David owns planning and backlog orchestration. Mary owns requirements, Aharon
owns technical architecture, and Sarratum will own optional experience design.
David's existing self-build source planning and readiness CAS are now
registered active, using the existing exact scopes and native story gates.

Project planning enters through Adam's existing enhancement route, e.g.
```json
{"request_id":"demo-plan-1","workspace_id":"demo","intent":"enhancement",
 "constraints":{"delivery_request":{"mode":"plan","expected_revision":"<actual backlog SHA-256>"}}}
```
Preview the exact grants with existing CLI submit --preview, install only
separately authorised scoped grants, then submit without --preview. Use a
new request identity for a new operation. Modes: plan (dependency layers,
not promised dates or capacity), dependencies (graph/holds), progress
(recorded lifecycle counts, not independent evidence), decompose (approved
ADR id/revision), record (same ADR and current backlog preimage, exact
package_sha256 and approval_ref). All requests explicitly name one project.
No automatic dispatch. Existing/manual holds never disappear because the
graph changes. No competing plan file or scheduling engine.

Decompose matches existing approved architecture components to requirement
criteria; it refuses duplicate requirement coverage, external dependencies,
missing or ambiguous mapping. The output is a candidate package of proposed,
non-dispatchable stories. Scope and tests still require refinement.
For record, independently approve action delivery.create_items, principal
delivery, kind workflow_continuation, resource
{"resource":"project_backlog_addition", ...approval_choice(payload,package)},
fingerprint/target_fingerprint = canonical digest of that choice,
source_fingerprint = expected_revision. The approved record must be current,
independent and exact. Uses existing .rig/backlog.lock and backlog atomic
write; preimages and grants are rechecked. Appends only, stores approval
provenance, no ready transitions or fabricated evidence. On uncertain effects,
reconcile retained ledger and current revision, never retry blindly.

Project execution readiness and scheduling across disjoint workspaces
require separate native DoR, actual ownership claims and host admission;
do not infer authority from graph layers. Existing self-build orchestration
remains unchanged. Broader semantic story refinement, calendars/resource
capacity, visual design handoff, live concurrency commissioning, native
acceptance and operational UAT remain tracked. Windows portable checks
remain available; native effects still fail closed pending RIG-0005.31.
