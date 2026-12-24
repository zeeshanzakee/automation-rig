# Exact-source regression optimisation (RIG-0005.35)

- Every PR: mandatory full macOS and Ubuntu suites, strict JUnit, exact identity
  manifest and current Windows portable tests. Pip downloads are cached;
  durations are collected. Preflight remains mandatory.
- Main merge: attempt to inherit an independently reviewed green PR run's
  full results only if the merged commit, two merge parents, tree, workflow,
  same-repository PR, runner job and attempt, image/Python/package fingerprint
  and report digest/count match exactly. A fresh bounded smoke must pass.
  The inherited report is byte-identical and **not** a newly run full test.
  A separate metadata file and fresh smoke report identify the provenance.
- Any mismatch (including squash/rebase, changed runner image, missing
  artifact, missing permissions, or unavailable GitHub API) automatically
  runs the full suite instead. No reuse for manual, nightly or PR runs.
- Windows stays a fresh portable run for every event. Nightly scheduled full
  regression is independent of main's concurrency group.
- No relaxation of mandatory tests, native quality/acceptance, or approval
  controls. This optimisation is for external GitHub CI evidence only.

First actual GitHub delivery will validate the reuse path. Savings depend on
runner availability and identity. This contribution collects slow test
durations; safe fixture-aware parallel sharding and risk-based selection
are tracked for later evidence-backed optimisation, not enabled blindly.

RIG-0005.37 correction: the Mary PR passed all three runner lanes; its
post-merge jobs selected full fallback. A depth-one GitHub checkout can
hide parents from traversal commands such as `git show --format=%P`.
The exact immutable raw commit headers now supply the parent IDs, with a
real shallow-clone regression on all runner lanes. All existing exact
reuse checks remain mandatory, and the smoke and Windows suites include
Aharon's portable cases. The next GitHub merge will verify whether reuse
actually occurs; no measured speedup is claimed yet.

David commissioning adds five portable smoke cases (19 total), two native cases, a full floor of 1179 and 63 Windows portable cases. No reduction of existing gates. Reuse must still match exact environment and source identity.

Six-agent commissioning: seven additional portable smoke/Windows cases (26 smoke, 70 Windows) and six native registered-skill cases (1192 full floor). No reduced gate.

## Runner availability and runtime limit (PR #13)
The previous Linux job was cancelled at the 45-minute job limit, while the
macOS job was cancelled and Windows passed. Both full lanes now allow 90
minutes. The two full platform jobs and the portable Windows job remain
parallel; no tests, thresholds, mandatory evidence, or approvals are removed.

Hosted runners remain the default. For an owner-controlled private repository,
an isolated, preferably ephemeral macOS GitHub Actions runner with labels
`self-hosted`, `macOS`, `rig-macos-isolated` can be registered using GitHub's
repository Settings > Actions > Runners. Provision it in a disposable isolated
VM/account with no personal, production, provider, signing or broad Git
credentials, no access to the operator's Rig state, and no untrusted jobs.
Follow GitHub's official setup and remove/rotate registration on retirement.
After validating that the runner is isolated and online, the repository owner
may set the Actions repository variable `RIG_MACOS_RUNNER=isolated` **before
starting or retrying a workflow**. Otherwise leave it unset. This routes only
same-repository main-targeted rig/contribution PRs and pushes to main to the
isolated Mac; forks, manual and scheduled runs remain hosted. Delete the
variable to restore hosted selection. No automatic runner provisioning or
credential registration is performed. The job name and required checks stay
the same. Actual runner OS and environment are verified. Local execution is
real GitHub CI, not a manually manufactured check or admin override.
Self-hosted evidence is never reused after merge: a new full run is required.
Hosted exact-identity reuse with a fresh smoke remains unchanged.

The owner approved the local-runner alternative; selecting it still requires
the separate runner isolation and repository variable configuration. Actual
hosted and local lane UAT remain pending. Safe within-platform fixture-aware
sharding remains tracked in RIG-0005.35; extra jobs are not introduced until
timings and shared-state isolation justify them. This correction does not
claim full operational E2E or native acceptance.

## Operational Patch 1 — parallel bounded regression

PR and full fallback on both macOS and Ubuntu now allocate **one hosted
runner per OS**, then run two independent pytest processes. This intentionally
avoids multiplying scarce macOS runner allocations or introducing a new
Linux aggregation job. Initial Linux multi-runner sharding is deferred until
real wall-clock and queue evidence establishes it helps. Windows retains its
fresh portable lane. The exact-tree/runner full-evidence reuse plus fresh
smoke path is preserved.

Collection occurs against an isolated exact checkout. Complete test modules
remain intact to preserve class/module fixtures. The planner balances by
previous successful JUnit module time if available; otherwise test counts.
Each subprocess has its own shallow detached clone, home, temp, cache,
configuration and Automation Rig state; Git remote is removed, and provider,
GitHub and operator environment secrets are not inherited. The subprocess
runs only the collected module set. Strict JUnit must exactly match each
planned identity, and all shards must be present, passing and disjoint.
Full evidence binds the actual collection, report hashes and merged XML to
the source commit/tree. Missing or duplicate tests, failed workers, missing
XML, and changed retained reports block; never synthesize or repair passes.

On a committed clean checkout, to benchmark full regression locally (two
workers; the build Mac has 8 GB RAM):

```sh
cd ~/AutomationRig/rig
work="$(cd ~/AutomationRig && pwd -P)/regression-$(date +%Y%m%d-%H%M%S)"
.venv/bin/python -m engine.ci_parallel --workers 2 --work-dir "$work" \
  --output "$work.xml"
```

Optional `--previous-junit /absolute/previous-passing.xml` is a scheduling hint
only. On a failed local run with a retained plan, repeat the exact command
with `--resume` to reuse only intact passing shard receipts for the same
source, Python/dependency environment, collection and plan. This does not
reuse arbitrary local evidence in GitHub; GitHub retries operate on failed
platform jobs. Retain the failed attempt log and investigate failures.
A new result must not overwrite an existing aggregate. Do not use on
untrusted projects or a credential-bearing shared runner.

The target is 1207 strict full cases on each Unix platform, 83 Windows
portable cases, and 39 fresh reuse smoke cases. The local fixture tests
actual concurrent pytest subprocesses with isolated state. Full-suite
independence, runtime, memory use and speedup must be measured on the real CI
lanes; no numerical speedup is promised. If worker interactions expose
hidden dependencies, repair the fixtures or keep affected modules serial
with full evidence rather than dropping cases.

## Operational Patch 3
Resource-aware 1–5 within-runner workers; exact source and full collection retained. Explicit owner ceiling via RIG_CI_MAX_WORKERS (1–5), memory/CPU observation and 15-second count-only progress. Samples are lab observations, not quality evidence. Slow test durations and recorded full wall time can be imported from verified retained CI artifacts into central-only Delivery Intelligence. No speedup claim before real CI comparison. See OPERATIONAL_PATCH_3.md.
