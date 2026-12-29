# Local records and parallel application work

Patch 23 targets the Patch 22 index tree b026512193cc68fe7b982bcf9abdc4e6005b84c1.
Use a clean committed Rig checkout with an existing private state and approval store,
a valid runtime grant inventory, Python 3.12 and /usr/bin/git supporting merge-tree
--write-tree (Git 2.38+). The controller makes no provider calls. It never pushes
an application, advances main, installs a daemon or exposes a port on the LAN.

## Try a disposable project on the Mac

Run from the Rig main checkout after committing. This creates a dedicated local test
repository under the ignored projects directory. It stops if that name already exists.
It only exercises deployment and does not represent approved requirements or intake.

```bash
(
  set -eu
  p=projects/records-smoke
  mkdir "$p"
  git init -q -b main "$p"
  mkdir -p "$p/app/fields"
  echo '{"id":"records-smoke","type":"project"}' > "$p/project.json"
  echo '{"title":"Work register"}' > "$p/app/form.json"
  echo '{"label":"Reference","kind":"text","required":true}' > "$p/app/fields/reference.json"
  git -C "$p" add project.json app
  git -C "$p" commit -qm "Register sample"
)
.venv/bin/python -m engine.local_mac ship records-smoke --owner "$(git config user.name)"
.venv/bin/python -m engine.local_mac serve records-smoke --port 9410
```

Review the frozen goal and type APPROVE once for that operation. Open the displayed
loopback address with username owner and the ephemeral terminal password. Never
share the password. Save a sample and use Command-P on its detail page. Stop
with Control-C. The command starts a foreground server. Restart it after a reboot
or a Rig upgrade. Use a different free high port per app. The data survives restarts.

## Merge two independent app changes

In another terminal from the Rig root, use two worktrees based on the same clean
project main. In real work the two authors commit independently. Only committed tips
count. Uncommitted worker edits are excluded.

```bash
(
  set -eu
  p=projects/records-smoke
  work=$(mktemp -d)
  echo "Thread worktrees remain under $work"
  git -C "$p" worktree add -b rig/thread/notes "$work/notes" main
  git -C "$p" worktree add -b rig/thread/cost "$work/cost" main
  echo '{"label":"Notes","kind":"notes","required":false}' > "$work/notes/app/fields/notes.json"
  echo '{"label":"Cost","kind":"money","required":true}' > "$work/cost/app/fields/cost.json"
  for name in notes cost; do
    git -C "$work/$name" add app
    git -C "$work/$name" commit -qm "Add $name"
  done
)
.venv/bin/python -m engine.local_mac ship records-smoke --owner "$(git config user.name)" \
  --branch rig/thread/notes --branch rig/thread/cost
.venv/bin/python -m engine.local_mac status records-smoke
```

The coordinator implements a fixed David sequence using registered testing,
development, quality and release skills. Noah runs disposable SQLite and rendering
checks before and after Git integration. Solomon's check compares the reviewed
definition, Git content, completed receipts and both test results. This is a
deterministic gate limited to a fixed app profile. Moshe activates the package
inside a database transaction with a health probe. Reload after activation.
Confirm the new form, save another sample, and check both detail pages.

Keep the returned integration.commit SHA. After checking the combined version,
advance the project with the exact tested commit before starting the next threads.

```bash
git -C projects/records-smoke merge --ff-only "${TESTED_COMMIT:?set TESTED_COMMIT to the reviewed SHA}"
```

Replace the placeholder before running. A rollback requires a new, exact owner
decision. Check the previous form returns and the newer record still prints.

```bash
.venv/bin/python -m engine.local_mac rollback records-smoke --owner "$(git config user.name)"
```

Rollback switches to the preceding release, preserving Git, all rows and their
original field definitions. It can toggle versions. Production data lives under
the private state root in local-apps/WORKSPACE/records.sqlite3. Use SQLite backup
before important upgrades. This is single-user, local HTTP, with no database
encryption of its own. Use synthetic data for commissioning.

## Code integration only

Use combine with one to eight disjoint branches in another project for ordinary
source changes. The result is a review branch, with no execution of branch code.
After reviewing it, run the project's own CI in isolation against the pinned SHA.
Only fast-forward main if the reviewed SHA and regression evidence still match.

```bash
.venv/bin/python -m engine.local_mac combine my-project --owner "$(git config user.name)" \
  --branch rig/thread/backend --branch rig/thread/frontend
```

Supported code roots are src, tests, templates and static. Use simple file names
and regular files with extensions py, js, mjs, ts, tsx, css, html, json, sql, svg
or md. No dependency changes, executable modes, links or arbitrary project hooks.
Branches must descend from the current base. Same-file edits, even identical edits,
require a human or worker to resolve and recommit. Git may also reject structural
conflicts. The immutable integration ref can remain after a later gate fails.
No automatic retries. Inspect status, refs, state and plans/SESSION/goal.json
before starting another operation. A completed run also writes receipts.json.
The 48-hour limit bounds a single reviewed run. It grants no standing permission.

## Boundary and checks

Ship serves only app/form.json (title) and up to 18 app/fields/KEY.json entries
(label, kind, required). Supported kinds are text, notes, money, integer and date.
Keys use lowercase letters, digits or underscores and start with a letter.
No arbitrary templates, SQL, code, delete operations or schema migrations run.
A release cannot remove or change the type of an existing field. No process
supervisor, custom business logic, cloud target or arbitrary application deployer
is included. The controller and database must both be protected by the local OS.

Run python -m pytest -q tests/test_local_mac.py for the isolated checks.
For the browser test, use a Python environment containing Playwright, Chromium
and the Rig dependencies. Set RIG_CHROMIUM if using a custom Chromium binary.
Run PYTHONPATH=. python tests/study/local_records.py.
