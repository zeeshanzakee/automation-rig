"""RIG-0005.36 · Second disposable project. No live provider or daemon."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import re
from threading import Barrier

import httpx
import pytest

from engine import local_blueprint as blueprint, local_domain as domain
from engine import local_mac, local_records as records

pytestmark = pytest.mark.integration
IDEA = "Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip."
BOOKING = dict(equipment="Camera-2", borrower="<Lee>", day="2026-05-10", start="10:00", end="11:00")


def package(idea=IDEA):
    return dict(workspace="desk", **blueprint.compile_spec(domain.interpret(idea), {}, "fixture"))


def install(path, spec, previous=None, rollback=False):
    previous = previous or [0, None]
    return records.activate(path, previous, spec, "goal-" + str(previous[0]), lambda: True,
                            rollback=rollback)["revision"]


def save(path, raw):
    with records.database(path, write=True) as db:
        rev = records.current(db)[1]
        app = records.bundle(db, rev)["app"]
        row = records.values(app, raw)
        key = db.execute("INSERT INTO entries(rev,body) VALUES(?,?)", (rev, json.dumps(row))).lastrowid
        domain.index(db, rev, app, key, row)
        return key


def test_checked_build_and_reproducible_exports():
    spec = package()
    assert spec == package()
    assert spec["app"]["rules"]["schedule"] == "equipment-v1"
    assert 'type="time"' in spec["changes"]["app/runtime/form.html"]
    assert 'action="/save"' not in spec["changes"]["app/runtime/form.html"]
    assert 'Booking slip' in spec["changes"]["app/runtime/print.html"]
    assert local_mac.probe(spec)["checks"]["overlap_rejected"] is True
    spec["files"]["app/runtime/form.html"] = "a" * 40
    with pytest.raises(ValueError, match="derived_artifact_changed"):
        local_mac.probe(spec)
    for invalid in [" Track Email as text.", " Include optional notes. Include optional notes.",
                    " Send reminders.", " Equipment must be unique.", " Schedule equipment reservations."]:
        with pytest.raises(ValueError):
            package(IDEA + invalid)
    for version in ["equipment-v2", "", False]:
        bad = deepcopy(spec["app"])
        bad["rules"]["schedule"] = version
        with pytest.raises(ValueError, match="invalid_schedule_rules"):
            records.validate(bad)
    old = deepcopy(spec["app"])
    old["rules"].pop("schedule")
    with pytest.raises(ValueError, match="profile_changed"):
        domain.compatible(spec["app"], old)


def test_http_agenda_slip_and_rejected_inputs(tmp_path):
    path = tmp_path.resolve() / "test" / "desk.db"
    rev = install(path, package())
    host = "http://127.0.0.1:9876"

    async def exercise():
        app = records.server(path, 9876, "test", "desk")
        async with httpx.AsyncClient(base_url=host, transport=httpx.ASGITransport(app=app)) as c:
            assert (await c.get("/")).status_code == 401
            c.auth = ("owner", "test")
            assert (await c.get("/?day=2026-02-30")).status_code == 422
            assert (await c.get("/?offset=-1")).status_code == 422
            page = (await c.get("/?day=2026-05-10")).text
            assert "No reservations" in page and 'type="time"' in page
            token = re.search('name="_csrf" value="(.*?)"', page)[1]
            form = dict(BOOKING, _csrf=token, _rev=rev)
            assert (await c.post("/save", data=form)).status_code == 403
            c.headers["Origin"] = host
            assert (await c.post("/save", data=dict(form, _csrf="wrong"))).status_code == 403
            assert (await c.post("/save", data=dict(form, _rev="stale"))).status_code == 409
            for bad in [dict(start="11:00"), dict(start="11:30"), dict(end="24:00"), dict(start="9:00"),
                        dict(start="09:60"), dict(equipment="kit /1"), dict(equipment="１２"),
                        dict(day="2026-02-30"), dict(extra="surprise")]:
                assert (await c.post("/save", data={**form, **bad})).status_code == 422
            assert (await c.post("/save", data=form)).headers["Location"] == "/record/1"
            for start, end in [("09:59", "10:01"), ("10:59", "11:30"), ("10:15", "10:45"),
                               ("09:30", "11:15"), ("10:00", "11:00")]:
                data = dict(form, equipment=" CAMERA-2 ", start=start, end=end)
                assert (await c.post("/save", data=data)).status_code == 409
            for ok in [dict(start="09:30", end="10:00"), dict(start="11:00", end="11:30"),
                       dict(equipment="kit-9"), dict(day="2026-05-11")]:
                assert (await c.post("/save", data={**form, **ok})).status_code == 303
            slots = (await c.get("/?day=2026-05-10")).text
            assert slots.count('class="booking"') == 4
            assert slots.index("09:30") < slots.index("10:00 – 11:00") < slots.index("11:30")
            assert "KIT-9" in slots and "&lt;Lee&gt;" in slots and "<Lee>" not in slots
            assert (await c.get("/?day=2026-05-11")).text.count('class="booking"') == 1
            slip = (await c.get("/record/1")).text
            assert all(s in slip for s in ("Booking slip", "CAMERA-2", "&lt;Lee&gt;", "10:00", "11:00"))
            assert "<Lee>" not in slip and "@media print" in slip
            assert len((await c.get("/api/records")).json()["items"]) == 5

    asyncio.run(exercise())


def test_writers_share_one_reservation(tmp_path):
    path = tmp_path.resolve() / "test" / "desk.db"
    rev = install(path, package())
    ready = Barrier(2)

    def book(person):
        ready.wait(timeout=10)
        try:
            return save(path, dict(BOOKING, borrower=person))
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(book, ("Lee", "Max"))) == {1, "booking_conflict"}
    with records.database(path) as db:
        records.health(db, rev)
        assert db.execute("SELECT COUNT(*) FROM entries").fetchone() == (1,)


def test_versioned_agenda_failed_activation_and_rollback(tmp_path, monkeypatch):
    path = tmp_path.resolve() / "test" / "desk.db"
    first = package()
    amended = package(IDEA + " Include optional notes.")
    a = install(path, first)
    save(path, BOOKING)
    with monkeypatch.context() as scoped:
        def fail_after_migration(*args):
            raise ValueError("probe_failed")
        scoped.setattr(records, "health", fail_after_migration)
        with pytest.raises(ValueError, match="probe_failed"):
            install(path, amended, [1, a])
    with records.database(path) as db:
        records.health(db, a)
        assert records.current(db) == (1, a)
        assert db.execute("SELECT count(*) FROM releases").fetchone() == (1,)
    b = install(path, amended, [1, a])
    with pytest.raises(ValueError, match="booking_conflict"):
        save(path, dict(BOOKING, notes="conflict"))
    save(path, dict(BOOKING, equipment="kit-5", notes="Do not discard"))
    assert install(path, first, [2, b], rollback=True) == a
    with records.database(path) as db:
        records.health(db, a)
        assert len(records.schedule.agenda(db, a, BOOKING["day"], 0)) == 2
        assert json.loads(db.execute("SELECT body FROM entries WHERE id=2").fetchone()[0])["notes"] == "Do not discard"
    with pytest.raises(ValueError, match="booking_conflict"):
        save(path, dict(BOOKING, equipment="KIT-5"))
    with pytest.raises(ValueError, match="stale_release"):
        install(path, amended, [1, a])


def test_activation_blocks_destructive_migration(tmp_path, monkeypatch):
    path = tmp_path.resolve() / "test" / "desk.db"
    rev = install(path, package())
    save(path, BOOKING)
    original = domain.migrate

    def damage(db, new, app):
        original(db, new, app)
        db.execute("UPDATE entries SET body='{}'")

    monkeypatch.setattr(domain, "migrate", damage)
    with pytest.raises(ValueError, match="release_changed_original_data"):
        install(path, package(IDEA + " Include optional notes."), [1, rev])
    with records.database(path) as db:
        records.health(db, rev)
        assert records.current(db) == (1, rev)
        assert json.loads(db.execute("SELECT body FROM entries").fetchone()[0])["borrower"] == BOOKING["borrower"]
