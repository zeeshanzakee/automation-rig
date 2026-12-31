# Patch 31 · commissioning and local operation

Parent on GitHub is bc23959f69b11da5a2372283696ea3b1341f5a08. This candidate has no authority to release, auto-promote, call providers, or change the held outcome of RIG-0008.6. Separate owner actions remain necessary.

## Operator paths

1. [Equipment Desk](PATCH31-DESK.md) covers a local project, availability, a free/busy export, backup, a change, restart and rollback. Use the same guide for amendment proposals.
2. [Three-story operation](PATCH31-SOLOMON.md) covers planning, limits, Solomon review and interruption handling. The three new P2 stories are for this future run. Their implementation is still outstanding.
3. [Coordination](PATCH31-COORDINATION.md) covers registered dispatch, replay, project boundaries and benchmark comparison. [Optional Mac API credentials](PATCH31-KEYCHAIN.md) require separate machine configuration. Subscription use needs no API key.

## Inspect daily usage from the central controller

```sh
umask 077
PY="$HOME/AutomationRig/rig/.venv/bin/python"
"$PY" -m engine.usage_report --days 7
"$PY" -m engine.usage_report --days 7 --agent solomon
OUT="$(mktemp -d)"
"$PY" -m engine.usage_report --format csv --days 31 > "$OUT/central-usage.csv"
```

Each UTC day has an all-agents row followed by attributed rows. Never sum across both levels. Blank metrics are unknown. Known values can be partial. Check missing counts, incomplete attempts, unpaired terminals, excluded conflicts and the event watermark before drawing conclusions. Separate currency amounts are encoded as JSON in one column to prevent repeating token totals. Empty days have no observations. Missing state produces an unavailable status. Never move these private reports to a workspace dashboard.

## Evidence and review

The local Mac runner checks inventory before regression. The actual pytest process captures its own case identities. The one platform-specific network test is required for the host. Only the comparison pin translates that name. Reports must agree with the unmodified execution collection and pass the existing strict checks. The three former subtest loops retain all their inputs and assertions. Failed assertions stop that case normally. Stable names replace OS errno values and raw XML parameter text.

Use the printed **Regression evidence** path for this command while the same tree and HEAD are present.

```sh
"$PY" -m engine.acceptance_run inspect "$EVIDENCE"
```

The directory contains the original JUnit file, nodes, host and package fingerprint, observed outcomes and a per-story trace. The impact section uses declared files and contract paths from the staged diff. Unmapped paths still require the full regression. Only explicit executable identities count as matches. Supporting tests, unresolved references, absent specifications, external qualifications and review obligations remain visible. The normalized observations use the staged Git tree as revision. These records support local integrity checks and are unsigned. A separate trusted review must establish origin, sufficiency and authority. Retain the whole directory privately before changing HEAD.

The Patch 30 engineering assessment is historical. Patch 31 pins reviewed criteria and grouped cases while retaining all 98 original lifecycle states. The bundled review distinguishes the 93 engineering stories from five external qualifications, the three follow-ons, and additional discovery and restoration registers. A release still requires current, independent evidence and owner approval.
