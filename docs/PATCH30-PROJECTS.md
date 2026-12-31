# Patch 30 project planning

## Scope and validation plan

- RIG-0004.30 and RIG-0004.44. Extend the existing Definition of Ready with explicit gate-cycle checks, scope conflicts, mandatory obligation preservation and structured referral reasons. Test transitive cycles, unknown links, stale criteria, manual holds and independent work.
- RIG-0004.35, RIG-0004.13 and RIG-0005.6. Compile explicitly supplied outcomes into traceable proposed stories and test specifications. Test deterministic projection, exact recovery of the supplied brief, missing outcomes and stale associations.
- RIG-0005.34, RIG-0005.35, RIG-0005.37 and RIG-0005.38. Reuse the existing Adam, Mary, Aharon and David contracts for project provisioning, requirements, architecture and proposal recording. Test positive and negative handoffs and actual repository effects in a disposable project. The existing JSON grant inventory, permissions, independent approvals and exact revisions remain mandatory.
- The CLI is an operator client of the registered routes. Scope excludes grant issuance, lifecycle promotion, autonomous provider selection, automatically inferred approval and production release.

## Try a project plan

Run from the candidate checkout with the Rig Python environment active. This example plans a local release report that checks a change inventory and flags missing evidence.

```sh
python -m engine.project_brief plan < docs/project-brief-example.json
python -m engine.project_brief plan < docs/project-brief-example.json | python -m engine.project_brief recover
python -m pytest -q tests/test_project_brief.py
```

Expect three proposed work items. The inventory and evidence libraries can be planned in parallel. The report depends on both. All six acceptance checks start pending. The tests use a disposable workspace on native POSIX hosts. For portable checks alone, use `python -m pytest -q tests/test_project_brief.py -k Portable`.

For a real project, copy the example into a private file outside version control and choose a new workspace ID. Keep the brief free of credentials and personal data. The plan includes the supplied source for recovery. `recover` reproduces the original JSON values only when the entire projection still agrees. It does not undo workspace changes.

Each outcome defines one requirement and one component. Specify component IDs in `depends_on`, concrete project-relative edit paths in `files`, and positive and negative acceptance checks. Automated checks use exact Python test nodes in the declared scope. Manual or external checks use `mode` of `manual` or `external` and a review procedure in `test`. Mandatory controls stay with the behaviour they protect. Assign wider acceptance work its own outcome and explicit dependencies. The available levels are `story`, `invocation`, `integration`, `milestone`, `release_candidate` and `deployed_release`.

Optional lists `resources` and `worktree` name shared resources and relative workspace paths to avoid scheduling together. The planner derives shared interfaces from the design. `capacity` bounds the advisory batch size from 1 through 32. Planning records no host reservation, worker claim or calendar commitment. Review scope, feasibility, intent and test sufficiency with the owner. Structural checks cannot establish those judgements.

## Move the brief through registered workflows

Keep the same brief and checkout for every command. Start with a preview.

```sh
brief="$HOME/private/my-project.json"
python -m engine.project_brief provision < "$brief"
```

Review the exact workspace, request ID, permissions and scopes. The existing operator process must independently authorize the required grants. To submit one reviewed stage, repeat that exact command and append `--submit` with its full `preview_sha256`. For example, after setting `PREVIEW` to that value, run

```sh
python -m engine.project_brief provision --submit "$PREVIEW" < "$brief"
```

Each stage below follows that same preview and explicit submission sequence. A preview digest confirms the displayed request and scopes. It conveys no authority. Approval flags take independent approval references from the trusted store. The preview's `independent_review` fields describe the requested action, resource and fingerprints. Verify them against the current document or package before independent review. Never install fixture approvals or fixture grants in a live project.

| Stage and flags after `python -m engine.project_brief` | What to check after submission |
| --- | --- |
| `provision` | Adam creates one workspace with proposed requirements and a proposed PRJ-001 placeholder. |
| `requirements` | Review Mary's questions and proposed criteria. Keep `mary.revision` as R. |
| `approve-requirement --requirements R --requirement REQ-001 --approval REF` | Repeat for each requirement ID. Each transition has its own approval and updates R from `mary.revision`. |
| `architecture --requirements R` | Inspect the interfaces and proposal. Keep `architecture.proposal.inventory_revision` as I. |
| `propose --requirements R --inventory I` | Keep the proposed decision's `architecture.revision` as D. |
| `approve-decision --requirements R --inventory I --decision D --approval REF` | Keep the approved decision's new `architecture.revision` as A. |
| `handoff --requirements R --decision A` | Read David's impact report. Keep `architecture.delivery.backlog_revision` as B. |
| `decompose --decision A --backlog B` | Check `delivery.data.package` and retain `delivery.data.package_sha256` as P. |
| `record --decision A --backlog B --package P --approval REF` | David reconciles the untouched placeholder under lock after checking the exact preimage, decision and approval. Keep `delivery.revision` as B2. |
| `schedule --backlog B2`, `dependencies --backlog B2` or `progress --backlog B2` | Inspect the live recorded project order, unresolved dependencies and status. |

Replace the capitalized values with exact returned values, supply the brief on stdin and use the default ADR-001 or one consistent `--decision-id`. Stop on clarification, denial or revision drift. Check current records and any partial effects before retrying. Confirmations are scoped to a single stage. No stage offers automatic fallback to a provider.

**Handoff boundary.** The result is a recorded, reviewable backlog with exact files, test specifications, interfaces and dependencies. The children are proposed and non-dispatchable. This client does not implement arbitrary projects, approve its own work, activate workers, qualify hardware or authorize release. Existing showcase-specific execution remains separately scoped. Reassess readiness and permissions before commissioning implementation.

## Diagnose work and compare evidence

These input-only commands read JSON from stdin. They make no lifecycle changes. Compute digests with `engine.commissioned_inputs.digest` over the corresponding parsed JSON object. Never substitute that digest for a live revision returned by a registered workflow.

- `triage` accepts `backlog` and ordered `task_ids`. Optionally supply `capacity`, `milestones`, `releases` and the last `next_review` object as `previous`. An unchanged selection triggers a referral to Mary and lets David inspect independent alternatives. A candidate still needs full live readiness. Manual and unclassified holds remain blocked.
- `refine` takes a proposed or blocked leaf `task`, its `expected_digest` and `allocations`. Each allocation names a `title`, `level`, one-based criterion `ordinals` and `after` allocation numbers. Assign every original criterion exactly once. `review-split` takes the full `backlog`, its `current_sha256` and that `proposal`. Optionally supply milestone and release rows. It checks a candidate in memory, reports downstream consumers for review and retains the original parent. Coordinated canonical edits and independent semantic review remain open.
- `trace` takes a `document` containing the brief, the independently expected `source_sha256` and a `report` containing `workspace_id`, `brief_sha256`, `source_fingerprint.digest` and `executed_tests` with `id` and `outcome` per row. Full Python paths or their JUnit module and class identities must match. Duplicate, ambiguous, missing, skipped and failing mappings stay unresolved. Mandatory manual and external gates are listed separately. This is a comparison of supplied metadata. It cannot authenticate a test run or confer acceptance.

The canonical Definition of Ready also checks a task's optional `acceptance_graph_v1` declaration. For example, a story requiring a release approval can declare

```json
{
  "requires": ["approval:release"],
  "producers": {
    "approval:release": ["evidence:integration"],
    "evidence:integration": ["milestone:MS-0.2"]
  }
}
```

A milestone that depends on the story closes a cycle. The diagnostic includes the path so the owner can separate engineering evidence from release approval while preserving both obligations. Undeclared gate relationships still require human review.
