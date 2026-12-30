# Patch 29 · Local commissioning candidate

Target the Patch 28 commit `5837041a1b8f6f7b66c4abf0972dc67296102477`. Keep your primary checkout, existing permissions, model inventory, credentials, supervised processes, and project data unchanged during validation. The runner neither pushes nor merges. Use a disposable project with synthetic data. The scoped trial creates and activates a real application in an independent local Git repository and private database. Independent release qualification remains open.

## 1. Apply in a clean worktree

Put `run-29.sh` and `rig29.patch` together in Downloads. Use Terminal with the same Python virtual environment used for Patch 28. The runner defaults to the main checkout at `$HOME/AutomationRig/rig`. It requires Bash, Git with merge-tree --write-tree support, shasum, Node, the Rig development dependencies, Playwright, Chromium and Chrome for the classic smoke.

```bash
cd "$HOME/Downloads"
bash run-29.sh apply
cd "$HOME/AutomationRig/worktrees/patch29-5837041"
git status --short --branch
git --no-pager diff --cached --stat
git --no-pager diff --cached --check
```

The script verifies the patch digest and creates `rig/patch29-5837041`. If the branch or directory already exists, inspect it. For a previously applied exact candidate continue with test. If the local base changed, stop and reconcile it. Never reset main to force a match. For a manual application use a new clean branch at the exact commit, run `git apply --check --index "$HOME/Downloads/rig29.patch"` and then `git apply --index "$HOME/Downloads/rig29.patch"`. Do not apply twice. The helper expects its named branch and worktree.

## 2. Validate the staged files

```bash
bash "$HOME/Downloads/run-29.sh" test
```

If Playwright is missing, install it in the existing Rig environment and install Chromium. If the browser download is unavailable, point CHROMIUM_PATH at installed Chrome for the two new browser scripts.

```bash
py="$HOME/AutomationRig/rig/.venv/bin/python"
"$py" -m pip install playwright
"$py" -m playwright install chromium
# Alternative for a locally installed Chrome
export CHROMIUM_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
```

Keep the printed private evidence directories. Inspect open.json and trust.json. Look for a checked registry, zero active contract violations, all 660 Canvas cases, a successful PDF export and a rejected booking conflict with HTTP 409. The existing `publish-local-mac.sh` is called only with `--check`. It compares full pytest collection to JUnit, enforces the existing minimum and runs both Node suites. No test has been removed. The new real Git test can take several minutes. A nonzero exit blocks the next step. Diagnose and rerun the failing command. Never publish after a partial test.

## 3. Pin a local candidate and check it

Only after reviewing the changes and the staged test result, commit in the new worktree. Runtime checks need a clean controller and actual Git commit. Leave the original main checkout as it is.

```bash
cd "$HOME/AutomationRig/worktrees/patch29-5837041"
git commit -m "Patch 29: Commission local booking delivery, scoped retrieval and opt-in architecture chat"
bash "$HOME/Downloads/run-29.sh" verify
```

The runner compares the entire tree with a fresh application of the supplied patch, then checks the real Chrome classic dashboard and all six existing showcase scenarios in an isolated clone. The browser smoke specifically checks the disabled notice and absent token entry. Patch 28 GitHub run 73 failed at the disabled notice on Windows and Ubuntu. The Mac job was cancelled. Retain the new dashboard screenshots and showcase receipt. Passing fixtures cannot authorise a production release.

## 4. Run the application without a provider

```bash
bash "$HOME/Downloads/run-29.sh" trial
```

This creates a separate clone and private temporary state. It has no Git remote and receives no model credentials. Keep the printed trial path private. Review each operation. At the prompts, type `INITIALISE` to create an empty test inventory, `BUILD` to provision and integrate, `ACTIVATE` to approve the exact reviewed integration, and optionally `SERVE` for an authenticated temporary server on 127.0.0.1 port 9488. Return declines the current step. Existing state is never reset. Use only the temporary credentials shown in Terminal. Ctrl+C stops the server. A fresh trial starts a new disposable clone.

Reserve KIT-1 for Lee from 09:00 to 10:00. Try the same day and equipment from 09:30 to 10:30. Confirm rejection and one remaining row. Check that 10:00 to 11:00 works. Open the original booking and print to PDF. Keep the trial directory until evidence review. The browser data, project and receipts belong to this clone only. The trial command is optional and separate from the owner console.

## 5. Commission the owner console on the Mac

Use a clean authorised controller with its own validated runtime grant inventory, private state and approvals databases, dedicated CLI authentication and reviewed Luna inventory. Worktree grant paths depend on the checkout. Never copy broad grants, redirect to the trial inventory or start with a permissive fallback. If the candidate worktree lacks a provisioned operator environment, use the isolated trial for now. Run the following only in an already provisioned candidate or the reviewed checkout after normal integration.

```bash
py="$HOME/AutomationRig/rig/.venv/bin/python"
export RIG_CODEX_AUTH_HOME="${RIG_CODEX_AUTH_HOME:-$HOME/.local/automation-rig-codex-auth}"
export RIG_CODEX_NODE_EXECUTABLE="$(command -v node)"
"$py" -m engine.adam_rag check
"$py" -m engine.di_owner connect
```

Use the printed URL and private token. A temporary monitor may start on another port. Open a fresh thread and review a fresh access preview before any chargeable turn. Old tickets do not inherit the new retrieval policy. For deterministic delivery use Owner console → Local app delivery. For an authorised model turn ask Adam for the brief below in a fresh project and use Preview with David. The same two-stage controller serves both routes.

> Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip.

Follow [the booking trial](PATCH29-EQUIPMENT.md) for the amendment, rollback and login-free server. See [retrieval](CHAT-CONTEXT.md), [Sol opt-in](PATCH29-SOL.md) and [registration checks](PATCH29-TRUST.md). Model identifiers are policy configuration, never proof of entitlement. Confirm the exact local CLI supports the selected model before opting in. Missing access must stop that route. Do not substitute a model, infer cost or pass chat authority to a build. Keep secrets, raw conversations and SQLite databases out of Git.

## Evidence and limits

- Adam provisions via the registered intake skill. Mary matches proposed criteria. Aharon checks the supplied interface. Sarratum checks contrast for the proposed palette. David checks the project graph. These checks make no independent ADR or product approval.
- Idris generates disjoint Git changes using up to two workers. Noah checks candidate and integrated content. Solomon compares evidence with the pinned package. Khwarizmi creates a private proposed lesson. Moshe promotes only after separate approval through the new equipment workflow. These deterministic skills do not imply ten model calls. The workspace is restricted to the supported single-item project graph. A manually held or unrelated backlog needs separate planning.
- The activation review binds the original controller, package, prior generation, exact integration, tests and role receipts. Reopening requires an unexpired, unrevoked session, valid inventory and unchanged source. A started but unconfirmed promotion requires reconciliation. Never replay it. Revocation leaves the integration for inspection. An expired allowance needs a new authorised decision.
- Existing CSV and JSON paths retain their existing gates. Use `python -m engine.showcase list` for scenarios A–F and `docs/SHOWCASE_UAT.md` for live obligations. The new tests cover interruption at a confirmed boundary, tampered approval, a moved integration, missing permission inventory, duplicate activation, schema amendment, conflicting writers, failed migration and rollback. Arbitrary interrupted merges, general autonomous rework, extended execution budgets, real provider accounting, live Chroma recovery, cross-project publication and independent review still need separate evidence. No live Windows or Linux qualification follows from a Mac run.
- The single canonical backlog retains the original lifecycle states. Read `python -m engine.commissioning_audit` for current open items. Patch metadata records scope and remaining checks. No mandatory controls or outstanding restoration work are waived. Collect a fresh GitHub run on the proposed commit before integration.

## Recovery

Before integration, leave the candidate branch in place and use the unchanged main checkout. Inspect the journal, release generation, project HEAD and recorded integration before retrying any failed effect. A failed activation leaves the previous database state intact through the SQLite transaction. A failure after activation, including a failed application branch update, may leave a healthy release active. Check release first. A reviewed rollback changes the active application version and preserves bookings. It does not rewind Git. For a previously integrated Rig change, use the normal reviewed revert and regression process. Do not remove project databases or overwrite newer work.
