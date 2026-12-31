"""RIG-0005.36, RIG-0005.41 and RIG-0011.2. Private Equipment Desk operations."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from engine import commission_desk as desk, local_blueprint, local_domain, local_records

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.name != "posix", reason="private POSIX trial")]
DAY = "2027-01-07"


def reserve(path, start="10:00", end="11:00", equipment="Camera-2", day=DAY):
    with local_records.database(path, write=True) as db:
        rev = local_records.current(db)[1]
        app = local_records.bundle(db, rev)["app"]
        data = dict(equipment=equipment, day=day, start=start, end=end,
                    borrower="Private Borrower", notes="Private Notes")
        row = local_records.values(app, data)
        key = db.execute("INSERT INTO entries(rev,body) VALUES(?,?)", (rev, json.dumps(row))).lastrowid
        local_domain.index(db, rev, app, key, row)


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve() / "private"))
    path = desk.local_mac.location(desk.ROOT, "desk")
    spec = local_blueprint.compile_spec(local_domain.interpret(desk._brief(None, "build")), {}, "fixture")
    local_records.activate(path, [0, None], dict(spec, workspace="desk"), "goal", lambda: True)
    reserve(path)
    reserve(path, "11:00", "12:00")
    reserve(path, "09:00", "12:00", equipment="CAMERA-3")
    reserve(path, "09:00", "12:00", day="2027-01-08")
    return path


def test_windows_clip_touching_bookings_and_exclude_other_assets_and_days(path, capsys):
    args = ["desk", "availability", "--equipment", "camera-2", "--day", DAY, "--start", "09:00",
            "--end", "12:30", "--minutes", "60"]
    assert desk.main(args) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["free"] == [dict(start="09:00", end="10:00")]
    assert not response["reservation_held"] and "Private" not in json.dumps(response)
    query = (desk.ROOT, "desk", "camera-2", DAY)
    assert desk.availability(*query, "10:30", "11:30", 1)["free"] == []
    assert desk.availability(*query, "11:30", "13:00", 60)["free"] == [dict(start="12:00", end="13:00")]
    assert desk.availability(*query, "07:00", "09:00", 30)["free"] == [dict(start="07:00", end="09:00")]
    assert desk.availability(*query, "13:00", "14:00", 60)["free"] == [dict(start="13:00", end="14:00")]
    assert not (path.parent / "recovery").exists()


def test_invalid_scopes_do_not_disclose_rows(path, capsys):
    for equipment, day in [("KIT 1", DAY), ("KIT-1", "2027-02-29"), ("KIT-1", "20270107")]:
        assert desk.main(["desk", "export", "--day", day, "--equipment", equipment]) == 2
        assert "Private" not in capsys.readouterr().out
    for start, end, minutes in [("10:00", "10:00", 5), ("8:00", "10:00", 5),
                                ("00:00", "24:00", 60), ("10:00", "12:00", 0)]:
        with pytest.raises(ValueError):
            desk.availability(desk.ROOT, "desk", "camera-2", DAY, start, end, minutes)
    assert not (path.parent / "recovery").exists()


def test_owner_reviewed_export_is_private_replayable_and_tamper_evident(path):
    args = (desk.ROOT, "desk", "camera-2", DAY)
    assert desk.export(*args, lambda *_: False)["status"] == "declined"
    assert not (path.parent / "recovery").exists()
    def approve(word, details):
        assert word == "EXPORT" and details["workspace"] == "desk" and "Private" not in json.dumps(details)
        return True
    result = desk.export(*args, approve)
    artifact = Path(result["file"])
    assert artifact.parent == path.parent / "recovery" and not artifact.stat().st_mode & 0o077
    assert result["sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    data = json.loads(artifact.read_bytes())
    assert set(data) == {"equipment", "day", "time_basis", "revision", "generation", "busy"}
    assert data["equipment"] == "CAMERA-2" and data["day"] == DAY
    assert data["busy"] == [dict(start="10:00", end="11:00"), dict(start="11:00", end="12:00")]
    assert desk.export(*args, approve) == result
    artifact.write_text("tampered")
    with pytest.raises(ValueError, match="export_collision"):
        desk.export(*args, approve)
    assert artifact.read_text() == "tampered"
    artifact.unlink()
    artifact.symlink_to(path)
    with pytest.raises(ValueError, match="export_collision"):
        desk.export(*args, approve)


def test_schedule_changes_and_damaged_records_stop_export(path):
    def concurrent_booking(*_):
        reserve(path, "13:00", "14:00")
        return True
    with pytest.raises(ValueError, match="schedule_changed"):
        desk.export(desk.ROOT, "desk", "camera-2", DAY, concurrent_booking)
    assert not (path.parent / "recovery").exists()
    with local_records.database(path, write=True) as db:
        db.execute("UPDATE entries SET body=replace(body, '10:00', '09:30') WHERE id=1")
    with pytest.raises(ValueError, match="inconsistent_schedule"):
        desk.availability(desk.ROOT, "desk", "camera-2", DAY, "09:00", "17:00", 60)


def test_restored_backup_rechecked_before_action_and_after_changes(path):
    proof = desk.protect(desk.ROOT, "desk")
    saved = proof["restored"]
    assert saved["records"] == 4 and not saved["live_database_changed"]
    assert desk.protect(desk.ROOT, "desk") == proof
    reserve(path, "13:00", "14:00")
    with pytest.raises(ValueError, match="application_changed"):
        desk.compare(desk.ROOT, "desk", saved, same_release=True)
    with pytest.raises(ValueError, match="records_changed"):
        desk.compare(desk.ROOT, "desk", saved, same_release=False)
    copy = path.parent / "recovery" / saved["file"]
    with copy.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="restore_proof_changed"):
        desk.compare(desk.ROOT, "desk", saved, same_release=False)


def test_custom_brief_is_bounded_and_unlinked(tmp_path):
    source = tmp_path.resolve() / "brief"
    source.write_text(desk.BRIEF + "\n")
    assert desk._brief(source, "create") == desk.BRIEF
    link = source.with_suffix(".link")
    link.symlink_to(source)
    with pytest.raises(ValueError, match="regular_brief_required"):
        desk._brief(link, "create")
    source.write_text("a" * 4097)
    with pytest.raises(ValueError, match="invalid_brief"):
        desk._brief(source, "build")
