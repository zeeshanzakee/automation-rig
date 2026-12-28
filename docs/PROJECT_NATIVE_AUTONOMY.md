# Project-native bounded delivery — CSV commissioning pilot

Canonical work: RIG-0005.38 (planning reconciliation), RIG-0005.40
(project implementation and testing), RIG-0005.41 (quality and release),
RIG-0005.26 (integrated native acceptance). This is an implemented bounded commissioning lane; this document alone does not grant authority or certify native acceptance.

## Ownership

David owns the deterministic lifecycle and checkpoint sequencing. Adam, Mary
and Aharon establish the exact approved workspace, requirements and architecture
revisions. David resolves the existing proposed intake scaffold against the
approved ADR, manages dependencies and fixes the edit/test scope before dispatch.
Idris proposes and implements code in the isolated project worktree. Noah
independently executes the mandatory tests. Solomon independently reviews the
candidate and actual Noah evidence, including semantic findings.

David then requests integration through Moshe. Moshe owns the integration and
release decision path, using the registered technical Git capability (SD-063
and SD-064); Idris remains technical Git operator where the existing binding
requires it. The registered project-aware bindings preserve that distinction.
David routes the integrated commit back to Noah for an independent full
project regression. Solomon evaluates *that* evidence, and only then can Moshe verify a release-ready candidate. David retains the exact proposal and stage receipts; this commissioning lane deliberately does not advance the authoritative backlog. No automatic
promotion to production or push to remote is implied.

## First project

Use the existing showcase-csv approved REQ-001/REQ-002 and ADR-CSV-001.
The planner reconciles the exact untouched PRJ-001 intake placeholder into a
package of two proposed stories, preserving its ID and complete preimage.
The library precedes the CLI. Existing authored work, incoming dependencies,
ownership, evidence or non-proposed lifecycle must fail closed. The existing
append approval must not authorise the distinct reconciliation operation.

David's registered decomposition now returns `native_pilot_proposal` for the
exact CSV scaffold and ADR. This freezes two editable files, the role order,
a 48-hour maximum, three source revisions and the synthetic test plan digest.
The proposed interface is `aggregate(csv_text: str)` and
`python -B src/csv_report.py INPUT.csv` with a JSON array of category, amount
(decimal string) and currency (AUD); nonzero exit, empty stdout and actionable
stderr on invalid input. This shape is still subject to the eventual one-goal
authorisation; it is not silently asserted as approved by the ADR.

Noah's independent acceptance plan must cover all of the following using
synthetic inputs, not customer data:

| Requirement | Observable independent verification |
|---|---|
| REQ-001 | Multiple rows grouped by category; sample books 20.00, food 8.00 AUD |
| REQ-001 | Decimal exactness (0.10 + 0.20), two-decimal representation |
| REQ-001 | Malformed row rejected, actionable row number, no partial report |
| REQ-001 | Execution in an actual no-egress sandbox; input SHA-256 before/after unchanged |
| REQ-002 | Missing/empty/whitespace-only category rejected |
| REQ-002 | Negative amounts reduce total; identical records counted separately |
| REQ-002 | Alphabetical order; trim whitespace but preserve case |
| REQ-002 | Fractional precision beyond two decimals rejected |
| REQ-002 | Missing columns and invalid amounts identify the issue; row, column and reason for invalid amount |
| REQ-002 | A valid prefix followed by any invalid record produces no partial output |

`engine/project_pilot.py` defines 14 synthetic cases and a pure host-side
oracle, frozen outside Idris's editable scope. It rejects missing/duplicate
cases, wrong currency/type/order, partial output, missing diagnostics and changed
input bytes. The oracle alone does not attest execution or isolation. Noah's registered project runner collects actual isolated process observations, verifies source and input identity, and calls the same oracle before and after integration. Network denial must be established by native isolation,
not by a mock or source string search.

## Single-goal authority model

One owner approval for a maximum of 48 hours binds workspace/repository identity,
initial project commit and clean source inventory, requirements/ADR/backlog
revisions, exact task/test scope, authenticated controller identity, provider
route and aggregate implementation/review budgets, separate role
capabilities and the destination integration ref. The approval does not waive
permission checks, independent quality, exact commit binding, tests, or release
gates. Never convert a model's self-assertion into human approval.

Use the existing registered dispatcher, authoritative grant/approval stores,
central gateway and execution state ledger. Generate output-derived exact
scopes only from the already-authorised plan and genuine upstream receipts.
A successful effect must be reused, not repeated. Unknown provider effects or
ambiguous Git/FS effects must stop for reconciliation, not automatically
retry. Expiry, cancellation, unsupported host, drift, non-waivable quality
failures and out-of-scope work remain mandatory stops.

## Operational pilot

The new owner-side command is `engine.project_native`. It is not a general
project execution API: only the initial approved, dependency-free showcase CSV
workspace and the two-file package described above are eligible. It uses the
registered David decomposition, Idris code and Git skills, Noah native process
runner, Solomon structured review, and Moshe release gate. Each stage is
authorised from the exact parent goal and completed upstream receipts, and
persisted through the registered execution ledger. Independent reviews are
actual separate subscription calls; they cannot bypass test, scope, commit,
authority or accounting gates.

Run from the clean, committed local controller on the supported Mac:

```sh
export RIG_CODEX_AUTH_HOME="$HOME/.local/automation-rig-codex-auth"
export RIG_CODEX_NODE_EXECUTABLE="$(command -v node)"
.venv/bin/python -m engine.project_native prepare --owner "Mohd Zeeshan Zakee"
.venv/bin/python -m engine.project_native start <session_id>
```

Review the goal, including the approved ADR and exact project files, test plan,
model route and limits; enter the displayed goal digest once. The 48-hour
maximum authorises one coding call and two separate Solomon calls, CLI
subscription only, no paid API fallback, no automatic retry. The input
reservation is 16,384 per call; output reservations are 6,000 for coding and
2,048 for each review. Reported overrun or unknown effects stop execution.

Use `status <session_id>` to see persisted stages and the final receipt;
`resume <session_id>` reuses only successfully completed receipts while
authority is live. Ambiguous/failed effects require reconciliation; no provider
replay or automatic extension. `revoke <session_id>` records a durable stop;
in-flight native processes also recheck authority. The pilot uses an exclusive
project claim; failed or completed claims are retained for operator review.

Unborn repository: the goal includes seeding exactly the previously reviewed
local scaffold in its independent Git repository before creating an isolated
candidate. Otherwise it requires one clean initial project commit, no extra
refs or custom Git configuration. No customer CSV is sent to a provider.
The final integration branch is not automatically promoted to project main,
pushed to remote, or accepted into the production lifecycle. The original
project documents and checkout remain unchanged except for the explicit initial
seed commit, if required.

## Acceptance limits

The portable regression exercises registry/contract resolution, exact authority,
fixture oracles, real scoped Git operations and synthetic test/review gate
sequencing. It cannot attest actual macOS isolation or live provider
invocations. The actual Mac run must return `release_candidate_ready` with
three settled provider attempts, independent passing tests on both exact
source snapshots, two Solomon reviews and the Moshe release receipt.
Commissioning references remain pending until native evidence is reviewed.
General-purpose project execution, automatic corrective loops, cross-platform
native parity, promotion and authoritative backlog lifecycle reconciliation
remain outside the pilot. No security or quality waiver is authorised.

## Test failures and retained candidate recovery

David records the failed test receipt as an incident routed to independent
Solomon triage. A failed assertion alone does not establish an Idris defect.
Noah owns correction of incorrect test expectations; Idris owns confirmed
implementation defects. The trusted test oracle lives outside the candidate
scope, so neither project code nor a review model may silently relax it.
Unknown provider effects, expired authority and ambiguous mutation remain stops.
General automated Solomon failure classification and bounded corrective
dispatch are not implemented by this narrow recovery lane.

The original invalid-amount test incorrectly required the literal word
"invalid" despite REQ-002 requiring an actionable row, column and reason.
The oracle now also accepts "expected a decimal number"; rejection, empty
stdout, row/column checks, and unchanged input remain mandatory. The old
test plan can be reconstructed for proof only, never executed as a new goal.

After committing the correction as the direct successor of the failed goal's
controller, use:

```sh
.venv/bin/python -m engine.project_test_recovery prepare csv-OLD --owner "OWNER"
.venv/bin/python -m engine.project_test_recovery start csv-NEW
.venv/bin/python -m engine.project_test_recovery status csv-NEW
.venv/bin/python -m engine.project_test_recovery resume csv-NEW
```

Preparation verifies the exact previous failed receipt, original completed
planning/preparation/implementation, unchanged retained files and original
workspace, and settled provider accounting. A fresh 48-hour recovery digest
authorises two Solomon reviews, zero coding calls, all 14 Noah cases before
and after integration, and Moshe's exact release gate. The old plan and
accounting are preserved; the old execution is not replayed. The old owner
authorization is stopped if still live, and a distinct immutable recovery
claim binds the retained candidate. No automatic retry of ambiguous effects,
backlog transition, promotion or push is authorised.

## 19D — correcting a retained CSV review

From the clean controller immediately following 19C, run
`python -m engine.project_correction start csv-7b2aeed58f5a4545`.
The printed session ID identifies this continuation. One APPROVE binds the
retained source, review, controller, scope, two isolated coding attempts,
up to three independent reviews and a 48-hour window. No paid fallback,
automatic promotion, push, or backlog lifecycle update. Use status, resume
or revoke with the **new** ID. Resume reuses completed effects. A failed
review is still a failed review when read from the ledger.

David accepts a verified contract finding with optional coverage/traceability
evidence gaps. Noah runs 19 frozen cases, including bare quotes, malformed
multiline records starting at line 3, valid multiline records, escaped quotes
and quoted commas. The convention for this trial is that a bare quote is
malformed and the record starting physical line identifies the row. The
synthetic fixture observations and source binding are verified before Solomon
reviews them. Only scoped synthetic observations are included in model input.
A second round is permitted for a repeat qualifying contract finding or
a proven rejection confined to the five new controls. Other test failures,
security or permission findings, ambiguous effects, exhausted budgets and
failed integrated acceptance require escalation. No agent edits its oracle.
The existing registered development skill performs technical Git operations
under Moshe's gate. A successful result is an isolated release candidate.
This commissioning lane retains its immutable correction claim after use.
