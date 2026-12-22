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
