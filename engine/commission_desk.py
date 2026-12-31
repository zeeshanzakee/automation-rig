"""Owner-operated Equipment Desk. All application changes use the registered controller."""
import argparse
from datetime import date
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile

from engine import local_backup, local_mac, local_records, local_schedule
from engine.local_trial import BRIEF
from engine.publish_preflight import SECRET
from engine.registry import ROOT
from engine.retained_continuation import require
from engine.web_controller import run_action


def _identity(db, workspace):
    identity = local_backup._identity(db, workspace)
    app = local_records.bundle(db, identity["revision"])["app"]
    require(local_schedule.enabled(app), "equipment_desk_required")
    return identity


def compare(root, workspace, snapshot, *, same_release):
    """Compare raw rows, including data hidden by an older presentation after rollback."""
    path = local_mac.location(root, workspace)
    directory = local_backup._directory(path)
    target = directory / snapshot["file"]
    require(target.parent == directory and target.name == "restored-" + snapshot["sha256"] + ".sqlite3"
            and target.resolve(strict=True) == target
            and not any(os.path.lexists(str(target) + suffix) for suffix in ("-wal", "-shm", "-journal")),
            "restore_proof_changed")
    with local_records.database(target) as restored, local_records.database(path) as live:
        require(local_backup._sha(target) == snapshot["sha256"], "restore_proof_changed")
        saved = _identity(restored, workspace)
        current = _identity(live, workspace)
        require(saved == {k: snapshot[k] for k in saved}
                and (not same_release or current == saved), "application_changed")
        require(local_records.same_rows(restored, live, "SELECT * FROM entries ORDER BY id"),
                "records_changed_inspect_before_retry")
        for db in (restored, live):
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "integrity_check_failed")
        return current


def protect(root, workspace):
    with local_records.database(local_mac.location(root, workspace)) as db:
        _identity(db, workspace)
    backup = local_backup.backup(root, workspace)
    saved = local_backup.restore_copy(root, workspace, backup["sha256"])
    compare(root, workspace, saved, same_release=True)
    return dict(backup_sha256=backup["sha256"], restored=saved)


def review(root, workspace, session, decide, *, expected=None):
    identity = dict(workspace=workspace, session=session)
    view = run_action(root, "local-review", identity)
    check = view["review"]
    require(expected is None or expected == view["promotion"], "review_changed")
    require(check["assessment"]["scope"] == local_schedule.PROFILE
            and check["checks"]["checks"]["overlap_rejected"] is True
            and check["advance"] is True and check["login_port"] is None, "booking_check_required")
    path = local_mac.location(root, workspace)
    protection = protect(root, workspace) if path.exists() else None
    confirmation = dict(**view, **identity, protection=protection)
    if not decide("ACTIVATE", confirmation):
        return dict(status="activation_pending", **identity)
    if protection:
        compare(root, workspace, protection["restored"], same_release=True)
    result = run_action(root, "local-promote", dict(identity, promotion=view["promotion"]))
    require(result["status"] == "activated" and result["main_changed"], "inspect_activation")
    status = local_mac.status(path, workspace)
    require(status["source"] == check["integration"]["commit"]
            and status["session_id"] == session and status["generation"] == check["previous"][0] + 1
            and status["revision"] == result["release"]["revision"], "inspect_integrated_revision")
    if protection:
        compare(root, workspace, protection["restored"], same_release=False)
    return dict(status="active", application=status, protection=protection, **identity,
                rig_release_approved=False)


def change(root, workspace, operation, idea, decide):
    require(operation in ("create", "build", "rollback"), "unsupported_operation")
    request = dict(workspace=workspace, operation=operation, branches=[], port=None, idea=idea)
    reverting = operation == "rollback"
    if not reverting:
        request["advance"] = True
    plan = run_action(root, "local-preview", request)
    require(plan["status"] == "review_required" and plan["provider_invocations"] == 0
            and local_schedule.enabled(plan["proposal"]["app"])
            and (reverting or plan.get("handoff")), "equipment_plan_required")
    protection = protect(root, workspace) if reverting else None
    if not decide("ROLLBACK" if reverting else "BUILD", dict(plan, protection=protection)):
        return dict(status="declined", workspace=workspace)
    if protection:
        compare(root, workspace, protection["restored"], same_release=True)
    result = run_action(root, "local-apply", dict(request, ticket=plan["ticket"]))
    if reverting:
        after = compare(root, workspace, protection["restored"], same_release=False)
        require(result["status"] == "activated" and not result["main_changed"]
                and after["revision"] == result["release"]["revision"]
                and after["generation"] == protection["restored"]["generation"] + 1,
                "rollback_not_confirmed")
        return dict(status="rolled_back", application=after, protection=protection, rig_release_approved=False)
    require(result["status"] == "activation_review_required" and not result["main_changed"],
            "activation_boundary_missing")
    return review(root, workspace, result["session_id"], decide, expected=result["promotion"])


def _scope(equipment, day, start="00:00", end="23:59"):
    require(date.fromisoformat(day).isoformat() == day, "invalid_agenda")
    return local_schedule.normalize(dict(equipment=equipment, borrower="check", start=start, end=end))["equipment"]


def _occupied(root, workspace, equipment, day):
    """Check the active projection against original entries before deriving free time."""
    equipment = _scope(equipment, day)
    with local_records.database(local_mac.location(root, workspace)) as db:
        state = _identity(db, workspace)
        rows = db.execute("""SELECT e.body, s.day, s.asset, s.starts, s.ends FROM entries e
                             LEFT JOIN booking_slots s ON s.entry=e.id AND s.rev=?
                             ORDER BY s.starts, s.ends""", (state["revision"],))
        busy = []
        for body, booked, asset, start, end in rows:
            original = json.loads(body)
            require((original["day"], original["equipment"], original["start"], original["end"])
                    == (booked, asset, start, end) and _scope(asset, booked, start, end) == asset,
                    "inconsistent_schedule")
            if (booked, asset) == (day, equipment):
                require(not busy or busy[-1]["end"] <= start, "inconsistent_schedule")
                busy.append(dict(start=start, end=end))
    return dict(equipment=equipment, day=day, time_basis="same_day_local", busy=busy,
                generation=state["generation"], revision=state["revision"])


def availability(root, workspace, equipment, day, start, end, minutes):
    _scope(equipment, day, start, end)
    require(type(minutes) is int and 1 <= minutes < 1440, "invalid_duration")
    snapshot = _occupied(root, workspace, equipment, day)
    free = []
    def clock(value):
        return 60 * int(value[:2]) + int(value[3:])
    cursor = start
    for slot in snapshot.pop("busy") + [dict(start=end, end=end)]:
        boundary = min(end, slot["start"])
        if clock(boundary) - clock(cursor) >= minutes:
            free.append(dict(start=cursor, end=boundary))
        cursor = max(cursor, slot["end"])
        if cursor >= end:
            break
    return dict(**snapshot, start=start, end=end, minimum_minutes=minutes, free=free, reservation_held=False)


def export(root, workspace, equipment, day, decide):
    """Save one reviewed asset/day. Never export names, notes, entry IDs or source rows."""
    snapshot = _occupied(root, workspace, equipment, day)
    body = (json.dumps(snapshot, sort_keys=True, indent=2) + "\n").encode()
    sha = hashlib.sha256(body).hexdigest()
    if not decide("EXPORT", dict(workspace=workspace, snapshot=snapshot, sha256=sha)):
        return dict(status="declined")
    require(_occupied(root, workspace, equipment, day) == snapshot, "schedule_changed")
    directory = local_backup._directory(local_mac.location(root, workspace))
    fd, name = tempfile.mkstemp(dir=directory, prefix=".busy-")
    target = directory / ("busy-" + sha + ".json")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, target)
        except FileExistsError:
            meta = target.lstat()
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == os.getuid()
                    and not meta.st_mode & 0o077 and meta.st_size == len(body)
                    and target.read_bytes() == body, "export_collision")
    finally:
        Path(name).unlink(missing_ok=True)
    return dict(status="exported", file=str(target), sha256=sha, reservations=len(snapshot["busy"]))


def _brief(path, operation):
    if path is None:
        return BRIEF + (" Include optional notes." if operation == "build" else "")
    source = Path(path).absolute()
    require(source.resolve(strict=True) == source and stat.S_ISREG(source.lstat().st_mode),
            "regular_brief_required")
    with source.open("rb") as stream:
        data = stream.read(4097)
    require(0 < len(data) <= 4096 and not SECRET.search(data), "invalid_brief")
    return data.decode("utf-8").strip()


def _decide(word, details):
    require(sys.stdin.isatty() and sys.stdout.isatty(), "interactive_terminal_required")
    print(json.dumps(details, indent=2), flush=True)
    return input("Type " + word + " for this request only or Return to stop > ") == word


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace")
    actions = parser.add_subparsers(dest="action", required=True)
    for operation in ("create", "build"):
        actions.add_parser(operation).add_argument("--brief", type=Path)
    actions.add_parser("review").add_argument("session")
    for operation in ("rollback", "status", "journal", "backup"):
        actions.add_parser(operation)
    for operation in ("export", "availability"):
        command = actions.add_parser(operation)
        command.add_argument("--day", required=True)
        command.add_argument("--equipment", required=True)
        if operation == "availability":
            command.add_argument("--start", required=True)
            command.add_argument("--end", required=True)
            command.add_argument("--minutes", type=int, required=True)
    args = parser.parse_args(argv)
    wid, action = args.workspace, args.action
    try:
        require(os.name == "posix", "posix_required")
        local_mac.n.owner_required(getpass.getuser())
        local_mac.location(ROOT, wid)
        if action in ("create", "build", "rollback"):
            idea = None if action == "rollback" else _brief(args.brief, action)
            result = change(ROOT, wid, action, idea, _decide)
        elif action == "review":
            result = review(ROOT, wid, args.session, _decide)
        elif action in ("status", "journal"):
            result = run_action(ROOT, "local-" + action, dict(workspace=wid))
        elif action == "backup":
            result = protect(ROOT, wid)
        elif action == "export":
            result = export(ROOT, wid, args.equipment, args.day, _decide)
        else:
            result = availability(ROOT, wid, args.equipment, args.day, args.start, args.end, args.minutes)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, sqlite3.Error, EOFError) as exc:
        code = str(exc) if type(exc) is ValueError and re.fullmatch("[a-z_0-9]{2,80}", str(exc)) else "inspect_status_and_journal"
        print(json.dumps(dict(status="blocked", reason_code=code, workspace=wid)))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
