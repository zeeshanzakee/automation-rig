# Native Rig Build from Terminal

## What this runs

`engine.native_delivery` takes one to three explicit implementation stories from the canonical Rig backlog. It sends a single finite goal through the existing operator session and registered David, Idris, Noah and Solomon paths. Each story needs current evidence, separate independent decisions and a verified local integration before the next story can depend on it. A completed session does not publish an integration, release a claim, change stable or authorise release.

This is an owner-operated macOS path. Project briefs, an offline rehearsal and the subscription CLI exercise different capabilities. A rehearsal does not demonstrate that the native provider can run, that the Mac sandbox works or that any story has passed independent acceptance.

## Before spending authority

Use the reviewed, clean committed controller and its approved virtual environment. Follow [the machine setup](OPERATIONAL_COMMISSIONING.md) for the private state directory, dedicated CLI authentication home, machine identity, original trusted runtime grants, model inventory and remote coordination. Unconfigured machine policy preserves the existing model routing. An opted-in machine policy must match the reviewed plan. Use the same controller, account and private state throughout a session.

The following read-only commands show local readiness and the proposed queue.

```sh
PY="$PWD/.venv/bin/python"
"$PY" -m engine.operational_commission status
"$PY" -m engine.native_delivery queue
```

Read the disposition, remaining work and individual criteria before selecting any code changes. A `verify_first` story can already have the feature. Check its actual remaining gap before spending another invocation. Published work pending native reconciliation is withheld. A candidate means planning inputs exist. Live model availability, actual mappings, permission, claim and independent acceptance are still checked in their own stages.

## Create a private plan

Use an existing clean linked worktree at the reviewed source commit or create a new one. These commands create local directories and one Git worktree. Run them from the clean approved controller. Use a separate name for each goal.

```sh
WORKSPACE="$HOME/AutomationRig"
BATCH="$(mktemp -d "$WORKSPACE/worktrees/native.XXXXXXXX")"
TREES="$BATCH/trees"
SOURCE="$BATCH/source"
mkdir -m 700 "$TREES"
git worktree add --detach "$SOURCE" HEAD
"$PY" -m engine.native_delivery queue --source "$SOURCE"
```

Set `STORY` to one reviewed candidate ID. Repeat `--task` with one or two other explicit IDs for a batch, including any required eligible predecessor. The native planner derives the smallest applicable set of milestones, orders the admitted stories and scopes David's planning permissions to that set. Every story receives its own task scope. Overlapping changes run serially. Scope drift or a failed required gate can stop the batch. Use one story when corrective handover is likely.

The values below illustrate per-invocation caps plus a session duration in seconds. Adjust them before preparing the plan to match the private inventory and the actual task. A failed or unsupported route needs review.

```sh
"$PY" -m engine.native_delivery prepare \
  --source "$SOURCE" --workspace "$WORKSPACE" --trees "$TREES" \
  --task "${STORY:?Set STORY to a reviewed canonical ID}" \
  --author-name "$(git config user.name)" --author-email "$(git config user.email)" \
  --input-tokens 10000 --output-tokens 3000 --seconds 180 \
  --duration 10800 --max-context-bytes 40000 --remote origin
```

`prepare` writes a private preview. It grants nothing, makes no claim and invokes no provider. Inspect the listed preview file and digest, especially the exact paths, baseline, role grants, coding model, budgets and expiry. If a dependency is deferred, its coding context is built only after the prerequisite is verified. Never edit generated authority files. Prepare a fresh plan for a changed scope.

## Run and review

Set `SID` to the returned session ID. The next command can record owner authority, write coordinated Git claim refs to the selected remote, invoke subscription coding, execute candidate code in the approved isolation backend and create local commits. It requires an explicit interactive confirmation. An active claim remains held after local completion until separate reviewed publication or abandonment.

```sh
"$PY" -m engine.native_delivery start "${SID:?Set SID to the reviewed session ID}" --guide
```

With `--guide`, the terminal asks for each required independent decision. Inspect Noah's real test evidence and the authorized candidate delta. For each category, provide an explicit verdict, the evidence reviewed and the rationale. Review the exact Git source and target before approving integration. After integration, review the postcheck and every acceptance criterion before independently accepting the story. The reviewer must be independent of implementation. The reviewed facts and digest are rebuilt at endorsement. A repeated decision, a changed source or any other exception stops guided progression. Press Enter at a decision to leave it open.

Without `--guide`, the runtime returns at the first required decision. Use `review` for one endorsement, or `review --resume` to continue immediately after that endorsement. A return code of 2 with an independent approval reason means the associated gate is still waiting. An interrupted session continues under its original ID, preserving settled effects.

```sh
"$PY" -m engine.native_delivery status "$SID"
"$PY" -m engine.native_delivery review "$SID" --resume
```

## Controls and handover

Run one applicable command at a time. Request pause or cancellation from another terminal while the session is running. The runtime checks active authority and observes requests at safe boundaries. Cancellation is terminal. Recheck status before resuming. A pending, unknown or overrun provider effect, revoked authority, expired goal or retired session requires a separate review.

| Command after `"$PY" -m engine.native_delivery` | Effect |
| --- | --- |
| `pause "$SID"` | Ask the registered runtime to record a pause. |
| `cancel "$SID"` | Ask it to cancel without discarding historical evidence. |
| `resume "$SID" --guide` | Revalidate and continue the same finite goal. |
| `status "$SID"` | Read the latest persisted checkpoint, blockers, recorded claims, budget and receipt IDs. |
| `handover "$SID"` | Include role observations, Noah's test counts and local commit identities. |
| `rework "$SID"` | Read explicit feedback and prepare one eligible corrective proposal. |
| `retain "$SID"` | Prepare a zero-provider successor for a supported expired, tested candidate. |
| `recover-overrun "$SID"` | Prepare an exact zero-provider recovery for a settled corrective overrun. |

A completed dispatch can report failed tests. Inspect the recorded observation as well as dispatch status. Local claim information does not establish current remote ownership. Status and handover never fetch or modify claims, publish or grant authority.

The last three commands create private proposals or isolated local source worktrees and may inspect a remote. Review the fresh preview before using `start NEW_SESSION_ID --guide`. The specialized authorizer validates original evidence, accounting, plan and claim lineage, then handles retirement when applicable and direct compare-and-swap transfer. Corrective review is limited to the supported settled single-provider checkpoint, tracked files, unchanged scope and one corrective attempt. Never replay an unknown effect, edit the ledger or manually discard an old claim. Recovery of arbitrary later-story batch interruptions with expired authority is still open.

## Evidence and remaining qualification

- RIG-0020.5 AC1, AC6–9 and AC12–13 have focused planning, authority, interruption and decision checks in `tests/test_native_delivery.py`. The existing `tests/test_native_continuation_cycles.py` drives real disposable Git worktrees and pytest through the registered controller with synthetic tasks and an assessor fixture. AC5 requires three consecutive eligible real stories and their live receipts. Actual coordinated remote operation, model switching after a validation failure and generalized recovery need separate evidence.
- RIG-0005.13 AC1–3 uses the existing scoped controls and durable continuation. RIG-0007.32 AC1–2 and AC4 use story-specific assessment, merge and acceptance records. AC3 and RIG-0001.48 AC1–3 retain their existing handover restrictions. Delegated review remains a separate explicitly approved single-story policy.
- RIG-0007.35 AC1–2 and AC4–5 have operator paths and bounded recovery tests. AC3 still needs a live Mac run and independent acceptance. RIG-0001.49 AC4 receives planning coverage only. RIG-0024.7–9 receive partial local correlation and recovery support. Distributed fairness, universal replay, broader engineering/test-design coverage and production release remain outside this proof.

Run the focused checks from the approved controller or an isolated patch test checkout. The native cycle tests use disposable test repositories, fixture edits, an independent fixture assessor and an isolation double. They do not invoke a live provider.

```sh
"$PY" -m pytest -q tests/test_native_delivery.py tests/test_session_prepare.py \
  tests/test_goal_continuation.py tests/test_quality_commission.py \
  tests/test_quality_rework.py tests/test_retained_continuation.py \
  tests/test_rework_overrun_recovery.py tests/test_task_claims.py \
  tests/test_native_continuation_cycles.py
```

## Three consecutive stories · RIG-0020.5 AC5

Select three distinct eligible Rig implementation stories that still need real code changes. Check the exact set before preparing a plan. A selection missing a required predecessor or containing a held story cannot qualify. Do not replay RIG-0008.6.

```sh
"$PY" -m engine.native_delivery check-batch --source "$SOURCE" \
  --task "${S1:?first ID}" --task "${S2:?second ID}" --task "${S3:?third ID}"
```

If the result is planning_only, inspect the scoped criteria, shared files and dependency order. For the prepare command above replace its single task line with all three task arguments. Review the generated plan, then use the same start and review steps for each story under the one session ID. Do not join separate runs or count empty changes. After the third completion, run

```sh
"$PY" -m engine.native_delivery handover "$SID"
"$PY" -m engine.native_delivery sequence "$SID"
```

The sequence command checks local continuity across thirteen stages per story, candidate and post-integration test counts, the recorded quality result, commits, session termination and accounting. Blocked means an observation requires investigation. review_required means the structural checks passed. It cannot authenticate remote claims, establish real-world work or issue independent acceptance. Preserve the exact commit chain, native isolation evidence, claims, budgets, owner approvals and separate reviewer records privately. Recheck the source, scope, acceptance criteria and remote ownership before making any lifecycle decision.
