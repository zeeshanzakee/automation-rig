# Patch 27 • Conversation and local delivery

## Connect on a Mac

Use the clean committed controller with the Patch 26 Codex CLI, Luna interpret inventory,
private login, Node, Chroma and isolated MiniLM environment. Run
`bash scripts/adam-console.sh`. Open the printed loopback URL, go to the controls
and enter the private owner token there. Keep the terminal and token private.
Never put it in a chat message. The default command leaves the listener on 9000 alone.

* A compatible supervised DI process reads a private, checkout-bound token. Connecting
  rotates it for up to 48 hours. The same controller can read it after a restart.
  Use `bash scripts/adam-console.sh disable` to disable this token for new requests.
* When the process is older or unrecognised, the command runs a separate temporary
  owner console on a free port. Leave its terminal open. Ctrl-C stops that console.
* Only when the dashboard is idle, `bash scripts/adam-console.sh restart` can
  request a supervised reload if the controller differs. This requires a matching
  user KeepAlive LaunchAgent, listener PID, script and interpreter. An unverified
  service is left alone. Never kill processes by port. Explicit process-only
  controls have their own lifetime.
* Existing application login services pin the Rig commit. Check their configuration
  before restarting them on a new controller. See PATCH24.md for lifecycle instructions.

## Talk to Adam

Select a workspace ID and a conversation such as main or invoice-design. A new
workspace can be discussed before it exists. Review chat access and authorise it.
Renew after changes to the reviewed sources or controller, including an upgrade
from Patch 26. Revoke the old conversation first. Revocation retains local history.

Enter sends, Shift+Enter adds a line. Search filters loaded messages. The activity
panel reports actual stages, never private reasoning. The connection can remain idle
during a model call. Load conversation after a disconnect before sending again.
A reserved turn with unknown outcome is never replayed automatically.

Address a specialist with the selector or a leading @name. Mary, David, Idris,
Noah, Solomon, Moshe, Khwarizmi and Sarratum provide scoped advice. Aharon requires
the Sol route and is unavailable on this Luna-only host. No profile is substituted.
A suggestion or a Solomon chat reply cannot issue a quality approval.

A chat authorisation covers at most 12 calls over 48 hours in one thread. Selected
excerpts, memory and owner text may go to Codex CLI. Keep credentials and private
customer records out. Retrieval uses local embeddings. An optional Idris correction
uses another available turn only for a structurally invalid application draft.
It cannot repair arbitrary application code or retry an uncertain provider effect.

## First application

Use an unused workspace such as paper-orders. Ask for a brief, for example

> Build an Orders app. Track Item as text and Amount as money. Print as Invoice.

In Local delivery, select Create new project and optionally Fast-forward app main.
An empty login port activates local data without starting a persistent web server.
For a browser app at Mac login choose an unused port such as 9410, separate from
DI, Chroma and project monitors. Preview with David, inspect the scaffold, definition,
port and branch options, then approve once. The standalone Local app delivery form
also accepts the brief directly without a conversation or model call.

Creation runs registered intake provisioning, records the proposed requirement and
backlog item, checks the scaffold and commits it in an independent project repository.
David coordinates the local records workflow. Idris integrates generated files,
Noah verifies the candidate and integrated release, Solomon applies the configured
deterministic quality checks and Moshe controls release activation. The optional
fast-forward occurs after activation and affects only the application repository.
No Rig push or further model call is part of that goal. Renew chat after creation.

For existing work use Build or the branch operations in Local app delivery. Only
supported independent changes can be combined. Conflicts and destructive migrations
stop for review. This profile builds local records, calculations, SQLite storage,
web forms and printable views. It does not implement arbitrary natural-language
software requests, general code conflict resolution or cloud deployments.

## Recovery

Refresh delivery to inspect the last five local goals. A started step without a
receipt has an uncertain outcome. Check release status, the application repository
and the login service before issuing another goal. Creation, integration, activation,
login installation and updating main are separate effects. A late failure can leave
an active release or an initial scaffold. Do not repeat creation or delete the
database to recover. Rollback of a release does not reverse Git history or restore
deleted data. Retain backups. For a failed optional fast-forward review the integration
ref and reconcile local work before advancing main.
