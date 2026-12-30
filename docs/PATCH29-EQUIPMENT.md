# Equipment Desk commissioning trial

Use synthetic data, a clean candidate checkout and a fresh project ID. This exercises a second application with single-site scheduling, a date-based agenda, SQLite conflict prevention and a printable confirmation. It shares the registered local release controller, authentication and transaction boundary. A deterministic compiler recognises a bounded brief. It does not execute arbitrary generated applications.

## Run the disposable checks

From the patched checkout on the Mac, run

```bash
"$HOME/AutomationRig/rig/.venv/bin/python" -m pytest -q tests/test_equipment_schedule.py tests/test_local_mac.py
```

These tests include two writers racing for the same slot, an injected failed upgrade, a destructive migration, a registered local release, repeated approval denial and HTTP requests using a temporary test transport. They do not use live provider access or install a background service.

For a browser trial with Playwright and Chromium available in the same environment, run the following command. It starts a temporary authenticated loopback service and checks the day agenda at four widths, a form submission, the printable slip and a conflict. It deletes the synthetic database on exit. A successful print export still needs a visual check.

```bash
"$HOME/AutomationRig/rig/.venv/bin/python" scripts/verify-equipment.py
```

## Exercise the owner controls

1. In the central dashboard, open **Local app delivery** with the local owner token. Use a new project ID such as `desk-29`. Select **Create, build and activate**. Keep the branches and persistent login port empty. For this disposable project choose **Fast-forward application main after activation** only if you intend to update its project branch. The follow-up amendment needs the integration commit on the project branch.
2. Enter the full brief below. Select **Preview goal**. Inspect the project, controller, intended main update, application fields, schedule rule `equipment-v1` and proposed sources. Stop if anything differs from the requested scope. Check the requirement and interface proposals, palette, parallel change groups and local effects. Select **Approve build and pause before activation** only for that reviewed proposal.
3. Inspect the integrated commit, role executions, test results, proposed lesson and release options. Select **Approve activation once** or **Revoke pending activation**. If the browser disconnects, enter the project ID again and choose **Review pending activation**. This reads the five most recent journal entries. Never create a second request to repair an uncertain result. Check the release and journal. Retain the candidate revision, integration commit, check results and assessment as private evidence. A registered deterministic check still requires independent operational acceptance.

> Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip.

In a separate interactive terminal at the same clean checkout, start the approved application on an unused local port.

```bash
"$HOME/AutomationRig/rig/.venv/bin/python" -m engine.local_mac status desk-29
"$HOME/AutomationRig/rig/.venv/bin/python" -m engine.local_mac serve desk-29 --port 9488
```

Use the printed loopback address with the temporary owner login. Keep the password private. Stop with Ctrl+C. The temporary server does not install a startup service.

## Observe behaviour and recovery

- Reserve `CAMERA-2` for Lee on a selected day from 10:00 to 11:00. Check the confirmation, print preview and date agenda.
- Retry `camera-2` from 10:30 to 11:30 on that day. Expect a conflict and one original booking. A reservation starting at 11:00 or using another asset must succeed.
- In **Build and activate**, enter the same full brief with **Include optional notes.** appended as its own sentence. Review and approve the changed goal separately. Check prior bookings, create another slot with a note and retain the confirmation number.
- Review and approve **Restore previous release**. Check the active revision, earlier agenda, later bookings and the original confirmation with its note. Release rollback returns to the older interface and retains submitted bookings. It does not rewind project Git history. Verify the source commit and controller separately.
- If activation fails, inspect the current generation, records and project Git state before retrying. Never reuse an approval. For upgrades, the writer locks the database and compares the original entries with a transient SQLite snapshot. It checks failed savepoint restoration before releasing the writer lock. The snapshot occupies memory proportional to the database and disappears at transaction end. Maintain a separately protected durable backup for operational data.

The scope is same-day local clock time, minute precision and case-insensitive alphanumeric equipment IDs with hyphens or underscores. Times must fall between 00:00 and 23:59 with the end later than the start. The application does not model time zones, cancellation, external calendars or reminders. Stop on unsupported requirements. Use the governed change process to extend this profile.
