# Contract-linked project integration review (RIG-0005.26)

Use Adam's structured enhancement route for an existing provisioned project.
The explicit `constraints.integration_review` object selects the registered
`enhance_project` workflow; other Adam routes retain their existing behaviour.
This review is a **bounded read-only projection**, not authorisation to
execute, merge, release or learn into persistent knowledge.

Supply a stable request ID, project workspace ID, intent `enhancement`,
and precisely these integration review fields:

- `requirements_revision`: current Mary requirements revision;
- `decision_id` and `decision_revision`: current independently approved
  Aharon ADR ID and revision (the ADR binds the requirement revision);
- `backlog_revision`: current David project backlog revision;
- `edit`: supplied exact-preimage edit, with the existing code.preview_fix
  input contract; no filesystem edit is performed;
- `visual_required`: true for review of supplied visual evidence; `visual`
  then follows the design.validate contract, otherwise must be null.

See contracts/project-integration-review-input.v1.schema.json and the
disposable request fixture in tests/test_project_integration.py for exact
schemas and test data. Obtain the revisions via the existing scoped Mary,
Aharon and David paths. Preview then submit with the existing CLI:

```sh
python -m engine.cli submit --preview --request-json "$(cat review.json)"
python -m engine.cli submit --request-json "$(cat review.json)"
```

Use the established grant approval process for previewed exact role scopes;
there is no automatic grant. Additional output-derived exact scopes are
returned at the corresponding blocked checkpoint, not guessed in advance.
Approve only reviewed scopes and submit the same unchanged request ID and
payload to resume. Changed data needs a fresh request, not a reused ID.
Replay checks current grants, source revisions, ADR approval and trusted
skill/agent/checkpoint identities; revoked or stale inputs fail closed.
Outputs remain in existing execution evidence; the returned result references
child execution IDs and output digests rather than echoing source/archive data.

## What runs

Adam -> Mary -> Aharon -> David; optional Sarratum -> Noah visual review;
Idris previews the exact candidate; Noah designs cases from the approved ADR's
Mary criteria; Solomon assesses supplied candidate; Moshe drafts and verifies
the exact package; Khwarizmi proposes a lesson. The registered skills,
contract-bound mapping and per-agent runtime checks are used throughout.

`review_ready` means only the bounded handoffs succeeded. It is not a
passing candidate test run, independent quality verdict, delivery acceptance,
published release or persisted lesson. The native Rig Build lifecycle is
unchanged. Full project-native worktree execution, independent testing and
promotion, actual browser/device capture and live provider/knowledge writes
remain tracked in the canonical backlog, including RIG-0005.26, .31, .36 and
.39–.42. Windows executes portable tests; native effects remain fail-closed.

## Reproducible commissioning fixture

```sh
python -m pytest -q tests/test_project_integration.py
```

This creates a disposable workspace and exact fixture approvals/grants,
exercises all ten roles with supplied visual evidence, blocks and resumes at
the quality checkpoint, rejects revoked grants and stale revisions, and
verifies zero provider calls and no project mutations. It does not run live
UAT or grant authority in a real workspace.
