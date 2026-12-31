# Optional macOS Keychain reference for coding

RIG-0024.24 AC5 applies across consumers. This change covers the explicit OpenAI **metered coding API** in `tools/ai/execute_coding_task.py`. The repository still disables that API transport. Selecting a credential issues no permission, changes no provider settings, starts no session and makes no provider call.

For ordinary Rig subscription work, keep the dedicated CLI authentication home. The CLI, automatic coding selection and subscription-only models never read this Keychain item. Conversation, retrieval and embedding credentials are outside this change.

## Choose how this checkout handles coding API credentials

| Machine setting | Explicit metered coding API |
| --- | --- |
| Field absent | Existing environment-based handling remains for compatibility. Existing policy fingerprints are unchanged. |
| `disabled` | No metered coding credential can be used, even with an environment key present. |
| `macos_keychain` | Only the fixed macOS Keychain service `Automation Rig OpenAI` and account `openai-api` are eligible. The environment key is ignored. |

The value is a non-secret reference in the existing private machine policy. An operator must provision and maintain the generic password item separately using the trusted local Keychain interface. Never put a password into a command, prompt, Git file or policy. Restrict access to the intended owner and trusted host. If the optional Python `keyring` package and its macOS backend are absent from the reviewed host environment, the protected route fails closed. No automatic package installation, backend selection, migration, storage or deletion takes place.

## Preview before saving

From the trusted controller, inspect the existing policy. Keep a review of any running or pending work before changing machine settings. A changed fingerprint requires a fresh review of any affected plan.

```sh
cd "$HOME/AutomationRig/rig"
PY="$HOME/AutomationRig/rig/.venv/bin/python"
"$PY" -m engine.machine_policy inspect
ACTION=set
"$PY" -m engine.machine_policy "$ACTION" --coding-api-credentials macos_keychain
```

For an unconfigured checkout use `ACTION=setup` instead of `ACTION=set` before the preview and review every default. To block metered coding credentials explicitly use `disabled` in both commands. Only when satisfied, replace the placeholder below with the full preview digest for the same action and selector.

```sh
DIGEST='replace-with-reviewed-digest'
"$PY" -m engine.machine_policy "$ACTION" --coding-api-credentials macos_keychain --confirm "$DIGEST"
"$PY" -m engine.machine_policy inspect
"$PY" -m engine.machine_policy validate
```

The saved selector is under `settings.coding_api_credentials`. The separate `credential` field describes CLI metadata. Inspection and validation never read a password. A successful validation says nothing about Keychain availability, item contents or provider authorization. To reverse a policy change preview `"$PY" -m engine.machine_policy rollback` and confirm with that action's own digest. Rollback restores the entire previous policy, which can restore legacy environment handling. A first setup has no previous policy. Use the reviewed `disabled` selector to keep the API credential blocked.

## Access and failure handling

The model, API transport and independent coding approval must be valid for the exact scope and the request must explicitly specify `api_only`. The gateway checks the request before the first lookup. The host checks the machine policy, provider configuration, candidate, permissions, cancellation and approval around each lookup. The lookup uses the named macOS backend and fixed identifiers separately for token counting and generation. Elapsed lookup time is deducted from the remaining call timeout. An OS prompt can itself take time. If denied, expired, missing, invalid or changed, there is no fallback to another backend or route.

The password is passed in process to the adapter. Keep the Python installation, operating system account and process environment trusted. Synthetic tests cannot establish Keychain access controls, absence of memory exposure or the security of other consumers. Generic counting or generation failures may require private investigation. Reconcile unknown outcomes and durable accounting before considering another run.

```sh
"$PY" -m pytest -q tests/test_coding_keychain.py tests/test_machine_policy.py tests/test_ai_execute_coding_task.py
```

Tests replace the OS backend and provider with fixtures. No real Keychain item is needed. Actual macOS qualification and independent acceptance remain pending.
