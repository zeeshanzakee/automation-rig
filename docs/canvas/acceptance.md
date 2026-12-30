# Visual & engineering acceptance
> Patch 28 override: use the compact typography and three modes specified in v2 design-tokens.json and PATCH28-HANDOFF.md.

Acceptance IDs below are test/design references, not backlog IDs. Map them to current canonical story acceptance criteria. PASS requires retained evidence at the exact implementation commit; unknown is not pass. Owner accepted Study 07 direction only.

| ID | Required check | Method / evidence |
|---|---|---|
| SARR-AC-01 | No condensed UI font; Forma display, Inter section/nav/body, Nexus KPI, monospace IDs. Real font load, no synthetic bold | computed styles, font file digests, loaded document.fonts; screenshot at 100% and 200% |
| SARR-AC-02 | Both themes and three genuinely different compositions; same data and scope | screenshots and DOM mode diffs; compare stable exact records and metrics across themes/modes |
| SARR-AC-03 | Primary focal subject; fine decorative lines never obscure labels | inspect screenshots against owner-approved reference and human review |
| SARR-AC-04 | WCAG 2.2 AA target: text contrast >=4.5:1 ordinary, >=3:1 large; meaningful graphical/UI contrast >=3:1; visible focus | measured computed composited colours; inspect interactive targets; no reliance on colour only |
| SARR-AC-05 | Responsive reflow, no overlap/clipping, no unexpected horizontal page scroll; local scroll only for wide record tables/charts with alternative | viewport matrix, DOM bounding boxes, screenshot and keyboard traversal |
| SARR-AC-06 | Every meaningful measure has unit, denominator where relevant, evidence state/scope/ref, exact value alternative | fixture, contract tests, DOM extraction and source record comparison |
| SARR-AC-07 | Unknown/unavailable != zero; empty denominator returns null; distinct stale/simulated/declared/measured states | missing-data fixtures, assertions and screenshots |
| SARR-AC-08 | Leaf-only progress, dedup stable identities, no cross-project counts, correct release membership and ratios | deterministic tests and actual source cross-check; reject conflicting duplicate IDs |
| SARR-AC-09 | A–H families obey documented encoding; no invented edges, dates, magnitude via depth, or unmeasured values | data-to-mark assertions, exact alternatives and visual review |
| SARR-AC-10 | C/G explicit directed prerequisite and parent-child connections; keyboard drilldown; no false edges | compare edge set to source, dangling-reference test, hierarchy test |
| SARR-AC-11 | Diagnostic importance separate from quantity; 1/305 blocked remains proportional, independent labelled cue | fixture screenshot, geometry assertions and record comparison |
| SARR-AC-12 | Operational flow only for actual correlated event; no ambient fake activity; replay idempotent | actual event trace, duplicate/replay/resync tests, demo fixture only |
| SARR-AC-13 | SSE incremental reconcile, stale badge on disconnect, scope safe resync, no full reload; preserve selection, scroll and keyboard focus | browser route and stream tests; no assumption filtered sequence contiguous |
| SARR-AC-14 | Reduced-motion OS pref, Still override, offscreen pause; no movement of reading text | media emulation, perf trace; 30fps cap for continuous drawing, no repeated timers on navigation |
| SARR-AC-15 | Keyboard, semantic names, table alternative, screen reader labels, modal focus trap/return, Escape/close | automated accessibility + manual keyboard/screen-reader audit; no canvas-only controls |
| SARR-AC-16 | No workspace provider/model token/cost leakage, no secret/claim/raw payload leak; no mutation/approval from read-only view | negative transport/DOM/export tests, permissions and scope integration; existing controller policy tests |
| SARR-AC-17 | No new inference/model calls on refresh/render/validation, no external assets; bounded local rendering | network and invocation ledger assertion, CSP checks, source review |
| SARR-AC-18 | Git/claim/approval/CI/readiness states distinct; unknown when evidence absent; no fake financial or delivery facts | current canonical source fixtures and independent quality review |
| SARR-AC-19 | Existing regression/route compatibility, no loss of filters/drilldowns; custom template conflict preserved | full and scoped regressions on actual main; template migration tests |
| SARR-AC-20 | Owner artistic sign-off on complete experience, not individual cards; compare original and approved reference | side-by-side rendered review, recorded deviations or explicit acceptance |
| SARR-AC-21 | Performance bounded on M3 8GB reference, no runaway rAF/observers/memory, render updates only affected visible view | measure 5-minute trace and repeated navigation, compare baseline; report actual results, target p95 interaction <=200ms on reference workload (proposed engineering budget, not measured) |
| SARR-AC-22 | Asset manifest/licence review, local font checks, no fixture/historical session data in deployed bundle | file checksums, build artifact scan, dependency licence approval |
| SARR-AC-23 | Sarratum generated design briefs schema-valid, scoped and traceable; no permission or approval side effects | input/output verification, negative context/scope tests, independent review |

## Browser evidence matrix
Run actual application on current implementation commit. Chrome/Chromium, Safari on actual Mac, Firefox where supported. Desktop 1920×1080, 1440×900, 1280×800, tablet 768×1024, mobile 390×844; 200% desktop zoom and 320 CSS px reflow; Nocturnal/Luminous; Living/Contemplative/Inspector; reduced motion and keyboard. Cover every route and all chart families. Screenshot stable initial state with fixed test data and paused motion, then actual interaction videos/traces for transitions. Verify chart selection, release→milestone expansion, exceptions, filter, paginated table, records, focus return, theme, mode, no data disclosure. Use fixture or controlled test harness only; never declare test screenshot data live.

## Deterministic tests vs human judgement
Automate schema, projection, ratios, edges, color contrast, focus, reflow, loading/empty/error/stale, scope, event replay, network and snapshots. Human owner evaluates visual masterfulness, atmosphere, visual priorities, artistic resonance and adequate information density. LLM not required for normal visual checks. Production browser suite and independent quality acceptance remain outstanding until integrated and run on latest main.
