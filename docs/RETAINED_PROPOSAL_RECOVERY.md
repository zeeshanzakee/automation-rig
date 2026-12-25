# Retained native proposal recovery (owner-operated)

A successful CLI generation may report input usage above its reviewed reservation.
That is a **known overrun**, not a successful implementation. The original session
remains blocked and its actual and charged exposure must not be rewritten. If the
native provider retained a validated proposal before cleanup, it can be reviewed
and introduced through the existing external Git, zero-provider workflow.

This narrowly scoped recovery supports one interrupted single-story subscription
CLI session at the selected checkpoint. The historical reservation must be settled,
with known overrun, matching succeeded usage, no unknown/pending effect, no active
provider lease, and a clean original feature candidate at the pinned commit.
The old story and compiled coding context must still match the current committed
controller (apart from the source commit identifier). Changed requirements, tests,
source preimages, planning scope, ownership or historical identity block recovery.
No generic replay, state edit, automatic budget increase, or independent quality
approval is supplied by these commands.

## Operator sequence

Use a clean stable controller, a trusted remote, the same machine identity and
shared private state. Set `OLD` to the failed session ID. Do not delete the
candidate, reset the old source, alter an expiry, release the old remote claim or
retry that session. Wait for its recorded expiry; these commands fail closed before
expiry.

1. Review the read-only historical retirement and proposal audit:

   ```sh
   .venv/bin/python -m engine.operator_session retire-preview "$OLD"
   .venv/bin/python -m engine.retained_proposal_recovery audit "$OLD"
   ```

   Review the old execution ID, hashes, scope, actual usage, and empirical overhead.
   The audit is not an approval. The local estimate is a bytes/4 heuristic, not
   an actual or guaranteed token count.

2. Explicitly retire the expired session using the reviewed execution ID:

   ```sh
   .venv/bin/python -m engine.operator_session retire "$OLD" \
     --execution-id "$OLD_EXECUTION" --approved-by "$OWNER"
   ```

   Retirement appends a receipt and does not release the retained claim.

3. Create a **new** clean Git worktree at the current stable controller commit
   (`SOURCE`), and a separate existing empty candidates directory (`TREES`),
   both under the original workspace (`WORKSPACE`). Do not reuse the dirty
   interrupted integration source. Prepare with the exact audit digest:

   ```sh
   .venv/bin/python -m engine.retained_proposal_recovery prepare "$OLD" \
     --source "$SOURCE" --workspace "$WORKSPACE" --trees "$TREES" \
     --interpreter "$PWD/.venv/bin/python" --review-digest "$REVIEW_DIGEST" \
     --author-name "$(git config user.name)" --author-email "$(git config user.email)"
   ```

   This writes a new private preview and creates a local recovered-proposal branch,
   using a temporary Git index. It does not apply the proposal to either checkout,
   execute it, grant authority, push code, or invoke a provider. Review the actual
   reconstructed changes with `git show "$RECOVERED_COMMIT"` (keep proposal
   contents private). Inspect the new preview, including zero provider limits
   and no provider approvals. If rejected, retain the evidence and stop.

4. Approve the exact fresh preview using the human owner identity and reviewed
   new digest. Then transfer the old claim to that session:

   ```sh
   .venv/bin/python -m engine.operator_session approve-goal "$PREVIEW" \
     --approved-by "$OWNER" --confirm-digest "$NEW_DIGEST"
   .venv/bin/python -m engine.retained_proposal_recovery handover "$OLD" \
     --preview "$PREVIEW" --approved-by "$OWNER" --confirm-digest "$NEW_DIGEST"
   ```

   Handover validates stored fresh approvals and the precise Git content, checks
   canonical remote eligibility and original claim identity, archives the old
   candidate branch using a non-forced rename, then atomically transfers the
   remote claim. The old claim commit is the parent of the new claim commit.
   If the remote transfer fails after branch rename, retain both worktrees and
   re-run **handover only** with the same valid reviewed plan. Do not force a ref
   or release another machine's claim. A confirmed transfer is idempotent.

5. Only after a confirmed handover, start the fresh native session:

   ```sh
   .venv/bin/python -m engine.operator_session run "$SESSION" \
     --source-root "$SOURCE" --approval-ref "$NEW_SESSION-owner"
   ```

   Existing native workflow implementation, testing, evidence, quality and merge
   checks apply. Separate quality, merge, acceptance and release approvals remain
   necessary. The external Git adoption calls no AI provider. A new failure is
   not automatic authority to bypass a gate.

## Commissioning evidence

The intended operational case is RIG-0007.9, session
`17cf05fbd7f14d1ea4b1697cc8fed1fe`, original baseline
`b144c905a6fef4c2fdbd3858fd2ef78928392057`. The owner reported 14,239 actual
input tokens against 12,000 reserved, 1,110 actual output, one invocation,
no unknown effects, zero metered subscription exposure, and a retained unapproved
proposal. Recovery commands verify the actual ledger and Git evidence on the host;
the transcript alone cannot establish authority.

RIG-0020.12 records general CLI budget calibration as proposed, non-dispatchable
work. This recovery is not a general budget predictor; it reports the empirical
difference for the actual reconstructed local context.
