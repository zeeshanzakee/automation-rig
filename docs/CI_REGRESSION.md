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
