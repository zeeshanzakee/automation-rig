# Automation Rig showcase — RIG-0005.36

Run these guided use cases in disposable workspaces after the relevant agent
commissioning and supported platform checks. Use real independently reviewed
grants, existing monitoring, and a bounded subscription model for semantic
steps. Retain exact request, plan, requirements revisions, execution IDs,
commit, test evidence, token/cost records and human verdict. No customer data.
Do not call a scenario passed merely because its component tests are green.

| Scenario | Demonstrate | Observable acceptance |
|---|---|---|
| A. New project | Ask Adam for a new disposable project, then Mary to clarify a small CSV reporting app. | Correct workspace; ambiguous text asks questions; reviewed requirements only, no silent assumptions; deterministic steps use zero AI. |
| B. Change an existing requirement | Request conflicting privacy/latency constraints and a changed reporting output. | Mary exposes conflicts and proposed criteria; independent approval bound to exact revision; history preserved; David sees impact without Mary rewriting backlog. |
| C. Dependency bottleneck | Two dependent stories, one manually held and a second held only for an unverified dependency. | No premature dispatch; once independent predecessor verification arrives, David recalculates full DoR and releases only the dependency hold; manual hold remains. |
| D. Delivery from request to release | Implement a small CSV report with a deliberately failing test, then fix it. | Aharon, David, Idris, Noah, Solomon, Moshe and Khwarizmi leave role-specific trace, tests, independent quality/release and reusable knowledge; no skipped gates. |
| E. Low-token repeat and CI | Repeat an unchanged request and compare deterministic versus authorised semantic work; merge a reviewed PR. | Replay has no second mutation/invocation; actual token and cost analytics; exact-tree CI inheritance plus smoke or fresh full fallback. |
| F. Cross-platform | Run supported scenarios on macOS and Linux; portable lane on Windows and actual machine UAT when available. | Actual results by platform, explicitly distinguish blocked Windows native candidate execution from portable passes. |

Demo scripts, sample fixtures, dashboard presentation and operational results
are deliverables of the canonical scenario item, not a second backlog. Scenario
D and full operational showcase wait for all relevant roles, independent
native acceptance and permissions; record blockers and resume rather than
fabricating evidence.

For scenario A and D (RIG-0005.37), additionally demonstrate the chain
Mary's approved requirement -> Aharon's exact template or semantic proposal
-> independently reviewed ADR -> David's current traceability receipt.
Show a rejected dependency cycle and stale requirement revision; confirm
no story advances just because the ADR is approved. Runnable UAT fixtures
and actual end-to-end operating evidence remain RIG-0005.36.

## David and optional Sarratum journey
Demonstrate approved ADR to non-dispatchable proposal, independent backlog append, dependency plan and recorded progress. Exercise missing authority, stale revision and manual-block preservation. Sarratum is proposed in RIG-0005.39; see docs/SARRATUM_COMMISSIONING_PLAN.md for deterministic visual checks, then test approved design-to-implementation evidence in the Idris/Noah and Solomon stages.

## Contract-linked review rehearsal

The disposable integration fixture documented in
[PROJECT_INTEGRATION_REVIEW.md](PROJECT_INTEGRATION_REVIEW.md) exercises
scenario D's registered role-to-role contracts including optional Sarratum.
It is a repeatable zero-provider rehearsal, not completion of scenario D:
actual project-native candidate testing, independent acceptance, publication,
and persisted knowledge remain separate operational UAT obligations.

### Runnable rehearsals (Operational Patch 3)
Use `python -m engine.showcase list` and `python -m engine.showcase run --scenario all --work-dir /absolute/disposable-directory` (add `--portable` for portable lane). A fresh isolated exact checkout runs a fixed scenario selection of contract-aware pytest cases and retains strict JUnit plus rehearsal receipt. This is fixture evidence, not live native acceptance. For actual guided demonstration use the supplied `templates/showcase/csv-new-project.json` and `sample.csv`, and the owner steps in [Operational Patch 3](OPERATIONAL_PATCH_3.md). No provider authentication or real project release is implied.
