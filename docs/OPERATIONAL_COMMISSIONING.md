# Operational Patch 1 — first native owner commissioning

This is the shortest safe route to real self-development using the existing
native Adam/David/Idris/Noah/Solomon/Moshe runtime. No second engine.
External code review and passing CI do not establish native acceptance.
The project integration review is still read-only; general project-native
candidate execution, independent promotion, deployment, real Sarratum
capture, and persistent Khwarizmi learning remain separate backlog work.

## 1. Inspect actual machine readiness

On the build Mac, after the exact patch merges, pull the clean committed
controller and use its existing private virtualenv:

```sh
cd ~/AutomationRig/rig
.venv/bin/python -m engine.operational_commission status
```

This reads the registry's provider configuration, private external machine
inventory and dedicated Codex authentication home metadata without exposing
or reading credential bytes. A ready preflight does **not** assert actual
provider authentication, sandbox verification or successful model use.

Set up the existing private `RIG_CODEX_AUTH_HOME` using the existing approved
dedicated Codex authentication procedure; never point it at the normal
operator Codex home. The directory and auth.json must be private and owned
by the operator. The configured Codex executable must be present. Keep
machine model inventory in the existing shared state root
(`model-inventory.json`, owner-only 0600, not Git). Each row is the existing
Model contract: logical profile, actual configured provider/model/transport,
billing, measured available/authorised capability and limits. Do not infer
actual models from Luna/Sol/Astra labels. Existing native execution currently
requires OpenAI subscription CLI on macOS; no API paid fallback, no Claude
or Copilot enablement is inferred.

## 2. Owner-selected finite development session

Prepare a clean isolated source worktree sharing the controller Git objects;
create the separate worktree-root directory. Select an approved milestone
and eligible story ID from the authoritative backlog. Externally published
stories with pending native reconciliation are not offered for paid repeat
development, and their native dependencies remain unsatisfied. Read actual eligibility:

```sh
.venv/bin/python -m engine.operational_commission status \
  --source /absolute/isolated/source --milestone APPROVED_MILESTONE
```

Then preview the exact finite session (replace the explicit placeholders,
and choose token/time budgets within reviewed machine/provider limits):

```sh
.venv/bin/python -m engine.operational_commission prepare \
  --source /absolute/isolated/source --workspace "$HOME/AutomationRig" \
  --trees /absolute/private/worktree-root --interpreter "$PWD/.venv/bin/python" \
  --milestone APPROVED_MILESTONE --task APPROVED_TASK_ID \
  --author-name "YOUR NAME" --author-email "YOUR GIT EMAIL" \
  --input-tokens 10000 --output-tokens 3000 --seconds 180 \
  --duration 3600 --max-context-bytes 40000
```

The owner-facing helper deterministically selects the model from actual
canonical scope and private inventory through the existing model-routing
policy, then calls the existing native session preparer. It never issues
grants or invokes providers. A preview that cannot route within the reviewed
limits fails closed; do not invent mappings to make it pass. Review its
private preview.json, exact scope, model, budget and approval digest.

Use the existing `engine.operator_session approve-goal` on the preview,
with your owner identity and exact reviewed digest. Then use
`engine.operator_session run` on session.json with the returned parent
approval reference and exact source root. These are the existing commands,
not new approvals. For uncertain results use the existing status/pause/
cancel/resume and recovery process; do not replay a provider call blindly.
Independent quality, merge, acceptance, and release approval remain separate.

Record actual invocation, usage, task evidence, test execution, independent
verdict, exact Git integration and publication to establish acceptance.
Repeat for independently eligible real stories under RIG-0020.5. The
web controllers in Patch 2 must use the same native policies and contracts.

## Known boundary

This increment commissions the first owner-operated native Rig Build path,
not universal operational execution. Generalised project-specific worktree
and test/quality/release authorities need secure source-bound implementation
and tests before the existing Rig Build lifecycle can be reused for arbitrary
projects. Windows portable CI is real; its native execution remains pending.
No full system, provider or project-native acceptance is marked complete.
