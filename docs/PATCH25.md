# Local application delivery

Apply to Patch 24 tree `da448e92b05931fb799977a217949387674258a3`. This extends
PATCH24.md and LOCAL_MAC.md. Use synthetic data for the first native run.
Keep the controller clean and the existing private Rig state configured. See
PATCH24.md before updating a Mac that has a pinned login job.

## Run one project

Use an existing independent, clean project on main with a committed project.json.
Alternatively, create a disposable project from the Rig root.

```bash
(
  set -eu
  p=projects/orders-demo
  mkdir "$p"
  git init -q -b main "$p"
  echo '{"id":"orders-demo","name":"Orders demo","type":"project"}' > "$p/project.json"
  git -C "$p" add project.json
  git -C "$p" commit -m "Create isolated orders demo"
)
```

Open the central dashboard with controls enabled. Under Owner access enter
the token from the running monitor and choose Local app delivery. Select
orders-demo and Build and activate. Paste this description.

> Build a Workshop app. Track Reference as text, Customer as text, Quantity as integer, Rate as money and optional Notes as notes. Reference must be unique. Quantity must be positive. Calculate Total as Quantity times Rate. Print as Work order. Use midnight.

Preview the goal. Review the source, calculated fields and any requested login
port. Approve and run once. Editing a field clears the preview. The monitor
rebuilds the goal under the project controller lock, verifies the digest and
records the owner identity using the local OS account. A goal is single use,
expires within 48 hours and has zero provider invocations. Check release after
a network interruption. Check status and the private plan receipts before
retrying any interrupted installation. A login failure can follow successful
activation. A blank port just activates the database. To serve interactively use

```bash
.venv/bin/python -m engine.local_mac serve orders-demo --port 9410
```

For the same build from the terminal instead of the dashboard, use

```bash
.venv/bin/python -m engine.local_mac build orders-demo --owner "$(git config user.name)" \
 --idea 'Build a Workshop app. Track Reference as text, Customer as text, Quantity as integer, Rate as money and optional Notes as notes. Reference must be unique. Quantity must be positive. Calculate Total as Quantity times Rate. Print as Work order. Use midnight.'
```

Enter three units at 1.20. Check the printed total of 3.60, reject zero units
and duplicate references, then restart the server and check the saved order.
The local service uses the trusted shared renderer. Review the returned
integration commit before advancing the independent project for the next build.

```bash
(
  set -eu
  p=projects/orders-demo
  tip=$(.venv/bin/python -m engine.local_mac status orders-demo |
     .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["source"])')
  test "$(git -C "$p" branch --show-current)" = main
  test -z "$(git -C "$p" status --porcelain)"
  git -C "$p" diff --stat HEAD "$tip"
  git -C "$p" merge --ff-only "$tip"
)
```

## Supported changes and controls

- Use a named app, typed fields and one sentence per rule. Names use ASCII letters,
  digits and spaces with a leading letter. Fields default to required. Supported
  kinds are text, notes, integer, date and money. Themes are bronze, forest and
  midnight. Use specific terms instead of an ambiguous number. Unrecognised
  instructions require clarification. Use only non-sensitive configuration.
- A committed requirements/local-app.json can use the Patch 24 format or add
  a rules object. A sample object follows. Defaults apply to existing records
  missing a field. Aliases map new names to original names. Retain the alias
  on later releases. Chained renames and changes of type are unsupported.

```json
{
  "positive": ["quantity"],
  "unique": ["reference"],
  "calculations": [
    {"key":"total","label":"Total","left":"quantity","op":"*","right":"rate"}
  ],
  "aliases": {"customer":"client"},
  "defaults": {"quantity":"1"}
}
```

- Addition and subtraction accept two money fields. Multiplication takes an
  integer and a money field. Calculations require mandatory inputs. Uniqueness
  is per field over trimmed values, case sensitive, with numeric normalisation.
  Activation rebuilds views and unique indexes in the same transaction as
  the release pointer. Rejected rows abort activation. The records list API
  shows the current projection. Individual receipts retain the original schema
  and values. Rollback revalidates projections and can fail on incompatible
  newer data. Keep independent database backups.
- Rules enable deterministic model, ASGI factory, sample form, print layout
  and test source generation under app/runtime. The HTML previews illustrate
  the output. Live services consume validated definitions. No supplied code runs
  during integration. After independent source review, run generated tests from
  the project root with the Rig on PYTHONPATH and pytest --import-mode=importlib.
- Ship combines up to eight rig/thread/... branches. Different properties
  in a definition and independent order suffixes merge in branch-name order.
  Derived files are rebuilt once and verified against the approved union. A
  modified generated branch must match its own definitions before combination.
  Rejection leaves project main untouched. Git objects and review refs may remain.
- Combine integrates ordinary application code for testing only. Python edits
  to separate top-level function bodies can share a file when the surrounding
  source and signatures match. Syntax checks cannot establish semantic correctness.
  Conflicting edits to the same body, arbitrary semantic conflict resolution,
  autonomous repair of general code and deployment of custom code remain outside
  this lane. Review and test the integration independently.
- The dashboard also offers status, previous-release rollback and installation
  at login. Use PATCH24.md for login job removal, controller upgrades and private
  credentials. Never expose the monitor or service to the LAN.
- Validate with tests/test_local_mac.py, tests/test_delivery_intelligence.py,
  tests/test_registry.py, tests/study/local_records.py and engine.dashboard_browser.
  Full native acceptance still requires a real Mac login and release trial.
