# Automation Rig

Deterministic-first engineering orchestration. Git is the source distribution and change-management mechanism; `rig-build/backlog.json` is the authoritative Rig Build backlog. The current successor is a work in progress, not a production-ready unattended development service. See `docs/DEVOPS_SUCCESSOR.md` and `docs/CONTINUOUS_DEV_AND_DI.md` for exact implementation boundaries.

## Clone and configure

Create a private GitHub repository, review tracked content and history before publication, and use normal Git credentials (never commit a token or embed it in a remote URL). On another machine:

```sh
git clone <your-private-repository-url> automation-rig
cd automation-rig
python3 setup.py --check-only
python3 setup.py --test
```

Python 3.12 recommended (minimum 3.11), Git required. Node and the chosen provider CLI are machine-local prerequisites. The setup creates `.venv` and private external state, creates a persistent machine ID, installs the listed dependencies including the HTTP-only Chroma client, and checks the registry. It does not delete existing work, start services, grant authority, or authenticate. Existing `.venv` is reused; requirements are version ranges, not a reproducible lockfile. macOS native sandbox-exec is required for the current Codex execution path. Linux/WSL support is limited to foundation/testing and manual services until a supported isolation backend exists. Native Windows is not supported. On a fresh host install Git/Python/Node using your trusted package manager; install Codex CLI separately if required.

The state root defaults to `~/.local/state/automation-rig` (or `$XDG_STATE_HOME/automation-rig`). Set `AUTOMATION_RIG_STATE_DIR` to an absolute private directory outside any Git worktree for isolation between separate rigs. Do not synchronise state or authentication directories across machines. Setup refuses non-private state directories; inspect and correct only your own dedicated state directory if necessary.

## Chroma and monitoring

Use a separate environment for the Chroma server, not the Rig virtualenv. Set `CHROMA_VERSION` to the exact approved matching server/client version (not a placeholder):

```sh
python3 setup.py --chroma-version "$CHROMA_VERSION"
python3 -m venv "$HOME/.local/state/automation-rig/services/chromadb-venv"
"$HOME/.local/state/automation-rig/services/chromadb-venv/bin/python" -m pip install "chromadb==$CHROMA_VERSION"
"$HOME/.local/state/automation-rig/services/chromadb-venv/bin/chroma" run --host 127.0.0.1 --port 8000 --path "$HOME/.local/state/automation-rig/services/chroma-data"
```

In separate terminals, from repository root:

```sh
.venv/bin/python -m engine.cli vector-health
.venv/bin/python monitoring/start.py
.venv/bin/python rig-build/monitoring/start.py
```

The central dashboard uses configured port 9000, Rig Build 9001, Chroma 8000. All bind to loopback; check availability before launching. Configure per-host supervision/launchd separately; these commands run in foreground and do not replace existing services. Do not move or overwrite prior vector data.

## Codex authentication

Use a dedicated private authentication directory outside the repo, e.g. `~/.local/state/automation-rig/services/codex-auth`. Create it with mode 0700 and use `CODEX_HOME=<absolute-private-directory> codex login` and `codex login status` there. Verify a regular `auth.json` with mode 0600; never print it. Export `RIG_CODEX_AUTH_HOME` pointing to that directory, and `RIG_CODEX_NODE_EXECUTABLE` pointing to the verified absolute Node executable. This is host configuration, not provider authority. Native CLI-only config and approval gates still apply. Do not invent model IDs or assume subscriptions on one host transfer to another.

## Model routing and session preparation

`config/model-routing.json` specifies deterministic weights, thresholds and per-agent policy. Maintain an external private `model-inventory.json` in the shared state directory; each row is an `engine.model_routing.Model` with actual configured provider/model/transport, logical profile, billing, capabilities, measured limits and explicitly checked availability/authority. No default mapping of Luna/Sol/Astra to undocumented model IDs is assumed. The existing provider config may need a separately reviewed change for the desired model. Inventory does not replace the AI Gateway.

`python -m engine.model_routing REQUEST.json` prints a recommendation using `Request` and `Budget` fields; `request_from_task` derives factors from canonical structured task fields. For preparation save owner-reviewed decisions keyed by task ID in a private routing JSON. Use `python -m engine.session_prepare --help` to generate a finite native plan from a clean committed controller and an isolated, clean Git worktree sharing the same Git repository. Supply explicit task IDs, milestone, source/workspace/worktree directories, selected venv interpreter, author name/email, duration, maximum context bytes, routing file and optionally `--write`. Defaults to GitHub coordination when origin is configured; explicit `--standalone` is for intentionally local-only operation. No grants or approvals are issued by preview. The current native implementation supports one OpenAI subscription CLI invocation per task; other adapters, models and retry lifecycles need verified integration. Follow `docs/DEVOPS_SUCCESSOR.md` for native preview/approval/run/status/pause/resume/cancel. Provider and independent quality decisions still require the actual native approval records. Do not launch until readiness, provider context limits and exact authority have been reviewed.

Use `python -m engine.model_decisions --help` for explicit durable owner decisions on recommended model upgrades/provider changes. It records routing intent, not permission to run. Do not blindly replay a failed provider attempt; retain evidence and reconcile the worktree first.

## Coordinated task ownership

Use `python -m engine.task_claims --remote origin status RIG-0002.5` to inspect a remote claim. The native opt-in coordinated session acquires create-only Git refs under `refs/heads/rig-claims/`, rejects competing owners, and retains claims on interruption. Sync the canonical branch before planning; keep GitHub branch protection on main. After successful local quality-gated integration has been published to the canonical remote branch, or explicit abandonment and confirmation that the old worker is stopped, release the exact claim:

```sh
python -m engine.task_claims --remote origin release RIG-0002.5 <claim-commit>
```

Never force-delete another worker's claim or bypass the claim mechanism in a coordinated session. No silent offline fallback, automatic stale claim stealing or automatic source push. A disconnected machine must retain recoverable work and reconcile when the remote becomes available. See the design notes for current limitations.

## GitHub publishing and CI

Before publishing, commit tested source on the isolated feature branch, then use:

```sh
.venv/bin/python -m engine.publish_preflight --history
```

Review the output plus a full independent secret-history scan (the built-in checks are deliberately limited). Existing credentials in history must be revoked/rotated and history remediated before pushing; ignore rules alone do not erase tracked or historical secrets. Review retained engineering evidence for confidential data. Configure GitHub remote and publish the approved feature branch using ordinary Git. Do not use `--mirror` or push all refs indiscriminately. Require regression CI and review on protected main; use separate authorised deployment/release steps. GitHub Actions are configured for macOS/Linux regression only; no personal Codex credentials or live provider call should be used in hosted CI. Actual hosted CI results must be verified. Local credentials, grants, logs, databases, virtualenvs, projects and runtime worktrees are excluded from Git; the canonical backlog, requirements, tests and deliberately retained assurance artifacts remain versioned.

### Hosted regression environment

Both hosted CI jobs create and use a real `.venv` with `requirements-dev.txt`. macOS exercises native candidate confinement; unsupported platforms exercise rejection without candidate execution or test evidence publication. A passing Linux regression does not certify live provider execution on Linux. Both CI jobs remain required; no native macOS security assertion is waived.
