# Mary — requirements commissioning (RIG-0005.35)

Adam's existing submit route resolves the exact target first. For an existing
project, submit an enhancement with a structured requirements input. The
preview lists exact Adam and separate Mary grants; it does not install them.

```sh
python -m engine.cli submit --preview --request-json '{"request_id":"demo-review-1","workspace_id":"demo","intent":"enhancement","constraints":{"requirements_input":{"items":[{"id":"REQ-001","title":"CSV export","description":"Export selected rows","acceptance_criteria":["CSV contains exactly the selected rows"]}]}}}'
```

After the operator installs the exact separately reviewed runtime grants, run
the same command without `--preview`. Mary reads the current requirements and
returns a proposal, current revision, measurable criteria, deterministic gaps
and impact by requirement ID; no automatic write. Input-only registered tools
also check explicit conflicting constraint keys, duplicate titles and required
NFR dimensions. A structured record must remain proposed. Submit a *new*
request ID with `constraints.requirements_change` containing the reviewed
`expected_revision`, `change` (operation add or edit, requirement_id, requirement)
and `approval_ref: null` to persist a proposed record using exact CAS and current
permissions. Preview this new request first. For approval, rejection,
supersession or retirement, use operation transition, requirement_id and
target_status; exact independently recorded workflow-continuation approval
must bind workspace, requirement ID, status, revision and current requirement
digest. Mary cannot manufacture approval or verified implementation evidence.
See the registered change contract. Use a new request for subsequent changes;
a replay is not a second write. The existing history journal retains before
and after revisions.

For free text, Mary returns clarification if an authorised semantic host is
unavailable. A configured trusted Python host can prepare an exact
`engine.mary_requirements.semantic_call`, then use the existing structured AI
gateway, its external invocation grants, durable budget/usage and independent
approval. One bounded subscription CLI call, Luna by default; higher profile
only when explicitly selected and authorised and adequate to complexity.
The payload includes only bounded exact-term relevant current requirements;
the result contains questions, candidate requirements and explicit assumptions,
never approvals or writes. Human replies are submitted as new reviewed input.
No API/paid fallback or automatic upgrade. No actual provider has been called
by this contribution. The shared context/knowledge retrieval skills are
available on Mary's role but automated compiler/vector retrieval, actual host
configuration, live provider/UAT and richer domain elicitation remain tracked.

Mary does not update the project backlog, schedule development, change
architecture, approve quality, or certify verification. David reviews exact
requirement-to-story references using his own authority. Existing Rig Build
canonical requirement/refinement paths remain unchanged; this project update
tool cannot directly edit Rig Build. The broader coordinated decomposition,
multi-file graph change and stale remote claim reconciliation in RIG-0004.44
remain pending. An explicitly David-owned dependency-only hold may be
reassessed with the complete DoR and exact revision; unclassified manual,
security, quality or approval holds remain blocked.

Windows supports the portable tests only. Native requirements file effects
remain fail-closed until RIG-0005.31; actual machine UAT is RIG-0005.33.
