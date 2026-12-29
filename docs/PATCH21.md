# Patch 21 • Local validation candidate

Apply once to the exact staged Patch 20F tree 2f5ff470b02a86d8e241df1e7663326f92f015ae. Keep both patches staged during regression. The original local history stays intact. A live controller needs a clean local commit. Remote publication and production promotion are separate decisions.

## Project delivery

The additional profile implements a local Python 3.12 command line that reads a JSON file and emits one JSON value. CSV commissioning and its existing recovery command remain separate. Do not supply a CSV session ID here.

Use a clean, independently versioned project under projects with at least one clean commit on main or master, no extra refs, remotes, ignored artifacts or custom Git policies. Use the Rig scaffold with a proposed PRJ-001 placeholder referencing the approved requirements. The existing requirements, architecture inventory and approved architecture decision must pass their normal validation. This profile supports one CLI and local library components, up to four components in a single atomic change to src/report.py. No arbitrary commands or extra dependencies are accepted.

Noah takes frozen examples from contracts/acceptance.json in that project. Map each approved criterion by its requirement ID and one-based position. Supply two to sixteen synthetic examples including both positive and negative cases. Inputs are literal text. Use only data suitable for transmission to the approved coding and review provider. The product processes inputs locally. The commissioning prompts contain the approved requirements, design and examples, and the review includes code and captured observations.

For a project with criteria to sum an array and reject non-arrays, the file could contain

```json
[
  {"id":"sum","criteria":["REQ-001:1"],"input":"[1,2]","json":3},
  {"id":"invalid","criteria":["REQ-001:2"],"input":"{}","error_contains":["array"]}
]
```

The examples must fit 3000 canonical bytes and the combined design, requirements and examples must fit 5200. Runtime review limits still apply. Avoid private data. Noah verifies exact typed JSON, exit status, empty error output on success, empty standard output on rejection, diagnostic terms and input preservation. Candidate code runs in the existing macOS sandbox after the network probe. A passing test does not substitute for Solomon's six review categories.

Use the design command for an optional Aharon proposal against an empty architecture inventory. It does not approve or write a decision. Follow the ordinary architecture review before preparing delivery. From the clean controller on the Mac, using an example project named totals, run

```sh
.venv/bin/python -m engine.project_package design totals REQ-001
.venv/bin/python -m engine.project_package prepare totals --decision ADR-001 --owner "Mohd Zeeshan Zakee"
```

Keep the returned session ID. Substitute it for JSON_SESSION below. Review the displayed plan before authorising. A goal lasts up to 48 hours from preparation. One approval covers up to two isolated implementation rounds and six subscription calls in total. There is no paid fallback or new authority on resume.

```sh
caffeinate -i .venv/bin/python -m engine.project_package start JSON_SESSION
.venv/bin/python -m engine.project_package status JSON_SESSION
.venv/bin/python -m engine.project_package resume JSON_SESSION
```

To permanently stop future effects for that goal, use `python -m engine.project_package revoke JSON_SESSION`. The central local owner controls also support status, resume and revoke. They cannot create or approve a package. Revocation cannot reverse completed effects. A retained claim blocks takeover of the same baseline. There is no automatic claim release after expiry or revocation. Preserve the evidence for reconciliation.

David checks the registered decomposition. Idris implements in an isolated branch. Noah tests before and after integration. Solomon independently reviews both. Moshe gates integration and the release candidate. The development integration skill performs the fast-forward in a separate worktree. A failed example or repairable finding may consume a second round. Revocation, ambiguous effects, inadequate standalone evidence, security findings, stale inputs and budget failures stop execution. The project checkout, authoritative backlog and remote branches are never promoted by this command.

## Delivery Intelligence

Central analytics reads up to 100 recent local JSON package directories and checks historical outcomes against the merge and release receipts. No examples, source code, filesystem locations, raw provider responses or project lessons are sent to other workspaces. Historical observations do not confer authority or prove the current worktree is unchanged.

To import unpacked trusted local CI artifacts, provide a canonical directory with one artifact folder per entry, at most 100. Run `python -m engine.ci_insights ingest /absolute/path/to/inbox`. Each item goes through the existing retained report verification. Rejected entries use zero-based indices in sorted directory order and cause a nonzero exit. Valid observations are retained. This command does not fetch from GitHub or approve release.

## Acceptance still required

Run the full Python and Node suites on the combined tree. Run the two browser checks under tests/study with Playwright and Chromium. Validate a fresh project on macOS with real provider accounting, post-integration review and safe interruption. Verify that controls are central-only and that the original project HEAD remains unchanged. The portable Git tests use controlled coding, review, planning and sandbox substitutes. They cannot establish live acceptance.

This increment does not implement free-form application adapters, autonomous ADR approval, unconstrained test generation, independently deployed multi-story scheduling, cross-project knowledge publication, automatic GitHub polling, or production deployment. Accessibility and M3 performance sign-off remain open. No backlog item is marked verified by this patch.
