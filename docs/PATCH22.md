# Local project commissioning

Patch 22 extends the staged 20F and 21 tree. Keep the combined change in one local controller commit for the retained CSV continuation. Pushing or promoting anything is a separate operation.

## Before commissioning

Run the Python and Node suites from the validation root. On macOS, the live controller must be clean and have its dedicated private Codex home, approvals and state databases, and subscription profile with coding and interpret capabilities. Run the controller check after local commit.

    .venv/bin/python -m engine.commission_projects check

This checks local prerequisites only. No provider is called and no approval is issued. A dirty controller during validation is expected. Check named project readiness by appending one or more workspace IDs. Passing the check does not prove live authentication or acceptance.

## Local JSON projects

Use the project layout and acceptance fixture format in PATCH21.md. Adam provisions the project. Mary owns approved criteria. Aharon's design command can propose a topology. Exactly one independently approved current architecture decision must be available for automatic selection. Unresolved requirements and ambiguous architecture stay with their owners.

The supported implementation is a Python standard-library JSON CLI with a proposed PRJ-001 placeholder, one to four component tasks ordered as one atomic implementation, and one editable file, src/report.py. A clean local main or master branch may have multiple commits. An existing program of at most 4000 bytes is included in provider context. Unrelated source files, other refs, remotes and nonstandard Git policy still block the profile. Check the provider disclosure and bounded context in PATCH21.md. Only use synthetic fixtures and material approved for processing by the subscription provider.

For example, replace totals and counts with actual independent workspace IDs. Each project has its own goal, immutable claim and expiry. Up to four independent projects can share one review. Each permits two isolated rounds and at most six subscription calls over 48 hours. Four projects therefore allow up to 24 calls. Paid fallback and production promotion are excluded.

    .venv/bin/python -m engine.commission_projects check totals counts
    caffeinate -i .venv/bin/python -m engine.commission_projects deliver --owner "Mohd Zeeshan Zakee" totals counts

The command prints the batch ID first. Read the plans and type APPROVE once only if the entire scope is correct. For a separate preview use prepare in place of deliver, followed by start BATCH_ID. The owner decision is stored per project. A storage failure during authorisation can leave only a subset approved. Inspect status before resuming. Resume never grants missing authority.

    .venv/bin/python -m engine.commission_projects status BATCH_ID
    caffeinate -i .venv/bin/python -m engine.commission_projects resume BATCH_ID
    .venv/bin/python -m engine.commission_projects revoke BATCH_ID

The last command is optional and permanently revokes future effects. Use a separate terminal if needed. A failed peer does not authorise substitute work. Reconciliation-required effects, uncertain provider usage, stale authority and exhausted budgets require inspection. A claim survives expiry. Never delete a claim to rerun a package.

## Feedback and evidence

Noah checks each oracle with a deliberately wrong output. When space permits, one equivalent whitespace input is derived before review. This tests the comparator and does not prove arbitrary defect detection. Idris gets the prior attempt and bounded feedback after a repairable failure. Solomon sees the issues again against the new source. Moshe's gates remain mandatory. A settled failed postcheck or rejected acceptance creates a separate verified baseline worktree through the registered preparation skill. It does not reset a user branch, redeploy a service or erase the rejected integration.

The token-protected central controls accept the batch ID for status, resume and revoke. Use an individual JSON session ID for the verified lesson action. Khwarizmi's exact retrieval reads gate and test receipts under that project identity. It exposes case names and source provenance, never the original fixtures or provider prompts. Existing project dashboards cannot use the owner controls.

## Remaining boundaries

The retained showcase-csv flow remains separate. Run the existing project_correction audit against the previous correction session before any live continuation. This patch does not grant new CSV execution authority. Native macOS acceptance, measured M3 performance, assistive-technology checks and UI design acceptance still need local evidence. Services, web applications, arbitrary project layouts, independent deployment of component tasks, cross-project memory sharing, automatic ADR approval and production rollout are outside these adapters. No task has been advanced to verified by applying this patch.
