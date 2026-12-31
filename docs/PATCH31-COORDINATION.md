# Patch 31 | Coordination and engineering review

## Try the coordinator locally

Run from the candidate worktree with the Rig Python environment active.

    python -m engine.coordination --exercise
    python -m engine.coordination --project rig-build
    python -m pytest -q tests/test_coordination.py tests/test_benchmark_review.py tests/test_delivery_intelligence.py
    node --check monitoring/frontend/observatory.js
    node --test tests/canvas/*.test.mjs

The isolated exercise calls the registered quality agent's deterministic artefact comparison. Expect 'fixture_passed', one attempt and three checkpoints even though the start message is submitted twice. The temporary state disappears on exit. There are no provider calls, runtime grants, backlog updates or independent acceptance decisions.

The project query reads the shared outbox. An unused project returns 'unknown'. The exercise deliberately leaves no observations there. In Delivery Intelligence, open **Analytics → Coordination signals** and click a source event for its projected fields. Use its workflow and task values for an ordered local replay.

    python -m engine.coordination --project rig-build --workflow WORKFLOW_ID --task TASK_ID

| Signal | Operator action |
| --- | --- |
| uncertain | Keep the scope reserved. Match an independent execution or rollback receipt to the recorded effect. |
| exhausted | Ask David for a revised plan. Three attempts have been used. |
| denied | Check the principal, project, capability and current scope with the owner. |
| dependency | Check predecessor completion and the source project's read permission. |
| overlap | Identify the active reservation. Never steal it. |
| capacity | Check the approved ceiling and refresh host capacity. |
| expired | Obtain a fresh reservation for unstarted work. |
| waiting | Review the next pass in the same approved priority class. |

Signals reflect up to 200 source events per project. The view marks observations older than 24 hours as stale. Missing, malformed, future or inconsistent ledger data yields unknown. Replays reject incomplete histories and histories over 10,000 events. They never reissue commands. Only scoped metadata is displayed. The views have no mutation controls.

**Operations → Git & work readiness** counts unique unmerged index paths. Resolving the conflict still leaves a changed tree until committed. A clean commit requires separate verification evidence. This check makes no remote calls. **Analytics → Engineering measures** links the definition, source field, principle and exact canonical backlog digest through the measure ID. Empty denominators remain unknown.

## Host integration and safety

The coordinator is an opt-in host API. Installing the patch leaves production scheduling unchanged. The trusted application supplies the existing ExecutionStateStore plus independently approved David plan digest, current authorization, resource observation and receipt-verification callbacks. Never derive approval from a submitted digest alone. See exercise() for an isolated example. Do not reuse fixture callbacks for operational work.

| Contract | Required semantics |
| --- | --- |
| Plan | version coordination-v1, owner delivery, registered project, workflow, capacity 1–32, 1–256 tasks. The workflow is pinned to its original plan. |
| Task | id, actor, instance, active deterministic skill, input_sha256, priority P0–P3, dependencies, files_to_modify, resources, interfaces, worktree, references and compensation. Files and scope use the existing plan_waves validator. |
| Authority | authorize(request) must return exactly True for each approved action, including plan, claim, start, query, dependency, read, recover and reconcile as applicable. Match the complete pinned plan, owner, workflow, project, task, agent instance and resources. A start also requires a trusted principal-bound tool permission callback. |
| Observation | observe() returns integer epoch seconds in at and total available host slots in slots. Unknown capacity, zero, stale observations over 30 seconds or future observations cannot allocate work. |
| Exchange | exchange(request) expects version, kind, id, plan and body. The command body repeats version, plan and id and sets op to claim, start or reconcile. A start binds task and revision, with payload and tool permissions supplied separately. A query body contains only task. Unknown versions and authority fields fail closed. Results and exceptions carry version and correlation. Events cannot be submitted as commands. |
| Dependency | Cross-project references pin project, workflow, task, instance and sha256. The verifier must check approved completion against source evidence at claim and dispatch. No route writes to another backlog. |
| Handover | A trusted reader supplies a pre-redacted, preapproved UTF-8 excerpt up to 1,024 bytes. Exact reference, recipient, digest and permissions are checked, including after reading. Common credential markers are rejected. The marker check cannot identify every secret. Never supply raw private material. |
| Reconciliation | verify(request) must independently bind a unique receipt digest to the exact effect, task, plan and outcome, confirming the worker has stopped before a retry. Outcomes are completed, no_effect and compensated. Compensation requires the task's verified_rollback declaration and separately authorized rollback evidence. The coordinator records that result and never launches a rollback on its own. |

The host calls command() or exchange() with a new stable ID per action. Repeating an identical ID retrieves its recorded result. Query the latest checkpoint after a crash. A changed command with a reused ID is rejected. An old revision cannot start work. Host recover() and new commands reconcile expired reservations under separate permission. An expired unstarted claim returns to the queue. A failed, interrupted or expired running attempt retains its scope in uncertain until independently reconciled. Only a proven absence of effects permits a retry. Completed, compensated and exhausted are terminal.

Each pass chooses at most one task. Approved priority comes first, then longer persisted waits, then task ID. With N continuously eligible, equally prioritized tasks and no new contenders, a task waits at most N−1 successful allocations in that class. Capacity loss, blocked dependencies, higher-priority tasks and overlapping leases can extend the wait. Reservations last 120 seconds and registered execution has a 90-second limit. Shared SQLite transactions serialize claims and outbox updates. The host runs the registered executor outside the database lock. All workers must use the same authoritative state database. This is a local coordination boundary.

The version-one skill allowlist covers comparison, validation, coverage, dependency analysis and supplied metric aggregation. Testing, quality and release ownership stay with their existing agents. This interface neither delegates peer work nor approves a release. Coordination is deterministic. No AI route is enabled. Outbox publication and retention continue through the existing host mechanisms.

## Benchmark review

Run privately with two owner-supplied reports in one JSON array.

    python -m engine.benchmark_review < paired.json

Each report requires the following fields. Use distinct evidence digests for at least three and at most 5,000 unique cases per report.

| Field | Value |
| --- | --- |
| version, scoring, thresholds | engineering-samples-v1, median-rates-v1, no-regression-v1 |
| dataset, environment, provider | Versioned identifiers. Dataset and environment must match across reports. |
| revision, observed_at | Full lowercase 40-character Git SHA and integer UTC epoch seconds within 30 days, in chronological order. |
| samples | Same set of case IDs in both reports. Each row has case, evidence (SHA-256), latency_ms and tokens (nonnegative integers), failed, cost_unknown, recurrence and reused (booleans). |

The review compares median latency, total usage and rates for failures, missing cost attribution, recurring defects and knowledge reuse. Any worsening is reported. Proposals rank reliability first, followed by attribution, recurrence, latency, reuse and usage. Each references the report pair. Exit 0 means unchanged or improved, 1 indicates regression and 2 indicates incomparable evidence. Semantic review is separate. Reports are owner observations. The command validates structure and comparability and cannot attest their underlying provenance or grant authority.

## Traceability

| Backlog items | Evidence exercised | Remaining boundary |
| --- | --- | --- |
| RIG-0024.7–9 | Versioned messages, real registered dispatch, simultaneous reservations, expiry, crash recovery, ordered replay, bounded retries and receipt deduplication in tests/test_coordination.py | Independent host authorization, real external reconciliation and production adoption |
| RIG-0024.10–11 | Scoped references, revoked reads, secret markers, ranked outbox signals and project filtering | Independent review of approved handovers and real operating data |
| RIG-0024.1–3, .6 | Scorecard provenance, class-specific result reuse, static typed dependency checks and comparable samples in tests/test_benchmark_review.py | Trusted benchmark collection, human semantic review and broader workflow adoption |
| RIG-0022.1 | Real temporary merge conflict, resolution and clean commit in tests/test_delivery_intelligence.py | Separate verification and remote ownership evidence |
| RIG-0008.6 | Known zero and missing usage remain distinct in central and per-agent totals | The earlier provider incident stays unresolved. No new execution or inferred billing. |

All checks here are engineering evidence. Solomon's independent operational acceptance remains open.
