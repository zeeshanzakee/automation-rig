# Adam — scoped intake commissioning

Adam owns request interpretation, validation, exact target selection, and the
handoff. He does not own requirements refinement, backlog prioritisation,
architecture, development, independent testing/quality, release or knowledge
curation. This contribution uses the existing registered skill dispatcher,
grant store, state database, AI gateway, workspace provisioner and David
planning entrypoint.

## Operator entrypoint

Use the existing CLI (from the Rig checkout):

```sh
python -m engine.cli submit --preview --request-json '{"request_id":"project-demo-001","workspace_id":"demo","intent":"new_project"}'
python -m engine.cli submit --request-json '{"request_id":"project-demo-001","workspace_id":"demo","intent":"new_project"}'
```

The preview is read-only. It lists exact proposed Adam permission scopes for
the registered operation; it does not install a grant, approve an operation,
start a project or call an AI model. Review and provision those exact scopes
using the existing private grant inventory and normal operator approval
process. No wildcard authority, credentials or grants are delivered here.
David's planning and downstream role grants are separate. Use the same request
ID and same payload for a retry; use a fresh ID for a changed or explicitly
confirmed request. The compatibility command
`python -m engine.cli create-project demo --name Demo --request-id project-demo-001`
also uses Adam's registered provisioner (use an identical provisioning envelope
to preview its exact grants, including name and initial records).

Structured new project requests create an empty proposed requirements/backlog
unless an explicit provisioning envelope supplies validated proposed records:
`{"request":{...},"name":"Demo","initial_requirements":{"items":[]},"initial_backlog":{"items":[]}}`.
Provisioning requires a new exact workspace and Git/FS/telemetry grants tied to
the request fingerprint; the existing loopback probe also requires
`network.local` for the exact configured port range and request. It checks
authority again before publication, does not overwrite an existing project,
and is resumable via retained execution results with permission rechecks.
Mary owns requirements, David owns backlog; no requirement approval or task
selection in the new workspace is implied.

For existing projects, use a stable lowercase workspace ID, not a path.
Discovery opens only that project's descriptor-relative manifest on supported
platforms and checks its identity. Rig Build keeps the existing exact logical
workspace grant and Adam-to-David planning lifecycle without scanning other
projects.

## Deterministic-first text and semantic fallback

Exact bounded text can be given as
`{"request_id":"project-demo-002","workspace_id":"demo","text":"enhance project"}`.
Rules cover nine supported request intents, with provenance; they are pure and
match entire normalized phrases, not fuzzy substrings. Ambiguous/unmatched text
asks for clarification. The CLI never calls a provider implicitly.

The trusted Python host can call `engine.adam_intake.submit_adam_request` with
an explicitly prepared existing `AIGateway`, verified local model inventory,
approval ID and cancellation token. Register the exact versioned
`adam-semantic-input` / `adam-semantic-output` contracts, a durable usage/approval
store, and the approved subscription CLI adapter. The existing model router
restricts this operation to Luna, one invocation, zero retries, 512 input and
64 output tokens, 30 seconds, no paid or higher-profile automatic fallback.
The model proposes only an intent (or null); it cannot set a project ID, approve
a change or trigger effects. Explicitly confirm by submitting a new structured
request. Token telemetry records actual usage separately from estimates and
never places raw text in the central usage ledger. Private execution state
retains the request for replay; protect it according to existing state policy.

Live authenticated provider installation, exact host grants and the matched
real-provider/token benchmark remain separate operational acceptance work.
The automated semantic E2E uses an injected mock adapter through the genuine
gateway and ledger, not a live provider.

## Availability boundary

- Rig Build: existing Adam/David read-only planning route preserved.
- New project: registered scoped provisioning and pending Mary/David handoff.
- Existing enhancement, defect and maintenance: validated target and route;
  explicit pending owner handoff, no uncommissioned downstream dispatch.
- Requirements/backlog updates, assessment and Rig defects: explicit
  unavailable route until the applicable workflow is commissioned.
- Existing common read/compare/validate/retrieve skills remain assigned to
  Adam; writes are not granted to him through common persistence. No other
  agent's skill subset is changed.
- macOS/Linux: native workflow tests run on supported hosts. Windows portable
  regression checks rule/role/scope behavior and explicit denial of native
  effects; full supported native Windows isolation remains RIG-0005.31.
- Linux and Windows real-machine UAT are tracked separately. The canonical
  backlog retains the six wave deliveries and pending native acceptance.

The external PR review, strict JUnit evidence, and native acceptance are separate
facts. Do not mark RIG-0005.34 or related restorations verified based on this
documentation alone.
