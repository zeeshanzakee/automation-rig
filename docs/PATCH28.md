# Patch 28 · Integration candidate

Based on Patch 27 at `9e6322e37118cb36a5d3ebf08e949f1b8cb7e84d`.
The GitHub base tree is `d7a8c48c430b3f9ff7036556cec5f7804d1b76bd`.

## Operating the dashboard

The primary monitor at `/intelligence` uses the supplied Sarratum shell, local fonts, chart models and renderers. The existing monitor service on port 9000 retains its lifecycle. Use `/intelligence?classic=1` to compare the legacy display. The native data controller retains the event stream and fallback polling. The scope switch clears the owner token and active detail state. A workspace selection in a central browser is a display filter. Issue a workspace-scoped monitor for access isolation.

The new views map requirements to Architecture, capabilities to Agents, operations to Execution, governance to Risk & release, and control to Owner console. Open Source records and operational details for the original filters, drilldowns and source links. The Conversation route uses the existing private chat controller. Credentials and authority remain server-validated. Usage and spend remain central, with unknown counts separate and currencies unconverted.

## When work stops

Open Conversation with the local owner token. Select the project and load its conversation. For a local records app, expand a recent run and prepare a diagnostic question. For the Rig itself, select rig-build and enter the interrupted native session ID. The owner can inspect and send the question through the registered specialist. Local project delivery also offers one opt-in diagnostic turn on a failed submission. This uses an available, approved chat turn. Unavailable chat, changed documents or expired authority can still require intervention.

The adviser sees finite checkpoint descriptions plus ordinary approved conversation context. It has no shell, raw incident log access or new write permission. An unknown phase goes to David. Noah handles test evidence, Solomon handles review, and Moshe handles local activation and rollback. A diagnostic response cannot authorise a retry, renew an execution budget, waive an independent decision or attest to an unconfirmed effect. Review chat access can issue a new time-limited chat allowance in the same thread. Existing execution authority is unchanged.

## Local validation

Use a clean worktree. From that worktree, use the original checkout's virtual environment. The read-only inventory includes one row per open priority item, unresolved references, criteria count, declared test references and SHA-256 of accessible declared files. A declared path or digest is insufficient evidence of implemented behaviour.

```bash
main="$HOME/AutomationRig/rig"
"$main/.venv/bin/python" -m engine.commissioning_audit
"$main/.venv/bin/python" scripts/verify-canvas.py --matrix
bash scripts/publish-local-mac.sh "$(git write-tree)" "$main" --check
```

Browser validation requires Playwright and its Chromium browser, or set CHROMIUM_PATH to a compatible browser executable. It uses an ephemeral loopback port. Keep captures private. It exercises actual pages and a simulated UI capability flag for draft preservation without submitting owner operations. The matrix checks page overflow at two interface scales. Review actual browser zoom separately. Review the images alongside the supplied preview and the handoff in docs/canvas. Legacy visual baselines still use classic mode. Never use the classic result to approve the new visuals.

For independent acceptance, test a disposable project with authorised local services. Check actual usage, denial, revocation, expiry, disconnect, interrupted effects, draft recovery, and post-integration evidence. Release and visual approval remain separate. Roll back the UI via the classic link. Before publication leave main unchanged if validation fails.

## Scope reconciliation

This is a change summary at the base revision. The sole lifecycle record remains rig-build/backlog.json. The inventory command is the current readout. Open rows may already contain implemented code from earlier patches. No lifecycle advancement follows from inventory or passing dashboard tests.

| Story | Priority | Accountable owner | Scope | Patch 28 contribution |
|---|---|---|---|---|
| RIG-0001.22 | P0 | Idris | Review architecture tool declarations (7 original manifests) | No functional change claimed |
| RIG-0001.23 | P0 | Idris | Review code tool declarations (8 original manifests) | No functional change claimed |
| RIG-0001.24 | P0 | Idris | Review core tool declarations (8 original manifests) | No functional change claimed |
| RIG-0001.26 | P0 | Idris | Review documentation tool declarations (1 original manifests) | No functional change claimed |
| RIG-0001.27 | P0 | Idris | Review evidence tool declarations (4 original manifests) | No functional change claimed |
| RIG-0001.28 | P0 | Idris | Review filesystem tool declarations (9 original manifests) | No functional change claimed |
| RIG-0001.30 | P0 | Idris | Review knowledge tool declarations (5 original manifests) | No functional change claimed |
| RIG-0001.31 | P0 | Idris | Review metrics tool declarations (8 original manifests) | No functional change claimed |
| RIG-0001.32 | P0 | Idris | Review process tool declarations (1 original manifests) | No functional change claimed |
| RIG-0001.36 | P0 | Idris | Review requirements tool declarations (6 original manifests) | No functional change claimed |
| RIG-0001.39 | P0 | Idris | Review vector tool declarations (10 original manifests) | No functional change claimed |
| RIG-0001.48 | P0 | Aharon and Idris | Durable zero-provider handover of reviewed engineering candidates | No functional change claimed |
| RIG-0001.49 | P0 | David / Idris | Reconcile trusted controller, canonical source and interrupted claim | No functional change claimed |
| RIG-0002.6 | P0 | Idris | Exact and structured knowledge retrieval before vectors | No functional change claimed |
| RIG-0002.8 | P0 | Idris | Reject false vector rebuild verification after lost writes | No functional change claimed |
| RIG-0003.3 | P0 | Idris | Filesystem reconciliation and last-valid projection | No functional change claimed |
| RIG-0004.30 | P0 | Mary | Requirement quality validation | No functional change claimed |
| RIG-0004.46 | P0 | Idris | Correct context discovery canonical scope and selector interoperability | No functional change claimed |
| RIG-0005.26 | P0 | David / Solomon | Post-Wave-6 integrated capability acceptance, activation and agent E2E commissioning | Commissioning inventory only |
| RIG-0005.31 | P0 | David / Solomon | Complete and independently verify secure Windows native engineering and full regression parity | No functional change claimed |
| RIG-0005.34 | P0 | Adam | Adam scoped intake commissioning and route completion | No functional change claimed |
| RIG-0005.35 | P0 | Mary / David / Noah / Solomon | Mary requirements commissioning, David dependency readiness and strict CI optimisation | No functional change claimed |
| RIG-0005.36 | P0 | David / all agent owners | Repeatable showcase demo use cases and operational UAT | No functional change claimed |
| RIG-0005.37 | P0 | Aharon / Mary / David | Aharon architecture commissioning and Mary-to-David architecture handoff | No functional change claimed |
| RIG-0005.38 | P0 | David | David project delivery commissioning and exact backlog proposals | No functional change claimed |
| RIG-0005.39 | P0 | Sarratum / Mary / Aharon / David | Sarratum optional visual and experience design commissioning | Supplied frontend integration and checks |
| RIG-0005.40 | P0 | Idris / Noah | Idris and Noah complete engineering and testing commissioning | No functional change claimed |
| RIG-0005.41 | P0 | Solomon / Moshe | Solomon and Moshe quality and release commissioning | No functional change claimed |
| RIG-0005.42 | P0 | Khwarizmi | Khwarizmi knowledge and continuous improvement commissioning | No functional change claimed |
| RIG-0007.29 | P0 | Noah | Make development-loop regression fixtures independent of live lifecycle and implemented files | No functional change claimed |
| RIG-0007.30 | P0 | Noah | Correct native test port-reservation authority on macOS | No functional change claimed |
| RIG-0007.31 | P0 | Noah | Canonical pytest identity and quiescent zero-provider recovery | No functional change claimed |
| RIG-0007.32 | P0 | Solomon / Aharon | Wire source-bound Solomon review preparation and independent decisions into native handoff | No functional change claimed |
| RIG-0007.33 | P0 | Aharon / Idris | Distinguish linked Git repository identity from protected checkout write target | No functional change claimed |
| RIG-0007.34 | P0 | Idris / Solomon | Recover reviewed committed candidate after merge-gate denial | No functional change claimed |
| RIG-0007.35 | P0 | Solomon / David / Moshe | Complete autonomous commissioning across independent assessment, recovery and operator decisions | Diagnostic handoff only |
| RIG-0008.10 | P0 | Idris | Improve provider-internal token caps where CLI supports them | No functional change claimed |
| RIG-0008.15 | P0 | Idris | Distinguish known token overrun from unknown provider accounting | No functional change claimed |
| RIG-0008.16 | P0 | Aharon / Idris | Compile minimum necessary task context deterministically | No functional change claimed |
| RIG-0008.17 | P0 | Idris | Use versioned minimal edit proposals and deterministic application | No functional change claimed |
| RIG-0008.18 | P0 | Idris / Noah | Retain validated proposals before application and resume without regeneration | No functional change claimed |
| RIG-0008.6 | P0 | Idris | Central token and cost aggregation | Central display only |
| RIG-0008.7 | P0 | Idris | Capability-based model routing and budgets | No functional change claimed |
| RIG-0011.21 | P0 | Moshe | Execute release-candidate assurance and manifest after engineering closure | No functional change claimed |
| RIG-0020.5 | P0 | Idris | Governed continuous autonomous self-development | No functional change claimed |
| RIG-0020.6 | P0 | David / Idris / Noah | Adopt externally implemented stories through the normal native lifecycle | No functional change claimed |
| RIG-0020.7 | P0 | David / Idris | Align dedicated authentication setup with native isolation | No functional change claimed |
| RIG-0024.24 | P0 | Aharon and Idris | Machine-local configuration store and unified execution policy | No functional change claimed |
| RIG-0001.43 | P1 | Idris | Govern runtime grant provisioning and lifecycle | No functional change claimed |
| RIG-0001.44 | P1 | Idris | Resolve request.match_rules permission and resource mapping | No functional change claimed |
| RIG-0004.13 | P1 | David | Grouped traceability metadata reconciliation | No functional change claimed |
| RIG-0004.35 | P1 | Mary | Requirement decomposition | No functional change claimed |
| RIG-0005.13 | P1 | David | Operational controls and recovery interface | Scoped incident consultation and chat renewal |
| RIG-0005.21 | P1 | Noah | Add bounded conditional skill execution and recovery | No functional change claimed |
| RIG-0005.22 | P1 | Adam | Implement bounded semantic request matching | No functional change claimed |
| RIG-0005.24 | P1 | Idris | Wave 1: shared deterministic foundation | No functional change claimed |
| RIG-0005.25 | P1 | Idris | Wave 2: context discovery, compilation and knowledge retrieval | No functional change claimed |
| RIG-0005.27 | P1 | Idris | Wave 3: shared structured AI, model routing and token accounting | No functional change claimed |
| RIG-0005.28 | P1 | Idris | Wave 4: shared workflow coordination, permission lifecycle and recovery | No functional change claimed |
| RIG-0005.29 | P1 | Idris | Wave 5: shared evidence visibility and central observability | No functional change claimed |
| RIG-0005.30 | P1 | Idris | Wave 6: Windows-compatible portable foundation and explicit platform boundaries | No functional change claimed |
| RIG-0005.32 | P1 | Solomon / Noah | Linux real-machine operational UAT | No functional change claimed |
| RIG-0005.33 | P1 | Solomon / Noah | Windows real-machine operational UAT | No functional change claimed |
| RIG-0005.4 | P1 | Idris | Agent and skill runtime registration | No functional change claimed |
| RIG-0005.5 | P1 | Idris | Controlled concurrent task dispatch | No functional change claimed |
| RIG-0005.6 | P1 | Idris | Deterministic architecture and development templates | No functional change claimed |
| RIG-0005.7 | P1 | Idris | Remaining skill and tool capability batches | No functional change claimed |
| RIG-0007.5 | P1 | Solomon | Expanded static and security quality checks | No functional change claimed |
| RIG-0007.7 | P1 | Noah | Deterministic bulk evidence refresh | No functional change claimed |
| RIG-0007.8 | P1 | Noah | Contract-aware regression selection and evidence reuse | No functional change claimed |
| RIG-0008.4 | P1 | Idris | Claude adapter capability and integration | No functional change claimed |
| RIG-0008.5 | P1 | Idris | Copilot adapter capability and integration | No functional change claimed |
| RIG-0008.8 | P1 | Idris | Initial provider-independent structured AI tools | No functional change claimed |
| RIG-0009.1 | P1 | Idris | Central overview, execution and usage views | Canvas integration, acceptance pending |
| RIG-0009.2 | P1 | Idris | Central knowledge, vector and system-health views | Canvas integration, acceptance pending |
| RIG-0009.3 | P1 | Idris | Workspace requirements, backlog and roadmap views | Canvas integration, acceptance pending |
| RIG-0009.4 | P1 | Idris | Workspace architecture, tests, quality and release views | Canvas integration, acceptance pending |
| RIG-0009.5 | P1 | Idris | Deterministic KPI definitions and aggregation | Canvas integration, acceptance pending |
| RIG-0009.6 | P1 | Idris | Dashboard template upgrades and browser regression | Canvas integration, acceptance pending |
| RIG-0010.1 | P1 | Khwarizmi | Weekly scheduling and catch-up | No functional change claimed |
| RIG-0010.2 | P1 | Khwarizmi | Knowledge review and deduplicated recommendations | No functional change claimed |
| RIG-0011.2 | P1 | Moshe | Versioned release packaging and reversible migration | No functional change claimed |
| RIG-0020.10 | P1 | David / Idris | Persist reviewed non-secret native machine configuration | No functional change claimed |
| RIG-0020.8 | P1 | David / Idris | Detect candidate isolation prerequisites in commissioning preflight | No functional change claimed |
| RIG-0020.9 | P1 | David / Idris | Provide governed recovery of expired sessions with unknown provider accounting | No functional change claimed |
| RIG-0022.1 | P1 | Idris | Defect and Git dashboard views | Git and observation views only |
| RIG-0023.1 | P1 | Khwarizmi | Improvement effectiveness and defect recurrence | No functional change claimed |
| RIG-0024.1 | P1 | David | Define deterministic excellence classification and scorecard contract | No functional change claimed |
| RIG-0024.10 | P1 | David | Coordinate cross-project work and reference-based context | No functional change claimed |
| RIG-0024.11 | P1 | Khwarizmi | Add Coordination Intelligence and deterministic inefficiency analysis | Checkpoint and claim display only |
| RIG-0024.2 | P1 | Khwarizmi | Add engineering excellence scorecard to delivery intelligence | No functional change claimed |
| RIG-0024.3 | P1 | Idris | Add verified execution optimization and workflow analysis | No functional change claimed |
| RIG-0024.4 | P1 | Solomon | Harden enterprise execution identity, isolation and supply chain | No functional change claimed |
| RIG-0024.6 | P1 | Khwarizmi | Establish repeatable engineering benchmark and drift programme | No functional change claimed |
| RIG-0024.7 | P1 | David | Define deterministic coordination contracts and event handovers | No functional change claimed |
| RIG-0024.8 | P1 | Idris | Add scoped ownership, capability discovery and deterministic fairness | No functional change claimed |
| RIG-0024.9 | P1 | Idris | Implement idempotent handovers, replay and side-effect reconciliation | No functional change claimed |
