"""A disposable controller and real project Git repository. No provider credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from engine.registry import ROOT

BRIEF = "Build an Equipment Desk app. Schedule equipment reservations. Use midnight. Print a Booking slip."


@pytest.mark.integration
@pytest.mark.skipif(os.name != "posix", reason="POSIX local project runtime only")
def test_registered_project_lifecycle(tmp_path, grant_data):
    """Project and runtime state are private to this test. The outer index is only read."""
    from engine.ci_parallel import clean_env
    work = tmp_path.resolve()
    source = work / "source"
    source.mkdir(mode=0o700)
    env = clean_env(work, source)
    # Local --check runs on a staged patch. Never silently exercise an older HEAD.
    subprocess.run(["git", "checkout-index", "--all", "--prefix=" + str(source) + "/"],
                   cwd=ROOT, check=True, timeout=90)
    def git(*args):
        subprocess.run(["git", *args], cwd=source, check=True, env=env, timeout=90,
                       stdout=subprocess.DEVNULL)
    git("init", "-b", "main")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "Isolated test")
    grant_data["grants"] = []
    (work/"fixture.json").write_text(json.dumps(grant_data))
    # Use the current pytest interpreter and its dependencies, with a fresh module root.
    code = "import runpy; runpy.run_path('tests/test_commissioning29.py')['trial_worker']()"
    result = subprocess.run([sys.executable, "-c", code],
                            cwd=source, env={**env, "RIG_TRIAL_WORKER": str(work)},
                            timeout=900, text=True, capture_output=True)
    assert result.returncode == 0 and "TRIAL-OK" in result.stdout, (result.stdout, result.stderr)
    print(result.stdout.strip())


def trial_worker():
    if "RIG_TRIAL_WORKER" not in os.environ:
        raise ValueError("trial_directory_required")
    import sqlite3
    from engine import commission_desk as desk, local_mac as m, project_native as native, web_controller as web
    from engine.runtime_paths import runtime_grant_path, shared_state_root
    from engine.structured_host import private_json

    work = Path(os.environ["RIG_TRIAL_WORKER"])
    assert ROOT == work/"source" and shared_state_root(ROOT) == work/"state"
    os.umask(0o077)
    database = native.shared_state_database(ROOT)
    database.parent.mkdir(mode=0o700, parents=True, exist_ok=False)
    native.ExecutionStateStore(database)
    native.ApprovalStore(database.parent/"approvals.db")
    grants = runtime_grant_path(ROOT)
    grants.parent.mkdir(mode=0o700, parents=True)
    inventory = (work/"fixture.json").read_bytes()
    assert json.loads(inventory)["grants"] == []
    grants.write_bytes(inventory)
    wid = "tool-room"
    db = m.location(ROOT, wid)
    project = m.project_path(ROOT, wid)

    def call(action, **kwargs):
        return web.run_action(ROOT, "local-"+action, dict(workspace=wid, **kwargs))

    def stage(idea, operation):
        body = dict(operation=operation, idea=idea, advance=True, branches=[], port=None)
        plan = call("preview", **body)
        assert "handoff" in plan and plan["provider_invocations"] == 0
        with pytest.raises(ValueError):
            call("apply", **dict(body, idea=idea.replace("Booking slip", "Other slip")), ticket=plan["ticket"])
        r = call("apply", **body, ticket=plan["ticket"])
        assert r["status"] == "activation_review_required" and not r["main_changed"]
        sid = r["session_id"]
        view = call("review", session=sid)
        assert view["review"] == r["review"] and view["promotion"] == r["promotion"]
        assert call("journal")["runs"][0]["awaiting_activation"]
        assert view["review"]["checks"]["checks"]["overlap_rejected"]
        assert native.git_text(project, "rev-parse", "HEAD") != r["review"]["integration"]["commit"]
        with pytest.raises(ValueError):
            call("promote", session=sid, promotion="0"*64)
        with pytest.raises(ValueError):
            web.run_action(ROOT, "local-review", dict(workspace="other", session=sid))
        return dict(session=sid, promotion=r["promotion"]), r["review"]

    first, review = stage(BRIEF, "create")
    assert not db.exists()
    assert set(review["integration"]["parents"]) == {"frontend", "backend", "layout", "model"}
    # Recheck permission availability even though previous executions succeeded.
    grants.unlink()
    with pytest.raises(ValueError):
        call("promote", **first)
    assert not db.exists()
    grants.write_bytes(inventory)
    ref = review["integration"]["ref"]
    commit = review["integration"]["commit"]
    initial = native.git_text(project, "rev-parse", "main")
    def update(new, old):
        subprocess.run(["git", "update-ref", ref, new, old], cwd=project, check=True, timeout=20)
    update(initial, commit)
    with pytest.raises(ValueError, match="integration_ref_changed"):
        call("promote", **first)
    assert not db.exists()
    update(commit, initial)
    live = call("promote", **first)
    assert live["main_changed"] and live["release"]["health"] == "passed"
    assert call("status")["source"] == commit == native.git_text(project, "rev-parse", "main")
    with pytest.raises(ValueError):
        call("promote", **first)
    folder = shared_state_root(ROOT)/"plans"/first["session"]
    receipts = private_json(folder/"receipts.json")
    assert all(receipts[k]["execution"] == v for k, v in review["executions"].items())
    state = native.ExecutionStateStore(database)
    roles = {state.get_execution(v["execution"]).task["runtime_skill_owner"] for v in receipts.values()}
    assert roles == {"intake","requirements","architecture","design","delivery","development",
                     "testing","quality","release","knowledge"}
    with m.records.database(db, write=True) as con:
        rev = m.records.current(con)[1]
        app = m.records.bundle(con, rev)["app"]
        booking = m.records.values(app, dict(equipment="KIT-1", borrower="Lee", day="2026-01-12",
                                             start="09:00", end="10:00"))
        key = con.execute("INSERT INTO entries(rev,body) VALUES(?,?)", (rev,json.dumps(booking))).lastrowid
        m.records.domain.index(con, rev, app, key, booking)
    with m.records.database(db) as con, sqlite3.connect(work/"before.sqlite") as backup:
        con.backup(backup)
        assert backup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        original = backup.execute("SELECT * FROM entries ORDER BY id").fetchall()
    change, updated = stage(BRIEF+" Include optional notes.", "build")
    assert call("status")["revision"] == rev
    assert desk.review(ROOT, wid, change["session"], lambda *_: False)["status"] == "activation_pending"
    assert call("status")["generation"] == 1
    active = desk.review(ROOT, wid, change["session"], lambda word, info:
                         word == "ACTIVATE" and info["promotion"] == change["promotion"])
    assert active["application"]["generation"] == 2 and active["protection"]["restored"]["records"] == 1
    assert active["application"]["revision"] == call("status")["revision"]
    assert call("status")["source"] == updated["integration"]["commit"]
    rolled = desk.change(ROOT, wid, "rollback", None, lambda word, info:
                         word == "ROLLBACK" and info["protection"]["restored"]["generation"] == 2)
    assert rolled["application"]["revision"] == rev and call("status")["generation"] == 3
    assert desk.availability(ROOT, wid, "kit-1", booking["day"], "08:00", "10:00", 60)["free"] == [
        dict(start="08:00", end="09:00")]
    with m.records.database(db) as con:
        assert con.execute("SELECT * FROM entries ORDER BY id").fetchall() == original
        assert m.records.schedule.agenda(con, rev, booking["day"], 0)[0][0] == key
    deferred = desk.change(ROOT, wid, "build", BRIEF.replace("midnight", "forest")+" Include optional notes.",
                           lambda word, info: word == "BUILD")
    assert deferred["status"] == "activation_pending"
    sid = deferred["session"]
    pending = dict(session=sid, promotion=call("review", session=sid)["promotion"])
    assert call("revoke", **pending)["status"] == "revoked"
    with pytest.raises(ValueError, match="checkpoint_revoked"):
        call("promote", **pending)
    assert call("journal")["runs"][0]["revoked"] and call("status")["generation"] == 3
    print("TRIAL-OK", json.dumps(dict(roles=sorted(roles), integration=commit,
          amendment=updated["integration"]["commit"], generation=3, providers=0)))
