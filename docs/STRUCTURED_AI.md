# Structured AI shared capability (Wave 3)

The two existing catalogue tools, `ai.interpret` and `ai.generate_structured`,
now have registered input/output contracts and executable bindings. They reuse
`AIGateway` and the existing provider adapters, not a second provider pathway.
They cannot modify source or select a provider from model output. The existing
coding path, coding-proposal retention and deterministic application are distinct
operations in the same gateway.

## Trusted commissioning boundary

* Prefer registered deterministic operations. The trusted host prepares compact,
  scoped input using the existing context compiler/retrieval paths; no implicit
  context expansion or model-supplied schema. Obtain a decision from
  `engine.model_routing.select_model` using verified machine inventory and budget.
  Model profiles are logical tiers, not CLI model names.
* Configure operation-specific **trusted** model capabilities
  (`structured_operations[operation]`: transport, inline input_schema,
  output_schema). Model and transport must be explicitly available and authorized.
  Existing provider configuration is unchanged; no live structured contract or
  provider-specific grant is installed by this patch.
* Construct the existing gateway with trusted adapter, permission and approval
  checks, cancellation, central `UsageLedger`, durable execution and session
  budget stores. Use the existing constrained process policy and private
  artifact area for CLI; API uses its existing constrained endpoint adapter.
  A real CLI sandbox/process policy and local authenticated provider must be
  independently commissioned; prompt instructions alone are not isolation.
* Bind the fully prepared, exact request and routing decision using
  `tools.ai.structured.prepared_structured_call` around normal dispatcher
  execution. No host context means denial. Request carries explicit agent,
  operation, workspace, task, workflow, execution, route and one-invocation
  budget; no edit scope or fallback. Dispatcher gates exact request-digest
  scopes for ai.invoke, network.external, telemetry.publish, approval.read
  and process.execute only for CLI. Gateway independently checks exact
  operation/input-schema/payload digest approval and permissions. No blanket
  permissions, automatic upgrade, paid fallback, retries or automatic source writes.
* Validate output against the trusted operation contract. Reconcile uncertain
  outcomes rather than retry blindly. A separately reviewed retry requires
  fresh bounded authority and a validation-aware routing decision. CLI
  reported token caps remain soft; measured overrun/unknown usage is not
  silently accepted on the structured path.

## Token measurement

The central ledger separates provider-reported input/output/cache/reasoning
tokens from canonical serialized UTF-8 payload and schema byte counts, SHA-256
payload identity, optional exact CLI stdin bytes and a ceil(bytes/4) local
estimate. No raw prompt, result or schema is stored in usage metadata.
The estimate is not actual provider tokens, context overhead or cost.
A matched real-provider benchmark and provider/client version provenance
remain acceptance obligations; no claim of measured monetary savings.

## Role and skill availability

No active skill subset or runtime grant changes. Existing skill declarations
already reference these tools: Adam intake.interpret; Mary requirements.extract,
identify_gaps, define_acceptance, assess_impact; Aharon architecture.assess,
design, define_interfaces; David delivery.resolve_dependencies, decompose;
Idris development.analyse; Noah testing.analyse_failure, design; Solomon
quality.review_changes, assess_compliance; Khwarizmi knowledge.detect_patterns,
capture, deduplicate, recommend. Moshe has no current proposed structured AI
sequence; use deterministic release operations unless another bounded need is
approved. These proposed skills remain planned. Post-Wave-6 commissioning
must establish actual host wiring, permissions, contracts, role bindings and E2E
evidence before declaring them operational. Track this in RIG-0005.26 and the
existing RIG-0008 stories. No alternative source of backlog truth.

Adam commissioning update (RIG-0005.34): the existing `intake.interpret` skill
has an exact trusted binding to `ai.interpret`, scoped to Adam and an explicitly
prepared local Luna subscription CLI. See [Adam intake](ADAM_INTAKE.md) for
confirmation and grant boundaries. This does not activate other agent skills
or install a live provider/grant; real provider acceptance remains pending.
