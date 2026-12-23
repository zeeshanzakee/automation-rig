# Six-agent bounded commissioning (RIG-0005.39–.42)

Available registered deterministic skills consume exact scoped structured inputs; every invocation requires explicit grants to the workspace, operation and request SHA-256. Input changes require a new grant. No automatic grant issuance, AI calls, filesystem writes or deployment. All agents retain their prior active skills. Shared read/compare/validate/context/knowledge capabilities are enabled; persistence remains separately authorised.

| Owner | Implemented | Remaining before operational acceptance |
|---|---|---|
| Sarratum | Eight structured design skills, selectable versioned profile, flow/contrast/geometry, static escaped prototype, asset metadata, visual measurements and RGB comparison | Approved design contract, independent capture, environment-bound goldens and real browser, asset/provider approvals, Adam optional design routing |
| Idris | Python import inventory, scaffold and exact-preimage edit proposals, pinned dependency plans | Apply and validate proposals using existing candidate-only implementation, dependencies actually resolved and tested |
| Noah | Case matrix, strict supplied JUnit summaries, acceptance trace coverage, visual comparison, existing standard and retained runner skills | Generate executable cases and source-bound browser capture, code coverage and real fixture execution |
| Solomon | Python AST review, supplied scanner findings, policy and trace comparisons, scope review | Independent real scanner evidence, gate composition with existing independent quality gate |
| Moshe | Candidate manifest projection, reproducible ZIP from supplied bytes, archive verification, rollback plan | Approved artifact persistence, deployment adapters, health and rollback rehearsal with exact source |
| Khwarizmi | Lesson proposals, duplicates, scoped metrics and pattern/recommendation projections, effectiveness and index change plan | Reviewed durable lesson capture; authorised vector sync with provenance and actual backend integration |

A successful projection means only the operation completed, never that a quality gate passed, a release was deployed, a source was verified or a lesson was persisted. Outputs explicitly distinguish these boundaries. The exact source-bound E2E acceptance remains RIG-0005.26/.36; Windows native parity .31 and live providers .22 remain pending. No user-facing operational E2E success is claimed.

Run `python -m pytest -q tests/test_remaining_commission.py`. Seven portable tests cover all 35 tool bindings, exact input authority, denials and negative semantics; six registered-skill tests run the native dispatcher with disposable state. Windows validates portable tests only. The canonical backlog retains all open obligations.

## Strict JUnit correction

The owner reported 550 tests and 35 subtests passed, but the strict JUnit
parser rejected the original report. The likely cause is the 35 successful
`unittest.subTest` events; the raw report was not available for independent
inspection. The portable role tests now run the same assertions as an
ordinary loop with skill-specific assertion messages. All seven portable and
six native pytest identities remain unchanged. A failing assertion fails its
parent test. No report is rewritten, no missing record is inferred, and no
strict JUnit or independent acceptance check has been weakened. Old
worktrees and raw evidence remain retained. The replacement delivery uses
a fresh 17-test local gate (13 commissioning tests, registry and three CI
policy tests) followed by the unchanged full macOS/Linux and Windows
portable CI gates. This avoids repeating the earlier broad local suite
solely to reach PR CI; it does not credit old results to the changed tree.

## Noah execution contract regression (RIG-0005.40)

PR #13 run 51331952959: macOS and Ubuntu each reported 1191 passing and one
failing test: the existing unlabelled registered candidate path. Windows
portable CI passed. Commissioning had replaced the standard execution input
and mapping with the labelled retained variant, so the existing candidate
caller was rejected before testing. Restore the standard contract and mapping
while keeping both skills active, the retained contract unchanged, and all
existing execution permissions, isolation and evidence gates intact. The
portable Noah case checks both schemas and mappings; the delivery gate requires
both existing candidate and completion lifecycle cases alongside the focused
commissioning, registry and CI policy checks, followed by full CI. Native
acceptance remains pending.
