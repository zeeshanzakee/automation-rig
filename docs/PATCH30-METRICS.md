# RIG-0009.5 · Owner operation metrics

Run `python -m engine.operation_metrics` in a private terminal from the controller checkout. The command reads the existing shared SQLite database in one read-only transaction. It creates no grants, launches no provider, contacts no remote and emits no record identifiers, prompts, tokens or costs. It has no workspace HTTP route.

The cohort is all retained records at the reported central outbox sequence. Reconcile comparable snapshots only. A changed manifest can make older attempts unclassifiable. The report checks event identity against the mirrored central ledger and uses the existing usage-event join. An unavailable database yields null ratios. Corrupt identities, invalid permissions or a ledger beyond the bounded scan return a blocked report and exit 2. This is operational evidence and carries no acceptance authority.

## Definitions and known gaps

- **Deterministic ratio** divides classified deterministic tool completions by all classified tool completions. Each eligible execution and step pair contributes its final completed attempt once. It needs matching start and completion events, attempt count, pinned manifest digest and version, trusted binding and dispatch evidence. Unmapped raw outputs are checked against their digest. A mapped output retains only a projection, so the original result cannot be rehashed from that checkpoint. Parent skill summaries, skipped steps and unsuccessful or unfinished attempts do not inflate completions. Missing class evidence is counted separately. A zero denominator yields null.
- **Embedding** is non-generative and has its own class. A workflow combining an embedding step and a deterministic step contributes one observation to each class. The workflow-level mixed count is separate from the operation denominator. A generative registration requires a positive invocation count. The mixed fixture tests the classifier. Currently planned vector manifests remain inactive, and unregistered embedding work has no durable tool-attempt observation here.
- **Initial queue wait** is the arithmetic mean in milliseconds from execution creation to first recorded step start for workflows containing a tool. Missing or inverted pairs are excluded and counted. This measures initial dispatch latency only. It excludes pre-creation backlog time and subsequent approval waits.
- **Claim collision** divides confirmed competing outcomes by held plus competing outcomes, using the latest retained continuation checkpoint per coordinated session and task. A held claim must match session, machine, task and commit shape. Remote outages and ambiguous evidence are separate. Already integrated work is excluded. Retries within one session and historical transitions that were overwritten cannot be reconstructed.
- **Retry success** divides succeeded reattempts by paired terminal reattempts directly following a failed attempt in the same gateway execution. Consecutive attempt numbers, timestamps, task, workspace, agent, workflow, operation, provider, model and transport must agree. This does not link newly created executions or infer a retry from two similar calls.
- **Escalation requests** count unique model-upgrade or provider-change requests matching durable central attempts by attempt ID, agent and Rig task. Their fraction uses all paired model attempts. Owner approval of a recommendation does not prove a changed route was dispatched. Actual escalation rate, defined as changed-route model attempts divided by eligible model attempts, stays null while that linkage is absent.

## Verification

```sh
python -m pytest -q tests/test_operation_metrics.py tests/test_events.py \
  tests/test_model_decisions.py tests/test_common_observability.py
```

These checks exercise criteria 1, 2, 3 and parts of 6. Criteria 4 and 5 still require wider correlation, delivery and refinement evidence. A real operational sample and independent confirmation remain separate.
