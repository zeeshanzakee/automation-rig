# Equipment Desk recovery drill

Run this from the reviewed Rig checkout with the project's Python environment. It works on macOS and Linux and needs the normal test dependencies. It accepts no project name, path, credentials or release approval.

```sh
"$PWD/.venv/bin/python" -B -m engine.local_recovery
```

For a private evidence file, use a fresh location and keep its permissions restricted.

```sh
(
  set -eu
  umask 077
  proof="$(mktemp "${TMPDIR:-/tmp}/rig-recovery-proof.XXXXXXXX")"
  printf 'Evidence file %s\n' "$proof"
  "$PWD/.venv/bin/python" -B -m engine.local_recovery > "$proof"
  cat "$proof"
)
```

Exit 0 and `recovery_drill_passed` mean the following checks succeeded on the synthetic Equipment Desk application. Every phase uses a fresh Python process with a private temporary state root. HTTP requests go straight to the FastAPI application in memory. The drill opens no listening socket, creates no grants, invokes no provider and accepts no live database. Normal completion or failure removes the temporary application, backups and copies. A hard interruption can leave the private temporary directory behind.

1. **Create and migrate.** Compile the equipment application and record a reservation through its authenticated form. Add optional notes, upgrade the package and submit a second reservation. Take a SQLite backup using the existing local backup implementation.
2. **Exercise failures.** Reject a changed generated form and missing activation authority. Inject a SQLite error while migrating the second record on a disposable copy. On a separate copy, remove a projected booking during an upgrade so the real health check fails. Both transactions must restore their original database bytes, schema, rows and active generation. Deliberately damage another copy and confirm the broken schedule fails health.
3. **Restore.** After the first process exits, verify the original and backup digests, then restore the backup to a separate file. Compare both release packages, schema, activation history, entries, projections and schedule with the original. Verify database integrity and the application health check. Exercise authenticated schema, agenda, record API and printable slips. An overlapping booking must be rejected.
4. **Roll back and restart.** On a further isolated copy, select the previous package through the records engine's rollback path. Verify the two original entries, including the newer note, remain available. A third process reopens both the restored application and the rolled-back copy. It repeats health, revision, data, authentication and duplicate-booking checks.

The returned digests identify this drill's original, backup, restored database and releases. Identical file contents can have identical digests even though the files have distinct identities. The proof contains no form values, credentials or live state paths. It is local diagnostic evidence. Preserve the reviewed controller commit and test output with it when recording commissioning results.

If the command fails, inspect the reported reason and leave any real application untouched. A changed backup or missing result is an unresolved failure. Do not point a service at a trial file or use these results to infer that an operator database has a usable backup. Run the focused regression with the same environment.

```sh
"$PWD/.venv/bin/python" -B -m pytest -q \
  tests/test_local_recovery.py tests/test_equipment_schedule.py \
  tests/test_operating_review.py tests/test_release.py
```

## Acceptance boundary

RIG-0011.2 AC1–4 receive local evidence of generated-artifact rejection, migration failure recovery, failed-health rollback and missing-authority refusal. RIG-0005.41 AC2 receives partial evidence of versioned application and database recovery. The activation callbacks simulate eligibility only inside the disposable records store. This drill does not perform registered Moshe promotion or attest independent Solomon assurance, production approval, arbitrary application migrations, a live database restore, a network deployment, or recovery after power loss.
