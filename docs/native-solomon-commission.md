# Solomon native quality commissioning

This controller contribution is not a release or successful native acceptance.
It registers a read-only `quality.prepare_review` skill and adds it to newly
approved native plans. Historic envelopes are not broadened. Native workflow
waits at the existing independent approval boundary after the new skill
records its real output. DI's existing registered skill execution trace can
display that invocation; a dedicated visual approval editor is not implemented.

## Continue an expired pre-quality Git-adoption candidate

Run on a clean committed trusted controller, using its approved venv:

```sh
.venv/bin/python -m engine.retained_continuation --old-session <expired-session> --duration 10800
```

This checks the exact external Git objects, implemented file bytes, prior
zero-provider ledger, completed Noah receipt/JUnit, candidate source
fingerprint, retained claim, and pre-quality boundary. The fresh plan uses the
old seed source and the current controller. No construction, test replay or
provider call occurs at preview. Review the private preview and exact scope,
then approve the new finite goal with `engine.operator_session approve-goal`.
Transfer the claim only after that approval:

```sh
.venv/bin/python -m engine.quality_commission handover --preview "$PREVIEW" --approved-by "$OWNER" --confirm-digest "$DIGEST"
.venv/bin/python -m engine.operator_session run "$PLAN/session.json" --source-root "$SOURCE" --approval-ref "$SID-owner"
```

The retained candidate is deliberately not archived or reimplemented. Reuse
the seed and candidate; do not merge an old controller into the current local
main blindly. The isolated integrated result will include the original seed
plus the story and governed metadata, not subsequently edited controller files.
Any later reconciliation/publication of the current controller and story is
separately reviewed.

## Solomon preparation and independent review

```sh
.venv/bin/python -m engine.quality_commission report "$SID"
```

Solomon reads the actual registered Noah evidence and JUnit and compares
changed paths with the trusted authorised story scope. It parses changed Python,
JSON and TOML, reports bounded pattern/AST findings, collects linked
requirements, criteria, tests and architecture references. No skill output
claims comprehensive security, dependency advisory, interface, architecture,
permission or line-coverage assurance. The existing acquired quality skill
is the final evidence gate; preparation is not its pass decision.

Inspect the actual candidate diff, report and relevant policy; supply
independently reviewed evidence and findings in a JSON file with six keys:
`contracts`, `traceability`, `security`, `permission`, `architecture`,
`coverage`. Each value has exactly `status`, `reviewed_evidence`, and
`rationale`. Use `passed` ONLY for a genuinely satisfied applicable check,
with specific evidence and substantive rationale. Failed, missing, uncertain,
or unresolved checks are blockers, not exceptions. Required external scans
remain required; review preparation does not supply them. No generic all-pass
file is provided. The host CLI does not verify external assertions in human
rationales; the independent owner is responsible for their accuracy.

```sh
.venv/bin/python -m engine.quality_commission preview "$SID" --stage quality --approved-by "$OWNER" --judgments "$REVIEW_FILE"
.venv/bin/python -m engine.quality_commission endorse "$SID" --stage quality --approved-by "$OWNER" --judgments "$REVIEW_FILE" --confirm-digest "$REVIEW_DIGEST"
.venv/bin/python -m engine.operator_session resume "$PLAN/session.json" --source-root "$SOURCE" --approval-ref "$SID-owner"
```

Review the preview before entering the digest. Endorse writes an immutable
human-assessment artifact and a source-bound approval, followed by the
candidate decision pointer. This does not execute or approve merge/release.
The real Solomon gate revalidates source, evidence and approval inside the
native workflow. If interrupted before the pointer write, repeating the
identical command is idempotent; different evidence requires separate review.

## Exact merge and independent whole-task acceptance

At `exact_merge_approval_required`, the merge preview binds the passed
Solomon result, exact candidate commit, exact target commit, and current
evidence. Review before endorsement:

```sh
.venv/bin/python -m engine.quality_commission preview "$SID" --stage merge --approved-by "$OWNER"
.venv/bin/python -m engine.quality_commission endorse "$SID" --stage merge --approved-by "$OWNER" --confirm-digest "$MERGE_DIGEST"
.venv/bin/python -m engine.operator_session resume "$PLAN/session.json" --source-root "$SOURCE" --approval-ref "$SID-owner"
```

At `independent_whole_task_acceptance_required`, inspect the actual integrated
postcheck and task acceptance criteria, and provide a substantive independent
acceptance rationale. No release approval is implied.

```sh
.venv/bin/python -m engine.quality_commission preview "$SID" --stage acceptance --approved-by "$OWNER" --rationale "$REVIEW_RATIONALE"
.venv/bin/python -m engine.quality_commission endorse "$SID" --stage acceptance --approved-by "$OWNER" --rationale "$REVIEW_RATIONALE" --confirm-digest "$ACCEPTANCE_DIGEST"
.venv/bin/python -m engine.operator_session resume "$PLAN/session.json" --source-root "$SOURCE" --approval-ref "$SID-owner"
```

Stop on any blocked, failed, or stale identity result; never fabricate
a gate file, edit history, or bypass independent approvals. The subsequent
release/promotion and full integrated regression remain separately governed.
The three-hour session limit is unchanged. If a session expires after
quality, commit, or merge, use only a separately supported recovery path;
this contribution does not add general post-quality expiry recovery.

## Pre-dispatch Git stage denial recovery

A linked worktree's Git common directory is a repository identity, not the
candidate's mutation destination. The native registered stage/commit/merge
permission adapter verifies the exact frozen story worktree, actual branch and
common Git directory before allowing that identity to refer to the protected
controller's shared repository metadata. The existing path, command and
independent approval gates still apply; no protected checkout writes are
approved.

For a retained zero-provider session stopped at an exact pre-dispatch
`git.stage / trusted_runtime_write_denied` after a passed Solomon review,
inspect the quiescent receipt, quality approval, source fingerprint, old
envelopes' release receipts, and empty index:

```sh
.venv/bin/python -m engine.stage_denial_recovery audit "$OLD_SID"
.venv/bin/python -m engine.stage_denial_recovery retire "$OLD_SID" --approved-by "$OWNER" --confirm-digest "$REVIEW_DIGEST"
.venv/bin/python -m engine.retained_continuation --old-session "$OLD_SID" --duration 10800
```

The reviewed retirement marker blocks old-session resumption without changing
its execution or accounting history. Only the exact zero-effect denial is
supported; uncertain staging, other failures, changed candidate or outstanding
grants are not eligible. A new finite plan and direct claim CAS transfer on the
new controller are required. Reuse the same candidate and Noah receipt;
Solomon's prior approval and passing receipt remain immutable historical
evidence. Re-prepare the source-bound review and independently endorse the
same judgments under the new session expiry, then use ordinary stage, commit,
merge and independent acceptance. No paid or subscription provider call is
needed. Do not manually stage/commit or edit the historical session.

## Committed-candidate merge denial recovery (zero provider)

The merge gate may refer to the genuine Noah JUnit capture for the exact
merge identity. A capture has status `captured`, not a generic independent
assessment's `passed`. The registered merge adapter validates exact identity
and the evaluator revalidates the capture and the separately endorsed
assessment. It does not reinterpret arbitrary captured artifacts as passing.

For a retained session stopped at `merge_not_successful` with a known denied
pre-effect merge, use the reviewed recovery command from a clean, committed
controller checkout:

```sh
.venv/bin/python -m engine.merge_denial_recovery recover <old-session-id> \
  --approved-by "<same independent owner>" --duration 172800
```

The operator confirms the exact retirement proof, then the new finite goal
and renewal of identical prior quality and merge endorsements. The command
reuses the existing candidate commit and Noah evidence; it never stages or
commits the implementation a second time. It creates a new isolated
integration branch from the exact reviewed target commit. It leaves the old
denied target, historical records and original approvals unchanged. No AI
provider capability is installed. A new remote claim CAS is necessary for
coordinated sessions; no controller/main push is performed by this command.

At the genuine whole-task independent acceptance boundary, the command
presents the current integrated evidence and criteria and requires the
owner's actual rationale and endorsement. Leave the rationale blank to
pause; subsequently run:

```sh
.venv/bin/python -m engine.merge_denial_recovery resume <preview.json> \
  --approved-by "<independent owner>"
```

A stopped or expired session cannot be blindly replayed. The recovery path
fails closed unless receipts, Git identities, released grants, accounting,
and exact prior approvals match. It does not automatically release or promote
stable main. Native macOS isolation and local acceptance still require
validation on the target machine, and the broader independent semantic
assessment, generalized recovery and DI approval interaction work is
tracked under RIG-0007.35. The fixture tests do not constitute production
acceptance or permission grants.
