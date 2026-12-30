# Aharon in owner chat

RIG-0005.37 · Mac commissioning candidate

Aharon can offer advisory architecture input using the OpenAI subscription CLI route requested as `gpt-6.2-sol`. This does not approve an architecture decision or schedule work. The general model inventory still excludes Sol. Other chat speakers retain Luna (`subscription-default`). No Claude, Copilot, paid API, extra allowance or provider substitution is enabled.

## 1. Verify the patch without spending allowance

Run from the Patch 29 checkout with the original Rig virtual environment.

```bash
py="$HOME/AutomationRig/rig/.venv/bin/python"
"$py" -m pytest -q tests/test_sol_conversation.py tests/test_adam_chat.py \
  tests/test_console27.py tests/test_provider_codex_cli.py tests/test_ai_gateway.py
node --check monitoring/frontend/observatory.js
```

These tests simulate provider responses. They exercise the real registered specialist, CLI adapter arguments, gateway, approval checks, budget, central usage and dashboard aggregation. They cannot establish native sandbox behaviour or account access.

## 2. Check the Mac before opting in

Use a clean, locally committed candidate and an already provisioned Rig owner environment. Never paste credentials or the console token into chat. Keep `RIG_CODEX_AUTH_HOME` distinct from your ordinary Codex home. The following checks do not submit a model prompt.

```bash
git status --short --branch
git rev-parse HEAD
codex --version
codex exec --help
CODEX_HOME="${RIG_CODEX_AUTH_HOME:?Use the existing dedicated Rig auth home}" codex login status
export RIG_CODEX_NODE_EXECUTABLE="$(command -v node)"
"$py" -c 'from engine import structured_host as h; h._environment(h.ROOT); h._inventory(h.ROOT); print("Local host and Luna inventory found")'
```

Confirm the installed CLI supports the required flags and exact model under this dedicated subscription. If access is uncertain, leave Sol off. Local metadata cannot prove entitlement. Do not issue an unaccounted inference probe.

If authorised, add one entry to the existing private JSON array in `model-inventory.json`. Keep the Luna row and all unrelated entries intact. Default location is `~/.local/state/automation-rig/`, overridden by `AUTOMATION_RIG_STATE_DIR` or `XDG_STATE_HOME/automation-rig`. The file must be owner-only, a single regular file outside Git with no links. Use a private editor and preserve mode 0600. Use the example below only for confirmed availability and owner authorisation. Reduce ceilings to match actual limits.

```json
{
  "profile": "sol", "provider": "openai", "model": "gpt-6.2-sol",
  "transport": "cli", "billing": "subscription",
  "capabilities": ["interpret"], "available": true, "authorised": true,
  "max_input_tokens": 30000, "max_output_tokens": 12000, "max_seconds": 300
}
```

Check the candidate locally without granting access or spending a turn.

```bash
"$py" -c 'from engine import structured_host as h; print(h._sol_candidate(h.ROOT).model)'
```

## 3. Owner acceptance with one authorised live turn

1. On the clean candidate, run `"$py" -m engine.di_owner connect` in a private terminal. This issues a private console token or starts a temporary loopback console if the supervisor runs a different revision. Leave other listeners alone. Use only the printed loopback address and enter the token in the owner control.
2. Choose a disposable workspace and fresh thread under Conversation. Set one call and one hour. With Sol unchecked, review access and confirm the absence of Sol. Then tick **Include Aharon on Sol**, review again and check the exact model, source scope, expiry and shared allowance. Neither preview invokes a provider.
3. Only if you accept sending the reviewed data to OpenAI, choose **Authorise chat**. Send `@Aharon Compare SQLite and CSV for a single writer. Give trade-offs only.` Leave draft correction off. Stop if the CLI reports substitution or an unsupported model.
4. Check one advisory response, no project changes, and one central attempt under Aharon with provider OpenAI, CLI transport and subscription billing. Inspect the central view for actual token counts. Cached and reasoning components are not additional totals. Cost stays unknown. The private history field `provider_execution_id` links usage to the turn. `execution_id` identifies the registered workflow. `requested_model` records the requested identity. The CLI may omit the resolved identity. Do not infer it from the answer.
5. Choose **Revoke chat**, reload and confirm the session is inactive. Retain private evidence of commit, CLI version, approval digest, route, usage and outcome. Never publish raw prompts, credentials, inventory or private logs.

One session shares at most 12 calls across all specialists over at most 48 hours. Each call has one attempt, zero retries, 16,384 input tokens, 2,048 output tokens, 16,384 local context bytes and 120 seconds. The gateway checks actual subscription tokens after generation. A failed reserved turn pauses the session. Investigate usage and effects before approving any new turn.

## Recovery

If the controller, sources, auth file, executable or effective approved route changes, revoke and review again. Historical sessions never gain Sol. To remove access, revoke Sol sessions, remove only the optional inventory row, and open a fresh Luna-only review. Stop a temporary console with Ctrl-C or disable supervised owner access with `"$py" -m engine.di_owner disable`. Keep the existing ledger and historical approvals.
