# Delivery Intelligence — operational Patch 2

## Launch
- Central read-only: `.venv/bin/python monitoring/start.py` → http://127.0.0.1:9000/intelligence.
- Owner console: `.venv/bin/python monitoring/start.py --enable-controls`. The token is printed in the local terminal and valid only for that process; paste into the console. Never share it. Loopback binding, exact Host and Origin, bounded JSON, bearer comparison and native authority checks apply. Do not expose via proxy, tunnel or LAN.
- Rig Build: `.venv/bin/python rig-build/monitoring/start.py` → configured workspace port (9001 by default).
- Existing project monitoring start scripts: use their configured workspace ports and visit `/intelligence`. The existing custom home remains unchanged; new templates use the shared shell. No central token, cost, approval or session data is exposed by scoped endpoints.
- Submit a structured Adam request only after preview and digest review. Existing grants are mandatory; no provider is configured by the web adapter. For goal run/resume first prepare the native protected preview via the existing Patch 1 workflow, open the exact private preview on disk, review its digest, separately approve, then run/resume. Pause/cancel use existing native runtime permissions. The console never creates independent quality, merge, acceptance or release approvals. These remain with existing native process/CLI. A long native call may run until its existing limits; monitor from another browser tab.

## Catalogue coverage and interpretation
The shared UI uses Sarratum's Computational Renaissance / Living Canvas visual language: sculptural charcoal and restrained warm brass/celadon, hierarchy and depth, responsive layout, keyboard navigation, interactive table sorting/filtering, record drilldown and SSE with periodic reconciliation, no page reload. All nine original font families and both original formats, QA, manifest, CSS and provenance are vendored byte-for-byte. Regalia Monumental titles, Forma panel headings, Ratio UI, Nexus numbers. No synthetic bold/italic. These are supplied evaluation fonts; internal integration is authorized by the owner, not external distribution/IP certification. Check small hollow punctuation readability and cross-platform font shaping.

| Catalogue | Implementation and boundary |
|---|---|
| VIS-001–004, 009 | Canonical leaf counts, verified / leaf progress, backlog filters, epic, milestone and release references; unresolved links explicit. No inferred acceptance. |
| VIS-005–006, 017 | Agent/skill/tool catalogue and permission declarations; runtime authorization is not inferred. |
| VIS-007–008 | Retained Noah test results and matching JUnit digest; historical, not current source fingerprint revalidation. External Git CI history is not imported into native acceptance. |
| VIS-010–012 | Canonical classification/title filter, observation and restoration records. |
| VIS-013, 015–016, 020, 023 | Local Git HEAD/branch/tracked changes, persisted continuation checkpoints, claim receipts, priority revision, pending dependencies, platform classification and sanitised event metadata. No remote claim freshness or provider route inferred. |
| VIS-014, 021 | Immutable approval record metadata, declared release status and owner console; independent approvals remain native. |
| VIS-018–019 | Central-only day/agent attempts, known tokens/cost by currency, unknown counts and execution state; no fabricated efficiency gain. |
| VIS-022 | Local knowledge inventory; Chroma heartbeat and quality evidence must be independently measured. |
| VIS-SDLC-01–18 | Declared traceability, linked requirements, dependency blockers and test references where available. All remaining schedule/forecast/capacity/DORA/SLO/risk/volatility/rollout/benefits/maturity measurements explicitly not measured; no fabricated data. Canonical RIG-0009.7–24 retains pending acceptance. |
| RIG-0009.6 | Shared tracked defaults and opt-in route; existing user-edited workspace templates preserved. Three-way template migration pending. |

## Verification
Portable pytest: `python -m pytest -q tests/test_delivery_intelligence.py`. Browser smoke: install `playwright==1.56.0` in the environment and ensure Google Chrome is installed, then `python -m engine.dashboard_browser --output /tmp/rig-dashboard-browser`. The workflow runs real browser checks on each existing macOS/Linux/Windows lane, validates viewport overflow, loaded supplied fonts, navigation, default-disabled owner console and JS errors; retains screenshots and source-bound proof. These are deterministic structural checks, not independently approved perceptual visual baselines. No LLM. Full CI, Windows portable CI and independent operator review required before Git merge; native acceptance stays pending.

## Sarratum v1.0 reference and candidate acceptance
The complete [normative creative baseline](../templates/design/sarratum/Sarratum-Design-Language-v1.0.md), [illustrative starter tokens](../templates/design/sarratum/sarratum.tokens.json) and [Observatory visual contract](../templates/design/sarratum/observatory.visual-contract.json) are versioned and linked from the existing design profile. See [reconciliation and acceptance matrix](SARRATUM_DASHBOARD_ACCEPTANCE.md). Contemplative mode gives the declared outcome and exceptions depth and selective focus; Engineering Inspector offers the same projection with compact exact tables. Nocturnal/Luminous modes, reduced motion and narrow reflow preserve meaning. Font tests do not certify production quality. Browser artifacts retain candidate screenshots, actual computed style checks, glyph probes and lab timings; independent goldens, manual WCAG review and field performance are pending.
