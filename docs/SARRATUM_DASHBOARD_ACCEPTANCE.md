# Sarratum v1.0 — Delivery Intelligence implementation reconciliation

Source review: GitHub main `58931c7abed73a30576d2b118494282e2fe4500d`, tree `3fe308cb74b23256c27ee5a2421688fe1cc40660`, inspected 2026-12-24. This matched the parallel review at the time of inspection. Operational Patch 1 was open (PR #15). Patch 2 builds on the exact Patch 1 tree, not an assumed merge SHA.

| Finding on inspected main | Patch 2 response |
|---|---|
| Profile has nine exact DNA pairs and composition summary | Retain them unchanged; reference the complete standard and starter tokens by SHA-256. |
| Design agent, design tools, commissioning plan and visual catalogue present | Keep existing definitions and permissions; link to standard. |
| Full v1.0 document/tokens absent | Vendor complete owner-supplied originals in `templates/design/sarratum/`. |
| Conventional system-font monitoring shell | Shared Engineering Observatory shell, two modes/themes, responsive composition, real data and evidence routes. |
| Catalogue is a design reference, not implementation proof | Keep existing VIS mapping and acceptance boundaries in DELIVERY_INTELLIGENCE.md. |
| Browser capture/baseline/full design integration pending | Real-browser source-bound candidate captures required in CI; independent golden approval and native integration remain pending. |
| No WOFF/WOFF2/TTF on main | Vendor supplied complete package and original manifest; serve only approved WOFF2/CSS at runtime. |

**Role reconciliation.** The reference describes a persona/skill rather than a tenth operational agent. The Rig's existing optional `agents/design.json` manifest is active, while `RIG-0005.39` is proposed and nondispatchable, and commissioning is pending. Preserve earlier registered role and design-only authority; manifest status is cataloguing, not an operative grant, independent acceptance or lifecycle authority. The dashboard explicitly separates these. Do not change the agent model without an approved decision.

## Acceptance matrix (candidate, before integration)
| Requirement / canonical work | Source | Test / evidence | Remaining |
|---|---|---|---|
| Complete creative constitution and provenance (RIG-0005.39, RIG-0009.6) | `templates/design/sarratum/`, `templates/design/profiles.json`, `tools/design/commission.py` | `test_normative_standard_and_token_identity`, `test_all_nine_normative_dna_pairs_and_seven_layers`, existing Sarratum contract tests | Qualitative human review, not DNA scoring |
| Seven layers, selective focus, meaningful navigation, static and inspector expression (RIG-0009.1/.6) | `monitoring/frontend/index.html`, `observatory.css`, `observatory.js` | `test_same_shell_two_modes_and_themes`, browser matrix | Human composition/visual review |
| Font roles, exact files, Regal Z, punctuation, slashed zero (RIG-0009.6) | `monitoring/frontend/sarratum/` | `test_assets_exact_allowlist_and_all_font_hashes`; source-bound Chrome font loading, render feature difference and glyph probes | Small-type legibility, Manus Calligraphique spacing/shaping, native zoom, production certification not claimed |
| Scope, source, denominator, availability, dependency accuracy (RIG-0009.1/.5, VIS-001–009) | `engine/delivery_intelligence.py`, `engine/monitor.py`, existing backlog/requirements contracts | Leaf denominator, unresolved/duplicate refs, invalid versus empty backlog, requirements availability/source digest, scoped API tests | Independent source and evidence acceptance; unmeasured metrics remain pending |
| Governance / interfaces (VIS-014/021, RIG-0022.1) | `engine/web_controller.py`, existing native Adam/operator contracts | Deny by default, owner token/origin/host, exact preview digest, permission path; central data isolation | Actual owner UAT and native acceptance |
| Sarratum role (RIG-0005.39) | Catalogue projection, unchanged agent/grants | `test_role_registration_is_not_runtime_authority` | Approved role clarification and operational commissioning |
| Contrast, keyboard, reflow, reduced motion, no dependence on optional effects (RIG-0009.6) | `observatory.visual-contract.json`, `engine/dashboard_browser.py`, existing design language checker | `test_visual_contract_candidate_only_and_palette_normal_text`, browser computed contrast, focus, 1440/820/390/320 widths, two themes/modes, CSS zoom proxy, disconnected/stale/fallback and scope checks | Chrome CI actual execution pending; manual WCAG 2.2 AA/assistive tech/native zoom and other supported browser UAT |
| Source-bound evidence/performance (RIG-0009.6) | Browser CI, existing visual assurance tools | Browser version, device scale, viewport, theme, motion, fonts, exact commit/tree and asset hashes; lab navigation/snapshot timing | No approved golden; no automatic rebaseline; no field performance measured |

The primary protagonist is the declared verified leaf-task ratio, labelled with numerator, denominator and non-acceptance caveat; unknown denominators do not become zero. The supporting planes place dependency exceptions before records. Sculptural static light is nonessential; essential controls, text and data sit on opaque high-contrast surfaces. Inspector mode removes decorative depth and supplies exact tabular values from the same projection. Both modes use the same scope and links to exact records. The visual standard's DNA is a qualitative preference, not a stylesheet quota. No provider calls or synthetic activity are added.

All canonical statuses and independent gates remain unchanged. Browser screenshots are candidate evidence, not acceptance or golden references. Real browser execution is required on macOS/Linux/Windows CI before merge; the preparation environment has no working Chrome binary. WCAG conformance, field performance and font production quality are explicitly unverified. The wider VIS-SDLC catalogue and pending analytics remain in the existing authoritative backlog, not a second register.
