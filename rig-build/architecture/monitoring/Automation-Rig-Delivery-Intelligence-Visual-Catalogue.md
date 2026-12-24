# Automation Rig — Delivery Intelligence Visual Design Catalogue

**Version:** 0.1 — conversation-derived reference designs

**Status:** Design reference, not implemented functionality or approval of new runtime permissions.

## Design rules

- One authoritative engineering backlog per workspace. Technical debt, deferred defects and restoration work remain within their engineering epics/work packages; other views are derived.
- Calculate delivery progress from leaf tasks, without counting parents twice. Label unweighted progress and distinguish verified, stale, blocked and planned work.
- Display actual execution evidence, source freshness, and data provenance. Never present illustrative metrics as live data.
- Initial dashboards are read-only. Mutations require separately authorised commands using the same contracts, policy evaluator and audit trail as CLI workflows.
- Preserve independent Rig Operations, Rig Build and project dashboards. AI usage, provider analytics and financial costs are central-only.
- Use deterministic aggregation, existing event contracts and SSE snapshot/replay mechanisms; avoid full-page reloads and generative AI for routine monitoring.
- Reconcile these references against existing monitoring requirements and acceptance gates before implementation; reuse existing backlog items.

## Visual and interaction catalogue

| ID | Reference design | Visual / interaction | Data and behaviour | Target dashboard |
|---|---|---|---|---|
| VIS-001 | Executive delivery status | KPI cards, compact status summary | Verified leaf tasks, total tasks, blocked work, active agents, latest valid regression result; no estimated percentages presented as actual | Rig Build / Project / Operations aggregate |
| VIS-002 | Release roadmap | Release timeline and horizontal progress bars | Release allocation, milestone dependencies, actual verified progress and readiness; no invented dates | Rig Build / Project |
| VIS-003 | Milestone readiness | Ordered checkpoints, exit-gate checklist, dependency closure | Required tasks, acceptance criteria, current evidence, blockers, formal status vs operational acceptance | Rig Build / Project |
| VIS-004 | Epic explorer | Collapsible hierarchy and category filters | Epic → work package → leaf task, counts and drill-down to requirements/tests | Rig Build / Project |
| VIS-005 | Capability tracker | Filterable status list | Verified, partial, blocked, planned and stale capabilities; evidence links | Rig Build / Project |
| VIS-006 | Agent readiness | Agent cards, skills/tools drill-down | Registered vs active agents, executable skills, trusted bindings, unresolved prerequisites; avoid subjective readiness percentages | Operations / Rig Build |
| VIS-007 | Regression trend | Line chart with checkpoints | Actual passing, failing, blocked and skipped counts, test suite size, source fingerprint; test count is not coverage | Rig Build / Project |
| VIS-008 | Evidence freshness | Status table and dependency impact view | Current/stale/missing evidence, changed source references, affected tests and verification provenance | Rig Build / Project |
| VIS-009 | Unified backlog | Hierarchical filterable task table | Stable IDs, classification, epic, status, priority, dependencies, milestone, evidence | Rig Build / Project |
| VIS-010 | Technical debt planner | Filterable debt list and milestone assignment selector | Derived from authoritative backlog; ordinary debt can be reassigned through authorised workflow; enforce mandatory restoration deadlines | Rig Build / Project |
| VIS-011 | Defect intelligence | KPI cards, severity bars, ageing table | Blocking, deferred, reopened and verified defects; risk acceptance and remediation history; known deferred defects visible in debt view | Rig Build / Project |
| VIS-012 | Control restoration | Due/overdue obligations and traceability table | Original principle, exemption rationale, approval, linked backlog item, restoration gate and evidence; no independent editable register | Rig Build / Project |
| VIS-013 | Git intelligence | Branch/worktree table, branch topology, merge readiness | Backlog-to-branch traceability, dirty state, candidate/stable commit, conflicts, merge and rollback evidence | Rig Build / Project |
| VIS-014 | Human intervention | Decision panel with rationale and scope | Approve eligible deferral, remediate or pause; validate approval identity, expiry and scope; never imply approval merely by selecting a draft option | Rig Build / Project |
| VIS-015 | Live execution | Step-by-step workflow trace and timeline | Agent, skill, tool, execution ID, checkpoints, retries, duration, failure and current state; live SSE updates | Operations / Rig Build / Project |
| VIS-016 | Environment capabilities | Capability matrix | Host vs sandbox vs application permissions, blocked prerequisites, approved execution outcomes | Operations / Rig Build / Project |
| VIS-017 | Permission and activation readiness | Gate checklist and scoped grant table | Required permissions, trusted grants, expiry, scope, denied operations, activation prerequisites; redact sensitive details | Operations / scoped workspace view |
| VIS-018 | Token and cost intelligence | Daily charts, provider/model/agent drill-down table | Input/output/cached tokens where reported, retries, usage per backlog item, cost and billing model; unknown is not zero | Operations only |
| VIS-019 | Engineering efficiency | Comparative bars and trend charts | Deterministic vs generative invocations, human interventions, tokens per verified item, time and rework for comparable tasks | Operations; non-financial scoped metrics where authorised |
| VIS-020 | Self-development lifecycle | Execution flow and milestone demonstration | Adam intake → David plan → Idris implementation → Noah tests → Solomon quality → controlled integration and Moshe promotion; actual execution evidence | Rig Build / Operations |
| VIS-021 | Release readiness | Gate checklist and candidate/stable comparison | Mandatory tests, unresolved defects, due restoration work, approvals, candidate identity and rollback readiness | Rig Build / Project |
| VIS-022 | Knowledge and improvement | Improvement trend and recurring issue table | Reuse, recurring defects, proposed optimisations, verified improvements and learning outcomes | Operations / scoped workspace view |
| VIS-023 | Coordination Intelligence | Workflow timeline, dependency/resource wait map, handover and ownership table, deterministic efficiency indicators | Versioned schedule decisions/reasons, task/instance ownership, wait causes, retries/recovery, permission outcomes and escalation history; unknown/stale states and source-event drilldown; no workspace token values | Rig Build / Operations / scoped project view |


## SDLC improvement assessment visual references

| VIS-SDLC-01 | Critical path and schedule float | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.7) |
| VIS-SDLC-02 | Schedule baseline and variance | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.8) |
| VIS-SDLC-03 | Historical delivery forecasts | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.9) |
| VIS-SDLC-04 | Resource capacity and allocation | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.6; backlog RIG-0009.10) |
| VIS-SDLC-05 | Probabilistic milestone forecasts | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.6; backlog RIG-0009.11) |
| VIS-SDLC-06 | Scheduling what-if simulator | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.6; backlog RIG-0009.12) |
| VIS-SDLC-07 | Five DORA metrics | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.13) |
| VIS-SDLC-08 | SLO attainment and error budgets | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.14) |
| VIS-SDLC-09 | Runtime dependency topology | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.15) |
| VIS-SDLC-10 | Product quality characteristics | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.16) |
| VIS-SDLC-11 | Risk-based verification matrix | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.17) |
| VIS-SDLC-12 | Requirements readiness | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.18) |
| VIS-SDLC-13 | Bidirectional traceability explorer | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.19) |
| VIS-SDLC-14 | Requirements volatility | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.20) |
| VIS-SDLC-15 | Progressive release monitoring | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.7; backlog RIG-0009.21) |
| VIS-SDLC-16 | Engineering Standards Assurance | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.4; backlog RIG-0009.22) |
| VIS-SDLC-17 | Benefits realisation | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.5; backlog RIG-0009.23) |
| VIS-SDLC-18 | Engineering maturity assessment | Executive summary with evidence-linked detailed drilldown | Source-linked observations and verified capability status; filters by project, milestone and release; measured/simulated states distinguished; read-only and no workspace token values | Rig Build / Operations / Project (v0.9; backlog RIG-0009.24) |

## Shared interaction conventions

- Click a KPI or progress segment to filter the underlying records, not create a separate data store.
- Drill down from release to milestone, epic, work package, task, requirement, test and evidence.
- Show empty, loading, stale, blocked, unavailable and unknown states explicitly.
- Use neutral status colours for ordinary data; use warning/error/success colours consistently for meaningful states.
- Support responsive layouts, keyboard access, text alternatives and non-colour status labels.
- For future editable views, show validation and approval requirements before submission, and display actual command outcome afterward.

## Build sequencing

1. Reconcile current monitoring architecture and existing acceptance criteria with this catalogue.
2. Prioritise basic operational visibility, execution events, delivery status and evidence freshness; establish central usage accounting with the first AI provider.
3. Implement complete Delivery Intelligence views in the approved v0.4 scope, with any earlier views justified by existing milestone dependencies.
4. Introduce editable planning and intervention controls only when their underlying authorised command contracts exist.
5. Verify data correctness, workspace isolation, central-only cost visibility, SSE recovery, accessibility and responsive layout using applicable acceptance tests.

## Provenance and limitations

These are design specifications reconstructed from the dashboard examples and interactions in the Automation Rig planning conversation. They are not exports of the original rendered widgets or executable dashboard source. Existing repository contracts, approved design decisions and current implementation remain authoritative. No repository changes have been made by creating this catalogue.

## Continuous refinement views (approved design direction, 2026-12-12)

Extend VIS-023 and VIS-SDLC-12/13/14, not a separate dashboard or data authority: show acceptance-level allocation, complete story/criterion/evidence/gate dependency paths, circular bootstrap dependencies, blocked-story redispatches, time to unblock, actual refinement outcomes and remaining independent eligible work. Reconcile RIG-0009.18/20/5 with Mary and David's RIG-0004.30/35/41/44 and RIG-0004.23. Show actual versus illustrative values, drill through canonical records, keep initial views read-only, and keep token/cost metrics central only.

### Implementation reference: Operational Patch 2
The versioned [Sarratum v1.0 standard](../../../templates/design/sarratum/Sarratum-Design-Language-v1.0.md) governs the Observatory expression; starter tokens are illustrative. See [operational view coverage](../../../docs/DELIVERY_INTELLIGENCE.md) and [candidate acceptance matrix](../../../docs/SARRATUM_DASHBOARD_ACCEPTANCE.md). This catalogue remains a design reference, not proof of delivered measurements or native acceptance.
