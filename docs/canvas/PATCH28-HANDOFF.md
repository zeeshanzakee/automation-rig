# Mandatory Patch 28 implementation instructions

Objective: deploy actual Sarratum Living Canvas, not extra charts inside the old dashboard. Source of creative authority: approved Studies 01–07; compact default overrides prior type sizes. The implementation modules supplied here are the candidate to integrate; do not substitute simplified versions.

## 1. Reconcile main
- Record latest commit and clean baseline, reconcile canonical backlog and existing Sarratum role/skills. No new backlog IDs or verified statuses. Review current monitoring/frontend/index.html, observatory.css, observatory.js, /assets/study/*, /assets/sarratum/*, control/SSE code, templates and workspace views. Paths based on historical patch data; confirm on main.
- Preserve supervised port 9000 lifecycle; no stopping monitoring for design reviews. Isolated dev instance on authorized alternate port.
- Inventory route names, filters, records, permissions, owner approval interfaces, claim/branch controls and conversational workflow. Preserve and map all. Reference has 11 destinations; confirm latest route changes.
- No production Git patch supplied: latest-main bytes not supplied here. Integrate reviewable changes against exact baseline; retain rollback/feature flag until independent acceptance.

## 2. Deploy actual implementation
- Mount dashboard.mjs, deploy art.mjs, render-charts.mjs, charts.mjs, core.mjs and CSS. Explicit static allowlist for modules and four active font faces (Inter two TTF; Forma/Nexus WOFF2). Seven other fonts supporting only. No external fetch. Keep provenance and licence approval.
- Preserve actual route/deep links, map overview, delivery, requirements, agents, quality, execution, usage, governance/risk, analytics, owner and conversation.
- Use entire shell. Do not retain old boxed hero, old sidebar and old grid as primary Living Canvas. Exact records in new table components or existing native island. Inspector precise, Contemplative single focus, Living Canvas Observatory/Atlas/Gallery.
- Typography: body 13px, nav/tables/controls 12px, metadata/identifier 11px, section 14–16px, page 22–24px, signature 28–36px, hero KPI 44–64px (48 default), supporting 24–32px. Inter body, section, controls; Forma display only; Nexus KPIs only; system mono IDs. No condensed face, synthetic bold or legacy font conflict. Native islands receive scoped aliases; replace hardcoded legacy names. Validate computed style and loaded fonts including chat.
- 100–200% persistent interface scale in 5% steps; reflow; local scroll only within wide record/chart region. Browser 200% zoom. Never shrink text to fit.

## 3. Adapter boundary
Use authoritative validated server read model. Keep server-side permission/scope/redaction. No new inference. See docs/adapter.md and contracts/dashboard.schema.json. Rendering guard is defence-in-depth only. Preserve all exact records even if chart subsets explicitly bounded. Missing data null/unavailable; declared verification not independent acceptance. No inferred release completion, dates, workflow transitions or dependencies.
Use source/revision from reconciled controller. If no ordered revision, add adapter monotonic sequence after accepted reconciliation; never interpret sequence as freshness. No source material in localStorage. Update same scope via app.update(snapshot); after validated switch use replaceScope(snapshot), ignoring late replies. Existing SSE handles reconnect, replay, dedup, stale marks, authorised operations. No duplicate controller, polling or fake activity. notifyEvent presentation-only from validated, correlated and already deduped real source event; 512-entry recent event display dedup not authoritative idempotency.

## 4. Preserve Patch 26/27
- Mount existing authorized controls with mountNative(slot, context). No changes to credentials, approvals, runtime authority, branch/process control. Return cleanup; island retained across same-route updates. Native controller owns authority.
- Adapt current Patch 27 chat controller via getState(), subscribe(), select(threadId), send(text), or preserve the full existing chat in native island and suppress unconnected reference fallback. Do not use both. Native controller owns history, processing, @mentions, authorisation, context/attachments, retries, decisions and SSE. Reference chat does not invent messages or processing; no second transport.
- Existing interactions must pass integration and authorization tests. Supplied native island is a seam, not replacement logic.

## 5. Visual gate
Actual browser render is mandatory.
1. Render all routes desktop 1920x1080, 1440x900, tablet 768x1024, mobile 390x844 and 320 CSS px, both themes, three modes, scale 100/200%, actual browser zoom 200%. Inspect fonts and computed sizes.
2. Capture actual main controlled fixture with still motion, compare to delivered offline preview and Study 07 approved artwork. Review motion separately, reduced motion, hidden/offscreen, 30fps cap. Verify every mark and exact value against source.
3. Browser tests filters/sort/pagination, drawer keyboard activation/focus return, theme/scale persistence, scope transitions, stale/replay, existing controls/chat. Verify focus/draft during refresh.
4. Inspect A sphere/arc; B stratified layers/shared scale; C fine mesh explicit arrows; D proportional stock ribbons/no invented transitions; E temporal sculptures actual date spacing; F matrix intensity and counts; G explicit sculptural hierarchy; H precision bars with unknown distinction. Reject generic table-first appearance.
5. Run existing full regression, independent Solomon review, owner visual acceptance. Original 23 criteria included, overridden typography in v2 tokens. Browser fixture suite supplemental. Mocked graphics calls do not equal rendered screenshot verification.
