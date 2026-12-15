# Implementation status and delivery baseline

This snapshot comes from the authoritative backlog and delivery catalogues. Stale evidence preserves the recorded verification history and does not satisfy current readiness. Snapshot date 2026-12-10.

## Overall backlog

| Scope | Current verified | Stale | Proposed | Ready | Active | Blocked | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| All backlog leaves | 0 | 90 | 61 | 1 | 5 | 1 | 158 |
| Implementation leaves | 0 | 88 | 54 | 1 | 5 | 1 | 149 |

## Milestones

| ID | Catalogue | Delivery | Current verified | Stale | Proposed | Ready | Active | Blocked | Total |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| MS-0.1 | planned | blocked | 0 | 45 | 14 | 0 | 0 | 0 | 59 |
| MS-0.1.1 | planned | blocked | 0 | 82 | 4 | 0 | 2 | 0 | 88 |
| MS-0.2 | planned | blocked | 0 | 86 | 18 | 1 | 2 | 0 | 107 |
| MS-0.3 | planned | blocked | 0 | 36 | 6 | 0 | 1 | 0 | 43 |
| MS-0.4 | planned | blocked | 0 | 49 | 8 | 0 | 0 | 0 | 57 |
| MS-0.5 | planned | blocked | 0 | 85 | 26 | 0 | 2 | 0 | 113 |
| MS-0.1-REG | planned | blocked | 0 | 14 | 0 | 0 | 0 | 0 | 14 |
| MS-0.1-EVID | planned | blocked | 0 | 18 | 0 | 0 | 0 | 0 | 18 |
| MS-0.1-PLAN | planned | blocked | 0 | 20 | 0 | 0 | 0 | 0 | 20 |
| MS-0.1.1-ADAM | planned | blocked | 0 | 41 | 0 | 0 | 0 | 0 | 41 |
| MS-0.1.1-GIT | planned | blocked | 0 | 43 | 1 | 0 | 0 | 0 | 44 |
| MS-0.1.1-SELF | planned | blocked | 0 | 88 | 5 | 0 | 2 | 0 | 95 |
| MS-0.6 | proposed | proposed | 0 | 84 | 16 | 1 | 2 | 0 | 103 |
| MS-0.7 | proposed | proposed | 0 | 82 | 11 | 0 | 2 | 0 | 95 |
| MS-0.8 | proposed | proposed | 0 | 82 | 8 | 0 | 2 | 0 | 92 |
| MS-0.9 | proposed | proposed | 0 | 85 | 27 | 0 | 2 | 0 | 114 |
| MS-1.0 | proposed | proposed | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| MS-0.1.1-ASSURE | planned | blocked | 0 | 0 | 5 | 0 | 3 | 1 | 9 |

Milestone and release counts include prerequisite leaves. Acceptance follows the canonical approval lifecycle.

## Releases

| ID | Current verified | Stale | Proposed | Ready | Active | Blocked | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| REL-0.1 | 0 | 45 | 14 | 0 | 0 | 0 | 59 |
| REL-0.1.1 | 0 | 88 | 10 | 0 | 5 | 1 | 104 |
| REL-0.2 | 0 | 86 | 18 | 1 | 2 | 0 | 107 |
| REL-0.3 | 0 | 36 | 6 | 0 | 1 | 0 | 43 |
| REL-0.4 | 0 | 49 | 8 | 0 | 0 | 0 | 57 |
| REL-0.5 | 0 | 85 | 26 | 0 | 2 | 0 | 113 |
| REL-0.6 | 0 | 84 | 16 | 1 | 2 | 0 | 103 |
| REL-0.7 | 0 | 82 | 11 | 0 | 2 | 0 | 95 |
| REL-0.8 | 0 | 82 | 8 | 0 | 2 | 0 | 92 |
| REL-0.9 | 0 | 85 | 27 | 0 | 2 | 0 | 114 |
| REL-1.0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

## Historical notes

The sections below preserve prior findings, historical runs, and decisions. They are retained as dated evidence and do not override the current status tables above.

## Findings and controls

- **Confirmed deferred defects:** 0. OBS-001 remains an unconfirmed suspected defect requiring reproduction and is linked to existing RIG-0001.18.
- **Technical debt:** RIG-0004.9 remains proposed for milestone acceptance lifecycle. It is the confirmed gap recorded by CR-030.
- **Control restoration:** CR-005, CR-009, CR-015, CR-016 and CR-017 remain future improvements linked to existing backlog leaves; none is a mandatory quality-gate exemption.
- **Maintenance:** OBS-002 (TestClient deprecation warning) → RIG-0007.9, proposed.
- **Environment constraints:** OBS-003 and OBS-004 remain environmental records, not product defects.
- **Historical reconciliation:** CR-001 through CR-030 are recorded in the authoritative backlog register. CR-022–028 remain unconfirmed candidates except CR-027 (not applicable); CR-029 is satisfied by existing work; CR-030 is the RIG-0004.9 lifecycle gap.
- **Unresolved permission mapping:** request.match_rules remains inactive under CR-006 because its manifest has no entrypoint and the permission-candidate file gives no unambiguous approved mapping.
- **Read-only SELF grants:** `david-self-backlog-read` (`backlog.read`) and `david-self-plan` (`delivery.plan`) are restricted to principal `delivery`, workflow `david.plan_self_development`, workspace `rig-build`, milestone `MS-0.1.1-SELF`, and expire 2027-01-08T23:59:59Z. No write, Git, network, AI, promotion or permission-administration grants were created.
- **Activated SELF components:** only David's `delivery.plan_self` skill and trusted `delivery.select_next_self` tool. Adam's existing intake and ADAM planning registrations remain separate.

## MS-0.1.1-ADAM operational acceptance

Operational acceptance evidence is recorded at `rig-build/builds/MS-0.1.1-ADAM/evidence/operational-acceptance.json`. The milestone dependency closure contains **41** tasks. The milestone catalog remains **planned** because it has no supported completion acceptance lifecycle; RIG-0004.9 tracks that missing capability. No release promotion was performed.

## Test evidence

- RIG-0001.10 focused evidence-contract tests: **14 passed**; task-specific JUnit XML and source fingerprint are recorded.
- Latest full regression: **507 passed, 0 failed**, including the current source and test traceability records. Unit marker run: **47 passed**; integration marker run: **40 passed**. All used local-only test boundaries; no provider or external API calls. One existing Starlette/httpx TestClient deprecation warning remains.
- Historical failed, stale-source and sandbox-blocked attempts remain preserved; no failed result was rewritten as a pass. Evidence is linked from `rig-build/builds/REGRESSION/evidence/current-regression-baseline-2026-12-09.json`.

## Next delivery readiness

The real SELF planner first selected RIG-0007.6 after its three dependencies revalidated against the shared baseline. After completing that item and reconciling RIG-0007.3, CR-015/CR-017 future restoration items were moved to MS-0.2 as approved by the 2026-12-09 operator instruction. The planner now returns `no_work` because the remaining SELF closure has no ready leaf with current dependencies. Planner side effects remained zero provider calls and zero source writes.

## Provider transport continuation — 2026-12-09

- RIG-0008.3 and RIG-0008.9 implementation is active; neither is verified or accepted. Direct OpenAI Responses API remains available as an inactive candidate; deterministic transport selection and a read-only Codex CLI structured patch adapter are mock-tested.
- Focused transport/gateway/dispatch/registry verification: 77 passed. Full regression: 467 passed, 7 failed (4 local socket/port environment failures; 3 planning/delivery readiness expectation failures outside the provider transport scope).
- CR-031 / RIG-0008.10 records the v0.3 hard CLI token enforcement restoration. No exemption, live invocation, production grant, activation or promotion was performed.
- Detailed evidence: `rig-build/builds/RIG-0008/evidence/provider-transport-candidate-2026-12-09.json`.

## SELF continuation — 2026-12-09

- Implemented RIG-0004.12's deterministic report schema and renderer. The four modes share one validated execution identity, use allowlisted fields, omit prompts, secrets, arbitrary checkpoints and raw idempotency keys, and expose absent metrics as null. Central AI usage remains separately recorded; joining it into execution reports is still future integration work.
- RIG-0004.12 is now verified against the shared baseline because all four report cases passed and RIG-0005.1/RIG-0005.2 dependencies revalidated. RIG-0007.6 and RIG-0007.3 also revalidated with complete test-case and execution-profile mappings; their historical evidence remains unchanged.
- Shared SQLite is healthy at the owner-only state path (`quick_check=ok`, database mode 0600, directory mode 0700). The readonly error came from the managed sandbox boundary denying writes outside the worktree. The real planner now runs with narrow access to this one shared state path; no application permission was broadened.
- The SELF milestone remains **not accepted**. Remaining dependencies include stale evidence for predecessor tasks not fully mapped by the latest run, plus inactive live-provider capabilities and the final operational acceptance gates. No live provider calls, production grants, unverified activation or promotion occurred.

## SELF execution control continuation — 2026-12-10

- RIG-0020.4 implements persisted-ID resume and cooperative cancellation with registry pin validation, bounded retries/time, fresh permission callbacks, and reconciliation for uncertain non-idempotent effects. CLI entry points remain default-denied until runtime grants exist. Its focused suite passed 41 tests across self-build, state, workflow and CLI modules.
- A new full regression baseline is being run against the current source; the 2026-12-09 baseline is historical and does not fingerprint this continuation. No production state, provider calls, activation or grants are used.
