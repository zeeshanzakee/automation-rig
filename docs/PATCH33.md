# Patch 33 • Review implementations already in the Rig

The first review covers 13 stories and 64 acceptance criteria. It opens no coding task. Regression prepares observations. Solomon makes an independent technical assessment through the registered quality skill. A separate owner action can record the positive decisions in the canonical backlog.

## Scope and changes

| Story | Criteria | Implementation and evidence |
|---|---|---|
| RIG-0005.4 | AC1–4 | Existing workflow and ledger controls with an additional isolated test for unknown and planned tools, false predicates, mandatory permission checks and idempotent execution. |
| RIG-0001.22, .24, .32, .36 | AC1–5 each | Architecture, core, process and requirements. Preserve original criteria and check the registered declarations and trusted bindings. |
| RIG-0001.23, .26, .27, .28, .30, .31, .39 | AC1–5 each | Code, documentation, evidence, filesystem, knowledge, metrics and vector. AC3 retains review of active declarations and documented planned designs. Each original text and tool list points to the new implementation story. The other criteria remain in place. |
| RIG-0001.50 | AC1–5 | All 38 planned tools carry explicit permissions, side effects and recovery. Validate both directions of the split, exact vocabulary, negative probes, effect consistency and continued inactivity. |

The seven planned counts in table order are 7, 1, 4, 5, 3, 8 and 10. Fifteen declare manual reconciliation. Twenty-three declare no side effects and recovery of none. All 38 have a null entrypoint. The catalogue covers 79 tools across 11 families, including 12 additions to the 67 originally listed. Its remaining 26 flags describe 12 additions, 10 tools with no registered skill path and five historical permission differences. One tool has two flags. These counts do not represent open stories.

The new story is P1 under EP-0001 and MS-0.1. Its implementation is supplied here. Its initial lifecycle is proposed pending an actual review. The canonical requirement, acceptance, test, trace, epic, milestone and dependency records are updated. The original 98-story matrix keeps its historical scope. The new story is outside that matrix.

The existing-work route extends RIG-0007.32 and RIG-0004.13. Both remain subject to their own full scope. This patch makes no decision about their completion. The protected routine coding allowlist and normal execution planning rules are unchanged.

## How the review works

1. Run the ordinary full local regression with the opt-in capture option below. The runner checks the actual inventory and JUnit identities and requires the test run to complete successfully. Its existing immediate run checks stay in place. Capture writes one private book of scoped evidence to the operator state directory under `story-runs`. Keep the original regression folder as well. Only the 13 named recipes are eligible. Each recipe connects the ordered criteria to actual passing test names, observed checks and the JUnit report identifier.
2. Inspect a packet with `plan`. The story review reads its own criteria. It does not test predecessor status, evidence age, or the current repository tree against a historical test tree. A later local commit does not invalidate the packet. Changing that story's AC text requires a review of the new criteria. The input identifiers prevent substitution of evidence, approvals and receipts. The structured host's existing source_fingerprint field identifies the supplied review packet. It never triggers a scan of the repository for this review.
3. The owner can authorise a limited batch. The registered `quality.interpret_review` skill uses the existing `solomon.review` workflow, isolated OpenAI subscription CLI route, machine policy, gateway and accounting. It receives only the selected evidence reports, output contract and review instructions. It receives no checkout, raw logs, credentials, editable scope or live operational authority. The CLI's existing diff field explicitly says this is an existing implementation with no change requested. MiniLM remains a local embedding model and supplies no quality verdict.
4. Each selected story has a separate execution key. The approval binds the actual packet, route, host and temporary scope. Active inventory denials still win. The owner sees the aggregate session limits and the per-call limits before confirmation. The gateway reserves each call within the session and records actual usage. There are zero automatic retries and no paid API fallback. An execution, accounting or dispatch fault stops further calls. A negative technical judgment leaves the story open and permits independent judgments on the others.
5. Status and recording reconstruct judgments from private completed skill checkpoints, matching owner approvals, invocation and session settlements, and the usage ledger. Six review categories must be supported. Coverage must cite the exact report once per criterion in order with distinct explanations. Missing, partial, denied, unaccounted and substituted outcomes cannot close a story. A draft worksheet is never an input to recording.
6. Only the owner-confirmed supported subset is written, in one locked atomic update on a clean, separate `rig/accept-*` worktree. The controller, execution branch and main remain untouched. A delivery hold solely for an unverified dependency is preserved in the receipt history and removed from the accepted leaf. Other holds, active claims, cancellations and existing decisions remain protected. Concurrent changes stop the write. The record contains reviewer, role, execution and approval references, criterion verdicts and test citations. Full rationales and owner details remain private. The public lifecycle becomes verified with evidence_status independently_accepted. Current build tests, operational acceptance and release controls remain separate.

This is a local trust boundary. Protect the checkout, operator account, private state, approval database and original test outputs. The record is not a remotely attested signature. The machine running status and recording needs the original private state to reconstruct the decision.

## Local test and review

The Mac bundle runs the full capture automatically in test mode. For a standalone application, use the tested branch's working directory, the Rig virtual environment and a clean staged or committed patch. A separate private folder is required for each run.

```bash
umask 077
PY="$HOME/AutomationRig/rig/.venv/bin/python"
RESULT="$(mktemp -d "${TMPDIR:-/tmp}/rig33-regression.XXXXXXXX")"
(umask 022; "$PY" -B -m engine.acceptance_run run "$RESULT" --retain-stories)
node --test tests/study/*.mjs tests/canvas/*.mjs
"$PY" -B -m engine.acceptance_run inspect "$RESULT"
export RIG33_RUN="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["run"])' "$RESULT/story-run.json")"
```

For the initial review, stay in the same terminal and trusted controller. The bundle prints the exact export line for RIG33_RUN. The ordinary regression, inventory, audit, offline plan and committed showcase have no live provider effect.

```bash
PY="$HOME/AutomationRig/rig/.venv/bin/python"
"$PY" -B -m engine.existing_work plan --run "$RIG33_RUN" --story RIG-0005.4
```

### Optional live assessment

Use a reviewed clean committed controller. For a newly trusted local branch, readiness requires the same private host configuration as [operational commissioning](OPERATIONAL_COMMISSIONING.md) and [machine policy](PATCH30-MACHINE.md). Use the Mac sandbox, trusted Codex executable, existing dedicated login, machine-specific Node configuration and a private inventory authorising the Luna OpenAI subscription-default CLI interpret route. Do not copy tokens, the ordinary Codex login, grants, state or database files into a checkout.

Run `prepare` only for first use. It asks before creating any missing private execution or approval stores and an empty per-checkout permission inventory. It never authorises a model, grants a permission, replaces an existing inventory or fabricates a prior review. A missing file in an existing policy directory requires recovery. The `check` command performs no invocation and proves configuration only.

```bash
OWNER="$(id -un)"
"$PY" -B -m engine.existing_work prepare --run "$RIG33_RUN" --all --owner "$OWNER"
"$PY" -B -m engine.existing_work check --run "$RIG33_RUN" --all
```

Only proceed after checking the facts and limits. You can replace `--all` with one or several `--story RIG-...` arguments on each command. A live review of all 13 can use up to 13 subscription invocations. The per-call limits are 16,384 input tokens, 2,048 output tokens, 16,384 local context bytes and 120 seconds. Full-batch limits are 212,992 input tokens, 26,624 output tokens and 39 minutes. The maximum metered API exposure is zero. Subscription usage is still recorded. Confirm only at the interactive prompt. Press return without typing the phrase to cancel.

```bash
"$PY" -B -m engine.existing_work review --run "$RIG33_RUN" --all --owner "$OWNER"
"$PY" -B -m engine.existing_work status --run "$RIG33_RUN" --all
```

Exit 2 means some selections remain open or need attention. Read the individual results. Status never retries a provider. Review only the remaining untouched stories if a batch was interrupted. Preserve an uncertain invocation for operator reconciliation. Do not reuse an execution or start another run to conceal an unknown outcome. An expired grant cannot authorise a new action. Its expiry alone does not invalidate a settled historical result.

### Optional owner recording

From the same controller, make a new, empty linked branch of the same repository. Inspect status first. If using a pre-existing acceptance worktree, supply its clean absolute path and skip worktree creation. Run RECORD only after reading the actual decisions. A partial result can record supported stories and return exit 2 for the others.

```bash
TARGET="$HOME/AutomationRig/worktrees/accept-33"
git worktree add -b rig/accept-33 "$TARGET" HEAD
"$PY" -B -m engine.existing_work record --run "$RIG33_RUN" --all --target "$TARGET" --owner "$OWNER"
git -C "$TARGET" diff --check
git -C "$TARGET" diff -- rig-build/backlog.json
```

The change is local and unstaged. Review the diff, keep the private receipts and use the ordinary change-review process to integrate the accepted records. A rerun against the same target identifies existing records without duplicating them. The controller's status reflects the controller's own backlog until the change is integrated. There is no automatic commit, publication, new coding session, integration or release.

## Outstanding work

The two cancelled stories RIG-0007.7 and RIG-0007.8 stay cancelled. RIG-0008.6 remains unresolved with no retry. The three reporting stories RIG-0009.25 through RIG-0009.27, the live Equipment Desk trial, visual baseline review, native commissioning and release decisions remain separate. A passing fixture showcase provides no live acceptance.
