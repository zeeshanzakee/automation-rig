# Aharon commissioning — RIG-0005.37

Aharon owns architecture proposals, interface contracts and architecture
decisions. Mary owns the current functional requirements document, and David
owns backlog traceability, story decomposition/readiness and delivery. No
agent is given runtime grants by this contribution.

## Registered capabilities

- **Assess:** read only the assigned project's existing
  `architecture/components.json` and `architecture/interfaces.json`, optionally
  one exact ADR. Inventory revision hashes the exact file bytes.
- **Retrieve patterns:** exact versioned templates `python-module` and
  `python-cli`. No guessed selection, automatically shared project data or
  unverified vector retrieval. Existing scoped context/knowledge skills are
  separately available to Aharon. Template matches are candidate starting
  points, not domain decisions.
- **Design:** structured proposal linked to current approved requirement
  IDs, requirement and inventory revisions, alternatives, rationale,
  trade-offs, risks and explicit constraints.
- **Define interfaces:** validate bounded inline Draft 2020-12 JSON Schemas,
  exact endpoints and contract fingerprints. References and alternate
  dialects are denied in this initial lane; deeper contract evolution,
  compatibility and actual interface implementation tests remain pending.
- **Validate:** requirement coverage, duplicate IDs, specified constraints,
  unknown dependencies, cycles and missing/invalid interface edges.
- **Manage decisions:** explicit single-ADR create then separately approved
  CAS transition; no automatic baseline rewrite. Existing project
  architecture/decisions directory remains the owned decision location.
- **Semantic proposal:** the existing shared structured gateway, Sol-first
  per model-routing policy, explicitly authorised Astra only where needed.
  Only a bounded selected requirement projection and structural IDs go to the
  model. At most one subscription CLI invocation, 4096 input / 2048 output
  tokens, 90 seconds; no retries, paid API, automatic upgrades or provider
  fallback. A valid proposal or clarification question is not authority.

## Using the existing Adam intake route

Create a disposable project through Adam, then use Mary to independently
approve the requirements. Obtain Mary's exact current requirements revision
through the existing requirements inspection. Use a **new** request ID for
each operation. Submit an enhancement with the structured
`constraints.architecture_request` value. For each request, use
`python -m engine.cli submit --preview --request-json '<json>'`, review/install
exact scoped grants through the existing operator process, then rerun
without `--preview`. No grant installation, real provider configuration or
approval fabrication is embedded here.

Illustrative review request (replace the revision with the actual digest):

```json
{
  "request_id": "demo-architecture-review-1",
  "workspace_id": "demo",
  "intent": "enhancement",
  "constraints": {
    "architecture_request": {
      "mode": "review",
      "requirements_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "requirement_refs": ["REQ-001"],
      "constraints": {
        "forbidden_component_kinds": ["external"],
        "required_protocols": [],
        "max_components": 5
      },
      "pattern_id": "python-cli",
      "design": null,
      "question": null
    }
  }
}
```

Mary rechecks the exact current requirements and requires accepted
lifecycle status, approval reference and explicit acceptance criteria for
each selected requirement. This reads canonical lifecycle status; it does
not recreate native requirement acceptance evidence. Aharon inventories the
current architecture, checks the proposal and returns it for review. Use
one of explicit selected pattern, structured design or an unstructured
question. With no matched pattern/design and no separately prepared
semantic host, the result is clarification. Do not put a requirement change
and an architecture request into the same mutation request.

After review:
1. New request, `mode: "propose"`, `decision_id: "ADR-001"`,
   the exact returned `proposal`, `expected_revision: null`,
   `approval_ref: null`. This can create only a proposed ADR. The
   JSON canonical decision digest is returned as `revision`.
2. Review that exact proposed ADR independently. The existing approval store
   must contain a valid workflow-continuation decision: action
   `architecture.approve_decision`, principal `architecture`, independent
   approved_by, resource formed by adding `resource: architecture_decision`
   to `tools.architecture.commission.approval_choice(workspace, decision_id,
   proposal, revision)`; fingerprint and target_fingerprint are the
   canonical digest of that choice; source_fingerprint is the revision.
   The approval must be current, action-bound and not self-approved.
3. New request, `mode: "approve"`, same decision_id/proposal, exact
   proposed ADR revision and approval_ref. Only this specific ADR changes.
4. New request, `mode: "handoff"`, decision_id, exact approved ADR
   `expected_revision`, original exact requirements_revision and
   requirement_refs. David reads the current approved decision,
   revalidates the independent grant and approval, and returns exact affected
   leaf stories and unmapped requirements under a separate read-only grant.
   David's receipt explicitly says traceability review required and no
   dispatch authority. Expired approval, concurrent edits, stale revisions
   or unclassified holds stop the handoff.

An interrupted write retains the actual ADR and requires reconciliation;
never infer successful execution from a failed response. Replays recheck
point-of-use permissions and read revisions. All source-changing project
operations remain POSIX-only until Windows native controls are verified.

## Deliberate remaining scope

The reviewed ADR stores a complete candidate design; applying coordinated
changes to the canonical component/interface inventory or source code,
source-derived dependency analysis and automatic scoped contextual retrieval,
project story decomposition/scheduling, live provider and native acceptance
are separate backlog obligations. The existing Rig Build canonical
architecture/planning path is not rewritten by this assigned-project tool.
Real multi-agent operation and Windows native execution remain tracked.
