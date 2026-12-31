# Patch 32 | Story acceptance, coordination and local matching

Start from committed Patch 31 tree `f3e6d7e8682dd549c0b71e26a9ab5511c5691747`.
The scripts prepare a separate local review branch. They do not grant permissions, publish code, start a live job or promote a release.

## Owner decisions

RIG-0007.7 and RIG-0007.8 are terminally cancelled under OWNER-20261231-CLOSURE. Their seven historical criteria remain visible. Cancellation never supplies a pass or a fulfilled prerequisite. RIG-0024.3 retains its other dependencies. The old sequencing link is recorded separately. CR-015 and CR-017 remain part of the historical record. No compulsory control or defect is cancelled. RIG-0005.4 AC3 retains the prior wording in its history.

For a **story decision**, examine just that story’s own criteria. An unfinished predecessor cannot veto recognition of existing work. Scheduling a new implementation, executing a privileged step, claiming a milestone or releasing still requires the applicable runtime and safety checks. If an AC itself requires an integrated result, show that result. No bulk reopening, evidence expiry by source fingerprint, inferred acceptance or test omission is added. Git tree and package identity guard application. A stored approval for an operation cannot be used to authorise a different operation.

## Independent review

Run the examples from the candidate root with the Rig interpreter. Keep review files outside the checkout.

```bash
py="$HOME/AutomationRig/rig/.venv/bin/python"
private=$(mktemp -d "${TMPDIR:-/tmp}/rig32-review.XXXXXXXX")
"$py" -B -m engine.quality_commission criteria RIG-0005.4 > "$private/review.json"
"$py" -B -m engine.weekly_audit audit > "$private/declarations.json"
```

Solomon can assess each row of the returned `worksheet`. Save just the worksheet object as `$private/decisions.json` with the original task ID, every ordinal, exact criterion text, verdict, evidence references and rationale. Use `passed`, `failed` or `pending`. The following check is read-only.

```bash
"$py" -B -m engine.quality_commission criteria RIG-0005.4 --judgments "$private/decisions.json"
```

This validates completeness. It cannot authenticate an arbitrary reference, sign Solomon’s verdict or update the lifecycle. Use the existing independent review path for an actual decision. Historical recognition still requires a real prior acceptance and reviewed mapping. The older 98-story assessment includes additional items and historical cancellations. It is preserved for audit. The 93-story owner queue has 91 active entries after the two cancellations. Neither denominator is a count of unbuilt features.

## Local matching

Use the central operator conversation with a fresh reviewed chat allowance. Check that the preview lists MiniLM. Select Adam and enter `/intent fix defect`. An exact match uses a chat slot and zero model calls. Try `/intent help me repair this faulty screen` to exercise local similarity ranking. This can suggest a single label or ask for clarification. It never starts a workflow. A failed model attempt uses the reserved slot. View central usage for `local`, `sentence-transformers/all-MiniLM-L6-v2`, input length and the shared session. Exact rules stay deterministic.

The model is an encoder for sentence similarity. It does not generate instructions, evaluate acceptance or replace the coding provider. Inference uses the existing local CPU environment with downloads disabled. The worker checks a 480-byte request, 1,024 total input tokens, a 90-second ceiling bounded by the session, a 0.60 minimum score and 0.10 lead. These are initial suggestion thresholds. A tie or low score needs clarification. Local-only turns are excluded from later model history. No automatic retry or remote fallback is available for this command. Other chat messages retain their previously authorised routing.

```bash
"$py" -B -m engine.machine_policy locations
```

The metadata check is local and does not load weights. Ignored model files in main need not exist in a linked worktree. Use the already provisioned trusted controller after integration. Do not copy credential stores or symlink the model. A plain model cache without the Rig’s reviewed worker and ready marker is insufficient. No downloads, credential reads or inference are performed by patch installation.

The explicit metered OpenAI coding route now requires the existing `macos_keychain` selector and the protected backend. The inherited environment-key route is disabled, including when the selector is absent. This supersedes the compatibility row in PATCH31-KEYCHAIN.md. Existing CLI subscription authentication remains separate. No profile or key is changed here.

## Coordination and planning

```bash
"$py" -B -m engine.coordination_host preview < docs/coordination-example.json
printf '%s\n' '{"project":"rig-build"}' | "$py" -B -m engine.coordination_host history-scope
```

The example is deliberately inert. Runtime `run` with the same document requires existing delivery.plan authority for the plan and each task. Each tool must separately authorise its own actor. Cross-project receipt consumption checks backlog.read at the source and delivery.plan at the recipient. Permission checks are repeated at use. The host uses deterministic skills only. Replaying a completed plan does not run those steps again. A changed plan needs its own workflow identity. Uncertain work requires an independent receipt before retry. A verified compensation receipt records the effect of a separately authorised rollback. It cannot perform rollback itself.

With existing scoped knowledge.read authority, `analysis-preview` reads a bounded projection and returns the exact second scope. `analyse` invokes Khwarizmi’s registered pattern detector. Both use the same project JSON as `history-scope`. Only deterministic transition counts are analysed, never prompts or workspace token totals. Unknown and stale projections are refused. The central history keeps at most 200 events in one view, with truncation indicated. There is no automatic grant or provider escalation.

```bash
printf '%s\n' '{"tasks":["RIG-0002.6","RIG-0003.3","RIG-0010.1"],"capacity":2}' |
  "$py" -B -m engine.refinement_commit diagnose
"$py" -B -m engine.refinement_commit preview < docs/refinement-example.json
```

Run planning previews on a clean committed controller. Diagnosis under existing authority can write a registered skill checkpoint. Return the exact `next_review` as `previous` on a later unchanged queue. Repeated selection moves to Mary and the other eligible wave remains visible. A manual hold is never retried. Missing review authority is reported. David owns scheduling, Mary owns requirements and Solomon owns independent review.

The split example only previews an allocation. The original retrieval story and its 35 indexing cases are unchanged by the patch. Every AC is allocated once, every case survives and each downstream consumer names its required ordinals. Only unclaimed proposed implementation leaves with one clear specification and criterion catalogue are supported. Ambiguous groups, defects, restoration work, protected holds and the reserved follow-ons require a separate preservation review. A split does not deliver a feature. Children remain proposed and non-dispatchable.

After the normal scoped authority process and independent preservation review, `stage --plan PLAN --approval REF` takes the same request on stdin and creates a single private `refs/rig/refinements/PLAN` Git candidate. The temporary index leaves the user checkout unchanged. Inspect it with `git diff HEAD refs/rig/refinements/PLAN` using the actual plan value. Repeating the exact stage recovers it. `withdraw --plan PLAN --approval REF` verifies the candidate and moves only this private reference back to its base. An edit or moved base stops publication. No private ref is automatically merged. Recalculate normal readiness when an independently reviewed proposal is integrated.

## Weekly checkpoint

The optional launchd job runs on login and hourly. Only a new local calendar week creates a checkpoint. It records missed weeks as catch-up observations from the current snapshot. It does not reconstruct old snapshots, execute tests, approve changes or dispatch providers. Keep the timezone stable. Review the generated file from an integrated trusted controller first.

```bash
"$py" -B -m engine.weekly_audit plist --zone Australia/Melbourne > "$private/weekly.plist"
plutil -lint "$private/weekly.plist"
plutil -p "$private/weekly.plist"
```

Only if you choose to activate this job on the trusted Mac, use the following in the same shell. The exclusive copy avoids overwriting a previous installation.

```bash
(
  set -eu
  target="$HOME/Library/LaunchAgents/local.automation-rig.weekly.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
  test ! -e "$target" && test ! -L "$target" || exit 1
  (umask 077; set -C; cat "$private/weekly.plist" > "$target")
  launchctl bootstrap "gui/$(id -u)" "$target"
  launchctl print "gui/$(id -u)/local.automation-rig.weekly"
)
```

To stop it, run `launchctl bootout "gui/$(id -u)/local.automation-rig.weekly"` and move the reviewed plist outside LaunchAgents. The patch runner never installs or loads this job.

## Regression repairs

P31-F01 requires a reviewed test inventory both at capture and inspection. The reference file includes each exact node, with only the declared platform-specific Seatbelt case substituted on macOS. P31-F02 reports staged paths when present and otherwise compares the local commit to its first parent, including deleted paths. Missing shallow history fails closed. These controls check actual executions. They never select a shorter regression or mark historical evidence stale. Existing private Patch 31 evidence should stay with its original controller.

## Criterion and source index

The following links are test leads. A passing lead alone never certifies an AC. The bundle provides the complete exact node IDs, including parameter values. Review items flag scope that still needs judgment or further work. No accepted lifecycle transitions, operational sign-off or release authority are included.

## RIG-0004-13

**RIG-0004.13** · Grouped traceability metadata reconciliation

`engine/commissioning_review.py` · `engine/weekly_audit.py` · `engine/acceptance_run.py`

**AC1 · Targeted checks** — Every repaired link resolves and is reciprocal.

Audit resolves reciprocal requirement, acceptance, specification and trace links.

`tests/test_commissioning_review.py::test_repaired_links_are_reciprocal_and_open_cases_remain_distinct`

**AC2 · Targeted checks** — Every mapped automated case names an exact executed test node from current-source evidence.

Exact collection identities and passing JUnit rows are checked separately from links.

`tests/test_acceptance_run.py::test_private_recheck_detects_drift` · `tests/test_patch32.py::test_inventory_pin_cannot_be_substituted`

**AC3 · Targeted checks** — Ambiguous associations remain unresolved and are reported separately.

Ambiguous associations stay unresolved. Supporting links do not become primary proof.

`tests/test_commissioning_review.py::test_supporting_evidence_cannot_promote_a_case` · `tests/test_commissioning_review.py::test_trace_does_not_convert_unmapped_cases_to_pass`

**AC4 · Targeted checks** — Missing automated coverage and manual/external gates remain mandatory and separately classified.

Unmapped, manual and external cases stay open and cannot count as passes.

`tests/test_regression.py::test_comprehensive_run_does_not_discharge_separate_checkpoint_gates`

**AC5 · Targeted checks** — Unrelated verified implementation is not blocked solely by missing administrative mappings.

Worksheets and recognition ignore sequencing. Gaps in the story’s own proof remain actionable.

`tests/test_patch32.py::test_criteria_only_review_survives_replanning_without_acceptance_or_refresh` · `tests/test_patch32.py::test_recognition_is_independent_of_predecessor_status`

**AC6 · Review needed** — Independent periodic audit checkpoints cover backlog completeness, implementation traceability and test effectiveness.

A separate scheduled checkpoint covers declaration completeness and exact case inventory. Solomon must assess assertion quality and observe the schedule on the Mac.

`tests/test_patch32.py::test_weekly_launchd_catchup_and_independent_trace`

**AC7 · Review needed** — Reconcile missing/invalid test mappings, reciprocal links and acceptance references in grouped work; distinguish actual coverage deficiencies from administrative metadata, audit separately from routine regression.

Reconciled the mapped subset. Ambiguous records and specifications with no authoritative case still require review. See the audit output.

`tests/test_commissioning_review.py::test_repaired_links_are_reciprocal_and_open_cases_remain_distinct` · `tests/test_patch32.py::test_weekly_launchd_catchup_and_independent_trace`

## RIG-0004-44

**RIG-0004.44** · Governed story refinement and dependency reconciliation

`engine/refinement_commit.py` · `engine/obligation_graph.py` · `engine/refinement.py`

**AC1 · Review needed** — Conserve original mandatory obligations and stable lineage; map exact downstream dependencies to independently sufficient verified capabilities.

All AC ordinals and case IDs must survive. Each consumer names its required subset. Semantic sufficiency requires independent preservation review.

`tests/test_refinement_commit.py::test_planning_ref_is_atomic_recoverable_and_withdrawable` · `tests/test_refinement_commit.py::test_split_rejects_loss_duplicate_and_unknown_consumer`

**AC2 · Targeted checks** — Stage coordinated canonical changes, validate requirements/test traceability, graph, milestone closures and gate preservation; detect concurrent changes and recover without overwriting unrelated edits.

One private Git ref publishes the proposed document set atomically. Interrupted retry, dirty files and withdrawal are tested.

`tests/test_refinement_commit.py::test_planning_ref_is_atomic_recoverable_and_withdrawable` · `tests/test_refinement_commit.py::test_split_rejects_loss_duplicate_and_unknown_consumer`

**AC3 · Review needed** — Recalculate readiness; distinguish story refinement from new delivered capability; support safe parallel execution with file/interface/resource/worktree conflict checks.

Child status stays proposed and non-dispatchable. Dependency closure and scheduling conflicts are checked. Final live readiness is assessed after integration.

`tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness` · `tests/test_refinement_commit.py::test_planning_ref_is_atomic_recoverable_and_withdrawable`

**AC4 · Review needed** — David detects repeated unchanged selection, blocked critical path, partially delivered scope, evidence/activation deadlock or all-work-blocked state; invoke Mary for requirements diagnosis and continue other eligible work. Mary owns semantic criteria/refinement, David owns scheduling. No blanket operator approval for authorised requirement-preserving refinement; no silent removal of mandatory gates or scope. Commit coordinated changes with provenance, before/after obligation coverage, concurrency validation, rollback/recovery and independent preservation checks. Reuse applicable historical acceptance via RIG-0004.43; do not fabricate acceptance.

Registered Mary, David and Quality checks cover reviewed proposals. No automatic integration, reclassification of an unknown effect or acceptance on behalf of Solomon.

`tests/test_patch32.py::test_recognition_is_independent_of_predecessor_status` · `tests/test_refinement_commit.py::test_planning_ref_is_atomic_recoverable_and_withdrawable` · `tests/test_refinement_commit.py::test_review_queue_unchanged_selection_yields_to_independent_work`

## RIG-0005-21

**RIG-0005.21** · Add bounded conditional skill execution and recovery

`engine/workflow.py` · `engine/refinement_commit.py`

**AC1 · Targeted checks** — Conditions use only a documented finite declarative operator set over validated prior outputs

Bounded typed equals and not-equals predicates use prior validated outputs.

`tests/test_common_workflow.py::TestCommonWorkflow::test_typed_predicates_and_transitive_skip`

**AC2 · Targeted checks** — Unknown, malformed or ambiguous conditions reject before tool execution

Unknown references and ambiguous operators fail validation.

`tests/test_common_workflow.py::TestCommonWorkflow::test_typed_predicates_and_transitive_skip`

**AC3 · Targeted checks** — Failed prerequisites skip dependent steps and propagate structured failure

Failure skips dependent work and keeps the overall failure.

`tests/test_common_workflow.py::TestCommonWorkflow::test_independent_pure_branch_does_not_accept_failed_work`

**AC4 · Targeted checks** — Resume reuses checkpoints only when idempotency and source conditions still match

Changed registration stops reuse. Identical operations reuse their checkpoints.

`tests/test_common_workflow.py::TestCommonWorkflow::test_typed_predicates_and_transitive_skip` · `tests/test_workflow.py::test_changed_registry_blocks_resume`

**AC5 · Targeted checks** — Existing deterministic sequential workflow behavior remains unchanged

Sequential and registered execution retain their existing path.

`tests/test_common_workflow.py::TestCommonWorkflow::test_typed_predicates_and_transitive_skip` · `tests/test_runtime.py::test_registered_skill_composition_persists_child_dispatch_and_resumes`

**AC6 · Review needed** — Route an unchanged blocker to prerequisite repair or Mary-led refinement; continue independent eligible work without retry loops. Distinguish acceptance evidence production from operational agent activation and preserve checkpoint identity.

Explicit review-queue handoff prevents repeated selections and keeps independent work visible. A live activation or an autonomous repair was not attempted.

`tests/test_refinement_commit.py::test_review_queue_unchanged_selection_yields_to_independent_work`

## RIG-0005-25

**RIG-0005.25** · Wave 2: context discovery, compilation and knowledge retrieval

`engine/session_prepare.py` · `engine/self_build.py` · `engine/planning.py` · `engine/coding_context.py`

**AC1 · Targeted checks** — Exact committed Python projection, local dependency closure and source hash; deny out-of-scope, missing symbols and revoked permissions before reading.

Existing committed Python projection and denial tests.

`tests/test_common_context.py::TestCommonContext::test_committed_context_projection_and_permissions`

**AC2 · Targeted checks** — Reuse the approved discovery kernel for Mary, including exact NFR links, bounded deterministic selectors, and gaps rather than inferred authority.

Existing Mary discovery and NFR scope checks.

`tests/test_common_context.py::TestCommonContext::test_mary_scoped_recommendations`

**AC3 · Targeted checks** — Exact ID first, then structured and keyword retrieval from scoped authoritative sources; ambiguous/duplicate IDs fail; inaccessible sources excluded; no vector or AI calls for exact/keyword results.

Deterministic scoped lookups run before semantic search.

`tests/test_common_context.py::TestCommonContext::test_exact_structured_keyword_retrieval`

**AC4 · Targeted checks** — Semantic fallback only when explicitly enabled and vector.read authorised; reject stale, unknown or cross-scope hits; return authoritative source content and references only.

Hints must resolve against current authorised sources.

`tests/test_common_context.py::TestCommonContext::test_semantic_hint_reconciled_to_current_source`

**AC5 · Review needed** — All ten registered roles may use the scoped common context and knowledge skills. Require exact permissions and allow no unauthorised reads. Deterministic retrieval needs no model. Advisory model access follows each role’s approved route, shares the session limit and records usage centrally. No implicit grant or provider fallback.

Ten role registrations and central chat accounting are preserved. No live calls for those agents were made.

`tests/test_adam_chat.py::test_local_intent_uses_one_shared_turn_and_never_remote` · `tests/test_commissioning_review.py::test_ten_agent_owner_revision_and_history` · `tests/test_common_context.py::TestCommonContext::test_registered_knowledge_scope_and_skill_dispatch`

**AC6 · Targeted checks** — Extend existing preview/live compiler with exact mandatory test mappings, deterministic capsule digest and component bytes; fail closed on missing or duplicate links; preserve budget bounds.

Preflight and compilation reject missing or duplicate links and retain mandatory cases and measured local bytes.

`tests/test_common_context.py::TestCommonContext::test_existing_compiler_capsule_and_mandatory_links` · `tests/test_patch32.py::test_duplicate_links_fail_closed_before_provider` · `tests/test_token_efficiency.py::EfficiencyTests::test_real_context_compiler_projection_and_budget`

## RIG-0020-8

**RIG-0020.8** · Detect candidate isolation prerequisites in commissioning preflight

`engine/candidate_isolation.py` · `engine/operational_commission.py` · `engine/session_prepare.py` · `tools/ai/execute_coding_task.py`

**AC1 · Targeted checks** — Use shared deterministic prerequisite validation in preflight and native candidate setup; reject protected-root overlap before provider reservation.

Protected roots are checked for equal, nested and enclosing paths before provider reservation.

`tests/test_patch32.py::test_preflight_rejects_both_directions_of_overlap`

**AC2 · Host evidence needed** — Return actionable finite reason codes without secrets; preflight must never claim a live provider authentication or sandbox execution proof it did not obtain.

Preflight limits its claim to static checks. Actual Seatbelt and provider authentication require the Mac.

`tests/test_operational_commission.py::TestOperationalPortable::test_native_preflight_reports_no_provider_proof` · `tests/test_patch32.py::test_preflight_rejects_both_directions_of_overlap`

## RIG-0024-24

**RIG-0024.24** · Machine-local configuration store and unified execution policy

`engine/machine_policy.py` · `providers/openai_responses.py` · `tools/ai/execute_coding_task.py` · `engine/local_intent.py`

**AC1 · Review needed** — One versioned, validated configuration resolver owns machine-local operational values; documented precedence and provenance; repository contains safe defaults and constitutional ceilings only. All consumers use the same resolved policy.

Existing resolver and safe ceilings are reused. No claim that every outstanding host-specific service has been migrated.

`tests/test_machine_policy.py::test_revision_review_restart_and_rollback` · `tests/test_machine_policy.py::test_strict_closed_secret_free_settings`

**AC2 · Targeted checks** — Support per-agent, per-model, per-task and default timeout configuration up to 18000 seconds per provider invocation; separately bounded session duration with allowance for preparation, testing and cleanup. Network tunnel, process, adapter and workflow deadlines never exceed the approved envelope or reset on reconnect/retry. A short connection timeout remains separate.

Deadline precedence, expiry and budget checks use synthetic clocks.

`tests/test_machine_policy.py::test_deterministic_timeouts_and_deadline_reserve` · `tests/test_machine_policy.py::test_fake_clock_session_budget_survives_restart`

**AC3 · Host evidence needed** — Expose machine identity, workspace/interpreter/CLI locations, SQLite state/approval/usage database paths, ChromaDB endpoint and collection/embedding settings, dashboard ports, and other local service locations; validate paths, connectivity, scopes and ownership without silent relocation or data loss.

Local model metadata is visible. Worker, vector connectivity, credentials and local service ownership require host verification.

`tests/test_machine_policy.py::test_explicit_locations_never_infer_a_session` · `tests/test_machine_policy.py::test_inspection_reports_external_input_drift`

**AC4 · Host evidence needed** — Maintain machine-local supported provider/model inventory, CLI versus API transport, subscription versus metered billing, capability/availability, logical Luna/Sol/Astra mappings, agent/task overrides, escalation modes, retry/approval and cost/token/concurrency budgets. No assumed availability, paid fallback or automatic escalation without exact authority.

Route, availability and budget denials are tested. Machine-specific inventory and actual transport availability need confirmation.

`tests/test_coding_keychain.py::test_preflight_fails_without_access` · `tests/test_machine_policy.py::test_strict_closed_secret_free_settings`

**AC5 · Host evidence needed** — Store API credentials in macOS Keychain or equivalent protected secret backend, not plaintext JSON, source, logs, telemetry or provider prompts. Configuration holds secret references only; use dedicated CLI authentication and least-privilege credential access. Reject invalid permissions, aliases and candidate mutation.

The metered coding path requires explicit Keychain configuration. Raw environment keys are ignored. No real secret was accessed.

`tests/test_ai_execute_coding_task.py::test_build_gateway_uses_production_selector_and_durable_api_accounting` · `tests/test_coding_keychain.py::test_fixed_lookup_only_after_approval_and_no_logged_secrets` · `tests/test_coding_keychain.py::test_no_fallback_on_error_or_change_during_os_prompt`

**AC6 · Host evidence needed** — Provide local setup/config show-redacted, validate, set, migrate, rollback and drift reporting; owner-authorised changes only. Support restart and a second machine with different local settings without changing Git-tracked source. Preserve existing databases, model inventory, approvals, historical accounting and evidence.

Setup, inspection, migration and rollback use disposable state. A real second machine is untested.

`tests/test_machine_policy.py::test_migration_metadata_only_and_drift` · `tests/test_machine_policy.py::test_migration_rejects_protected_state_and_symlink` · `tests/test_machine_policy.py::test_revision_review_restart_and_rollback`

**AC7 · Targeted checks** — Bind effective non-secret policy fingerprint and version to each reviewed preview and operating envelope; changes cannot extend running or expired authority; missing/invalid configuration fails closed. No blanket security gate waiver or rewriting old approvals.

Current policy remains bound to authority. This check does not age an accepted story.

`tests/test_machine_policy.py::test_inspection_checks_expiry_without_renewal` · `tests/test_machine_policy.py::test_inspection_reports_external_input_drift`

**AC8 · Host evidence needed** — Positive and negative automated tests exercise five-hour policy propagation using a fake clock, short and long deadlines, expiry/cancellation, insufficient session time, secret redaction, configuration precedence, drift, restart and migration; actual host validation and independent review before activation.

Mac use, independent review and host activation remain open.

`tests/test_machine_policy.py::test_deterministic_timeouts_and_deadline_reserve` · `tests/test_machine_policy.py::test_fake_clock_session_budget_survives_restart` · `tests/test_machine_policy.py::test_strict_closed_secret_free_settings`

## RIG-0024-7

**RIG-0024.7** · Define deterministic coordination contracts and event handovers

`engine/coordination.py` · `engine/coordination_host.py`

**AC1 · Targeted checks** — Proposed versioned contracts define validation, compatibility, identity and stable correlation for commands, events, queries, results and exceptions.

Version, identity, correlation and invalid-message handling exercised.

`tests/test_coordination.py::test_exchange_compatibility_and_exception_correlation`

**AC2 · Targeted checks** — State machines define legal transitions, terminal states, timeout/retry semantics, checkpoints and recovery; invalid transitions fail closed.

Recovery holds uncertain effects. Expired claims cannot start late.

`tests/test_coordination.py::test_crash_replay_expiry_unknown_and_no_retry_without_evidence` · `tests/test_coordination.py::test_expired_foreign_reservation_releases_scope_but_late_worker_cannot_start`

**AC3 · Targeted checks** — Dependency resolution, schedule choice, routing and transitions are deterministic with stable tie-breaking; policy versions, inputs, external observations and outcomes are recorded.

Deterministic dependencies, priorities and waiting order retain policy and observation records.

`tests/test_coordination.py::test_contract_compatibility_david_scope_and_dependency_order` · `tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness`

**AC4 · Targeted checks** — Events carry no authority; trusted runtime validates agent requests, blocks uncontrolled peer delegation, and preserves mandatory approval gates.

No self-authorising events. Current scoped grants checked before dispatch.

`tests/test_coordination.py::test_unauthorised_event_and_revocation_before_dispatch` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

**AC5 · Targeted checks** — No coordination-only logical agent is introduced; existing workflow, dispatcher, scheduler and runtime are extended.

The opt-in host dispatches registered skills. No new agent or replacement default scheduler.

`tests/test_commissioning_review.py::test_ten_agent_owner_revision_and_history` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

## RIG-0024-8

**RIG-0024.8** · Add scoped ownership, capability discovery and deterministic fairness

`engine/coordination_host.py` · `engine/coordination.py` · `engine/obligation_graph.py`

**AC1 · Review needed** — Capability/resource discovery uses validated registered declarations and current observations; stale or unknown capacity is not allocatable.

Registered capabilities and a current bounded host capacity are used. Actual machine contention needs host exercise.

`tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

**AC2 · Targeted checks** — Ownership and leases are atomic, scoped, expiring and recoverable; expired, duplicate or out-of-scope claims fail closed.

Scoped atomic ownership and expired reservation handling.

`tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness` · `tests/test_coordination.py::test_expired_foreign_reservation_releases_scope_but_late_worker_cannot_start`

**AC3 · Targeted checks** — Overlapping write scopes are detected before dispatch; disjoint scopes run only within approved concurrency limits.

Overlap waits and disjoint independent execution stay within plan capacity.

`tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

**AC4 · Targeted checks** — Equivalent eligible work has stable deterministic tie-breaking and documented fairness bounds; waits and reasons persist.

Stable order uses priority, accumulated waits and task ID among eligible tasks. No bound while authority or capacity is unavailable.

`tests/test_coordination.py::test_durable_claim_overlap_capacity_and_fairness`

**AC5 · Review needed** — Default-deny permissions are scoped to instance, workflow, project, task and resource; testing, quality and release duties remain independent.

Per-plan and per-task grants include instance and input. The host cannot grant release authority. Operational separation must be witnessed on the Mac.

`tests/test_coordination.py::test_unauthorised_event_and_revocation_before_dispatch` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

## RIG-0024-9

**RIG-0024.9** · Implement idempotent handovers, replay and side-effect reconciliation

`engine/coordination.py` · `engine/coordination_host.py`

**AC1 · Targeted checks** — Duplicate or out-of-order events use stable idempotency keys and cannot repeat completed effects.

Repeated start and replay cannot repeat a completed skill.

`tests/test_coordination.py::test_skill_dispatch_checks_principal_input_and_cannot_repeat` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

**AC2 · Targeted checks** — Handovers reference validated workflow/task/instance and bounded context references; events cannot create authority or widen scope.

Handover references bind the project, instance, task and authorized receipt.

`tests/test_coordination.py::test_project_reference_requires_exact_recipient_digest_and_revocable_read` · `tests/test_coordination_host.py::test_cross_project_exact_receipt_and_revocation`

**AC3 · Targeted checks** — Replay reproduces ordered internal transitions and marks non-replayable external observations/effects.

Replay reports internal transitions. External effects are not reissued.

`tests/test_coordination.py::test_crash_replay_expiry_unknown_and_no_retry_without_evidence`

**AC4 · Review needed** — Recovery resumes from durable checkpoints; compensations are declared, permission-checked and idempotent; uncertain effects are reconciled before retry.

Recovery accepts independent, idempotent completed, no-effect or verified compensation receipts. The coordinator never launches an external rollback. The skill list is restricted to deterministic analyses.

`tests/test_coordination.py::test_compensation_receipt_is_idempotent_and_terminal` · `tests/test_coordination.py::test_crash_replay_expiry_unknown_and_no_retry_without_evidence` · `tests/test_coordination.py::test_three_distinct_receipts_exhaust_budget_and_cannot_be_reused`

**AC5 · Review needed** — Retries, recovery, handovers and compensation outcomes record policy version, input references and evidence.

Replay and receipt unit tests cover the kernel. An actual reconciled effect under production authority remains unobserved.

`tests/test_coordination.py::test_compensation_receipt_is_idempotent_and_terminal` · `tests/test_coordination.py::test_crash_replay_expiry_unknown_and_no_retry_without_evidence`

## RIG-0024-10

**RIG-0024.10** · Coordinate cross-project work and reference-based context

`engine/coordination.py` · `engine/coordination_host.py`

**AC1 · Targeted checks** — Cross-project dependencies use explicit scoped references and cannot mutate another project backlog without that project authorised route.

Two project scopes are required. A handover cannot update either backlog.

`tests/test_coordination_host.py::test_cross_project_exact_receipt_and_revocation`

**AC2 · Targeted checks** — Context handovers use references, provenance and bounded excerpts; access is revalidated at read time and secret-bearing content is excluded.

Revalidate source and recipient before consuming the bounded completion receipt.

`tests/test_coordination.py::test_project_reference_requires_exact_recipient_digest_and_revocable_read` · `tests/test_coordination_host.py::test_cross_project_exact_receipt_and_revocation`

**AC3 · Targeted checks** — Default-deny tests reject guessed identifiers, revoked access, wrong project/recipient and overbroad requests.

Guessed, revoked and incorrectly scoped references are denied.

`tests/test_coordination.py::test_project_reference_requires_exact_recipient_digest_and_revocable_read` · `tests/test_coordination.py::test_unauthorised_event_and_revocation_before_dispatch` · `tests/test_coordination_host.py::test_cross_project_exact_receipt_and_revocation`

**AC4 · Review needed** — David-authorised plan retains strategic priorities and dependency policy; runtime performs deterministic coordination only.

Exact David plan and task authority is checked. No live owner plan was approved or run here.

`tests/test_coordination.py::test_contract_compatibility_david_scope_and_dependency_order` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan`

## RIG-0024-11

**RIG-0024.11** · Add Coordination Intelligence and deterministic inefficiency analysis

`engine/coordination.py` · `engine/coordination_host.py` · `engine/delivery_intelligence.py` · `monitoring/frontend/observatory.js`

**AC1 · Review needed** — Events capture project/workflow/task/instance IDs; schedule choices/reasons; dependency/resource waits; handovers; ownership; retries/recovery; permission decisions; AI-assisted coordination; and human/David escalations.

Scopes, grants, observations, transitions and escalations are projected. No AI-driven coordination was enabled.

`tests/test_coordination.py::test_crash_replay_expiry_unknown_and_no_retry_without_evidence` · `tests/test_coordination.py::test_signals_use_outbox_project_freshness_and_deterministic_order`

**AC2 · Review needed** — Events are durable/replayable via existing outbox/ledger and respect project scopes and retention.

Durable scoped history is bounded to the latest 200 events. Truncation is explicit. Retention under a live operational policy needs review.

`tests/test_coordination.py::test_scoped_projection_rejects_corrupt_outbox_and_never_copies_payload` · `tests/test_coordination.py::test_signals_use_outbox_project_freshness_and_deterministic_order`

**AC3 · Host evidence needed** — Coordination Intelligence is added to the existing visual catalogue with provenance, unknown/stale states and source-event drilldown.

The existing dashboard shows ranked causes and event rows. Operator visual and accessibility acceptance remain open.

`tests/test_coordination.py::test_scoped_projection_rejects_corrupt_outbox_and_never_copies_payload` · `tests/test_coordination.py::test_signals_use_outbox_project_freshness_and_deterministic_order`

**AC4 · Targeted checks** — Khwarizmi performs deterministic aggregation and ranks inefficiency signals first; any AI is conditional, justified, central-gateway mediated and separately observable.

Khwarizmi uses the registered pattern detector with exact grants. Deterministic counts suffice. Zero reasoning calls.

`tests/test_coordination.py::test_signals_use_outbox_project_freshness_and_deterministic_order` · `tests/test_coordination_host.py::test_khwarizmi_registered_signal_review_is_bounded_and_revocable`

**AC5 · Targeted checks** — Workspace dashboards show no token values; the view is read-only and cannot approve, dispatch or promote work.

No token values or mutating control in the workspace projection.

`tests/test_coordination.py::test_scoped_projection_rejects_corrupt_outbox_and_never_copies_payload` · `tests/test_coordination_host.py::test_host_dispatches_registered_skills_once_with_exact_plan` · `tests/test_coordination_host.py::test_khwarizmi_registered_signal_review_is_bounded_and_revocable`

## RIG-0001-44

**RIG-0001.44** · Resolve request.match_rules permission and resource mapping

`tools/request/match_rules.py` · `engine/local_intent.py`

**AC1 · Targeted checks** — Implemented behavior and data access are inventoried before assigning permissions

Existing finite in-memory rules. No files, network or resource reads.

`tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access`

**AC2 · Targeted checks** — Input-only matching uses an empty permission list only when tests prove no external/resource access

The input-only matcher retains its empty permission list.

`tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access`

**AC3 · Design decision retained** — Any file-backed matching uses an existing approved permission with one exact canonical resource scope

There is no file-backed rule path. A future one needs separate exact scope.

`tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access`

**AC4 · Targeted checks** — Unknown permissions, wildcard scopes and unreviewed side effects are rejected

Unknown mappings and wildcard permissions are rejected.

`tests/test_commissioning_review.py::test_live_catalogue_and_exact_vocabulary` · `tests/test_commissioning_review.py::test_permission_uncertainty_blocks_every_family_without_authority`

**AC5 · Review needed** — request.match_rules remains planned and inactive pending separate verification and activation approval

Patch 31 already registers the deterministic matcher as active. This older inactive-state criterion remains an explicit historical discrepancy. No new activation.

`tests/test_adam_commission.py::TestAdamPortable::test_role_scope_and_active_catalogue`

## RIG-0005-22

**RIG-0005.22** · Implement bounded semantic request matching

`engine/adam_chat.py` · `engine/ai_gateway.py` · `engine/local_intent.py` · `engine/adam_embeddings.py`

**AC1 · Targeted checks** — A single validated rule match returns a structured route and rule provenance

A unique exact rule has provenance and performs no inference.

`tests/test_adam_chat.py::test_local_intent_uses_one_shared_turn_and_never_remote` · `tests/test_adam_commission.py::TestAdamPortable::test_exact_rules_all_intents_and_no_access`

**AC2 · Targeted checks** — No match or ambiguous match returns clarification without dispatch

Low score, tie and invalid input cannot dispatch a workflow.

`tests/test_adam_chat.py::test_local_intent_denial_budget_and_no_clarification_dispatch` · `tests/test_adam_chat.py::test_minilm_null_tie_and_invalid_embeddings` · `tests/test_adam_commission.py::TestAdamNative::test_unmatched_and_semantic_confirm_no_effect_and_usage_recorded`

**AC3 · Host evidence needed** — Any semantic model call uses the existing AI Gateway with explicit reason, budget and validated output contract

Adam explicitly requests local MiniLM with /intent. A fake encoder exercised the gateway, quota and usage. Real weights and threshold suitability require the Mac.

`tests/test_adam_chat.py::test_local_intent_denial_budget_and_no_clarification_dispatch` · `tests/test_adam_chat.py::test_local_intent_uses_one_shared_turn_and_never_remote`

**AC4 · Targeted checks** — Missing permission, gateway or budget fails closed with zero fallback calls

Missing permission, metadata, accounting or budget fails closed without a remote fallback.

`tests/test_adam_chat.py::test_local_intent_denial_budget_and_no_clarification_dispatch` · `tests/test_adam_chat.py::test_local_intent_denied_without_reviewed_model` · `tests/test_adam_chat.py::test_malformed_or_readdressed_intent_stays_private`

**AC5 · Review needed** — The tool remains inactive until mapping, trusted binding, approval and tests are verified

The legacy exact matcher was already active. Local advice needs a reviewed ticket. No activation authority was issued.

`tests/test_adam_chat.py::test_local_intent_denied_without_reviewed_model` · `tests/test_adam_commission.py::TestAdamPortable::test_role_scope_and_active_catalogue`

## RIG-0008-16

**RIG-0008.16** · Compile minimum necessary task context deterministically

`engine/coding_context.py` · `engine/session_prepare.py` · `engine/self_build.py`

**AC1 · Targeted checks** — Preview and live use one pure compiler pinned to canonical commit, hashes, exact references and scope. Deterministically select relevant source with complete required interfaces, linked decisions and applicable NFRs; no arbitrary semantic guesses.

Shared bounded projection and approved mandatory links.

`tests/test_common_context.py::TestCommonContext::test_existing_compiler_capsule_and_mandatory_links` · `tests/test_token_efficiency.py::EfficiencyTests::test_real_context_compiler_projection_and_budget`

**AC2 · Targeted checks** — Keep full file content only when necessary (new/small files or explicit approved fallback); never auto-expand context, drop mandatory cases or expose sensitive files.

Scope, append preservation and link denials.

`tests/test_patch32.py::test_duplicate_links_fail_closed_before_provider` · `tests/test_token_efficiency.py::EfficiencyTests::test_append_preserves_all_old_tests` · `tests/test_token_efficiency.py::EfficiencyTests::test_explicit_symbols_and_omitted_anchor_rejected`

**AC3 · Host evidence needed** — Report local bytes per component and estimated tokens (with provenance); reconcile actual provider-reported usage separately. Initial proposed benchmark for comparable small stories: 8-12 KiB local, 4-6k actual input, >=50% aggregate actual token reduction versus current 21,138 when workload is equivalent; treat thresholds as review targets, not unconditional hard CLI guarantees.

Byte accounting and overrun checks have tests. The comparative provider benchmark requires like-for-like real usage.

`tests/test_token_efficiency.py::EfficiencyTests::test_actual_overrun_and_legacy_preserved` · `tests/test_token_efficiency.py::EfficiencyTests::test_real_context_compiler_projection_and_budget`

**AC4 · Design decision retained** — For RIG-0002.6, review moving retrieval tests to a separate new module, retaining all 35 existing indexing cases for Noah; keep current exact mandatory mappings until reviewed migration after claim reconciliation.

Existing retrieval and indexing mappings stay in place. Migration awaits claim reconciliation.

`tests/test_common_context.py::TestCommonContext::test_existing_compiler_capsule_and_mandatory_links` · `tests/test_token_efficiency.py::EfficiencyTests::test_append_preserves_all_old_tests`

## RIG-0010-1

**RIG-0010.1** · Weekly scheduling and catch-up

`engine/weekly_audit.py` · `engine/engineering_review.py`

**AC1 · Targeted checks** — missed week => one run

One checkpoint for each missed local week with current-snapshot provenance.

`tests/test_operating_review.py::test_weekly_dst_exactly_once_and_catch_up` · `tests/test_patch32.py::test_weekly_launchd_catchup_and_independent_trace`

**AC2 · Targeted checks** — restart same week => no duplicate

Restart within the same week produces no duplicate.

`tests/test_operating_review.py::test_weekly_dst_exactly_once_and_catch_up` · `tests/test_patch32.py::test_weekly_launchd_catchup_and_independent_trace`

**AC3 · Host evidence needed** — DST transition => correct period

Melbourne DST rollover is covered in a simulated clock. The generated launchd job still needs a real login and wake observation.

`tests/test_operating_review.py::test_weekly_dst_exactly_once_and_catch_up` · `tests/test_patch32.py::test_weekly_launchd_catchup_and_independent_trace`

## RIG-0005-4

**RIG-0005.4** · Agent and skill runtime registration

`engine/state.py` · `engine/workflow.py`

**AC1 · Targeted checks** — unknown step => invalid

Rejection before an unknown step can run.

`tests/test_workflow.py::test_registered_skill_rejects_unknown_tool_and_blocks_inactive_agent`

**AC2 · Targeted checks** — planned => blocked

Planned or inactive participants are blocked.

`tests/test_workflow.py::test_registered_skill_rejects_unknown_tool_and_blocks_inactive_agent`

**AC3 · Targeted checks** — Mandatory workflow steps with no applicable authorised agent are blocked; an explicitly optional step may be skipped only under its declared skip rule. No mandatory permission, evidence or security gate is bypassed.

Mandatory owner absence blocks. Only an explicitly conditioned optional step skips.

`tests/test_common_workflow.py::TestCommonWorkflow::test_typed_predicates_and_transitive_skip` · `tests/test_patch32.py::test_missing_mandatory_owner_blocks`

**AC4 · Targeted checks** — Runtime-owned execution ledger writes must be preflighted and use finite applicable authorisation without requiring agents to administer the database or request recurring approval for the same authorised operation.

The runtime owns one ledger target and finite operations. Redirected targets, aliases and concurrent writers are denied.

`tests/test_common_workflow.py::TestCommonWorkflow::test_duplicate_execution_writer_and_step_contention` · `tests/test_patch32.py::test_runtime_ledger_is_finite_bound_and_rechecked`

## RIG-0007-7

**RIG-0007.7** · Deterministic bulk evidence refresh

`engine/backlog.py` · `engine/planning.py` · `contracts/backlog.v1.schema.json`

**AC1 · Cancelled** — batch refresh uses deterministic Python and actual recorded test results without generative AI

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

**AC2 · Cancelled** — missing, failed, blocked or stale test evidence remains non-passing

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

**AC3 · Cancelled** — each refreshed item receives current source fingerprints and preserved prior test history

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

## RIG-0007-8

**RIG-0007.8** · Contract-aware regression selection and evidence reuse

`engine/backlog.py` · `engine/planning.py` · `contracts/backlog.v1.schema.json`

**AC1 · Cancelled** — changed contracts select their linked required regression tests

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

**AC2 · Cancelled** — current passing evidence is reused only when all relevant fingerprints match

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

**AC3 · Cancelled** — blocked or omitted mandatory integration tests cannot be reported as passed

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`

**AC4 · Cancelled** — All acceptance executions capture source-before/after, actor, exact test nodes and actual results by default. During bootstrap allow the existing human evidence reconciliation contract without planned Noah activation; detect existing implementation and route ordinary, historical or refinement acceptance appropriately. No fabricated execution or repeated historical testing.

Owner cancelled this optional scope. Preserved for history and excluded from delivery and verification totals.

`tests/test_patch32.py::test_terminal_cancelled_is_neither_delivery_nor_execution`
