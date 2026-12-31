# Equipment Desk operations and project changes

## Outcome 1 · use a local booking application

Use synthetic records for this first pass. Run from a **clean, committed Patch 31 controller** configured for your operating system account with its own trusted private grants and state. A linked candidate does not inherit those permissions. Use the configured controller only after reviewing and accepting the patch locally. Never copy grants, state, or fixture approvals across checkouts. If you only need a disposable trial, run `"$PY" -m engine.local_trial` from a clean committed checkout, inspect each prompt, and stop after the temporary server. That trial uses separate state and cannot activate this persistent project.

### 1. Create and inspect a fresh project

```sh
cd "$HOME/AutomationRig/rig"
PY="$HOME/AutomationRig/rig/.venv/bin/python"
DESK=equipment-31
git status --short
git rev-parse HEAD
"$PY" -m engine.commission_desk "$DESK" status
"$PY" -m engine.commission_desk "$DESK" journal
```

Expect clean Git status, the reviewed commit, inactive status and an empty journal for a new ID. Use a different fresh ID if occupied. Keep this shell open. The default brief requests a midnight Equipment Desk with a same-day agenda and printable booking slip.

```sh
"$PY" -m engine.commission_desk "$DESK" create
```

Review the project, requested fields, `equipment-v1` schedule, controller and proposed application branch update before typing `BUILD`. At the next prompt inspect the integration commit, role executions and overlap check. Type `ACTIVATE` to activate the release and fast-forward the **application's own** main branch. The Rig branch stays unchanged. No model call, remote publication, or startup service is requested. Generation 1 should be active with zero records. Retain the source, session and revision privately.

Press Return instead of activating to leave a pending review. To resume, inspect `journal`, set `SESSION` to the exact pending `local-...` session and run `"$PY" -m engine.commission_desk "$DESK" review "$SESSION"`. Use the owner console if you want to revoke it. If interrupted, denied, stale or uncertain, inspect status, journal and application Git state before any retry. An activation may have succeeded even if a later check failed.

### 2. Book and check availability

```sh
"$PY" -m engine.local_mac serve "$DESK" --port 9488
```

Open the printed loopback URL, use the temporary owner credentials and keep them out of screenshots. Select 7 January 2027. Book CAMERA-2 from 10:00 to 11:00 for a synthetic borrower. Verify the slip and print preview. A second booking for camera-2 from 10:30 to 11:30 must conflict. Confirm there is one entry. Stop the server with Ctrl+C.

```sh
"$PY" -m engine.commission_desk "$DESK" availability --equipment camera-2 --day 2027-01-07 --start 09:00 --end 17:00 --minutes 60
"$PY" -m engine.commission_desk "$DESK" export --equipment CAMERA-2 --day 2027-01-07
```

Expect available windows 09:00–10:00 and 11:00–17:00. This is a local-time snapshot. It neither holds a slot nor checks a physical asset inventory. Review the single occupied interval and type `EXPORT` to write that one asset and date into a private JSON file in recovery storage. It includes generation and revision but omits borrowers, notes and entry numbers. A changed schedule requires a fresh preview. Protect the file and digest. Nothing is shared automatically.

### 3. Change the app without losing a reservation

Stop all writers before backup, upgrade and rollback. Keep adequate disk space for private SQLite copies alongside the live database. These copies contain **all private booking data**. Keep a separate protected off-device backup.

```sh
"$PY" -m engine.commission_desk "$DESK" backup
"$PY" -m engine.commission_desk "$DESK" build
```

Verify the backup and restored copy report the correct workspace, one record and original revision. The default build adds optional notes. Inspect the new proposal and type `BUILD` then `ACTIVATE` after review. A safety copy and isolated restore are checked before the activation prompt, even if you decline. The tool checks raw rows again after changing releases. Expect generation 2 and a new revision. For a custom brief, use `--brief` on create or build with a complete plain UTF-8 equipment brief of at most 4096 bytes in a regular file. See [supported wording](PATCH29-EQUIPMENT.md). Custom builds replace the default brief.

```sh
"$PY" -m engine.local_mac serve "$DESK" --port 9488
```

Check the first reservation, then book CAMERA-2 at 11:00–12:00 on the same date with a synthetic note. Keep both confirmation numbers. Stop the server.

### 4. Rehearse rollback on the synthetic project

```sh
"$PY" -m engine.commission_desk "$DESK" rollback
"$PY" -m engine.commission_desk "$DESK" status
"$PY" -m engine.commission_desk "$DESK" journal
"$PY" -m engine.local_mac serve "$DESK" --port 9488
```

Type `ROLLBACK` only after checking the target. Expect generation 3, the original revision and two records. The previous entry form returns, with both original slips still readable. Application Git history remains intact. Recheck after closing and reopening the temporary server. Stop with Ctrl+C. Retain the private evidence for Solomon's independent assessment. This workflow cannot qualify other projects or approve a Rig release. Scheduling is local, single-site and same-day. Cancellation, external calendars and reminders are outside this profile.

## Inspect a proposed change to a project brief

This separate planning command compares supplied inputs offline. Save the original plan digest at review time. The example changes a check in the release report sample. It writes only to a private temporary directory.

```sh
umask 077
WORK=$(mktemp -d)
"$PY" -m engine.project_brief plan < docs/project-brief-example.json > "$WORK/original.json"
"$PY" - "$WORK" <<'PY'
from pathlib import Path
import copy, json, sys
work = Path(sys.argv[1])
plan = json.loads((work / "original.json").read_text())
proposed = copy.deepcopy(plan["source"])
proposed["outcomes"][0]["checks"][0]["criterion"] = "Preserve unique IDs in input order."
(work / "compare.json").write_text(json.dumps(dict(original=plan["source"], proposed=proposed,
    expected_digest=plan["brief_sha256"])))
PY
"$PY" -m engine.project_brief amend < "$WORK/compare.json"
```

Expect REQ-001 directly changed and REQ-003 downstream. Review removed and added obligations, interfaces, story renumbering and both scheduling plans. For your own project preserve the previously reviewed `original` and `expected_digest`, replacing only `proposed`. Resolve outstanding questions before replanning. This command cannot submit changes or carry approvals forward. Reconcile any live records separately under [project governance](PATCH30-PROJECTS.md).

## Verification

```sh
"$PY" -m pytest -q tests/test_commissioning29.py tests/test_commission_desk.py tests/test_amendment.py tests/test_equipment_schedule.py
```

The registered trial builds from the Git index. It covers guarded changes, data retention, local review and revocation across ten roles. The focused checks cover RIG-0005.36, RIG-0005.41 and RIG-0011.2 for this profile, plus change analysis relevant to RIG-0004.44 and RIG-0005.35. Independent acceptance and real-host qualification remain separate.
