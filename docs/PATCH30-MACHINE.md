# Patch 30 · Local settings and context

## Before starting a new goal

Use the reviewed controller checkout and its existing virtual environment.
Keep the same private state root across terminal restarts. The Rig still uses
`AUTOMATION_RIG_STATE_DIR`, then `XDG_STATE_HOME/automation-rig`, then
`~/.local/state/automation-rig` on Mac. No command below starts a provider,
moves a database or grants execution permission.

```sh
python -m engine.machine_policy inspect
python -m engine.machine_policy locations
```

`inspect` redacts login paths. A private file passes only the metadata check.
Authentication, model availability and sandbox operation still need a host
check. `locations` is for the owner at a private terminal. It shows local
paths, dashboard and Chroma settings without testing connectivity. Do not
share its output. To locate one previously prepared session explicitly, use
`python -m engine.machine_policy locations --session SESSION_ID` with an ID
from `inspect`. An expired plan remains expired. A current plan still requires
its original authority and checkpoint checks.

## Opt in to a reviewed profile

Finish or stop outstanding sessions first. The existing environment-only
workflow remains available if you have no profile. Enabling or revising a
profile invalidates older previews and conversations for this checkout.
Create new previews after any change. Keep the original evidence.

For a checkout already set up under Patch 29, use the terminal with its
existing dedicated login and Node executable. Check the existing inventory
under the state root as described in [operational commissioning](OPERATIONAL_COMMISSIONING.md).
The canonical example for the separate login is
`$HOME/.local/automation-rig-codex-auth`, mode 0700, with an owner-only
single-link `auth.json` at mode 0600. Keep the directory outside all Git,
controller, project, worktree, shared-state and ordinary credential roots.
Do not copy credentials or point it at your normal Codex home.

```sh
python -m engine.machine_policy migrate
```

Review the returned settings and the two existing environment references
`RIG_CODEX_AUTH_HOME` and `RIG_CODEX_NODE_EXECUTABLE` privately. To persist
those references, rerun the same command with `--confirm DIGEST`, replacing
`DIGEST` with the displayed digest. The settings contain paths only. Unset
the two environment variables in later terminals to use the saved references.
A conflicting environment path blocks operation. Re-run migration after
intentionally changing the references. No shell startup file is modified.

For settings without saved paths, use `setup` instead of `migrate` to create
a first profile. The following are separate examples of review commands.
Every write requires the same arguments with the matching `--confirm DIGEST`.

```sh
python -m engine.machine_policy setup --session-seconds 7200 --reserve-seconds 120
python -m engine.machine_policy set --agent idris 300 --model subscription-default 300 --task RIG-0002.6 180
python -m engine.machine_policy validate
python -m engine.machine_policy rollback
```

A profile is private to the controller path on this machine. It lives under
`machine-policy/` in the external state root. The directory is 0700 and the
file is 0600. Rollback restores the preceding settings as a fresh revision.
It cannot reinstate authority. `inputs_changed` signals drift in the CLI
location, unmigrated references, machine ID or private model inventory.
Investigate before accepting an intentional change. A bare `set` proposes
recording current input identities. A stale confirmation digest is rejected.
`validate` exits 2 on missing settings, drift, or missing or unsafe configured
credentials. An unset dedicated login remains `not_configured` and cannot
pass native readiness. A settings check cannot demonstrate a working login.

## Limits and provider selection

Timeout precedence runs from task to agent to model to default. Defaults
are 300 seconds per invocation, 48 hours per session and a 30-second reserve.
A requested coding route must still match the deterministic selection from
the canonical task, tracked policy and private `model-inventory.json`.
A configured profile rejects a forged selection or a larger request before
writing a plan. Preview includes the policy fingerprint in both parent and
child envelopes. Approval, grant installation and live admission recheck it.
A coding launch must fit the earlier of expiry and the original session
deadline, including the reserve. A restart does not renew the session.
An owner chat turn must fit its remaining ticket before reserving a turn.

The maximum configurable timeout is 18,000 seconds. The existing subscription
model limit is 300 seconds and the aggregate CLI duration cap remains
600 seconds. Shorter ceilings always win. Choose a route that fits all limits.
A five-hour profile value was exercised with a simulated clock. No five-hour
provider call, API credential storage, paid fallback or wider authority is
enabled here. Token settings bound requested budgets. Provider-internal hard
CLI token caps and actual savings remain unproven.

## Continuing a long record

Ask for a record directly, for example `@Mary RIG-0024.24 acceptance criteria`.
For a partial list, copy the complete `@Mary /more …` command shown under
source coverage into the very next turn. This is a new owner-requested turn
under the existing allowance. The cursor is bound to the previous successful
turn, specialist, workspace, conversation, record, document and next offset.
Changing those inputs, replaying a cursor, or withdrawing authority blocks it.
For a fresh request use an explicit ID and offset, for example
`@Mary RIG-0024.24 criteria from 5`. No automatic page requests are made.

Coding preview and dispatch both bound the larger of the serialized gateway
payload and CLI stdin plus its schema file. Byte-derived estimates remain
separate from provider telemetry. Explicit read-only class selections include
fields, decorators, method signatures and documentation. Unsupported dynamic
class declarations stop compilation. Existing edit scopes and mandatory
test mappings, including the indexing suite, remain intact.

## Offline checks

```sh
python -m pytest -q tests/test_machine_policy.py tests/test_session_prepare.py \
  tests/test_adam_chat.py tests/test_chat_context.py tests/test_knowledge.py \
  tests/test_token_efficiency.py tests/test_model_routing.py tests/test_ai_gateway.py \
  tests/test_provider_codex_cli.py tests/test_structured_host.py
```

These checks exercise RIG-0020.7 AC1–2, RIG-0020.10 AC1–2,
RIG-0024.24 AC1–8, RIG-0002.6 AC1–4, RIG-0008.7 AC1–5,
RIG-0008.10 AC6 and RIG-0008.16 AC1–4 to different extents.
RIG-0024.24 remains partial. The resolver covers the selected coding,
structured provider and conversation paths. Service migration, live
connectivity, Keychain-backed API secrets, all-consumer adoption and
independent host acceptance remain open. RIG-0008.16 also needs
representative usage measurements and independent review of any migration
of the existing retrieval tests.
