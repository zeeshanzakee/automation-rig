from datetime import date, datetime, timezone
from pathlib import Path
import json
import os
import subprocess

import pytest

from engine import engineering_review as review, local_backup, local_mac, local_records
from engine import release_check, web_controller, vector
from engine.observability import story_usage
from engine.runtime_paths import shared_state_database
from engine.usage import UsageLedger

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def state(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOMATION_RIG_STATE_DIR", str(tmp_path.resolve() / "state"))
    return tmp_path.resolve()


def test_engineering_measure_denominators_and_ranked_proposals():
    assert all(m["ratio"] is None for m in review.scorecard([]))
    rows = [dict(id=str(i), title="private subject", status="blocked", dependencies=["unknown"],
                 defect_record={"signature":"repeated secret"}) for i in range(3)]
    scores = {r["id"]:r for r in review.scorecard(rows)}
    assert scores["recurrence"]["ratio"] == round(2/3,5)
    assert scores["dependency_wait"]["ratio"] == 1
    first = review.recommendations(rows, "demo")
    assert first == review.recommendations(rows[::-1], "demo") and first != review.recommendations(rows, "other")
    assert all(i["decision"] == "proposed" and i["benefit"] is None for i in first)
    assert "private" not in str(first) and "secret" not in str(first)
    with pytest.raises(ValueError):
        review.scorecard(rows+rows)


def test_benchmark_unknown_incomparable_or_regressed():
    data = dict(version=review.V1, samples=4, dataset="desk-v1", scoring="v1", environment="mac",
                latency_ms=20, failure_rate=0, unknown_cost_rate=0, recurrence_rate=0,
                knowledge_reuse_rate=0.2, tokens=100)
    for change in (dict(samples=2),dict(environment="other"),dict(failure_rate=2),dict(tokens=True)):
        assert review.benchmark(data,{**data,**change})["status"] == "unknown"
    assert review.benchmark(data,dict(data,tokens=90,failure_rate=0.4))["status"]=="regressed"
    assert review.benchmark(data,dict(data,tokens=90))["status"]=="improved"


@pytest.mark.skipif(os.name!="posix",reason="POSIX private state")
def test_weekly_dst_exactly_once_and_catch_up(state):
    def week(day):
        return review.weekly(ROOT,"rig-build", zone="Australia/Melbourne",
                             now=datetime(2026,10,day,13,30,tzinfo=timezone.utc))
    assert week(3)["created_weeks"]==["2026-09-28"]
    assert week(4)["created_weeks"]==["2026-10-05"]
    assert week(4)["created_weeks"]==[]
    assert week(18)["created_weeks"]==["2026-10-12","2026-10-19"]
    assert week(18)["current"]["provider_invocations"]==0
    with pytest.raises(ValueError):
        review.weekly(ROOT,"missing",zone="UTC",now=datetime.now(timezone.utc))


@pytest.mark.skipif(os.name!="posix",reason="POSIX private state")
def test_real_records_backup_restore_and_tamper(state):
    path=local_mac.location(ROOT,"ledger")
    package=dict(workspace="ledger",app={"title":"Ledger","fields":{"name":{"kind":"text","required":True,"label":"Name"}}})
    local_records.activate(path,[0,None],package,"g1",lambda: True)
    with local_records.database(path,write=True) as db:
        db.execute("INSERT INTO entries(rev,body) VALUES(?,?)",(local_records.current(db)[1],'{"name":"Rae"}'))
    live=path.read_bytes()
    first=local_backup.backup(ROOT,"ledger")
    assert first["records"]==1 and local_backup.backup(ROOT,"ledger")==first
    out=local_backup.restore_copy(ROOT,"ledger",first["sha256"])
    assert not out["live_database_changed"] and out["revision"]==first["revision"]
    folder=path.parent/"recovery"
    assert (folder/out["file"]).stat().st_mode & 0o077==0
    with local_records.database(folder/out["file"]) as db:
        assert db.execute("SELECT body FROM entries").fetchone()[0]=='{"name":"Rae"}'
    assert path.read_bytes()==live
    with pytest.raises(ValueError):
        local_backup.restore_copy(ROOT,"ledger","../")
    source=folder/first["file"]
    source.write_bytes(source.read_bytes()+b"changed")
    with pytest.raises(ValueError,match="snapshot_changed"):
        local_backup.restore_copy(ROOT,"ledger",first["sha256"])
    assert path.read_bytes()==live


def test_staged_secret_blocks_advisory_separate_and_no_leak(state):
    def git(*args):
        subprocess.run(["git","-C",str(state),*args],capture_output=True,check=True)
    git("init")
    src=state/"demo.py"
    src.write_text("broken =")
    git("add","demo.py")
    assert release_check.review(state,scanner=None)["status"]=="blocked"
    result=release_check.review(state)
    assert result["status"]=="checked" and result["advisory"] and not result["release_authority"]
    assert result["installed_python_components"] and result["source"][0]["file"]=="demo.py"
    fake="ghp_"+"x"*25
    src.write_text(fake)
    git("add","demo.py")
    src.write_text("safe=1")
    result=release_check.review(state)
    assert result["status"]=="failed" and fake not in str(result) and "source" not in result


def test_per_story_rollup_and_conflict(state):
    story="RIG-0020.5"
    assert story_usage(ROOT,story)["status"]=="unavailable"
    ledger=UsageLedger(shared_state_database(ROOT))
    def event(key,status,task=story):
        return ledger.record(dict(attempt_id=key, execution_id="execution",provider="private-provider",
            model="secret-model", task_id=task,workflow_id="workflow",workspace_id="rig-build",
            status=status,agent_id="mary",operation="interpret",billing_type="metered",input_tokens=7))
    event("one","started")
    event("one","succeeded")
    event("one","succeeded")
    event("two","started")
    event("two","failed","RIG-0002.6")
    event("three","succeeded","RIG-0002.6")
    result=web_controller.run_action(ROOT,"story-usage",dict(story=story))
    assert result["overall"]["attempts"]==1 and result["overall"]["unknown_cost_attempts"]==1
    assert result["daily"][0]["agents"]["mary"]["metrics"]["input_tokens"]["known_total"]==7
    assert result["conflicting_attempts"]==1 and "secret" not in str(result)
    with pytest.raises(ValueError):
        story_usage(ROOT,"arbitrary")


def test_health_is_local_only_and_redacted(monkeypatch):
    monkeypatch.setattr(vector,"_read_config",lambda:dict(mode="http",host="other"))
    monkeypatch.setattr(vector,"health",lambda:pytest.fail("unexpected connection"))
    assert web_controller.run_action(ROOT,"vector-health",{})["status"]=="not_checked"
    monkeypatch.setattr(vector,"_read_config",lambda:dict(mode="http",host="127.0.0.1"))
    monkeypatch.setattr(vector,"health",lambda:dict(status="degraded",host="private"))
    assert web_controller.run_action(ROOT,"vector-health",{})=={"status":"degraded"}
