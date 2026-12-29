# Patch 24 • Local application commissioning

Built against GitHub main 5d2ec549a1804a88ec1a61d9e1b92ff24073fd2f, tree
d6022f443fa3f61b45136a4dcfb03e2e53940883. Keep this checkout clean.
This extends LOCAL_MAC.md. Use synthetic data for the first native trial.

## Regression

GitHub Actions run 52484924088 reported 1,361 passing tests on macOS.
The XML claimed 1,375 cases for 1,361 elements. Ubuntu shard 2 had
327 versus 313 and shard 3 skipped the macOS sandbox test. Four pilot and
ten David input variants now have independent test identities. macOS exercises
the actual sandbox. Other systems must reject Seatbelt before launching.
No XML is rewritten and strict rejection of skipped, duplicate or missing tests
is preserved. The publishing script checks the full collection against JUnit
before committing. It only waits for the push and verification of the remote SHA.

## One local build

Start in the clean Rig repository after publication. Use the existing private Rig
state and checkout grant inventory. The example creates an independent demo project.
It refuses to reuse an existing directory. An already provisioned project needs
its own clean main or master, project.json, and a committed requirements/local-app.json.
Use Git 2.38 or newer at /usr/bin/git. Do not put credentials or real records in a brief.

```bash
(
  set -eu
  p=projects/workshop
  mkdir "$p"
  git init -b main "$p"
  mkdir "$p/requirements"
  echo '{"id":"workshop","name":"Workshop","type":"project"}' > "$p/project.json"
  cp templates/local/records.json "$p/requirements/local-app.json"
  git -C "$p" add project.json requirements/local-app.json
  git -C "$p" commit -m "Define workshop and printable work order"
)
.venv/bin/python -m engine.local_mac build workshop --owner "$(git config user.name)"
```

Review the printed definition, previous release and source. Type APPROVE once.
To also request Mac login startup in that same operation, add --login-port 9410
to the build command instead of running the separate login command below.

The typed brief sets the title, print title, theme (bronze, midnight or forest)
and field order. Each field has a unique key, label, required boolean and kind
(text, integer, date, money or notes). No code, URLs, SQL or template expressions
are interpreted. A generation run creates one or two commits from the same base
using independent temporary indices. It verifies all generated blobs after merge,
runs field-specific invalid and blank probes before and after integration, checks
the completed test receipts and promotes the exact definition transactionally.
No provider is called. The 48-hour bound is specific to this reviewed goal.
No automatic release of arbitrary source code is authorized.

```bash
.venv/bin/python -m engine.local_mac status workshop
.venv/bin/python -m engine.local_mac serve workshop --port 9410
```

Open http://127.0.0.1:9410/ using owner and the displayed temporary password.
Save a record, print with Command-P, stop with Control-C, restart and reopen.
GET /api/schema and /api/records/1 require the same local authentication.
The central Delivery Intelligence Risk & release view displays installed revisions.
It does not expose saved values, service credentials or a claim of live availability.

After testing, set TESTED_COMMIT to the integration.commit SHA from the build.
Fast-forward the application repository to that exact SHA before the next build.

```bash
git -C projects/workshop merge --ff-only "${TESTED_COMMIT:?set the tested SHA}"
```

Commit brief changes in the project, then build again. Existing types and keys
must remain compatible. New fields do not rewrite old records. New releases add
source provenance inside the SQLite transaction. Back up SQLite before real upgrades.
Use the rollback command in LOCAL_MAC.md with workshop. It requires another exact
decision and restores the preceding definition, leaving Git and records intact.
Parallel combine now accepts shared edits with identical final blob identities.
Divergent edits to the same file still require resolution.

## Optional login service on macOS

Only use this on a trusted stable main checkout and its operator-owned .venv.
Stop foreground serving first. Use an unused high port. An already installed
release can be attached without a new build.

```bash
.venv/bin/python -m engine.local_mac login workshop --login-port 9410 --owner "$(git config user.name)"
launchctl print "gui/$(id -u)/local.automation-rig.workshop"
```

The per-user job runs on Aqua login and retries abnormal exits. It checks the
pinned controller commit and clean checkout on start. It serves loopback only.
The installation probe expects a Basic challenge. Verify the intended application
yourself before entering its password. Check a full logout and login on the Mac.
The owner password lives in the private state directory at
local-apps/workshop/login-password (no newline). Read it only in a private terminal,
keep it out of logs and never paste it into chat. The database and password use
OS access control, with no additional encryption. A failed bootstrap can leave
an installed release and plist. Inspect status and launchctl before attempting
another operation. The private plans directory contains release.json if activation
completed before a login installation failure.

Before updating the controller, unload the job and archive its exact plist.
After the upgrade, run the login command again with the new controller.
This avoids an unattended change of trusted runtime.

```bash
label=local.automation-rig.workshop
launchctl bootout "gui/$(id -u)/$label" &&
  mv -n "$HOME/Library/LaunchAgents/$label.plist" "$HOME/$label.$(date +%s).plist.disabled"
```

If the agent never loaded, verify that launchctl print reports it absent before
archiving its plist. The job is user-scoped. Do not use sudo.

## Boundaries

Native Mac launchd, hosted CI and operator acceptance remain to be demonstrated.
This is a deterministic records application profile. It does not infer an arbitrary
business application from prose, execute generated services or migrations,
resolve semantic conflicts, or accept arbitrary code for production.
The generic code-only combine lane produces a review branch. Deployment, backup
policy, and independent acceptance for custom web stacks remain separate work.
