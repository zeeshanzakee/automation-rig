# Solomon delegated review for the three reporting stories

Patch 31 introduces one to three independently ready implementation stories under one explicit owner decision. The proposed follow-on work is RIG-0009.25 for slow test trends, RIG-0009.26 for unstable test history and RIG-0009.27 for a weekly regression summary. Each still needs implementation and acceptance. RIG-0008.6 remains on hold. Never replay its unknown effect.

## Local checks with no live provider

Run from the clean committed Patch 31 controller using a symlink-based Python virtual environment with the project dependencies. The synthetic test runs fixture code in disposable worktrees with a fake CLI, synthetic authentication and a test isolation substitute. Its records exercise local control flow only.

```sh
PY="$PWD/.venv/bin/python"
"$PY" -m pytest -q tests/test_solomon_batch.py tests/test_autonomous_goal.py \
  tests/test_quality_commission.py tests/test_structured_host.py
"$PY" -m engine.autonomous_goal eligible
"$PY" -m engine.native_delivery check-batch \
  --task RIG-0009.25 --task RIG-0009.26 --task RIG-0009.27
```

A proposed story can show `dor_passed: true` and `ready: false` together. David still needs to refine it through the registered lifecycle. Leave the backlog unchanged.

## Prepare a real Mac session

Use [machine setup](OPERATIONAL_COMMISSIONING.md) and [machine policy](PATCH30-MACHINE.md). The reviewed source must already be the canonical version on origin for coordinated work. Confirm the private machine identity, dedicated private authentication home, approved runtime grants and trusted Codex CLI. The private inventory must allow subscription coding and one available, authorised Luna `openai` / `subscription-default` CLI route with `interpret` capability for Solomon. Confirm the model limits against the proposed values. The preflight checks metadata. Authentication, actual usage and isolation still need live proof.

Use a single shell for the commands below. Stop on an error or blocker. Inspect the machine status, Git status and exact tasks before creating a plan. All three stories must still require real changes. Expect `planning_only`, no blockers and no shared edit paths.

```sh
umask 077
PY="$PWD/.venv/bin/python"
WORKSPACE="$HOME/AutomationRig"
OWNER="$(git config user.name)"
EMAIL="$(git config user.email)"
git status --short --branch
"$PY" -m engine.operational_commission status
BATCH="$(mktemp -d "$WORKSPACE/worktrees/solomon.XXXXXXXX")"
SOURCE="$BATCH/source"
TREES="$BATCH/trees"
mkdir -m 700 "$TREES"
git worktree add --detach "$SOURCE" HEAD
"$PY" -m engine.native_delivery check-batch --source "$SOURCE" \
  --task RIG-0009.25 --task RIG-0009.26 --task RIG-0009.27
```

These example limits allow 16,000 input and 4,096 output tokens per coding call. Each Solomon call separately allows 16,384 input and 2,048 output tokens over 120 seconds. This example therefore permits six total calls, 97,152 input tokens and 18,432 output tokens within one three-hour session. The normal native accounting shows coding calls. The evidence command below adds settled Solomon receipts. No retries, automatic rework, paid API fallback or release authority are included.

```sh
"$PY" -m engine.native_delivery prepare --source "$SOURCE" --workspace "$WORKSPACE" \
  --trees "$TREES" --interpreter "$PY" --remote origin \
  --task RIG-0009.25 --task RIG-0009.26 --task RIG-0009.27 \
  --author-name "${OWNER:?Set your author name}" --author-email "${EMAIL:?Set your email}" \
  --input-tokens 16000 --output-tokens 4096 --seconds 180 \
  --duration 10800 --max-context-bytes 65536 > "$BATCH/plan.json"
cat "$BATCH/plan.json"
```

Only continue with `preview_written`. Check the private preview, tasks, canonical criteria, source, grants, expiry and combined budget. The following commands grant nothing.

```sh
PLAN="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["preview"])' "$BATCH/plan.json")"
SID="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["session_id"])' "$BATCH/plan.json")"
"$PY" -m engine.autonomous_goal preview "$PLAN" --owner "$OWNER"
```

## Live operation only after review

The next command asks for the exact owner confirmation `APPROVE`. Confirmation authorises coding, candidate tests, remote task claim writes, independent Solomon review, and local integration and acceptance decisions within the approved policy. Solomon has a separate review-only provider call. The host records each of quality, exact merge and post-integration acceptance after its own gate. It checks citations against every criterion in order, plus real Noah evidence and unchanged edited bytes after integration. Insufficient evidence, a finding, a missing receipt, authority drift or an ambiguous outcome stops progression. An unusual or oversized diff can require human review.

```sh
"$PY" -m engine.autonomous_goal start "$PLAN" --owner "$OWNER"
```

Check status before resuming. Run just the applicable control command, using the same controller, state, owner and session ID in any second terminal.

| Command | Purpose |
| --- | --- |
| `"$PY" -m engine.native_delivery status "$SID"` | Inspect the checkpoint, claims and coding accounting. |
| `"$PY" -m engine.native_delivery pause "$SID"` | Request a pause during native execution. |
| `"$PY" -m engine.autonomous_goal run "$SID"` | Continue the same approved session after a safe interruption. |
| `"$PY" -m engine.native_delivery cancel "$SID"` | Ask a running native session to cancel. |
| `"$PY" -m engine.autonomous_goal revoke "$SID" --owner "$OWNER"` | Permanently withdraw delegation for this session. Active work observes revocation at authority checks. |

Do not replay an unknown effect or create a second session to work around a blocker. Preserve the private evidence and all claims for reconciliation. Revocation cannot undo completed effects.

## Check the retained evidence

```sh
"$PY" -m engine.native_delivery handover "$SID"
"$PY" -m engine.autonomous_goal evidence "$SID" > "$BATCH/evidence.json"
cat "$BATCH/evidence.json"
```

`three_delegated_reviews_reconciled` requires three native completions, settled coding usage, three different frozen Solomon executions and nine ordered decisions. The combined counts refer to that earlier run. Reading evidence makes no calls. Inspect each candidate and integration commit, Noah results and current remote claims independently. This supplies local evidence for RIG-0007.32 AC5, RIG-0007.35 AC1–3 and RIG-0020.5 AC5. A fixture cannot establish live qualification. Publication, claim release and release approval remain separate owner decisions.
